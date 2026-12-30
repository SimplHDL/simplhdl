from __future__ import annotations

import logging
import os
import shutil
from hashlib import sha256
from pathlib import Path

from simplhdl.api.v1 import Generator
from simplhdl.project.files import ChiselBuildFile
from simplhdl.utils import sh

logger = logging.getLogger(__name__)


class ChiselGenerator(Generator):
    # Temporary hint for the legacy inspection interface, not an execution filter.
    supported_file_types = (ChiselBuildFile,)

    def run(self, context, config, project, flow, generator_dir):
        purposes = flow.categories & {"simulation", "implementation"}
        inputs = project.files(file_type="chiselbuildfile", usage=purposes or None)
        if not inputs:
            return

        logger.debug("Running Chisel Generator")
        sbt_dir = generator_dir / "sbt"
        (generator_dir / "ivy2").mkdir(parents=True, exist_ok=True)
        outputs = []
        for source in inputs:
            name = source.path.parent.name
            identity = sha256(os.fsencode(str(source.path))).hexdigest()
            output_dir = generator_dir / "projects" / name / identity
            # An old workspace may contain symlinks created by the legacy generator.
            # Refuse to copy through them, which could overwrite original inputs.
            if any(path.is_symlink() for path in (output_dir, output_dir.parent, output_dir.parent.parent)) or any(
                (root / entry).is_symlink()
                for directory, dirs, files in os.walk(output_dir)
                for root in [Path(directory)]
                for entry in (*dirs, *files)
            ):
                raise ValueError(f"Chisel workspace contains a symlink: {output_dir}")

            def ignore_build(directory, names):
                return [
                    name
                    for name in names
                    if flow.build_dir.resolve().is_relative_to((Path(directory) / name).resolve())
                ]

            shutil.copytree(source.path.parent, output_dir, dirs_exist_ok=True, ignore=ignore_build)
            sh(["sbt", "--sbt-dir", str(sbt_dir.resolve()), "run"], cwd=output_dir, output=True)
            outputs.append((source, sorted(output_dir.rglob("*.v"))))

        with project.edit():
            for source, files in outputs:
                anchor = source
                for file in files:
                    anchor = project.add_generated_file(
                        file.absolute(),
                        fileset=source.fileset,
                        file_type="verilogfile",
                        library=source.library,
                        inputs=[source],
                        insert_after=anchor,
                    )
