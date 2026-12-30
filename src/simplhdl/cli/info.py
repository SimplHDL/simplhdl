from __future__ import annotations

from rich.console import Console

from ..api.v1 import Flow, FlowInfo
from ..api.v1.inspection import Inspector


class Info(Flow):
    @classmethod
    def add_arguments(cls, parser) -> None:
        parser.add_argument("--files", action="store_true", help="List files in project")
        parser.add_argument("--filesets", action="store_true", help="List files sets in project")
        parser.add_argument("--libraries", action="store_true", help="List libraries in project")
        parser.add_argument("--hooks", action="store_true", help="List hooks in project")
        parser.add_argument("--flow", dest="infoflow", help="List project based on flow")
        parser.add_argument("-g", "--generate", action="store_true", help="Run generators before listing files")

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"default"}, build_dir=build_dir)

    def run(self, context, config, project, info) -> None:
        self.console = Console()
        self.args = context.cli.args
        self.model = project
        self.builddir = info.build_dir
        if self.args.files:
            self.print_files()
        elif self.args.filesets:
            self.print_filesets()
        elif self.args.libraries:
            self.print_libraries()
        elif self.args.hooks:
            self.print_hooks()
        else:
            self.print_info()

    def print_files(self) -> None:
        inspector = Inspector(
            self.model,
            files=getattr(self, "selected", None),
            console=self.console,
            protected_outputs=[self.builddir / "simplhdl.log"],
        )
        inspector.print_source_view(force=self.args.generate)
        inspector.print_files()
        inspector.graph_files(self.builddir)

    def print_filesets(self) -> None:
        inspector = Inspector(
            self.model,
            files=getattr(self, "selected", None),
            console=self.console,
            protected_outputs=[self.builddir / "simplhdl.log"],
        )
        inspector.print_source_view(force=self.args.generate)
        inspector.print_filesets()
        inspector.graphs(self.builddir)

    def print_hooks(self) -> None:
        Inspector(self.model, files=(), console=self.console).print_hooks()

    def print_libraries(self) -> None:
        Inspector(self.model, files=(), console=self.console).print_libraries()

    def print_info(self) -> None:
        inspector = Inspector(
            self.model,
            files=getattr(self, "selected", None),
            console=self.console,
            protected_outputs=[self.builddir / "simplhdl.log"],
        )
        inspector.print_info(self.builddir, force_source=self.args.generate)
