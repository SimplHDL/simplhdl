from __future__ import annotations

import logging
import json
import shutil
from argparse import Namespace
from pathlib import Path

from simplhdl import Project
from simplhdl.api.v1 import Flow, FlowInfo
from simplhdl.plugin import FlowError, FlowTools, ImplementationFlow
from simplhdl.utils import sh

from ..quartusflow import LegacyQuartusFlow as QuartusFlow
from ..quartusflow import _invoke_quartus, auxiliary_flow_log, prepare_quartus_project
from ..resources.templates import quartus as templates

logger = logging.getLogger(__name__)


class LegacyQuartusDseFlow(ImplementationFlow):
    @classmethod
    def parse_args(self, subparsers) -> None:
        parser = subparsers.add_parser("quartus-dse", help="Quartus Design Space Explore Flow")
        parser.add_argument("--gui", action="store_true", help="Open project in Quartus GUI")
        parser.add_argument(
            "--dse-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for Quartus Design Space Explore command",
        )
        parser.add_argument(
            "--dse-file",
            action="store",
            metavar="FILE",
            help="The .dse configuration file to be used for this project",
        )
        parser.add_argument(
            "--num-seeds",
            action="store",
            help="Number of seeds to sweep as part of the exploration space. "
            + "DSE auto-generates seed values when this is provided",
        )

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.templates = templates
        self.tools.add(FlowTools.QUARTUS)

    def _attach_v1_project_view(self, project_view):
        self._quartus_project_view = project_view

    def run(self) -> None:
        quartus = QuartusFlow("quartus", None, self.project, self.builddir)
        try:
            if hasattr(self, "_quartus_project_view"):
                quartus._attach_v1_project_view(self._quartus_project_view)
            quartus.validate()
            quartus.configure()
            quartus.generate()
            self.execute(quartus)
        finally:
            quartus._close_log()

    def execute(self, quartus=None):
        if quartus is None:
            quartus = QuartusFlow("quartus", None, self.project, self.builddir)
            try:
                if hasattr(self, "_quartus_project_view"):
                    quartus._attach_v1_project_view(self._quartus_project_view)
                return self.execute(quartus)
            finally:
                quartus._close_log()
        name = self.project.name
        if self.args.gui:
            quartus._invoke(["quartus_dsew", name], runner=sh, cwd=self.builddir)
            return
        args = self.args.dse_args
        if self.args.num_seeds:
            args += f" --num-seeds {self.args.num_seeds}"
        if self.args.dse_file:
            args += f" --use-dse-file {self.args.dse_file}"
        command = f"quartus_dse {args} {name}".split()
        quartus._invoke(command, runner=sh, cwd=self.builddir, output=True)

    def is_tool_setup(self) -> None:
        exit: bool = False
        if shutil.which("quartus_sh") is None:
            logger.error("quartus_sh: not found in PATH")
            exit = True
        if shutil.which("quartus") is None:
            logger.error("quartus: not found in PATH")
            exit = True
        if exit:
            raise FileNotFoundError("Quartus is not setup correctly")


class QuartusDseFlow(LegacyQuartusDseFlow, Flow):
    def __init__(self, *legacy_args):
        # Temporary construction support for legacy inspection.
        if legacy_args:
            super().__init__(*legacy_args)

    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument("--gui", action="store_true", help="Open project in Quartus GUI")
        parser.add_argument("--dse-args", default="", metavar="ARGS", help="Extra arguments for Quartus DSE")
        parser.add_argument("--dse-file", metavar="FILE", help="The .dse configuration file")
        parser.add_argument("--num-seeds", help="Number of seeds to sweep")

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"implementation"}, tools={"quartus"}, build_dir=build_dir)

    @staticmethod
    def _flow_log_guard(project, builddir):
        return auxiliary_flow_log(project, builddir, "quartus-dse")

    def run(self, context, config, project, info):
        self._run(context, project, info)

    def _run(self, context, project, info):
        builddir = info.build_dir.resolve()
        marker = builddir / ".simplhdl-quartus-dse.json"
        sources = {reference.path.resolve() for reference in project.files(view="source")}
        sources.update(reference.path.resolve() for reference in project.files())
        if marker.is_symlink() or marker.resolve() in sources:
            raise FlowError(f"Unsafe DSE ownership record: {marker}")
        if marker.exists():
            try:
                if not marker.is_file() or marker.stat().st_nlink != 1:
                    raise ValueError("unsafe record")
                record = json.loads(marker.read_text())
                if record.get("plugin") != "simplhdl.quartus-dse" or not isinstance(record.get("files"), dict):
                    raise ValueError("invalid record")
            except (OSError, ValueError, AttributeError) as exc:
                raise FlowError(f"Unknown ownership of {marker}") from exc
        else:
            record = {"plugin": "simplhdl.quartus-dse", "files": {}}

        def stamp(path):
            stat = path.stat()
            return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]

        scripts = [builddir / "project.tcl", builddir / "run.tcl"]
        for path in scripts:
            if path.resolve() in sources or path.is_symlink():
                raise FlowError(f"Unsafe DSE destination: {path}")
            if path.exists() and (
                not path.is_file() or path.stat().st_nlink != 1 or record["files"].get(path.name) != stamp(path)
            ):
                raise FlowError(f"Unknown ownership of {path}")
        try:
            prepared = prepare_quartus_project(context, project, builddir)
        finally:
            for path in scripts:
                if path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1:
                    record["files"][path.name] = stamp(path)
            if record["files"]:
                marker.write_text(json.dumps(record))
        if not prepared:
            return
        args = context.cli.args
        if args.gui:
            command = ["quartus_dsew", project.name]
            _invoke_quartus(command, project_view=project, runner=sh, cwd=info.build_dir)
        else:
            extra = args.dse_args
            if args.num_seeds:
                extra += f" --num-seeds {args.num_seeds}"
            if args.dse_file:
                extra += f" --use-dse-file {args.dse_file}"
            command = f"quartus_dse {extra} {project.name}".split()
            _invoke_quartus(command, project_view=project, runner=sh, cwd=info.build_dir, output=True)
