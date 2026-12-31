from __future__ import annotations

try:
    from importlib.resources import files as resources_files
except ImportError:
    from importlib_resources import files as resources_files
import logging
import os
import re
import shutil
import tempfile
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
from simplhdl.utils import CalledShError, dict2str, generate_from_template, sh

from .resources.templates import vivado as templates
from .staging import (
    check_flow_scripts,
    check_project_ownership,
    check_staging_root,
    record_flow_scripts,
    record_project_ownership,
    record_vendor_outputs,
    require_staged,
    staged_input_paths,
)
from .workspace import (
    check_protected_output,
    check_public_output,
    copy_scripts,
    marker_state,
    prepare_workspace,
    publish_output,
    record_flow_log,
    record_workspace,
    verify_marker,
)

logger = logging.getLogger(__name__)
PROJECT_OUTPUT_SUFFIXES = ("cache", "gen", "hw", "ip_user_files", "runs", "sim", "srcs")


def tcl_text(value):
    """Escape text inside a Tcl double-quoted word."""
    text = str(value)
    return text.translate(
        str.maketrans({"\\": "\\\\", '"': '\\"', "$": "\\$", "[": "\\[", "]": "\\]", "\n": "\\n", "\r": "\\r"})
    )


def tcl_path(value):
    text = str(value)
    return tcl_text(text.replace("\\", "/") if os.name == "nt" else text)


def tcl_word(value):
    text = str(value)
    return text if re.fullmatch(r"[A-Za-z0-9_.:+-]+", text) else f'"{tcl_text(text)}"'


def configure_template_filters(environment):
    environment.filters.update(tcl_path=tcl_path, tcl_text=tcl_text, tcl_word=tcl_word)


def render_project(context, project, references, directory, *, paths=None):
    """Render the common Vivado scripts using model references and optional tool paths."""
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
            path=ref.path if paths is None else paths[ref],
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
    configure_template_filters(environment)
    generate_from_template(
        environment.get_template("project.tcl.j2"),
        directory,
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
    generate_from_template(environment.get_template("run.tcl.j2"), directory, project=model)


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
        configure_template_filters(environment)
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

    @staticmethod
    def _flow_log_directory(project, builddir):
        """Use a fresh private log directory without touching a user's build files."""
        builddir.mkdir(parents=True, exist_ok=True)
        protected = {ref.path.resolve() for view in ("source", "active") for ref in project.files(view=view)}
        requested = os.environ.pop("SIMPLHDL_SESSION_LOG_DIR", None)
        if requested is not None:
            directory = Path(requested)
            if (
                not directory.is_absolute()
                or directory.parent.resolve() != builddir.resolve()
                or not directory.name.startswith(".simplhdl-vivado-log-")
                or directory.is_symlink()
                or not directory.is_dir()
                or any(path.is_relative_to(directory.resolve()) for path in protected)
            ):
                raise ValueError("Unsafe session Vivado Flow log directory")
            return directory
        for _ in range(8):
            created = Path(tempfile.mkdtemp(prefix=".simplhdl-vivado-log-", dir=builddir.resolve()))
            directory = builddir / created.name
            if not any(path.is_relative_to(directory.resolve()) for path in protected):
                return directory
        raise ValueError("Cannot allocate a Vivado Flow log without colliding with a project input")

    _flow_log_acquired = staticmethod(record_flow_log)

    @staticmethod
    def _read_flow_log(text):
        return {"logs": {"simplhdl.log": text}, "unavailable_logs": ["vivado.log"]}

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"implementation"}, tools={"vivado"}, build_dir=build_dir)

    @staticmethod
    def inspection_files(context, config, project, info):
        supported = tuple(
            cls.__name__.lower() for cls in LegacyVivadoFlow.supported_file_types if cls is not UnknownFile
        )
        return [
            ref
            for ref in project.files(usage="implementation")
            if ref.file_type is None or any(context.file_types.is_kind_of(ref.file_type, kind) for kind in supported)
        ]

    def run(self, context, config, project, info):
        args = context.cli.args
        builddir = info.build_dir
        if (
            not isinstance(project.name, str)
            or not project.name
            or project.name in (".", "..")
            or "/" in project.name
            or "\\" in project.name
        ):
            raise ValueError(f"Unsafe Vivado project name: {project.name!r}")
        references = project.files(usage="implementation")
        source_paths = {ref.path.resolve() for ref in project.files(view="source")}
        protected = set(source_paths)
        ip_references = [
            ref
            for ref in references
            if ref.file_type is not None
            and any(
                context.file_types.is_kind_of(ref.file_type, kind)
                for kind in ("vivadoxcifile", "vivadoxcixfile", "vivadobdfile")
            )
        ]
        for ref in project.files():
            if ref not in ip_references:
                protected.add(ref.path.resolve())
        workspaces = set()
        for ref in ip_references:
            workspaces.add(require_staged(ref.path, builddir, protected))
        for root in {workspace.parent for workspace in workspaces}:
            workspaces.update(check_staging_root(root, protected))
        for ip_workspace in workspaces:
            protected.update(staged_input_paths(ip_workspace))
        for root in {workspace.parent for workspace in workspaces}:
            check_staging_root(root, protected)
        workspace = prepare_workspace(builddir, protected)
        projectfile = workspace / f"{project.name}.xpr"
        public_project = builddir / projectfile.name
        public_archive = builddir / f"{project.name}.zip"
        archivefile = workspace / public_archive.name
        check_public_output(public_project, projectfile, protected, ".simplhdl-vivado-public.json")
        if args.archive:
            check_public_output(public_archive, archivefile, protected, ".simplhdl-vivado-archive.json")
        for suffix in PROJECT_OUTPUT_SUFFIXES:
            target = workspace / f"{project.name}.{suffix}"
            public = builddir / target.name
            check_protected_output(public, protected)
            if target.exists():
                check_public_output(public, target, protected, f".simplhdl-vivado-output-{suffix}.json")
        identity = {
            "part": project.part,
            "top_levels": list(project.top_levels),
            "files": [[str(ref.path), ref.file_type, ref.library, sorted(ref.usage)] for ref in references],
        }
        check_project_ownership(
            projectfile,
            protected,
            required=bool(args.archive),
            identity=identity if args.archive or (args.gui and projectfile.exists()) else None,
        )
        check_flow_scripts(builddir, protected, required=bool(args.archive))

        def invoke(command, *, output=False):
            prepare_workspace(builddir, protected)
            for root in {ip_workspace.parent for ip_workspace in workspaces}:
                check_staging_root(root, protected)
            markers = [
                (workspace / ".simplhdl-workspace.json", workspace),
                (workspace / ".simplhdl-vivado-project.json", workspace),
            ]
            markers.extend((ip_workspace / ".simplhdl-owner.json", ip_workspace) for ip_workspace in workspaces)
            snapshots = [(path, root, marker_state(path, root)) for path, root in markers]
            failure = None
            try:
                sh(command, cwd=workspace, output=output)
            except CalledShError as exc:
                failure = exc
            for path, root, expected in snapshots:
                verify_marker(path, root, expected)
            for ip_workspace in workspaces:
                record_vendor_outputs(ip_workspace, protected)
            record_project_ownership(projectfile, identity, complete=failure is None)
            record_workspace(workspace, protected)
            if failure is not None:
                raise failure
            publish_output(public_project, projectfile, protected, ".simplhdl-vivado-public.json")
            for suffix in PROJECT_OUTPUT_SUFFIXES:
                target = workspace / f"{project.name}.{suffix}"
                if target.exists():
                    publish_output(
                        builddir / target.name,
                        target,
                        protected,
                        f".simplhdl-vivado-output-{suffix}.json",
                    )
            if args.archive:
                publish_output(public_archive, archivefile, protected, ".simplhdl-vivado-archive.json")

        if args.archive:
            steps = {
                "project": "archive",
                "project-exclude-results": "archive_exclude_results",
                "project-include-settings": "archive_include_settings",
            }
            invoke(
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
                output=True,
            )
            return
        if args.gui and projectfile.exists():
            invoke(["vivado", projectfile.name])
            return
        if shutil.which("vivado") is None:
            raise FileNotFoundError("vivado: not found in PATH")
        references = self.inspection_files(context, config, project, info)
        if not project.validate_compile_plan(references).can_continue:
            return
        render_project(context, project, references, builddir)
        record_flow_scripts(builddir)
        copy_scripts(builddir, workspace, protected)
        invoke(["vivado", "-mode", "batch", "-notrace", "-source", "project.tcl"], output=True)
        if args.gui:
            invoke(["vivado", projectfile.name])
        elif args.step != "project":
            invoke(
                ["vivado", projectfile.name, "-mode", "batch", "-notrace", "-source", "run.tcl", "-tclargs", args.step],
                output=True,
            )
