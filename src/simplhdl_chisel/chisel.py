from __future__ import annotations

import logging
import os
import shutil
import tempfile
from hashlib import sha256
from pathlib import Path

from simplhdl.api.v1 import Generator
from simplhdl.plugin.flow import FlowCategory
from simplhdl.project.files import ChiselBuildFile, UsedIn
from simplhdl.utils import sh

logger = logging.getLogger(__name__)


def _digest(path):
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def _file_state(path):
    stat = path.stat()
    return (_digest(path), stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns)


class ChiselGenerator(Generator):
    # Temporary hint for the legacy inspection interface, not an execution filter.
    supported_file_types = (ChiselBuildFile,)
    inspection_input_type = "chiselbuildfile"

    @staticmethod
    def inspection_applies(flow):
        """The registered build type and Flow purposes cover all possible inputs."""
        return True

    def accepts_inspection_input(self, file, flow):
        """Offer a usage hint only; execution queries the shared v1 model."""
        category = getattr(flow, "category", FlowCategory.DEFAULT)
        if category == FlowCategory.SIMULATION:
            return UsedIn.SIMULATION in file.usedin
        if category == FlowCategory.IMPLEMENTATION:
            return UsedIn.IMPLEMENTATION in file.usedin
        return True

    def run(self, context, config, project, flow, generator_dir):
        purposes = flow.categories & {"simulation", "implementation"}
        inputs = project.files(file_type="chiselbuildfile", usage=purposes or None)
        if not inputs:
            return

        logger.debug("Running Chisel Generator")
        outputs = []
        for source in inputs:
            name = source.path.parent.name
            identity = sha256(os.fsencode(str(source.path))).hexdigest()
            workspace_root = generator_dir / "projects" / name / identity
            # Never refresh or delete an old workspace: it may contain user-owned data.
            # Refuse symlinked parents before creating a uniquely owned directory.
            if any(
                path.is_symlink()
                for path in (generator_dir, workspace_root.parent.parent, workspace_root.parent, workspace_root)
            ):
                raise ValueError(f"Chisel workspace has a symlinked parent: {workspace_root}")
            workspace_root.mkdir(parents=True, exist_ok=True)
            output_dir = Path(tempfile.mkdtemp(prefix="run-", dir=workspace_root))
            sbt_dir = Path(tempfile.mkdtemp(prefix="sbt-", dir=workspace_root))

            excluded = generator_dir.resolve()

            def ignore_build(directory, names):
                ignored = []
                for name in names:
                    path = Path(directory) / name
                    target = path.resolve()
                    if target.is_relative_to(excluded) or (path.is_symlink() and excluded.is_relative_to(target)):
                        ignored.append(name)
                return ignored

            shutil.copytree(source.path.parent, output_dir, dirs_exist_ok=True, ignore=ignore_build)
            copied_verilog = {path: _file_state(path) for path in output_dir.rglob("*.v") if path.is_file()}
            sh(["sbt", "--sbt-dir", str(sbt_dir.resolve()), "run"], cwd=output_dir, output=True)
            generated = []
            for path in sorted(output_dir.rglob("*.v")):
                if path.is_symlink():
                    raise ValueError(f"Chisel output is a symlink: {path}")
                if not path.is_file():
                    continue
                if path not in copied_verilog or _file_state(path) != copied_verilog[path]:
                    generated.append(path)
                else:
                    logger.warning(
                        "Cannot determine whether sbt emitted unchanged copied Verilog '%s'; "
                        "it is not registered. File metadata may not reveal every rewrite.",
                        path,
                    )
            outputs.append((source, generated))

        with project.edit():
            for source, files in outputs:
                anchor = source
                for file in files:
                    anchor = project.add_generated_file(
                        file.absolute(),
                        fileset=source.fileset,
                        file_type="verilogfile",
                        library=source.library,
                        usage=source.usage,
                        inputs=[source],
                        insert_after=anchor,
                    )
