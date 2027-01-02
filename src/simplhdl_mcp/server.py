from __future__ import annotations

import argparse
import json
from functools import wraps
from inspect import getattr_static
from pathlib import Path
import subprocess
import sys
import traceback
from contextvars import ContextVar
from collections.abc import Callable, Mapping
from typing import Any, TypedDict, cast
from weakref import finalize

from simplhdl import __version__
from simplhdl.api.v1 import Diagnostic, DiagnosticFailure, RunContext
from simplhdl.api.v1._runtime import plugin_config
from simplhdl.plugin.flow import FlowFactory

from ._run_logs import RunLogSession
from .context import (
    build_flow_cli_args,
    build_server_instructions,
    ensure_plugins_loaded,
    get_skill_data,
    load_project,
    read_log_file,
    register_external_mcp_extensions,
    run_simpl_cli,
    serialize_model_files,
    serialize_model_fileset_tree,
    serialize_flows,
    serialize_plugins,
    serialize_project_info,
    serialize_targets,
    verify_loaded_v1_plugins,
)

_direct_run_logs = RunLogSession()
_run_logs_context: ContextVar[RunLogSession | None] = ContextVar("simplhdl_mcp_run_logs", default=None)


def _run_logs():
    return _run_logs_context.get() or _direct_run_logs


def _generated_inspection(operation: str, project: dict[str, Any], options: dict[str, Any]) -> Any:
    request = json.dumps({"operation": operation, "project": project, "options": options})
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl_mcp.inspection_worker", request],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if result.returncode:
        raise RuntimeError(f"Generated inspection failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def get_project_info(
    project_dir: str = ".",
    projectspec: str | None = None,
    outputdir: str = "_build",
) -> dict[str, Any]:
    """
    Return structured metadata for a SimplHDL project.

    Includes project name, FPGA part, top-levels, libraries, defines,
    parameters, generics, plusargs, hooks, and runnable targets.
    """
    project = load_project(project_dir=project_dir, projectspec=projectspec, outputdir=outputdir)
    return serialize_project_info(project)


class FileListResponse(TypedDict):
    """MCP list-files result and request-level inspection completeness."""

    result: list[dict[str, Any]]
    selection_declared: bool


def _list_files_response(
    project_dir: str = ".",
    projectspec: str | None = None,
    order: str = "compile",
    usedin: str | None = None,
    file_type: str | None = None,
    library: str | None = None,
    fileset: str | None = None,
    run_generators_for_flow: str | None = None,
    outputdir: str = "_build",
    flow: str | None = None,
    generate: bool = False,
    view: str = "active",
) -> FileListResponse:
    """
    List files in the SimplHDL project in 'compile' or 'hierarchy' order.

    Optional filters:
    - usedin: 'simulation' or 'implementation'
    - file_type: class name such as 'SystemVerilogFile', 'VerilogFile', 'VhdlFile', 'SystemRdlFile', 'VivadoXdcFile'
    - library: HDL library name (e.g., 'work')
    - fileset: exact fileset name
    - run_generators_for_flow: flow name (e.g., 'questasim' or 'vivado') to run code/IP generators before listing files
    - flow: inspect files in the context of this flow, including generator inputs before generation
    - generate: run generators before listing files (requires flow; may run external tools and write files)
    - view: 'active' (selected files) or 'source' (all original declarations)
    """
    project_options = dict(
        project_dir=project_dir,
        projectspec=projectspec,
        outputdir=outputdir,
        run_generators_for_flow=run_generators_for_flow,
        flow=flow,
        generate=generate,
    )
    file_options = dict(order=order, usedin=usedin, file_type=file_type, library=library, fileset=fileset, view=view)
    if generate or run_generators_for_flow:
        return cast(FileListResponse, _generated_inspection("files", project_options, file_options))
    project, inspector, declared = load_project(**project_options, return_inspection=True)
    return {
        "result": serialize_model_files(
            project, inspector.project, **file_options, selected=inspector.files, selection_declared=declared
        ),
        "selection_declared": declared,
    }


def list_files(
    project_dir: str = ".",
    projectspec: str | None = None,
    order: str = "compile",
    usedin: str | None = None,
    file_type: str | None = None,
    library: str | None = None,
    fileset: str | None = None,
    run_generators_for_flow: str | None = None,
    outputdir: str = "_build",
    flow: str | None = None,
    generate: bool = False,
    view: str = "active",
) -> list[dict[str, Any]]:
    """Return file entries; the MCP tool additionally reports request-level completeness."""
    return _list_files_response(
        project_dir,
        projectspec,
        order,
        usedin,
        file_type,
        library,
        fileset,
        run_generators_for_flow,
        outputdir,
        flow,
        generate,
        view,
    )["result"]


def get_fileset_tree(
    project_dir: str = ".",
    projectspec: str | None = None,
    order: str = "compile",
    outputdir: str = "_build",
    flow: str | None = None,
    generate: bool = False,
    view: str = "active",
) -> dict[str, Any]:
    """
    Validate the project DAG and return the fileset hierarchy and files per fileset.
    """
    project_options = dict(
        project_dir=project_dir, projectspec=projectspec, outputdir=outputdir, flow=flow, generate=generate
    )
    if generate:
        return _generated_inspection("filesets", project_options, {"order": order, "view": view})
    _, inspector, declared = load_project(**project_options, return_inspection=True)
    return serialize_model_fileset_tree(inspector, order=order, view=view, selection_declared=declared)


def list_targets(
    project_dir: str = ".",
    projectspec: str | None = None,
    outputdir: str = "_build",
) -> dict[str, Any]:
    """
    List all targets defined in the project specification and identify the default target.
    """
    project = load_project(project_dir=project_dir, projectspec=projectspec, outputdir=outputdir)
    return serialize_targets(project)


def list_flows() -> list[dict[str, Any]]:
    """
    List all registered SimplHDL flows, their categories (simulation, implementation, default),
    available steps, and CLI options.
    """
    return serialize_flows()


def list_plugins() -> dict[str, Any]:
    """
    List all registered SimplHDL plugins (built-in and third-party):
    parsers (ordered by priority), generators, flows, and registered file types/extensions.
    """
    return serialize_plugins()


def get_skill(name: str = "project-spec") -> dict[str, Any]:
    """
    Fetch a SimplHDL skill/guide (such as 'project-spec' for the active project specification format).
    """
    return get_skill_data(name=name)


def project_spec_skill_resource() -> str:
    """Return the active project specification skill markdown for `simplhdl://skills/project-spec`."""
    return str(get_skill_data("project-spec")["content"])


async def run_flow(
    flow: str,
    project_dir: str = ".",
    projectspec: str | None = None,
    outputdir: str = "_build",
    step: str | None = None,
    extra_args: list[str] | str | None = None,
    verbose: int = 0,
    timeout: int = 600,
    allow_gui: bool = False,
) -> dict[str, Any]:
    """
    Execute any SimplHDL flow (e.g., 'questasim', 'modelsim', 'vcs', 'rivierapro',
    'xsim', 'icarus', 'vivado', 'quartus', 'lint', 'encrypt', 'info', or third-party flows).
    """
    cli_args = build_flow_cli_args(
        flow=flow,
        projectspec=projectspec,
        outputdir=outputdir,
        step=step,
        extra_args=extra_args,
        verbose=verbose,
        allow_gui=allow_gui,
    )
    private_reader = _private_flow_log_reader(flow)
    if private_reader is not None:
        build_dir = (Path(project_dir).resolve() / outputdir / flow).absolute()
        session = _run_logs()
        pending = session.prepare(build_dir)
        registered = False
        try:
            result = await run_simpl_cli(
                cli_args, cwd=project_dir, timeout=timeout, report_private_log=True, session_log=pending
            )
            reported = result.pop("_private_log_file")
            if reported is not None:
                session.register(pending, reported)
                registered = True
            result["log_file"] = reported
        finally:
            if not registered:
                pending.close()
    else:
        result = await run_simpl_cli(cli_args, cwd=project_dir, timeout=timeout)
        log_path = Path(project_dir).resolve() / outputdir / flow / "simplhdl.log"
        result["log_file"] = str(log_path) if log_path.is_file() else None
    return result


async def run_target(
    target: str | None = None,
    project_dir: str = ".",
    projectspec: str | None = None,
    outputdir: str = "_build",
    verbose: int = 0,
    timeout: int = 600,
) -> dict[str, Any]:
    """
    Run a named project target (`simpl run -t <target>`) or the default target if `target` is omitted.
    """
    extra = ["-t", target] if target else []
    cli_args = build_flow_cli_args(
        flow="run",
        projectspec=projectspec,
        outputdir=outputdir,
        extra_args=extra,
        verbose=verbose,
    )
    return await run_simpl_cli(cli_args, cwd=project_dir, timeout=timeout)


async def run_lint(
    project_dir: str = ".",
    projectspec: str | None = None,
    files: list[str] | None = None,
    fix: bool = False,
    outputdir: str = "_build",
    verbose: int = 0,
    timeout: int = 300,
) -> dict[str, Any]:
    """
    Run `simpl lint` (Verible, VSG, Flake8) on the project or a specific list of files.
    """
    extra: list[str] = []
    if fix:
        extra.append("--fix")
    if files:
        extra.extend(["-f", *files])

    return await run_flow(
        flow="lint",
        project_dir=project_dir,
        projectspec=projectspec,
        outputdir=outputdir,
        extra_args=extra,
        verbose=verbose,
        timeout=timeout,
    )


def _private_flow_log_reader(flow: str):
    ensure_plugins_loaded()
    flow_class = FlowFactory.get_flows().get(flow)
    if flow_class is None:
        return None
    reader = getattr_static(flow_class, "_read_flow_log", None)
    if reader is None:
        return None
    if not isinstance(reader, (staticmethod, classmethod)):
        raise ValueError(f"Flow '{flow}' log reader must be static")
    return flow_class._read_flow_log


def read_flow_log(
    flow: str,
    project_dir: str = ".",
    outputdir: str = "_build",
    tail_lines: int = 200,
    log_file: str | None = None,
) -> dict[str, Any]:
    """
    Read the tail of `<outputdir>/<flow>/simplhdl.log` and any tool-specific `.log` files in that build directory.
    """
    reader = _private_flow_log_reader(flow)
    if reader is not None:
        if not log_file:
            raise ValueError("Pass the log_file returned by the specific run_flow invocation")
        build_dir = (Path(project_dir).resolve() / outputdir / flow).absolute()
        text = _run_logs().read(build_dir, log_file, tail_lines)
        return {"flow": flow, "build_dir": str(build_dir), **reader(text)}
    if log_file is not None:
        raise ValueError(f"Flow '{flow}' does not support a run-specific log_file")
    return read_log_file(flow=flow, project_dir=project_dir, outputdir=outputdir, tail_lines=tail_lines)


def create_server(
    *,
    severity_overrides: Mapping[str, str] | None = None,
    diagnostic_sink: Callable[[Diagnostic], None] | None = None,
) -> Any:
    """Create the server with independently configured startup diagnostics.

    API v1 extensions receive their startup plugin section and server-scoped reporter. This
    configuration and reporter are independent of any subsequent project run. Hook names and
    legacy extension integration remain provisional until API v1 is released.
    """
    try:
        from mcp.server.mcpserver import MCPServer
    except ModuleNotFoundError as exc:
        if exc.name not in {"mcp", "mcp.server", "mcp.server.mcpserver"}:
            raise
        raise ImportError("MCP SDK 2.x is required. Install or repair SimplHDL with: pip install simplhdl") from exc

    startup = RunContext(sink=diagnostic_sink)
    plugin_config(startup, "parser", "")
    startup.diagnostics.configure(severity_overrides or {})
    definitions_registered = ensure_plugins_loaded(startup)
    if not definitions_registered:
        verify_loaded_v1_plugins(startup)
    instructions = build_server_instructions()
    mcp = MCPServer("simplhdl", instructions=instructions)
    run_logs = RunLogSession()
    finalize(mcp, run_logs.close)

    @wraps(run_flow)
    async def session_run_flow(*args, **kwargs):
        token = _run_logs_context.set(run_logs)
        try:
            return await run_flow(*args, **kwargs)
        finally:
            _run_logs_context.reset(token)

    @wraps(run_lint)
    async def session_run_lint(*args, **kwargs):
        token = _run_logs_context.set(run_logs)
        try:
            return await run_lint(*args, **kwargs)
        finally:
            _run_logs_context.reset(token)

    @wraps(read_flow_log)
    def session_read_flow_log(*args, **kwargs):
        token = _run_logs_context.set(run_logs)
        try:
            try:
                return read_flow_log(*args, **kwargs)
            except ValueError as exc:
                flow = kwargs.get("flow", args[0] if args else None)
                if flow is None or _private_flow_log_reader(flow) is None:
                    raise
                from mcp.server.mcpserver.exceptions import ToolError

                raise ToolError(str(exc)) from exc
        finally:
            _run_logs_context.reset(token)

    mcp.tool()(get_project_info)

    @wraps(_list_files_response)
    def list_files(*args: Any, **kwargs: Any) -> FileListResponse:
        from mcp.types import CallToolResult, TextContent

        result = _list_files_response(*args, **kwargs)
        # MCP passes CallToolResult through and validates its structured content
        # against the declared response schema. Preserve one text block per file.
        content = [
            TextContent(type="text", text=json.dumps(item, ensure_ascii=False, indent=2, default=str))
            for item in result["result"]
        ]
        return cast(FileListResponse, CallToolResult(content=content, structured_content=result))

    list_files.__name__ = "list_files"
    mcp.tool()(list_files)
    mcp.tool()(get_fileset_tree)
    mcp.tool()(list_targets)
    mcp.tool()(list_flows)
    mcp.tool()(list_plugins)
    mcp.tool()(get_skill)
    mcp.tool()(session_run_flow)
    mcp.tool()(run_target)
    mcp.tool()(session_run_lint)
    mcp.tool()(session_read_flow_log)

    mcp.resource("simplhdl://skills/project-spec")(project_spec_skill_resource)

    register_external_mcp_extensions(mcp, startup, definitions_registered=definitions_registered)
    return mcp


def parse_mcp_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="simpl-mcp",
        description="Model Context Protocol (MCP) server for SimplHDL",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"simpl-mcp (SimplHDL version {__version__})",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    parser.add_argument(
        "--diagnostic-severity",
        action="append",
        default=[],
        metavar="IDENTIFIER=SEVERITY",
        help="Provisional server-startup diagnostic severity override; namespace patterns end in .*",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_mcp_args(argv)
    diagnostics: list[Diagnostic] = []

    def display(item: Diagnostic) -> None:
        diagnostics.append(item)
        print(f"{item.severity}: {item.identifier}: {item.message}", file=sys.stderr)

    try:
        overrides = {}
        for setting in args.diagnostic_severity:
            identifier, separator, severity = setting.partition("=")
            if not separator:
                raise ValueError(f"Invalid diagnostic severity setting: {setting}")
            overrides[identifier] = severity
        server = create_server(
            diagnostic_sink=display,
            severity_overrides=overrides,
        )
    except DiagnosticFailure as exc:
        if exc.__cause__ is not None and any(item.cause is exc.__cause__ for item in diagnostics):
            traceback.print_exception(type(exc.__cause__), exc.__cause__, exc.__cause__.__traceback__, file=sys.stderr)
        return 1
    except ImportError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    server.run(transport=args.transport)
    return 0


if __name__ == "__main__":
    sys.exit(main())
