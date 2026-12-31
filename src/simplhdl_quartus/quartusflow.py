from __future__ import annotations

try:
    from importlib.resources import files as resources_files
except ImportError:
    from importlib_resources import files as resources_files
import logging
import os
import shutil
import json
from argparse import Namespace
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

from simplhdl import Project, FileOrder, FilesetOrder
from simplhdl.api.v1 import Flow, FlowInfo
from simplhdl.plugin import FlowError, FlowTools, GeneratorError, ImplementationFlow
from simplhdl.project.files import (
    EdifFile,
    HdlSearchPath,
    MemoryHexFile,
    MemoryInitFile,
    QuartusIniFile,
    QuartusIpFile,
    QuartusQipFile,
    QuartusQsfFile,
    QuartusQsysFile,
    QuartusSourceTclFile,
    QuartusStpFile,
    SdcFile,
    SystemVerilogFile,
    TclFile,
    UnknownFile,
    VerilogFile,
    VerilogIncludeFile,
    VhdlFile,
    UsedIn,
)
from simplhdl.utils import generate_from_template, same_path, sh

from .resources.templates import quartus as templates

logger = logging.getLogger(__name__)

_auxiliary_log_state = ContextVar("quartus_auxiliary_log_state", default=None)


def _auxiliary_log_marker(builddir):
    state = _auxiliary_log_state.get()
    if state is None or state["builddir"] != builddir.resolve():
        return ()
    if _auxiliary_marker_state(state["marker"], state["protected"]) != state["marker_state"]:
        raise FlowError(f"Unknown ownership of {state['marker']}")
    return (state["marker"],) if state["marker_state"] is not None else ()


def _auxiliary_marker_state(marker, protected):
    if marker.is_symlink() or marker.resolve() in protected:
        raise FlowError(f"Unsafe flow log ownership record: {marker}")
    if not marker.exists():
        return None
    if not marker.is_file() or marker.stat().st_nlink != 1:
        raise FlowError(f"Unsafe flow log ownership record: {marker}")
    info = marker.stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _check_export_log_guard(builddir):
    state = _auxiliary_log_state.get()
    if state is None or state["flow"] != "quartus-export" or state["builddir"] != builddir.resolve():
        raise FlowError("Quartus export log ownership guard is not active")
    if _auxiliary_marker_state(state["marker"], state["protected"]) != state["marker_state"]:
        raise FlowError(f"Unknown ownership of {state['marker']}")
    return state


def _note_export_record(builddir, marker):
    state = _check_export_log_guard(builddir)
    if marker.is_symlink() or not marker.is_file() or marker.stat().st_nlink != 1:
        raise FlowError(f"Unsafe export ownership record: {marker}")
    info = marker.stat()
    state["export_record"] = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


@contextmanager
def auxiliary_flow_log(project, builddir, flow_name):
    """Guard the core-owned log with the auxiliary Flow's ownership record."""
    from .spd import _qsys_related

    builddir = builddir.resolve()
    log = builddir / "simplhdl.log"
    marker = builddir / f".simplhdl-{flow_name}-log.json"
    protected = {reference.path.resolve() for reference in project.files(view="source")}
    protected.update(reference.path.resolve() for reference in project.files())
    if marker.is_symlink() or marker.resolve() in protected or log.is_symlink() or log.resolve() in protected:
        raise FlowError(f"Unsafe flow log: {log}")
    if marker.exists():
        try:
            if not marker.is_file() or marker.stat().st_nlink != 1:
                raise ValueError("unsafe record")
            record = json.loads(marker.read_text())
            if record.get("plugin") != f"simplhdl.{flow_name}":
                raise ValueError("invalid record")
        except (OSError, ValueError, AttributeError) as exc:
            raise FlowError(f"Unknown ownership of {marker}") from exc
    else:
        record = {}

    def stamp(path):
        stat = path.stat()
        return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]

    if log.exists() and (not log.is_file() or log.stat().st_nlink != 1 or record.get("log") != stamp(log)):
        raise FlowError(f"Unknown ownership of {log}")

    def log_state():
        if log.is_symlink():
            raise FlowError(f"Unsafe flow log: {log}")
        if not log.exists():
            return None
        if not log.is_file() or log.stat().st_nlink != 1:
            raise FlowError(f"Unsafe flow log: {log}")
        info = log.stat()
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    state = {
        "flow": flow_name,
        "builddir": builddir,
        "marker": marker,
        "protected": protected,
        "marker_state": _auxiliary_marker_state(marker, protected),
        "export_record": record.get("export_record"),
        "log_state": log_state(),
        "published": False,
    }

    def before_log_open():
        from .staging import owned_input_and_tool_paths, tool_workspaces

        sources = {reference.path.resolve() for reference in project.files(view="source")}
        paths = sources | {reference.path.resolve() for reference in project.files()}
        for view in ("source", "active"):
            for reference in project.files(view=view, file_type="quartusqsysfile"):
                source = reference.path
                if source.is_file():
                    paths.update(source.parent / name for name in _qsys_related(source))
        qsys_files = project.files(usage="implementation", file_type="quartusqsysfile")
        qsys_owners = {owner.resolve() for owner, _ in tool_workspaces(qsys_files, sources)}
        for reference in qsys_files:
            candidates = (
                reference.path.parent / f".{reference.path.name}.owner.json",
                reference.path.parent / f".{reference.path.name}.zip.owner.json",
            )
            if not any(path.resolve() in qsys_owners for path in candidates):
                raise FlowError(f"Cannot safely write Flow log: Qsys input was not staged: {reference.path}")
        ip_files = [
            *project.files(usage="implementation", file_type="quartusipfile"),
            *qsys_files,
        ]
        paths.update(owned_input_and_tool_paths(ip_files, sources))
        if any(same_path(path, log) or same_path(path, marker) for path in paths):
            raise FlowError(f"Flow log or ownership record is a Qsys-related input: {log}")
        if _auxiliary_marker_state(marker, protected) != state["marker_state"]:
            raise FlowError(f"Unknown ownership of {marker}")
        if log_state() != state["log_state"]:
            raise FlowError(f"Unknown ownership of {log}")

    def log_opened():
        state["published"] = True

    token = _auxiliary_log_state.set(state)
    try:
        yield SimpleNamespace(before_log_open=before_log_open, log_opened=log_opened)
    finally:
        _auxiliary_log_state.reset(token)
        if state["published"] and not log.is_symlink() and log.is_file() and log.stat().st_nlink == 1:
            if _auxiliary_marker_state(marker, protected) != state["marker_state"]:
                raise FlowError(f"Unknown ownership of {marker}")
            final = {"plugin": f"simplhdl.{flow_name}", "log": stamp(log)}
            if flow_name == "quartus-export":
                final["export_record"] = state["export_record"]
            marker.write_text(json.dumps(final))


def _invoke_quartus(command, *, project_view=None, legacy_files=(), builddir=None, runner=sh, **options):
    """Guard plugin-owned staged inputs around a vendor tool invocation."""
    from .staging import check_tool_workspaces, record_tool_outputs, tool_workspaces

    if project_view is None:
        # A legacy caller without the shared view cannot identify declared sources.
        # Continue only when there are no staged Quartus ownership records.
        for file in legacy_files:
            path = file.path
            if not path.is_absolute():
                path = builddir / path
            markers = (path.parent / f".{name}.owner.json" for name in (path.name, f"{path.name}.zip"))
            if any(marker.exists() or marker.is_symlink() for marker in markers):
                raise GeneratorError("Cannot safely run Quartus staging without the shared project view")
        return runner(command, **options)
    source_paths = {reference.path.resolve() for reference in project_view.files(view="source")}
    ip_files = [
        *project_view.files(usage="implementation", file_type="quartusipfile"),
        *project_view.files(usage="implementation", file_type="quartusqsysfile"),
    ]
    workspaces = tool_workspaces(ip_files, source_paths)
    check_tool_workspaces(workspaces, source_paths)
    result = runner(command, **options)
    for owner, source in workspaces:
        record_tool_outputs(owner, source, source_paths)
    return result


def prepare_quartus_project(context, project, builddir, *, path_for=None, files=None):
    """Generate a Quartus project from the shared model before invoking a workflow."""
    if not project.top_levels:
        raise ValueError("No top level specified")
    LegacyQuartusFlow.is_tool_setup(None)
    registry = context.file_types
    supported = tuple(cls.__name__.lower() for cls in LegacyQuartusFlow.supported_file_types if cls is not UnknownFile)

    def kind(reference, name):
        return reference.file_type is not None and registry.is_kind_of(reference.file_type, name)

    if files is None:
        files = [
            file
            for file in project.files(usage="implementation")
            if file.file_type is None or any(kind(file, name) for name in supported)
        ]
    if not project.validate_compile_plan(files).can_continue:
        return False
    if path_for is not None:

        class FileForProject:
            def __init__(self, reference):
                self.reference = reference
                self.path = path_for(reference)

            def __getattr__(self, name):
                return getattr(self.reference, name)

        files = [FileForProject(file) for file in files]
    environment = Environment(loader=FileSystemLoader(resources_files(templates)), trim_blocks=True)
    updated = generate_from_template(
        environment.get_template("project-v1.tcl.j2"), builddir / "project.tcl", project=project, files=files, kind=kind
    )
    generate_from_template(environment.get_template("run.tcl.j2"), builddir, project=project)
    if updated:
        _invoke_quartus(["quartus_sh", "-t", "project.tcl"], project_view=project, cwd=builddir, output=True)
    return True


class LegacyQuartusFlow(ImplementationFlow):
    supported_file_types = (
        HdlSearchPath,
        VerilogIncludeFile,
        VerilogFile,
        SystemVerilogFile,
        VhdlFile,
        SdcFile,
        TclFile,
        QuartusSourceTclFile,
        QuartusIpFile,
        QuartusQipFile,
        QuartusQsysFile,
        MemoryInitFile,
        MemoryHexFile,
        QuartusQsfFile,
        QuartusIniFile,
        QuartusStpFile,
        EdifFile,
        UnknownFile,
    )

    @classmethod
    def parse_args(self, subparsers) -> None:
        parser = subparsers.add_parser("quartus", help="Quartus FPGA Build Flow")
        parser.add_argument(
            "-s",
            "--step",
            action="store",
            choices=["project", "elaborate", "implement", "finalize", "compile"],
            default="compile",
            help="flow step to run",
        )
        parser.add_argument("--gui", action="store_true", help="Open project in Quartus GUI")
        parser.add_argument(
            "--archive",
            choices=["project", "project-service-request", "project-source"],
            help="Archive Quartus project, settings and results",
        )

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.templates = templates
        self.tools.add(FlowTools.QUARTUS)

    def _attach_v1_project_view(self, project_view):
        self._quartus_project_view = project_view

    def _invoke(self, command, *, runner=None, **options):
        return _invoke_quartus(
            command,
            project_view=getattr(self, "_quartus_project_view", None),
            legacy_files=self.get_files(),
            builddir=self.builddir,
            runner=runner or sh,
            **options,
        )

    def run(self) -> None:
        if self.args.archive:
            self.archive()
        else:
            self.validate()
            self.configure()
            self.generate()
            self.execute(self.args.step)

    def archive(self) -> None:
        name = self.project.name
        if self.args.archive == "project":
            fileset = "full_db"
        elif self.args.archive == "project-service-request":
            fileset = "sr"
        elif self.args.archive == "project-source":
            fileset = "basic"
        else:
            raise Exception("Unknown value for argument --archive: {self.args.archive}")
        command = (
            f"quartus_sh --archive -use_file_set {fileset} -revision {name} -no_discover -output {name}.qar {name}"  # noqa
        )
        self._invoke(command.split(), output=True, cwd=self.builddir)

    def validate(self):
        if not self.project.defaultDesign.toplevels:
            raise Exception("No top level specified")

    def configure(self):
        os.makedirs(self.builddir, exist_ok=True)
        self.is_tool_setup()

    def generate(self):
        templatedir = resources_files(templates)
        environment = Environment(loader=FileSystemLoader(templatedir), trim_blocks=True)

        template = environment.get_template("project.tcl.j2")
        project_updated = generate_from_template(
            template,
            self.builddir,
            HdlSearchPath=HdlSearchPath,
            isinstance=isinstance,
            VerilogIncludeFile=VerilogIncludeFile,
            VerilogFile=VerilogFile,
            SystemVerilogFile=SystemVerilogFile,
            VhdlFile=VhdlFile,
            SdcFile=SdcFile,
            QuartusIpFile=QuartusIpFile,
            EdifFile=EdifFile,
            QuartusQsfFile=QuartusQsfFile,
            QuartusStpFile=QuartusStpFile,
            QuartusQipFile=QuartusQipFile,
            QuartusQsysFile=QuartusQsysFile,
            QuartusSourceTclFile=QuartusSourceTclFile,
            QuartusIniFile=QuartusIniFile,
            MemoryInitFile=MemoryInitFile,
            MemoryHexFile=MemoryHexFile,
            TclFile=TclFile,
            project=self.project,
            UsedIn=UsedIn,
            FileOrder=FileOrder,
            FilesetOrder=FilesetOrder,
            files=self.get_files(),
        )
        template = environment.get_template("run.tcl.j2")
        generate_from_template(template, self.builddir, project=self.project)
        command = "quartus_sh -t project.tcl".split()
        self.is_tool_setup()
        if project_updated:
            self._invoke(command, cwd=self.builddir, output=True)

    def execute(self, step: str):
        name = self.project.name
        if self.args.gui:
            self._invoke(["quartus", name], cwd=self.builddir)
            return

        command = f"quartus_sh -t run.tcl {step} -project {name}".split()
        logfile = self.builddir.joinpath("quartus.log")
        self._invoke(command, cwd=self.builddir, output=True, log=logfile)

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


class QuartusFlow(LegacyQuartusFlow, Flow):
    def __init__(self, *legacy_args):
        # Temporary compatibility for the legacy inspection flow; v1 construction is argument-free.
        if legacy_args:
            super().__init__(*legacy_args)

    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument(
            "-s", "--step", choices=["project", "elaborate", "implement", "finalize", "compile"], default="compile"
        )
        parser.add_argument("--gui", action="store_true", help="Open project in Quartus GUI")
        parser.add_argument("--archive", choices=["project", "project-service-request", "project-source"])

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"implementation"}, tools={"quartus"}, build_dir=build_dir)

    @staticmethod
    def inspection_files(context, config, project, info):
        """Select implementation inputs used by the Quartus Flow."""
        supported = tuple(
            cls.__name__.lower() for cls in LegacyQuartusFlow.supported_file_types if cls is not UnknownFile
        )
        return [
            file
            for file in project.files(usage="implementation")
            if file.file_type is None or any(context.file_types.is_kind_of(file.file_type, name) for name in supported)
        ]

    def run(self, context, config, project, info):
        args = context.cli.args
        builddir = info.build_dir

        def invoke(command, **options):
            return _invoke_quartus(command, project_view=project, runner=sh, **options)

        if args.archive:
            fileset = {"project": "full_db", "project-service-request": "sr", "project-source": "basic"}[args.archive]
            invoke(
                [
                    "quartus_sh",
                    "--archive",
                    "-use_file_set",
                    fileset,
                    "-revision",
                    project.name,
                    "-no_discover",
                    "-output",
                    f"{project.name}.qar",
                    project.name,
                ],
                output=True,
                cwd=builddir,
            )
            return
        files = self.inspection_files(context, config, project, info)
        if not prepare_quartus_project(context, project, builddir, files=files):
            return
        if args.gui:
            invoke(["quartus", project.name], cwd=builddir)
        else:
            invoke(
                ["quartus_sh", "-t", "run.tcl", args.step, "-project", project.name],
                cwd=builddir,
                output=True,
                log=builddir / "quartus.log",
            )
