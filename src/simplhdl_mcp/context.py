from __future__ import annotations

import argparse
import asyncio
import json
import os
from contextlib import contextmanager
from copy import deepcopy
from importlib import metadata
import logging
import shlex
import sys
import uuid
from argparse import Namespace
from pathlib import Path
from typing import Any, Generator, cast

from simplhdl.api.v1 import Flow, Generator as V1Generator, Parser, RunContext
from simplhdl.api.v1.inspection import Inspector
from simplhdl.api.v1._runtime import plugin_config, plugin_errors
from simplhdl.api.v1._target import Target as V1Target
from simplhdl.plugin.flow import FlowBase, FlowFactory, inspection_files, inspection_selection
from simplhdl.plugin.generator import GeneratorBase, GeneratorFactory
from simplhdl.plugin.implementationflow import ImplementationFlow
from simplhdl.plugin import loader as plugin_loader
from simplhdl.plugin.loader import get_external_plugins, load_plugins
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.plugin.simulationflow import SimulationFlow
from simplhdl.project.files import File, FileFactory
from simplhdl.project.fileset import FileOrder, Fileset, FilesetOrder
from simplhdl.project.project import Project
from simplhdl.simplhdl import Simplhdl
from simplhdl.utils import chdir


def ensure_plugins_loaded(context: RunContext | None = None) -> bool:
    """Load SimplHDL built-in and entry-point plugins if not already loaded."""
    if not FlowFactory.get_flows():
        load_plugins(context)
        return True
    return False


def _iter_all_subclasses(cls: type) -> set[type]:
    """Recursively collect all subclasses of `cls`."""
    subclasses: set[type] = set()
    work = list(cls.__subclasses__())
    while work:
        sub = work.pop()
        if sub not in subclasses:
            subclasses.add(sub)
            work.extend(sub.__subclasses__())
    return subclasses


@contextmanager
def reset_project_state() -> Generator[None, None, None]:
    """Reset singleton and WeakRef caches before and after in-process operations."""
    root_logger = logging.getLogger()
    initial_handlers = list(root_logger.handlers)
    setattr(Project, "_instance", None)
    Fileset._cache.clear()
    for fs_sub in _iter_all_subclasses(Fileset):
        cache = getattr(fs_sub, "_cache", None)
        if cache is not None and hasattr(cache, "clear"):
            cache.clear()
    File._cache.clear()
    for file_sub in _iter_all_subclasses(File) | set(FileFactory._registered_types.values()):
        cache = getattr(file_sub, "_cache", None)
        if cache is not None and hasattr(cache, "clear"):
            cache.clear()
    File.set_path_relative_to(None)
    try:
        yield
    finally:
        for handler in list(root_logger.handlers):
            if handler not in initial_handlers:
                root_logger.removeHandler(handler)
                handler.close()


def _build_simpl_arg_parser() -> tuple[argparse.ArgumentParser, Any]:
    """
    Build the SimplHDL CLI ArgumentParser with all registered flow subparsers,
    without invoking `argcomplete.autocomplete`.
    """
    ensure_plugins_loaded()
    parser = argparse.ArgumentParser(prog="simpl", add_help=False)
    parser.add_argument("--projectspec", type=Path, help="Project specification file")
    parser.add_argument("--diagnostic-severity", action="append", default=[], metavar="IDENTIFIER=SEVERITY")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="Increase verbosity")
    parser.add_argument(
        "-o",
        "--outputdir",
        default=Path("_build"),
        type=Path,
        help="output directory for build files",
    )
    subparsers = parser.add_subparsers(title="Flows", dest="flow")
    for name, flow_class in FlowFactory.get_flows().items():
        if issubclass(flow_class, Flow):
            flow_class.add_arguments(subparsers.add_parser(name))
        else:
            flow_class.parse_args(subparsers)
    return parser, subparsers


def build_default_flow_namespace(
    flow_name: str,
    projectspec: Path | None,
    outputdir: Path,
    verbose: int = 0,
) -> Namespace:
    """
    Create an `argparse.Namespace` populated with all default arguments registered
    by `flow_name`'s subparser so third-party parsers, generators, and flows can
    safely access any flow argument attribute.
    """
    parser, subparsers = _build_simpl_arg_parser()
    if flow_name in subparsers.choices:
        argv: list[str] = ["-o", str(outputdir)]
        if verbose > 0:
            argv.append("-" + "v" * min(verbose, 3))
        if projectspec is not None:
            argv.extend(["--projectspec", str(projectspec)])
        argv.append(flow_name)
        args = parser.parse_args(argv)
        args.projectspec = projectspec
        args.outputdir = outputdir
        return args

    return Namespace(
        projectspec=projectspec,
        outputdir=outputdir,
        flow=flow_name,
        verbose=verbose,
    )


def _resolve_order_files(order: str) -> FileOrder:
    order_norm = order.strip().upper()
    if order_norm == "COMPILE":
        return FileOrder.COMPILE
    if order_norm == "HIERARCHY":
        return FileOrder.HIERARCHY
    raise ValueError(f"Unsupported file order '{order}'. Must be 'compile' or 'hierarchy'.")


def _resolve_order_filesets(order: str) -> FilesetOrder:
    order_norm = order.strip().upper()
    if order_norm == "COMPILE":
        return FilesetOrder.COMPILE
    if order_norm == "HIERARCHY":
        return FilesetOrder.HIERARCHY
    raise ValueError(f"Unsupported fileset order '{order}'. Must be 'compile' or 'hierarchy'.")


def load_project(
    project_dir: str | Path = ".",
    projectspec: str | Path | None = None,
    outputdir: str | Path = "_build",
    run_generators_for_flow: str | None = None,
    flow: str | None = None,
    generate: bool = False,
    *,
    return_view: bool = False,
    return_inspection: bool = False,
) -> Any:
    """
    Parse, elaborate, and validate a SimplHDL project in-process.

    If `run_generators_for_flow` is given, also runs registered Generator plugins
    for that flow and re-elaborates the project.
    """
    ensure_plugins_loaded()
    project_dir_path = Path(project_dir).absolute()
    if not project_dir_path.is_dir():
        raise FileNotFoundError(f"Project directory does not exist: {project_dir_path}")

    spec_path: Path | None = None
    if projectspec is not None:
        raw_spec = Path(projectspec)
        spec_path = raw_spec if raw_spec.is_absolute() else (project_dir_path / raw_spec).absolute()

    raw_output = Path(outputdir)
    output_path = raw_output.resolve() if raw_output.is_absolute() else (project_dir_path / raw_output).resolve()
    if run_generators_for_flow and flow and run_generators_for_flow != flow:
        raise ValueError("flow and run_generators_for_flow must name the same flow")
    if generate and not (flow or run_generators_for_flow):
        raise ValueError("flow is required when generate is true")
    flow_name = flow or run_generators_for_flow or "info"
    should_generate = generate or run_generators_for_flow is not None
    if flow_name not in FlowFactory.get_flows():
        raise ValueError(f"Unknown flow '{flow_name}'")

    with reset_project_state(), chdir(project_dir_path):
        args = build_default_flow_namespace(
            flow_name=flow_name,
            projectspec=spec_path,
            outputdir=output_path,
            verbose=0,
        )
        run = RunContext(args)
        for _, _, plugin_cls in _v1_plugins():
            register = getattr(plugin_cls, "register_diagnostics", None)
            if callable(register):
                with plugin_errors(run):
                    register(run.diagnostic_registry)
            register_types = getattr(plugin_cls, "register_file_types", None)
            if callable(register_types):
                plugin_config(run, "parser", "")
                with plugin_errors(run):
                    register_types(run.file_types)
        run.check_diagnostics()
        simpl = Simplhdl(args, run)
        # New inspection requests use the same isolated location as `simpl info`.
        # Keep the older run_generators_for_flow path for compatibility.
        builddir = (
            output_path.joinpath("info", flow_name)
            if flow and not run_generators_for_flow
            else output_path.joinpath(flow_name)
        )
        project = simpl.create_project(builddir)
        project._inspection_model = simpl.project_view
        project._inspection_file_types = simpl.context.file_types
        inspector = Inspector(simpl.project_view)
        selection_declared = True

        if flow or run_generators_for_flow:
            flow_class = FlowFactory.get_flows()[flow_name]
            if issubclass(flow_class, Flow):
                info, flow_files = simpl.inspect_v1_flow(flow_class, args, project, builddir, should_generate)
                project._inspection_flow = info if flow else None
                project._inspection_generators = GeneratorFactory.inspection_generators()
                project._inspection_generated = should_generate
                if flow:
                    project._inspection_flow_files = flow_files
            else:
                flow_instance = FlowFactory.get_flow(flow_name, args, project, builddir)
                try:
                    generators = (
                        list(GeneratorFactory.get_generators(args, project, builddir))
                        if should_generate
                        else GeneratorFactory.inspection_generators()
                    )
                    # The legacy option generated files without filtering the result.
                    project._inspection_flow = flow_instance if flow else None
                    project._inspection_generators = generators
                    project._inspection_generated = should_generate
                    if should_generate:
                        simpl.run_generators(flow_instance, generators)
                finally:
                    flow_instance._close_log()

            inspector, selection_declared = simpl.inspection_snapshot(
                project,
                flow=project._inspection_flow,
                generators=project._inspection_generators,
                include_generator_inputs=not project._inspection_generated,
                flow_files=getattr(project, "_inspection_flow_files", None),
            )

        if return_inspection:
            return project, inspector, selection_declared
        return (project, simpl.project_view) if return_view else project


def serialize_project_info(project: Project) -> dict[str, Any]:
    """Serialize a Project instance into a JSON-compatible dictionary."""
    design = project.defaultDesign
    libraries = []
    toplevels: list[str] = []
    default_lib: str | None = None

    if design is not None:
        default_lib = design.defaultLibrary.name if design.defaultLibrary else None
        toplevels = list(design.toplevels)
        for lib in design.libraries:
            libraries.append(
                {
                    "name": lib.name,
                    "external": bool(lib.external),
                    "path": str(lib.path),
                }
            )

    targets: dict[str, dict[str, Any]] = {}
    default_target_name: str | None = None
    if project.targets:
        first_target = next(iter(project.targets.values()))
        if not isinstance(first_target, V1Target):
            default_target_name = first_target.name
        for name, target in project.targets.items():
            serializable_args: list[str] | dict[str, Any]
            if isinstance(target, V1Target):
                serializable_args = list(target.args)
                flow_name = target.flow
            else:
                target_args = vars(target.args).copy() if target._args is not None else {}
                serializable_args = {
                    k: str(v) if isinstance(v, Path) else v for k, v in target_args.items() if not callable(v)
                }
                flow_name = serializable_args.get("flow")
            targets[name] = {
                "name": name,
                "default": name == default_target_name,
                "cwd": str(target.cwd),
                "flow": flow_name,
                "args": serializable_args,
            }

    return {
        "name": project.name,
        "part": project.part,
        "build_dir": str(project.buildDir) if project.buildDir else None,
        "default_library": default_lib,
        "toplevels": toplevels,
        "defines": deepcopy(dict(project.defines)),
        "parameters": deepcopy(dict(project.parameters)),
        "generics": deepcopy(dict(project.generics)),
        "plusargs": deepcopy(dict(project.plusargs)),
        "hooks": {k: list(v) for k, v in deepcopy(dict(project.hooks)).items()},
        "libraries": libraries,
        "targets": targets,
    }


def serialize_files(
    project: Project,
    order: str = "compile",
    usedin: str | None = None,
    file_type: str | None = None,
    library: str | None = None,
    fileset: str | None = None,
) -> list[dict[str, Any]]:
    """Return filtered project files in compile or hierarchy order."""
    design = project.defaultDesign
    if design is None:
        return []

    file_order = _resolve_order_files(order)
    all_files = design.files(order=file_order)
    snapshot = getattr(project, "_inspection_selection", None)
    if snapshot is None:
        snapshot = inspection_selection(
            project,
            flow=getattr(project, "_inspection_flow", None),
            generators=getattr(project, "_inspection_generators", []),
            include_generator_inputs=not getattr(project, "_inspection_generated", False),
            file_types=getattr(project, "_inspection_file_types", None),
        )
    selected_files, selection_declared = snapshot
    selected = set(selected_files)

    results: list[dict[str, Any]] = []
    for file in all_files:
        if file not in selected:
            continue
        file_cls_name = file.__class__.__name__
        file_lib = getattr(file, "library", None)
        file_lib_name = file_lib.name if file_lib is not None else None
        parent_name = file.parent.name if file.parent is not None else None
        file_usedin = [str(u.value if hasattr(u, "value") else u) for u in file.usedin]

        if usedin is not None and usedin.lower() not in [u.lower() for u in file_usedin]:
            continue
        if file_type is not None and file_cls_name.lower() != file_type.lower():
            continue
        if library is not None and (file_lib_name is None or file_lib_name.lower() != library.lower()):
            continue
        if fileset is not None and (parent_name is None or parent_name != fileset):
            continue

        entry: dict[str, Any] = {
            "path": _inspection_file_path(project, file),
            "type": file_cls_name,
            "library": file_lib_name,
            "fileset": parent_name,
            "usedin": file_usedin,
            "encrypt": bool(file.encrypt),
            "order": float(file.order),
            "generated": file.generated,
            "parent_file": _inspection_file_path(project, file.parent_file) if file.parent_file else None,
            "selection_declared": selection_declared,
        }
        if hasattr(file, "scope") and getattr(file, "scope") is not None:
            entry["scope"] = getattr(file, "scope")
        if hasattr(file, "includeDir"):
            entry["include_dir"] = str(getattr(file, "includeDir"))
        results.append(entry)

    return results


def serialize_model_files(
    project: Project,
    model: Any,
    *,
    order: str = "compile",
    usedin: str | None = None,
    file_type: str | None = None,
    library: str | None = None,
    fileset: str | None = None,
    view: str = "active",
    selected: Any = None,
    selection_declared: bool = True,
) -> list[dict[str, Any]]:
    """Inspect public model references without pairing them to legacy graph positions."""
    if view not in {"active", "source"}:
        raise ValueError("view must be 'active' or 'source'")
    _resolve_order_files(order)
    normalized_order = order.strip().lower()
    references = model.files(view=view, order=normalized_order, usage=usedin.lower() if usedin else None)
    if selected is not None and view == "active":
        selected_set = set(selected)
        references = [ref for ref in references if ref in selected_set]
    matching = None
    if file_type is not None and file_type.lower() != "unknownfile":
        matches = model.files(
            view=view, order=normalized_order, usage=usedin.lower() if usedin else None, file_type=file_type
        )
        if not matches and file_type != file_type.lower():
            matches = model.files(
                view=view, order=normalized_order, usage=usedin.lower() if usedin else None, file_type=file_type.lower()
            )
        matching = set(matches)

    # Legacy-only fields have no public v1 equivalent. Retain them only when a
    # single legacy object matches, never by position in a coalesced query.
    legacy_by_path: dict[tuple[str, str], list[File]] = {}
    if project.defaultDesign is not None:
        for item in project.defaultDesign.files(order=_resolve_order_files(order)):
            key = (_inspection_file_path(project, item), item.parent.name if item.parent else "")
            legacy_by_path.setdefault(key, []).append(item)

    def input_info(ref: Any) -> dict[str, Any]:
        return {
            "path": str(ref.path),
            "file_type": ref.file_type,
            "library": ref.library,
            "fileset": ref.fileset.name,
            "usedin": sorted(ref.usage),
            "is_active": ref.is_active,
        }

    results = []
    for reference in references:
        if library is not None and (reference.library is None or reference.library.lower() != library.lower()):
            continue
        if fileset is not None and reference.fileset.name != fileset:
            continue
        candidates = legacy_by_path.get((str(reference.path), reference.fileset.name), [])
        legacy = candidates[0] if len(candidates) == 1 else None
        effective = reference.file_type
        registered_class = FileFactory._registered_types.get(effective) if effective is not None else None
        display_type = registered_class.__name__ if registered_class is not None else effective
        if display_type is None:
            display_type = type(legacy).__name__ if legacy is not None else "UnknownFile"
        if file_type is not None:
            if matching is not None:
                if reference not in matching and not (
                    reference.file_type is None and display_type.lower() == file_type.lower()
                ):
                    continue
            elif display_type.lower() != "unknownfile":
                continue
        properties = reference.properties
        inputs = reference.inputs
        entry = {
            "path": str(reference.path),
            "type": display_type,
            "file_type": effective,
            "declared_file_type": reference.declared_file_type,
            "library": reference.library,
            "fileset": reference.fileset.name,
            "usedin": sorted(reference.usage),
            "encrypt": bool(properties.get("encrypt", legacy.encrypt if legacy is not None else False)),
            "order": float(legacy.order) if legacy is not None else None,
            "generated": reference.generated,
            "parent_file": _inspection_file_path(project, legacy.parent_file)
            if legacy is not None and legacy.parent_file
            else None,
            "inputs": None if inputs is None else [input_info(item) for item in inputs],
            "inputs_complete": reference.inputs_complete,
            "selection_declared": selection_declared,
        }
        if properties.get("scope") is not None:
            entry["scope"] = properties["scope"]
        if legacy is not None and hasattr(legacy, "includeDir"):
            entry["include_dir"] = str(legacy.includeDir)
        results.append(entry)
    return results


def serialize_model_fileset_tree(
    inspector: Inspector, *, order: str = "compile", view: str = "active", selection_declared: bool = True
):
    """Serialize the public Fileset hierarchy and the Inspector's selected references."""
    if view not in {"active", "source"}:
        raise ValueError("view must be 'active' or 'source'")
    fileset_order = _resolve_order_filesets(order)
    filesets = list(inspector.project.filesets())
    selected = inspector.files if view == "active" else inspector.project.files(view="source")
    dependencies = {fileset: tuple(fileset.dependencies) for fileset in filesets}
    children = {child for values in dependencies.values() for child in values}
    ordered = list(reversed(filesets)) if fileset_order == FilesetOrder.COMPILE else filesets
    return {
        "roots": [fileset.name for fileset in filesets if fileset not in children],
        "filesets": [
            {
                "name": fileset.name,
                "library": fileset.library,
                "parents": [parent.name for parent in filesets if fileset in dependencies[parent]],
                "children": [child.name for child in dependencies[fileset]],
                "files": [str(file.path) for file in selected if file.fileset == fileset],
            }
            for fileset in ordered
        ],
        "selection_declared": selection_declared,
    }


def _inspection_file_path(project: Project, file: File) -> str:
    model = getattr(project, "_inspection_model", None)
    return str(model._reference_for_core_inspection(file).path if model is not None else file.path)


def _inspection_selection_declared(project: Project) -> bool:
    snapshot = getattr(project, "_inspection_selection", None)
    if snapshot is not None:
        return snapshot[1]
    _, complete = inspection_selection(
        project,
        flow=getattr(project, "_inspection_flow", None),
        generators=getattr(project, "_inspection_generators", []),
        include_generator_inputs=not getattr(project, "_inspection_generated", False),
        file_types=getattr(project, "_inspection_file_types", None),
        warn=False,
    )
    return complete


def serialize_fileset_tree(project: Project, order: str = "compile") -> dict[str, Any]:
    """Serialize the fileset DAG and file memberships."""
    design = project.defaultDesign
    if design is None:
        return {"roots": [], "filesets": [], "selection_declared": _inspection_selection_declared(project)}

    design.validate()
    fileset_order = _resolve_order_filesets(order)
    ordered_filesets = cast(list[Fileset], design.filesets(order=fileset_order))
    snapshot = getattr(project, "_inspection_selection", None)
    selected = set(snapshot[0]) if snapshot is not None else None

    filesets_data: list[dict[str, Any]] = []
    for fs in ordered_filesets:
        fs_lib = fs.library.name if fs.library is not None else None
        files = (
            (file for file in fs.files(order=FileOrder.COMPILE) if file in selected)
            if selected is not None
            else inspection_files(
                project,
                flow=getattr(project, "_inspection_flow", None),
                generators=getattr(project, "_inspection_generators", []),
                fileset=fs,
                include_generator_inputs=not getattr(project, "_inspection_generated", False),
                file_types=getattr(project, "_inspection_file_types", None),
            )
        )
        fs_files = [_inspection_file_path(project, f) for f in files]
        parents = [p.name for p in (fs.parents or [])]
        children = [c.name for c in fs.children]
        filesets_data.append(
            {
                "name": fs.name,
                "library": fs_lib,
                "parents": parents,
                "children": children,
                "files": fs_files,
            }
        )

    return {
        "roots": [r.name for r in design.roots],
        "filesets": filesets_data,
        "selection_declared": _inspection_selection_declared(project),
    }


def serialize_targets(project: Project) -> dict[str, Any]:
    """Serialize all targets registered in the project."""
    info = serialize_project_info(project)
    return {
        "default_target": next((name for name, t in info["targets"].items() if t["default"]), None),
        "targets": info["targets"],
    }


def _flow_category_name(flow_class: type[FlowBase]) -> str:
    if isinstance(flow_class, type):
        if issubclass(flow_class, SimulationFlow):
            return "simulation"
        if issubclass(flow_class, ImplementationFlow):
            return "implementation"
    return "default"


def serialize_flows() -> list[dict[str, Any]]:
    """Introspect all registered SimplHDL flows and their CLI options."""
    _, subparsers = _build_simpl_arg_parser()
    flows_map = cast(dict[str, type[FlowBase]], FlowFactory.get_flows())

    help_by_name: dict[str, str] = {}
    for choice_action in getattr(subparsers, "_choices_actions", []):
        help_by_name[choice_action.dest] = choice_action.help or ""

    results: list[dict[str, Any]] = []
    for name, flow_class in sorted(flows_map.items()):
        subparser = subparsers.choices.get(name)
        options: list[dict[str, Any]] = []
        steps: list[str] | None = None

        if subparser is not None:
            for action in subparser._actions:
                if action.dest == "help":
                    continue
                choices = list(action.choices) if action.choices is not None else None
                if action.dest == "step" and choices:
                    steps = [str(c) for c in choices]
                default_val = action.default
                if isinstance(default_val, Path):
                    default_val = str(default_val)
                options.append(
                    {
                        "flags": list(action.option_strings),
                        "dest": action.dest,
                        "choices": choices,
                        "default": default_val,
                        "help": action.help,
                    }
                )

        results.append(
            {
                "name": name,
                "class": flow_class.__name__,
                "module": flow_class.__module__,
                "category": _flow_category_name(flow_class),
                "help": help_by_name.get(name, ""),
                "steps": steps,
                "options": options,
            }
        )

    return results


def _get_parser_format_guide(parser_cls: type) -> str | None:
    """Return an explicit parser guide or its unambiguous distribution description."""
    guide = getattr(parser_cls, "format_guide", None)
    if isinstance(guide, str) and guide.strip():
        return guide

    package = parser_cls.__module__.partition(".")[0]
    distributions = metadata.packages_distributions().get(package, [])
    # Namespace packages can belong to multiple distributions; do not guess.
    if len(distributions) != 1 or distributions[0].lower().replace("_", "-") == "simplhdl":
        return None
    try:
        description = metadata.metadata(distributions[0]).get("Description")
    except metadata.PackageNotFoundError:
        return None
    return description if description and description.strip() else None


def serialize_plugins() -> dict[str, Any]:
    """
    Introspect all registered SimplHDL plugins (parsers, generators, flows, and file types),
    including third-party plugins discovered via entry points.
    """
    ensure_plugins_loaded()

    parsers: list[dict[str, Any]] = []
    for name, parser_cls, eff_prio in ParserFactory.get_ordered_parsers(include_wip=False):
        parsers.append(
            {
                "name": name,
                "class": parser_cls.__name__,
                "module": parser_cls.__module__,
                "priority": eff_prio,
                "format_id": getattr(parser_cls, "_format_id", None),
                "has_format_guide": bool(_get_parser_format_guide(parser_cls)),
            }
        )

    generators: list[dict[str, Any]] = []
    for name, gen_cls, priority in GeneratorFactory.get_ordered_generators():
        generators.append(
            {
                "name": name,
                "class": gen_cls.__name__,
                "module": gen_cls.__module__,
                "priority": priority,
            }
        )

    extensions_by_cls: dict[type[File], list[str]] = {}
    for ext, file_cls in FileFactory._registered_extensions.items():
        extensions_by_cls.setdefault(file_cls, []).append(ext)

    file_types: list[dict[str, Any]] = []
    for type_key, file_cls in sorted(FileFactory._registered_types.items()):
        file_types.append(
            {
                "type": type_key,
                "class": file_cls.__name__,
                "module": file_cls.__module__,
                "extensions": sorted(extensions_by_cls.get(file_cls, [])),
            }
        )

    return {
        "parsers": parsers,
        "generators": generators,
        "flows": serialize_flows(),
        "file_types": file_types,
    }


def get_active_parser_info() -> dict[str, Any]:
    """
    Return metadata and format guide for the highest-priority registered parser
    (ignoring work-in-progress parsers with `priority <= 0`).
    """
    ensure_plugins_loaded()
    ordered = ParserFactory.get_ordered_parsers(include_wip=False)
    if not ordered:
        return {
            "name": "none",
            "class": None,
            "module": None,
            "priority": 0,
            "format_id": None,
            "format_guide": "No active SimplHDL parser registered.",
        }

    top_name, top_cls, top_prio = ordered[0]
    guide = _get_parser_format_guide(top_cls)

    if not guide:
        # Fallback: include SimplHdlParser's guide if a 3rd-party parser did not define format_guide
        fallback_guide = ""
        for _, cls, _ in ordered:
            candidate = _get_parser_format_guide(cls)
            if candidate:
                fallback_guide = candidate
                break
        format_id_note = (
            f" (header/format ID: `{getattr(top_cls, '_format_id')}`)" if getattr(top_cls, "_format_id", None) else ""
        )
        guide = (
            f"# Active Project Parser: `{top_name}` (`{top_cls.__module__}.{top_cls.__name__}`){format_id_note}\n\n"
            f"Note: Third-party parser `{top_name}` (priority {top_prio}) has precedence over `#%SimplAPI=1.0`, "
            f"but does not bundle a custom `format_guide`.\n\n"
            f"---\n\n{fallback_guide}".strip()
        )

    return {
        "name": top_name,
        "class": top_cls.__name__,
        "module": top_cls.__module__,
        "priority": top_prio,
        "format_id": getattr(top_cls, "_format_id", None),
        "format_guide": guide,
    }


def get_skill_data(name: str = "project-spec") -> dict[str, Any]:
    """
    Return a SimplHDL skill/guide by name.

    Currently supported skills:
    - `project-spec`: Documentation for the highest-priority active project specification format
      (defaults to `#%SimplAPI=1.0` unless overridden by a third-party parser or `SIMPLHDL_CONFIG` / `SIMPLHDL_PARSER`).
    """
    normalized = name.strip().lower()
    if normalized in {"project-spec", "simplapi", "parser"}:
        active = get_active_parser_info()
        return {
            "skill": "project-spec",
            "uri": "simplhdl://skills/project-spec",
            "active_parser": active["name"],
            "parser_class": active["class"],
            "priority": active["priority"],
            "format_id": active["format_id"],
            "content": active["format_guide"],
        }

    raise ValueError(f"Unknown skill '{name}'. Available skills: ['project-spec']")


def build_server_instructions() -> str:
    """Build concise MCP server instructions injected during client initialization."""
    active = get_active_parser_info()
    fmt = f" (format ID: `{active['format_id']}`)" if active["format_id"] else ""
    return (
        "SimplHDL MCP Server instructions:\n"
        f"- Active project specification parser: `{active['name']}` (`{active['class']}`, priority {active['priority']}){fmt}.\n"
        "- Before creating or editing project specification files, read resource `simplhdl://skills/project-spec` "
        "or call `get_skill('project-spec')`.\n"
        "- Before running a simulation or build flow, call `list_targets` or `get_project_info` to check for defined targets.\n"
        "- Prefer `step='compile'` or `step='elaborate'` via `run_flow` for fast verification before full simulation or synthesis.\n"
        "- On flow failure, inspect logs with `read_flow_log`."
    )


def _plugin_registries() -> list[tuple[str, dict[str, Any]]]:
    return [
        ("parser", ParserFactory.registry),
        ("generator", GeneratorFactory.registry),
        ("flow", FlowFactory.get_flows()),
    ]


def _v1_plugins() -> list[tuple[str, str, type]]:
    plugins = []
    seen: set[type] = set()
    for role, registry in _plugin_registries():
        for name, plugin_cls in registry.items():
            if issubclass(plugin_cls, (Parser, V1Generator, Flow)) and plugin_cls not in seen:
                seen.add(plugin_cls)
                plugins.append((role, name, plugin_cls))
    return plugins


def verify_loaded_v1_plugins(startup: RunContext) -> None:
    """Detect v1 registrations lost when another public operation loaded plugins first."""
    seen: dict[tuple[str, str], type] = {}
    roles = (
        ("parser", Parser, ParserBase, ParserFactory.registry),
        ("generator", V1Generator, GeneratorBase, GeneratorFactory.registry),
        ("flow", Flow, FlowBase, FlowFactory.get_flows()),
    )
    for entry in plugin_loader.get_external_plugins("simplhdl.plugins"):
        try:
            plugin_cls = entry.load()
        except Exception:
            # An unloadable entry point has no knowable API version.
            continue
        if not isinstance(plugin_cls, type):
            continue
        for role, base, legacy_base, registry in roles:
            if not issubclass(plugin_cls, (base, legacy_base)):
                continue
            key = (role, entry.name)
            previous = seen.get(key)
            is_v1 = issubclass(plugin_cls, base)
            collision = previous is not None and (is_v1 or issubclass(previous, base))
            if collision or (is_v1 and registry.get(entry.name) is not plugin_cls):
                error = ValueError(f"Failed to register {role} plugin '{entry.name}': duplicate or lost registration")
                startup.diagnostics.emit("simplhdl.plugin_registration", message=str(error), cause=error)
                startup.check_diagnostics()
            seen[key] = plugin_cls


def register_external_mcp_extensions(
    mcp: Any, startup: RunContext | None = None, *, definitions_registered: bool = False
) -> list[str]:
    """
    Allow third-party plugins to register additional MCP tools/resources on `mcp`:
    1. V1 plugins defining `register_mcp(server, config, diagnostics)`.
    2. Legacy plugins defining `register_mcp_tools(mcp)`.
    3. Callables registered under the `simplhdl.mcp` entry-point group.

    V1 definitions and diagnostics belong to this startup, not to an inspection run.
    The legacy paths remain provisional migration behavior.
    """
    ensure_plugins_loaded()
    logger = logging.getLogger(__name__)
    loaded_extensions: list[str] = []

    startup = startup or RunContext()
    v1_plugins = _v1_plugins()
    if not definitions_registered:
        for _, _, plugin_cls in v1_plugins:
            register = getattr(plugin_cls, "register_diagnostics", None)
            if callable(register):
                with plugin_errors(startup):
                    register(startup.diagnostic_registry)
            register_types = getattr(plugin_cls, "register_file_types", None)
            if callable(register_types):
                plugin_config(startup, "parser", "")
                with plugin_errors(startup):
                    register_types(startup.file_types)
    startup.diagnostics.validate_overrides()
    startup.check_diagnostics()
    for role, name, plugin_cls in v1_plugins:
        hook = getattr(plugin_cls, "register_mcp", None)
        if callable(hook):
            config = plugin_config(startup, role, name)
            with plugin_errors(startup):
                hook(mcp, config, startup.diagnostics)
            startup.check_diagnostics()
            loaded_extensions.append(f"{plugin_cls.__module__}.{plugin_cls.__name__}")

    seen_classes: set[Any] = set()
    for _, registry in _plugin_registries():
        for name, plugin_cls in registry.items():
            if plugin_cls in seen_classes:
                continue
            seen_classes.add(plugin_cls)
            hook = getattr(plugin_cls, "register_mcp_tools", None)
            if callable(hook):
                try:
                    hook(mcp)
                    loaded_extensions.append(f"{plugin_cls.__module__}.{plugin_cls.__name__}")
                except Exception as exc:
                    logger.error(f"Failed to run register_mcp_tools on plugin '{name}': {exc}")

    for ep in get_external_plugins("simplhdl.mcp"):
        try:
            register_fn = ep.load()
            register_fn(mcp)
            loaded_extensions.append(ep.name)
        except Exception as exc:
            logger.error(f"Failed to load MCP extension '{ep.name}': {exc}")

    return loaded_extensions


def build_flow_cli_args(
    flow: str,
    projectspec: str | Path | None = None,
    outputdir: str | Path = "_build",
    step: str | None = None,
    extra_args: list[str] | str | None = None,
    verbose: int = 0,
    allow_gui: bool = False,
) -> list[str]:
    """Construct validated CLI arguments for running `python -m simplhdl`."""
    ensure_plugins_loaded()
    flows = FlowFactory.get_flows()
    if flow not in flows:
        available = ", ".join(sorted(flows.keys()))
        raise ValueError(f"Unknown flow '{flow}'. Available flows: {available}")

    parsed_extra: list[str] = []
    if isinstance(extra_args, str):
        parsed_extra = shlex.split(extra_args)
    elif extra_args is not None:
        parsed_extra = [str(a) for a in extra_args]

    if not allow_gui:
        for arg in parsed_extra:
            if arg == "--gui" or arg.startswith("--gui="):
                raise ValueError(
                    "Interactive '--gui' flag is disabled by default in MCP server mode to prevent hanging. "
                    "Pass allow_gui=True if GUI launch is intentional."
                )

    cli_args: list[str] = []
    if verbose > 0:
        cli_args.append("-" + "v" * min(verbose, 3))
    if outputdir:
        cli_args.extend(["-o", str(outputdir)])
    if projectspec is not None:
        cli_args.extend(["--projectspec", str(projectspec)])

    cli_args.append(flow)
    if step:
        cli_args.extend(["--step", step])
    cli_args.extend(parsed_extra)
    return cli_args


async def run_simpl_cli(
    cli_args: list[str],
    cwd: str | Path = ".",
    timeout: int = 600,
    env: dict[str, str] | None = None,
    report_private_log: bool = False,
    session_log=None,
) -> dict[str, Any]:
    """Run `python -m simplhdl` in an isolated async subprocess and capture output."""
    cwd_path = Path(cwd).resolve()
    if not cwd_path.is_dir():
        raise FileNotFoundError(f"Working directory does not exist: {cwd_path}")

    cmd = [sys.executable, "-m", "simplhdl", *cli_args]
    report_id = uuid.uuid4().hex if report_private_log else None
    if report_id:
        env = dict(os.environ if env is None else env)
        env["SIMPLHDL_PRIVATE_LOG_REPORT"] = report_id
    process_options = {}
    if session_log is not None:
        env["SIMPLHDL_SESSION_LOG_DIR"] = str(session_log.path.parent)
        env["SIMPLHDL_SESSION_LOG_FD"] = str(session_log.log_fd)
        process_options["pass_fds"] = (session_log.log_fd,)
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        **process_options,
    )

    timed_out = False
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        timed_out = True
        proc.kill()
        stdout_bytes, stderr_bytes = await proc.communicate()

    stderr = stderr_bytes.decode(errors="replace")
    log_file = None
    if report_id:
        prefix = f"SIMPLHDL_PRIVATE_LOG:{report_id}:"
        messages = []
        retained = []
        for line in stderr.splitlines(keepends=True):
            if line.startswith(prefix):
                try:
                    messages.append(json.loads(line[len(prefix) :]))
                except ValueError:
                    messages.append(None)
            else:
                retained.append(line)
        if len(messages) == 1 and isinstance(messages[0], str):
            log_file = messages[0]
        stderr = "".join(retained)
    result = {
        "returncode": -1 if timed_out else (proc.returncode or 0),
        "timed_out": timed_out,
        "command": cmd,
        "cwd": str(cwd_path),
        "stdout": stdout_bytes.decode(errors="replace").strip(),
        "stderr": stderr.strip(),
    }
    if report_private_log:
        result["_private_log_file"] = log_file
    return result


def read_log_file(
    flow: str,
    project_dir: str | Path = ".",
    outputdir: str | Path = "_build",
    tail_lines: int = 200,
) -> dict[str, Any]:
    """Read the tail of `<outputdir>/<flow>/simplhdl.log` and any flow-specific log files."""
    project_dir_path = Path(project_dir).resolve()
    raw_output = Path(outputdir)
    output_path = raw_output.resolve() if raw_output.is_absolute() else (project_dir_path / raw_output).resolve()
    flow_dir = output_path / flow

    if not flow_dir.is_dir():
        raise FileNotFoundError(f"Flow build directory does not exist: {flow_dir}")

    logs: dict[str, str] = {}
    for log_path in sorted(flow_dir.glob("*.log")):
        lines = log_path.read_text(errors="replace").splitlines()
        if tail_lines > 0 and len(lines) > tail_lines:
            lines = lines[-tail_lines:]
        logs[log_path.name] = "\n".join(lines)

    return {
        "flow": flow,
        "build_dir": str(flow_dir),
        "logs": logs,
    }
