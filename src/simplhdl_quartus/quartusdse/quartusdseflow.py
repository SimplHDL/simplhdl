import logging
import shutil
from argparse import Namespace
from pathlib import Path

from simplhdl import Project
from simplhdl.plugin import FlowTools, ImplementationFlow
from simplhdl.utils import sh

from ..quartusflow import LegacyQuartusFlow as QuartusFlow
from ..resources.templates import quartus as templates

logger = logging.getLogger(__name__)


class QuartusDseFlow(ImplementationFlow):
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
