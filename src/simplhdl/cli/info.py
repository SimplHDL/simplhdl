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

    def print_source_files(self) -> None:
        def fields(file):
            return (file.path, file.fileset, file.library, file.usage, file.file_type, file.generated, file.properties)

        source = self.model.files(view="source")
        active = self.model.files(view="active")
        try:
            differs = [fields(file) for file in source] != [fields(file) for file in active]
        except RecursionError:
            # Detached type properties may contain cycles; retain both views rather than guessing equality.
            differs = True
        if self.args.generate or differs:
            self.console.print("SOURCE FILES:")
            Inspector(self.model, console=self.console).print_source_files()
            self.console.print("ACTIVE FILES:")

    def print_files(self) -> None:
        self.print_source_files()
        inspector = Inspector(self.model, files=getattr(self, "selected", None), console=self.console)
        inspector.print_files()
        inspector.graph_files(self.builddir)

    def print_filesets(self) -> None:
        self.print_source_files()
        inspector = Inspector(self.model, files=getattr(self, "selected", None), console=self.console)
        inspector.print_filesets()
        inspector.graph_files(self.builddir)
        inspector.graph_filesets(self.builddir)

    def print_hooks(self) -> None:
        self.console.print("HOOKS:")
        for name, value in self.model.hooks.items():
            self.console.print(f"  - {name}: {list(value)}")

    def print_libraries(self) -> None:
        self.console.print("LIBRARIES:")
        for library in self.model.libraries:
            self.console.print(f"  - {library.name}")

    def print_parameters(self) -> None:
        self.console.print("PARAMETERS")
        for name, value in self.model.parameters.items():
            self.console.print(f"  - {name}: {value}")

    def print_generics(self) -> None:
        self.console.print("GENERICS")
        for name, value in self.model.generics.items():
            self.console.print(f"  - {name}: {value}")

    def print_defines(self) -> None:
        self.console.print("DEFINES")
        for name, value in self.model.defines.items():
            self.console.print(f"  - {name}: {value}")

    def print_plusargs(self) -> None:
        self.console.print("PLUSARGS")
        for name, value in self.model.plusargs.items():
            self.console.print(f"  - {name}: {value}")

    def print_toplevels(self) -> None:
        self.console.print("TOPLEVELS")
        for top in self.model.top_levels:
            self.console.print(f"  - {top}")

    def print_resources(self) -> None:
        self.console.print("RESOURCES")
        for resource in (lib for lib in self.model.libraries if lib.external):
            self.console.print(f"  - {resource.name}: {resource.path}")

    def print_project(self) -> None:
        self.console.print("PROJECTNAME")
        self.console.print(f"  - {self.model.name}")

    def print_part(self) -> None:
        self.console.print("PART")
        self.console.print(f"  - {self.model.part}")

    def print_info(self) -> None:
        self.print_project()
        self.console.print()
        self.print_part()
        self.console.print()
        self.print_toplevels()
        self.console.print()
        self.print_plusargs()
        self.console.print()
        self.print_defines()
        self.console.print()
        self.print_parameters()
        self.console.print()
        self.print_generics()
        self.console.print()
        self.print_hooks()
        self.console.print()
        self.print_resources()
        self.console.print()
        self.print_libraries()
        self.console.print()
        self.print_filesets()
