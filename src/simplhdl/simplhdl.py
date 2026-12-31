from __future__ import annotations

import logging
import json
import os
import sys
from argparse import Namespace
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from contextvars import copy_context
from inspect import getattr_static
from itertools import groupby
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

import networkx as nx

from .api.v1 import Flow as V1Flow
from .api.v1 import CliArguments, DiagnosticFailure, FlowInfo, RunContext
from .api.v1 import Generator as V1Generator
from .api.v1 import Parser as V1Parser
from .api.v1._model import ProjectView
from .api.v1._runtime import plugin_config, plugin_errors
from .api.v1._target import Target as V1Target
from .plugin.flow import (
    FlowCategory,
    FlowError,
    FlowFactory,
    FlowTools,
    _abandon_buffered_flow_log,
    _acquire_buffered_flow_log,
    _acquire_flow_log,
    _check_input_collisions,
    _record_flow_failure,
    _publish_buffered_flow_log,
    _release_flow_log,
    inspection_selection,
)
from .plugin.generator import GeneratorBase, GeneratorError, GeneratorFactory
from .plugin.parser import ParserFactory
from .project.attributes import Library
from .project.design import Design
from .project.project import Project, ProjectError
from .utils import chdir, same_path

logger = logging.getLogger(__name__)


def _preflight_generator_directories(builddir, names, project, *, include_active=True):
    """Reject known aliases without treating the directories as a sandbox."""
    directories = [(name, builddir / name) for name in names]

    def contains(directory, path):
        return any(same_path(directory, ancestor) for ancestor in (path, *path.parents))

    def direct_parent(directory, source):
        # Either spelling of the user's output root is legitimate; links below
        # the Generator directory are still aliases rather than direct paths.
        for base in (directory, directory.resolve()):
            try:
                relative = source.parent.relative_to(base)
            except ValueError:
                continue
            current = base
            for part in relative.parts:
                current = current / part
                if current.is_symlink():
                    break
            else:
                return True
        return False

    for index, (name, directory) in enumerate(directories):
        if (directory.exists() or directory.is_symlink()) and not directory.is_dir():
            raise GeneratorError(f"Generator directory '{directory}' is not an existing directory")
        for other_name, other in directories[:index]:
            if contains(directory, other.resolve()) or contains(other, directory.resolve()):
                raise GeneratorError(f"Generator directories for '{name}' and '{other_name}' overlap")

    sources = (
        reference.path
        for view in (("source", "active") if include_active else ("source",))
        for reference in project.files(view=view)
        if not reference.generated and not reference.path.is_dir()
    )
    for source in sources:
        for name, directory in directories:
            # A symlink in the user-selected output root is not redirection by a
            # Generator directory. Preserve that root's actual filesystem semantics.
            ordinary = Path(os.path.abspath(builddir.resolve() / name))
            redirected = directory.resolve() != ordinary
            source_parent = source.resolve().parent
            filesystem_alias = any(
                ancestor != directory.resolve() and same_path(directory, ancestor)
                for ancestor in (source_parent, *source_parent.parents)
            )
            if same_path(directory, source) or (
                (redirected or filesystem_alias or source.is_symlink() or not direct_parent(directory, source))
                and contains(directory, source_parent)
            ):
                raise GeneratorError(f"Generator directory '{directory}' aliases declared source '{source}'")


@contextmanager
def _flow_log(builddir, project, flow_class=None, inherited_fd=None, on_acquired=None):
    """Keep the v1 Flow log scoped to its invocation."""
    log_path = builddir / "simplhdl.log"
    sources = [file.path for view in ("source", "active") for file in project.files(view=view)]
    _check_input_collisions([log_path], sources, "Flow log")
    builddir.mkdir(parents=True, exist_ok=True)

    def check_descriptor():
        if inherited_fd is not None:
            info = log_path.lstat()
            held = os.fstat(inherited_fd)
            if log_path.is_symlink() or info.st_nlink != 1 or (info.st_dev, info.st_ino) != (held.st_dev, held.st_ino):
                raise FlowError("Session Flow log identity changed before acquisition")

    check_descriptor()
    # Temporary internal bridge for bundled Flows with pre-existing, plugin-owned log records.
    declaration = getattr_static(flow_class, "_flow_log_guard", None) if flow_class is not None else None
    guard = getattr(flow_class, "_flow_log_guard") if isinstance(declaration, (staticmethod, classmethod)) else None
    with guard(project, builddir) if guard is not None else nullcontext() as log_guard:
        deferred = callable(getattr(log_guard, "before_log_open", None))
        handler = _acquire_buffered_flow_log(log_path) if deferred else _acquire_flow_log(log_path, inherited_fd)
        if not deferred and getattr(handler, "deferred", False):
            _release_flow_log(handler)
            raise FlowError(f"Flow log has not been acquired: {log_path}")
        published = not deferred

        def publish():
            nonlocal handler, published
            if published:
                return
            sources = [file.path for view in ("source", "active") for file in project.files(view=view)]
            _check_input_collisions([log_path], sources, "Flow log")
            log_guard.before_log_open()
            check_descriptor()
            handler = _publish_buffered_flow_log(handler, inherited_fd)
            log_guard.log_opened()
            published = True
            if on_acquired is not None:
                on_acquired(log_path)

        try:
            if published and on_acquired is not None:
                on_acquired(log_path)
            yield publish
        except Exception as exc:
            if published:
                cause = exc.__cause__ if isinstance(exc, DiagnosticFailure) and exc.__cause__ is not None else exc
                _record_flow_failure(handler, cause)
            else:
                logger.warning("Flow file log was not written: %s", log_path)
            raise
        finally:
            if deferred and not published:
                _abandon_buffered_flow_log(handler)
            else:
                _release_flow_log(handler)


@contextmanager
def _legacy_inspection_flow(name, args, project, builddir):
    """Close only log handlers installed for the temporary legacy Flow instance."""
    flow = None
    try:
        flow = FlowFactory.get_flow(name, args, project, builddir)
        yield flow
    except Exception as exc:
        if flow is not None:
            flow._log_failure(exc)
        raise
    finally:
        if flow is not None:
            flow._close_log()


class Simplhdl:
    def __init__(self, args: Namespace, context: RunContext | None = None):
        self.args = args
        self.builddir: Path = args.outputdir
        self.context = context or RunContext(args)

    def create_project(self, builddir: Path) -> Project:
        filename = self.args.projectspec
        project = Project("default")
        project.buildDir = builddir
        design = Design("default")
        project.add_design(design)
        project.defaultDesign.defaultLibrary = Library("work")
        self.project_view = ProjectView(project, self.context)
        parser, spec_path, parser_name = ParserFactory.select_for_run(filename, self.context)
        self.context.specification_path = Path(spec_path).absolute() if spec_path is not None else None
        if isinstance(parser, V1Parser):
            config = plugin_config(self.context, "parser", parser_name)
            with plugin_errors(self.context):
                parser.parse(self.context, config, self.project_view, spec_path)
            self.context.check_diagnostics()
            self.project_view.check_healthy()
        else:
            with self.project_view.legacy_execution():
                fileset = parser.parse(spec_path, project, self.args)
                self.project_view.check_healthy()
                project.defaultDesign.add_fileset(fileset)
        self.project_view.validate()
        self.context.check_diagnostics()
        return project

    def run(self):
        # Keep the caller's path spelling (including symlinks), but supply absolute
        # directories to both legacy and v1 plugins.
        builddir = self.builddir.absolute().joinpath(self.args.flow)
        project = self.create_project(builddir)
        if self.args.flow == "run" and not getattr(self.args, "list", None):
            name = getattr(self.args, "target", None)
            if name:
                target = project.get_target(name)
            else:
                if not project.targets:
                    raise ProjectError("No target defined")
                target = project.defaultTarget
                if isinstance(target, V1Target):
                    raise FlowError("Select a v1 Target explicitly with -t; default Target selection is not decided")
            if isinstance(target, V1Target):
                self.run_target(target, project)
            else:
                if getattr(self.args, "flow_args", ()):
                    raise FlowError("Additional flow arguments require an explicitly selected v1 Target")
                if target.args.flow == "run":
                    raise FlowError("Target flow can't be 'run'")
                with chdir(target.cwd):
                    Simplhdl(target.args).run()
            return
        self.run_prepared_flow(project, builddir)

    def run_prepared_flow(self, project, builddir):
        """Dispatch a Flow against the project already prepared for this run."""
        flow_class = FlowFactory.get_flows()[self.args.flow]
        if self.args.flow == "info":
            with _flow_log(builddir, self.project_view):
                self.run_info(flow_class, project, builddir)
            return
        if issubclass(flow_class, V1Flow):
            logdir = builddir
            log_directory = getattr_static(flow_class, "_flow_log_directory", None)
            if log_directory is not None:
                if not isinstance(log_directory, (staticmethod, classmethod)):
                    raise FlowError("Flow log directory hook must be static")
                with plugin_errors(self.context):
                    logdir = flow_class._flow_log_directory(self.project_view, builddir)
                if not isinstance(logdir, Path) or not logdir.is_absolute() or not logdir.is_relative_to(builddir):
                    raise FlowError("Flow log directory must be absolute and within the build directory")
            descriptor = os.environ.pop("SIMPLHDL_SESSION_LOG_FD", None) if log_directory is not None else None
            report = os.environ.pop("SIMPLHDL_PRIVATE_LOG_REPORT", None) if log_directory is not None else None

            def on_acquired(log_path):
                acquired = getattr_static(flow_class, "_flow_log_acquired", None)
                if acquired is not None:
                    if not isinstance(acquired, (staticmethod, classmethod)):
                        raise FlowError("Flow log acquired hook must be static")
                    with plugin_errors(self.context):
                        flow_class._flow_log_acquired(log_path)
                if report:
                    print(f"SIMPLHDL_PRIVATE_LOG:{report}:{json.dumps(str(log_path))}", file=sys.stderr, flush=True)

            with _flow_log(
                logdir,
                self.project_view,
                flow_class,
                int(descriptor) if descriptor is not None else None,
                on_acquired if log_directory is not None else None,
            ) as publish_log:
                self.run_v1_flow(flow_class, project, builddir, publish_log=publish_log)
            return
        flow = FlowFactory.get_flow(self.args.flow, self.args, project, builddir)
        try:
            # Temporary opt-in bridge for legacy Flows needing the same v1 model view.
            attach_model = getattr(flow, "_attach_v1_project_view", None)
            if attach_model is not None:
                attach_model(self.project_view)
            self.run_generators(flow)
            with self.project_view.legacy_execution():
                flow.run()
            self.project_view.check_healthy()

        except nx.NetworkXUnfeasible:
            project.defaultDesign.validate()
        except Exception as exc:
            flow._log_failure(exc)
            raise
        finally:
            flow._close_log()

    def run_info(self, flow_class, project, builddir):
        """Inspect through the v1 model, adapting only temporary legacy selectors."""
        from .cli.arguments import parse_arguments

        flow, info = self.describe_v1_flow(flow_class, builddir)
        target = getattr(self.args, "infoflow", None)
        generate = getattr(self.args, "generate", False)
        if target:
            if target not in FlowFactory.get_flows() or target in ("info", "run"):
                raise FlowError(f"Unknown inspection flow '{target}'")
            try:
                target_args = parse_arguments([target], context=self.context)
            except SystemExit as exc:
                raise FlowError(f"Cannot inspect flow '{target}' without required options") from exc
            names = (
                "projectspec",
                "outputdir",
                "verbose",
                "diagnostic_severity",
                "validate_after_each_generator",
                "parallel_generators",
                "generator_workers",
            )
            for name in names:
                setattr(target_args, name, getattr(self.args, name))
            target_args._simplhdl_explicit.update(self.args._simplhdl_explicit.intersection(names))
            target_class = FlowFactory.get_flows()[target]
            if issubclass(target_class, V1Flow):
                target_info, target_files = self.inspect_v1_flow(
                    target_class, target_args, project, builddir / target, generate
                )
                generators = () if generate else GeneratorFactory.inspection_generators()
                inspector, _ = self.inspection_snapshot(
                    project,
                    flow=target_info,
                    generators=generators,
                    include_generator_inputs=not generate,
                    flow_files=target_files,
                )
                flow.selected = inspector.files
            else:
                with _legacy_inspection_flow(target, target_args, project, builddir / target) as target_flow:
                    if target_flow.supported_file_types is None:
                        logger.warning(
                            "Flow '%s' has not declared file selection; the inspection may be incomplete "
                            "and may contain possible inputs that may not be selected by the Flow",
                            target,
                        )
                    if generate:
                        original_args, original_cli = self.args, self.context.cli
                        self.args = target_args
                        self.context.cli = CliArguments(target_args)
                        try:
                            self.run_generators(target_flow)
                            generators = GeneratorFactory.inspection_generators()
                        finally:
                            self.args, self.context.cli = original_args, original_cli
                    else:
                        generators = GeneratorFactory.inspection_generators()
                    inspector, _ = self.inspection_snapshot(
                        project,
                        flow=target_flow,
                        generators=generators,
                        include_generator_inputs=not generate,
                    )
                    flow.selected = inspector.files
        elif generate:
            self.run_v1_generators(project, builddir, info)
        config = plugin_config(self.context, "flow", "info")
        with plugin_errors(self.context):
            flow.run(self.context, config, self.project_view, info)
        self.context.check_diagnostics()
        self.project_view.check_healthy()

    def run_target(self, target, project):
        from .cli.arguments import parse_arguments

        if target.flow not in FlowFactory.get_flows():
            raise FlowError(f"Unknown target flow '{target.flow}'")
        if target.flow == "run":
            raise FlowError("Recursive Target invocation through 'run' is not supported")
        with chdir(target.cwd):
            flow_args = self.args.flow_args
            if flow_args and flow_args[0] == "--":
                flow_args = flow_args[1:]
            global_names = (
                "projectspec",
                "outputdir",
                "verbose",
                "diagnostic_severity",
                "validate_after_each_generator",
                "parallel_generators",
                "generator_workers",
            )
            namespace = Namespace(**{name: getattr(self.args, name) for name in global_names})
            args = parse_arguments([target.flow, *target.args, *flow_args], namespace=namespace, context=self.context)
            for name in global_names:
                if name in self.args._simplhdl_explicit:
                    args._simplhdl_explicit.add(name)
            self.args = args
            self.context.cli = CliArguments(args)
            # Relative Target output roots belong to the Target's working context.
            builddir = args.outputdir.absolute() / args.flow
            project.buildDir = builddir
            self.run_prepared_flow(project, builddir)

    def run_generators(self, flow, generators=None):
        with self.project_view.generation(debug=getattr(self.args, "validate_after_each_generator", False)):
            self._run_generators(flow, generators)

    def _run_generators(self, flow, generators=None):
        def run(generator):
            if isinstance(generator, V1Generator):
                info = FlowInfo(
                    categories={flow.category.name.lower()},
                    tools={tool.name.lower() for tool in flow.tools},
                    build_dir=flow.builddir,
                )
                self.run_v1_generator(generator, info)
                return
            with self.project_view.legacy_execution():
                if generator.supported_file_types is None or generator.get_files(flow):
                    generator.run(flow)
                try:
                    self.project_view.check_healthy()
                    self.project_view.prepare()
                    self.project_view.check_healthy()
                    self.project_view.generator_completed()
                except ProjectError as exc:
                    raise GeneratorError(exc) from exc

        self._schedule_generators(flow.args, flow.project, flow.builddir, run, generators)

    def run_v1_generator(self, generator, info):
        generator_dir = info.build_dir / generator.name
        generator_dir.mkdir(parents=True, exist_ok=True)
        config = plugin_config(self.context, "generator", generator.name)
        with plugin_errors(self.context):
            generator.run(self.context, config, self.project_view, info, generator_dir)
        self.context.check_diagnostics()
        self.project_view.check_healthy()
        self.project_view.generator_completed()

    def describe_v1_flow(self, flow_class, builddir):
        with plugin_errors(self.context):
            flow = flow_class()
        builddir.mkdir(parents=True, exist_ok=True)
        config = plugin_config(self.context, "flow", self.args.flow)
        with plugin_errors(self.context):
            info = flow.describe(self.context, config, self.project_view, builddir)
        self.context.check_diagnostics()
        if not isinstance(info, FlowInfo) or info.build_dir != builddir:
            raise FlowError("A v1 flow must describe the supplied build directory")
        self.project_view.check_healthy()
        return flow, info

    def inspect_v1_flow(self, flow_class, target_args, project, builddir, generate):
        # A Flow description and its Generators receive the same parsed context
        # as an ordinary invocation, not the inspection command's arguments.
        original_args, original_cli = self.args, self.context.cli
        self.args = target_args
        self.context.cli = CliArguments(target_args)
        try:
            _, info = self.describe_v1_flow(flow_class, builddir)
            if generate:
                self.run_v1_generators(project, builddir, info)
            return info, self.v1_flow_inspection_files(flow_class, info)
        finally:
            self.args, self.context.cli = original_args, original_cli

    def inspection_snapshot(
        self, project, *, flow=None, generators=(), include_generator_inputs=False, flow_files=None
    ):
        """Capture the normal inspection selection as public model references."""
        from .api.v1.inspection import Inspector

        selected, complete = inspection_selection(
            project,
            flow=flow,
            generators=generators,
            include_generator_inputs=include_generator_inputs,
            file_types=self.context.file_types,
            flow_files=flow_files,
        )
        # Retain the temporary core selection for existing legacy consumers.
        project._inspection_selection = (selected, complete)
        return Inspector(self.project_view, files=self.project_view._references_for_core_selection(selected)), complete

    def v1_flow_inspection_files(self, flow_class, info):
        """Adapt an optional public, side-effect-free v1 Flow selector for core inspection."""
        selector = getattr_static(flow_class, "inspection_files", None)
        if selector is None:
            return None
        if not isinstance(selector, (staticmethod, classmethod)):
            logger.warning("Flow inspection selector is not static; selection may be incomplete")
            return None
        try:
            config = plugin_config(self.context, "flow", self.args.flow)
            references = tuple(flow_class.inspection_files(self.context, config, self.project_view, info))
            files = self.project_view._core_files_for_inspection(references)
        except Exception:
            self.context.check_diagnostics()
            self.project_view.check_healthy()
            logger.warning("Flow inspection selector is unusable; selection may be incomplete")
            return None
        self.context.check_diagnostics()
        self.project_view.check_healthy()
        return files

    def run_v1_flow(self, flow_class, project, builddir, *, publish_log=None):
        flow, info = self.describe_v1_flow(flow_class, builddir)
        config = plugin_config(self.context, "flow", self.args.flow)
        with plugin_errors(self.context):
            flow.preflight(self.context, config, self.project_view, info)
        self.context.check_diagnostics()
        self.project_view.check_healthy()
        if self.args.flow != "run":
            self.run_v1_generators(project, builddir, info)
        if publish_log is not None:
            publish_log()
        config = plugin_config(self.context, "flow", self.args.flow)
        with plugin_errors(self.context):
            flow.run(self.context, config, self.project_view, info)
        self.context.check_diagnostics()
        self.project_view.check_healthy()

    def run_v1_generators(self, project, builddir, info):
        with self.project_view.generation(debug=getattr(self.args, "validate_after_each_generator", False)):
            self._run_v1_generators(project, builddir, info)

    def _run_v1_generators(self, project, builddir, info):
        def run(generator):
            if isinstance(generator, V1Generator):
                self.run_v1_generator(generator, info)
            else:
                # Translate only descriptions that the temporary legacy interface can represent.
                categories = {
                    "default": FlowCategory.DEFAULT,
                    "simulation": FlowCategory.SIMULATION,
                    "implementation": FlowCategory.IMPLEMENTATION,
                }
                if len(info.categories) != 1 or next(iter(info.categories)) not in categories:
                    # The default legacy execution selector cannot select an input when its
                    # declared types are absent. Do not infer this for overridden selectors.
                    if (
                        generator.supported_file_types is not None
                        and type(generator).get_files is GeneratorBase.get_files
                        and type(generator).accepts_file is GeneratorBase.accepts_file
                        and not any(
                            isinstance(file, generator.supported_file_types) for file in project.defaultDesign.files()
                        )
                    ):
                        self.project_view.check_healthy()
                        self.project_view.prepare()
                        self.project_view.check_healthy()
                        self.project_view.generator_completed()
                        return
                    raise FlowError("Cannot represent v1 flow purposes for a legacy generator")
                try:
                    tools = {FlowTools[name.upper()] for name in info.tools}
                except KeyError as exc:
                    raise FlowError("Cannot represent v1 flow tools for a legacy generator") from exc
                legacy_flow = SimpleNamespace(
                    name=self.args.flow,
                    args=self.args,
                    project=project,
                    builddir=builddir,
                    category=categories[next(iter(info.categories))],
                    tools=tools,
                    usedin=None,
                )
                with self.project_view.legacy_execution():
                    if generator.supported_file_types is None or generator.get_files(legacy_flow):
                        generator.run(legacy_flow)
                    self.project_view.check_healthy()
                    self.project_view.prepare()
                    self.project_view.check_healthy()
                    self.project_view.generator_completed()

        self._schedule_generators(self.args, project, builddir, run)

    def _schedule_generators(self, args, project, builddir, run, generators=None):
        """Admit bounded peers, stopping admissions immediately on worker failure."""
        ordered = GeneratorFactory.get_ordered_generators()
        supplied = {generator.name: generator for generator in generators} if generators is not None else None
        if supplied is not None:
            ordered = [item for item in ordered if item[0] in supplied]
        _preflight_generator_directories(builddir, (item[0] for item in ordered), self.project_view)
        parallel = getattr(args, "parallel_generators", False) and not getattr(
            args, "validate_after_each_generator", False
        )
        workers = getattr(args, "generator_workers", 1)
        if not isinstance(workers, int) or isinstance(workers, bool) or workers < 1:
            raise GeneratorError("Generator worker limit must be a positive integer")
        gate = Lock()
        failed = False

        def invoke(name):
            nonlocal failed
            with gate:
                if failed or self.context.diagnostics.failed:
                    return
            try:
                self.project_view.check_healthy()
                generator = (
                    supplied[name]
                    if supplied is not None
                    else GeneratorFactory.get_generator(name, args, project, builddir, context=self.context)
                )
                run(generator)
            except BaseException:
                with gate:
                    failed = True
                self.project_view.abort()
                raise

        for _, group in groupby(ordered, key=lambda item: item[2]):
            _preflight_generator_directories(
                builddir, (item[0] for item in ordered), self.project_view, include_active=False
            )
            names = iter(item[0] for item in group)
            if not parallel:
                for name in names:
                    invoke(name)
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    pending = set()

                    def admit():
                        with gate:
                            if failed or self.context.diagnostics.failed:
                                return False
                            name = next(names, None)
                            if name is None:
                                return False
                            # Workers need their own snapshot of run-scoped plugin guards.
                            pending.add(pool.submit(copy_context().run, invoke, name))
                            return True

                    for _ in range(workers):
                        if not admit():
                            break
                    while pending:
                        done, pending = wait(pending, return_when=FIRST_COMPLETED)
                        for future in done:
                            future.result()
                        for _ in done:
                            if not admit():
                                break
            self.project_view.check_healthy()
            self.project_view.prepare()
            self.project_view.check_healthy()
