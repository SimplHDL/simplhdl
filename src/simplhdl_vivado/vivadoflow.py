from __future__ import annotations

try:
    from importlib.resources import files as resources_files
except ImportError:
    from importlib_resources import files as resources_files
import logging
import os
import shutil
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

from simplhdl import Project
from simplhdl.api.v1 import Flow, FlowInfo
from simplhdl.plugin import FlowTools, ImplementationFlow
from simplhdl.project.files import (
    EdifFile,
    HdlSearchPath,
    MemoryFile,
    SystemVerilogFile,
    TclFile,
    UnknownFile,
    UsedIn,
    VerilogFile,
    VerilogIncludeFile,
    VhdlFile,
    VivadoBdFile,
    VivadoBdTclFile,
    VivadoDcpFile,
    VivadoStepFile,
    VivadoXciFile,
    VivadoXcixFile,
    VivadoXdcFile,
)
from simplhdl.utils import dict2str, generate_from_template, sh

from .resources.templates import vivado as templates

logger = logging.getLogger(__name__)


class LegacyVivadoFlow(ImplementationFlow):
    supported_file_types = (
        VerilogFile,
        SystemVerilogFile,
        VerilogIncludeFile,
        VhdlFile,
        HdlSearchPath,
        VivadoXdcFile,
        VivadoXciFile,
        VivadoXcixFile,
        VivadoBdFile,
        VivadoBdTclFile,
        VivadoDcpFile,
        VivadoStepFile,
        EdifFile,
        TclFile,
        MemoryFile,
        UnknownFile,
    )

    @classmethod
    def parse_args(self, subparsers) -> None:
        parser = subparsers.add_parser("vivado", help="Vivado FPGA Build Flow")
        parser.add_argument(
            "--step",
            action="store",
            choices=[
                "lint",
                "project",
                "elaborate",
                "synthesis",
                "opt",
                "power_opt",
                "place",
                "phys_opt",
                "route",
                "bitstream",
            ],
            default="bitstream",
            help="flow step to run",
        )
        parser.add_argument("--gui", action="store_true", help="Open project in Vivado GUI")
        parser.add_argument(
            "--archive",
            choices=["project", "project-exclude-results", "project-include-settings"],
            help="Archive Vivado project, result can be excluded",
        )

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.templates = templates
        self.tools.add(FlowTools.VIVADO)

    def is_tool_setup(self) -> None:
        exit: bool = False
        if shutil.which("vivado") is None:
            logger.error("vivado: not found in PATH")
            exit = True
        if exit:
            raise FileNotFoundError("Vivado is not setup correctly")

    def archive(self) -> None:
        name = self.project.name
        if self.args.archive == "project":
            tclargs = "archive"
        elif self.args.archive == "project-exclude-results":
            tclargs = "archive_exclude_results"
        elif self.args.archive == "project-include-settings":
            tclargs = "archive_include_settings"
        else:
            raise ValueError(f"Unknown value for argument --archive: {self.args.archive}")
        command = f"vivado {name}.xpr -mode batch -notrace -source run.tcl -tclargs {tclargs}"
        sh(command.split(), cwd=self.builddir, output=True)
        raise SystemExit

    def setup(self):
        self.is_tool_setup()
        os.makedirs(self.builddir, exist_ok=True)

    def generate(self):
        templatedir = resources_files(self.templates)
        environment = Environment(loader=FileSystemLoader(templatedir), trim_blocks=True)
        template = environment.get_template("project.tcl.j2")
        generate_from_template(
            template,
            self.builddir,
            isinstance=isinstance,
            files=self.get_files(),
            dict2str=dict2str,
            VerilogIncludeFile=VerilogIncludeFile,
            VerilogFile=VerilogFile,
            SystemVerilogFile=SystemVerilogFile,
            VhdlFile=VhdlFile,
            VivadoXdcFile=VivadoXdcFile,
            VivadoXciFile=VivadoXciFile,
            VivadoXcixFile=VivadoXcixFile,
            VivadoStepFile=VivadoStepFile,
            VivadoBdTclFile=VivadoBdTclFile,
            VivadoBdFile=VivadoBdFile,
            EdifFile=EdifFile,
            VivadoDcpFile=VivadoDcpFile,
            project=self.project,
            UsedIn=UsedIn,
        )
        template = environment.get_template("run.tcl.j2")
        generate_from_template(template, self.builddir, project=self.project)
        command = "vivado -mode batch -notrace -source project.tcl"
        sh(command.split(), cwd=self.builddir, output=True)

    def execute(self, step: str):
        name = self.project.name
        command = f"vivado {name}.xpr -mode batch -notrace -source run.tcl -tclargs {step}".split()
        sh(command, cwd=self.builddir, output=True)

    def run(self) -> None:
        if self.args.archive:
            self.archive()
        if self.args.gui:
            projectfile = self.builddir.joinpath(f"{self.project.name}.xpr")
            if not projectfile.exists():
                self.setup()
                self.generate()
            sh(["vivado", projectfile.name], cwd=self.builddir)
            return

        self.setup()
        self.generate()
        if self.args.step == "project":
            return
        self.execute(self.args.step)


class VivadoFlow(Flow):
    """API v1 Vivado workflow, with a temporary legacy-construction bridge."""

    def __new__(cls, *args, **kwargs):
        # Legacy inspection and export still construct the old flow directly.
        if args or kwargs:
            return LegacyVivadoFlow(*args, **kwargs)
        return super().__new__(cls)

    @classmethod
    def add_arguments(cls, parser):
        LegacyVivadoFlow.parse_args(SimpleNamespace(add_parser=lambda *args, **kwargs: parser))

    @classmethod
    def parse_args(cls, subparsers):
        # Temporary legacy inspection/MCP bridge.
        LegacyVivadoFlow.parse_args(subparsers)

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"implementation"}, tools={"vivado"}, build_dir=build_dir)

    def run(self, context, config, project, info):
        args = context.cli.args
        builddir = info.build_dir
        if args.archive:
            steps = {
                "project": "archive",
                "project-exclude-results": "archive_exclude_results",
                "project-include-settings": "archive_include_settings",
            }
            sh(
                [
                    "vivado",
                    f"{project.name}.xpr",
                    "-mode",
                    "batch",
                    "-notrace",
                    "-source",
                    "run.tcl",
                    "-tclargs",
                    steps[args.archive],
                ],
                cwd=builddir,
                output=True,
            )
            return
        projectfile = builddir / f"{project.name}.xpr"
        if args.gui and projectfile.exists():
            sh(["vivado", projectfile.name], cwd=builddir)
            return
        if shutil.which("vivado") is None:
            raise FileNotFoundError("vivado: not found in PATH")
        references = project.files(usage="implementation")
        kinds = tuple(cls.__name__.lower() for cls in LegacyVivadoFlow.supported_file_types if cls is not UnknownFile)
        references = [
            ref
            for ref in references
            if ref.file_type is None or any(context.file_types.is_kind_of(ref.file_type, kind) for kind in kinds)
        ]
        if not project.validate_compile_plan(references).can_continue:
            return
        model = SimpleNamespace(
            name=project.name,
            part=project.part,
            parameters=project.parameters,
            generics=project.generics,
            defines=project.defines,
            defaultDesign=SimpleNamespace(
                defaultLibrary=SimpleNamespace(name=project.default_library), toplevels=project.top_levels
            ),
        )
        files = [
            SimpleNamespace(
                path=ref.path,
                file_type=ref.file_type,
                library=SimpleNamespace(name=ref.library),
                scope=ref.properties.get("scope"),
            )
            for ref in references
        ]

        def is_kind(file, cls):
            if file.file_type is None:
                return cls is UnknownFile
            return context.file_types.is_kind_of(file.file_type, cls.__name__.lower())

        environment = Environment(loader=FileSystemLoader(resources_files(templates)), trim_blocks=True)
        template = environment.get_template("project.tcl.j2")
        generate_from_template(
            template,
            builddir,
            isinstance=is_kind,
            files=files,
            dict2str=dict2str,
            VerilogIncludeFile=VerilogIncludeFile,
            VerilogFile=VerilogFile,
            SystemVerilogFile=SystemVerilogFile,
            VhdlFile=VhdlFile,
            VivadoXdcFile=VivadoXdcFile,
            VivadoXciFile=VivadoXciFile,
            VivadoXcixFile=VivadoXcixFile,
            VivadoStepFile=VivadoStepFile,
            VivadoBdTclFile=VivadoBdTclFile,
            VivadoBdFile=VivadoBdFile,
            EdifFile=EdifFile,
            VivadoDcpFile=VivadoDcpFile,
            project=model,
            UsedIn=UsedIn,
        )
        generate_from_template(environment.get_template("run.tcl.j2"), builddir, project=model)
        sh(["vivado", "-mode", "batch", "-notrace", "-source", "project.tcl"], cwd=builddir, output=True)
        if args.gui:
            sh(["vivado", projectfile.name], cwd=builddir)
        elif args.step != "project":
            sh(
                ["vivado", projectfile.name, "-mode", "batch", "-notrace", "-source", "run.tcl", "-tclargs", args.step],
                cwd=builddir,
                output=True,
            )
