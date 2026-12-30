from __future__ import annotations

import logging
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import networkx as nx

from .api.v1 import Flow as V1Flow
from .api.v1 import CliArguments, FlowInfo, RunContext
from .api.v1 import Generator as V1Generator
from .api.v1 import Parser as V1Parser
from .api.v1._model import ProjectView
from .api.v1._runtime import plugin_config, plugin_errors
from .api.v1._target import Target as V1Target
from .plugin.flow import FlowCategory, FlowError, FlowFactory, FlowTools
from .plugin.generator import GeneratorError, GeneratorFactory
from .plugin.parser import ParserFactory
from .project.attributes import Library
from .project.design import Design
from .project.project import Project, ProjectError
from .utils import chdir

logger = logging.getLogger(__name__)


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
        if isinstance(parser, V1Parser):
            config = plugin_config(self.context, "parser", parser_name)
            with plugin_errors(self.context):
                parser.parse(self.context, config, self.project_view, spec_path)
            self.context.check_diagnostics()
            self.project_view.check_healthy()
        else:
            with self.project_view.legacy_execution():
                fileset = parser.parse(spec_path, project, self.args)
                project.defaultDesign.add_fileset(fileset)
        if isinstance(parser, V1Parser):
            self.project_view.validate()
            self.context.check_diagnostics()
        else:
            with self.project_view.legacy_execution():
                project.elaborate()
                project.validate()
        return project

    def run(self):
        # Keep the caller's path spelling (including symlinks), but supply absolute
        # directories to both legacy and v1 plugins.
        builddir = self.builddir.absolute().joinpath(self.args.flow)
        project = self.create_project(builddir)
        if self.args.flow == "run" and getattr(self.args, "target", None) and not getattr(self.args, "list", None):
            target = project.get_target(self.args.target)
            if isinstance(target, V1Target):
                self.run_target(target, project)
                return
        if self.args.flow == "run" and not getattr(self.args, "list", None) and not getattr(self.args, "target", None):
            if not project.targets:
                raise ProjectError("No target defined")
            if isinstance(next(iter(project.targets.values()), None), V1Target):
                raise FlowError("Select a v1 Target explicitly with -t; default Target selection is not decided")
        if self.args.flow == "run" and getattr(self.args, "flow_args", ()):
            raise FlowError("Additional flow arguments require an explicitly selected v1 Target")
        self.run_prepared_flow(project, builddir)

    def run_prepared_flow(self, project, builddir):
        """Dispatch a Flow against the project already prepared for this run."""
        flow_class = FlowFactory.get_flows()[self.args.flow]
        if issubclass(flow_class, V1Flow):
            self.run_v1_flow(flow_class, project, builddir)
            return
        flow = FlowFactory.get_flow(self.args.flow, self.args, project, builddir)
        target_flow = None
        try:
            # Temporary opt-in bridge for legacy Flows needing the same v1 model view.
            attach_model = getattr(flow, "_attach_v1_project_view", None)
            if attach_model is not None:
                attach_model(self.project_view)
            if self.args.flow == "info":
                flow.inspection_file_types = self.context.file_types
                target = getattr(self.args, "infoflow", None)
                target_flow = flow
                if target:
                    from .cli.arguments import parse_arguments

                    if target not in FlowFactory.get_flows() or target in ("info", "run"):
                        raise FlowError(f"Unknown inspection flow '{target}'")
                    try:
                        target_args = parse_arguments([target], context=self.context)
                    except SystemExit as exc:
                        raise FlowError(f"Cannot inspect flow '{target}' without required options") from exc
                    target_args.projectspec = self.args.projectspec
                    target_args.outputdir = self.args.outputdir
                    target_args.verbose = self.args.verbose
                    target_flow = FlowFactory.get_flow(target, target_args, project, builddir / target)
                    if target_flow.supported_file_types is None:
                        logger.warning(
                            "Flow '%s' has not declared file selection; the inspection may be incomplete", target
                        )
                flow.view_flow = target_flow if target else None
                generators = GeneratorFactory.get_generators(
                    target_flow.args, project, target_flow.builddir, context=self.context
                )
                if getattr(self.args, "generate", False):
                    with self.project_view.generation(debug=getattr(self.args, "validate_after_each_generator", False)):
                        flow.generators = list(generators)
                        self._run_generators(target_flow, flow.generators)
                else:
                    flow.generators = list(generators)
            else:
                self.run_generators(flow)
            with self.project_view.legacy_execution():
                flow.run()

        except nx.NetworkXUnfeasible:
            project.defaultDesign.validate()
        except Exception as exc:
            flow._log_failure(exc)
            if (
                target_flow is not None
                and target_flow is not flow
                and target_flow._log_handler is not flow._log_handler
            ):
                target_flow._log_failure(exc)
            raise
        finally:
            if target_flow is not None and target_flow is not flow:
                target_flow._close_log()
            flow._close_log()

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
        if generators is None:
            generators = GeneratorFactory.get_generators(flow.args, flow.project, flow.builddir, context=self.context)
        for generator in generators:
            if isinstance(generator, V1Generator):
                info = FlowInfo(
                    categories={flow.category.name.lower()},
                    tools={tool.name.lower() for tool in flow.tools},
                    build_dir=flow.builddir,
                )
                self.run_v1_generator(generator, info)
                continue
            with self.project_view.legacy_execution():
                if generator.supported_file_types is not None and not generator.get_files(flow):
                    continue
                generator.run(flow)
                try:
                    self.project_view.check_healthy()
                    self.project_view.prepare()
                    self.project_view.check_healthy()
                    self.project_view.generator_completed()
                except ProjectError as exc:
                    raise GeneratorError(exc) from exc
        with self.project_view.legacy_execution():
            flow.project.elaborate()

    def run_v1_generator(self, generator, info):
        generator_dir = info.build_dir / generator.name
        generator_dir.mkdir(parents=True, exist_ok=True)
        config = plugin_config(self.context, "generator", generator.name)
        with plugin_errors(self.context):
            generator.run(self.context, config, self.project_view, info, generator_dir)
        self.context.check_diagnostics()
        self.project_view.check_healthy()
        self.project_view.generator_completed()

    def run_v1_flow(self, flow_class, project, builddir):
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
        with self.project_view.generation(debug=getattr(self.args, "validate_after_each_generator", False)):
            self._run_v1_generators(project, info, builddir)
        config = plugin_config(self.context, "flow", self.args.flow)
        with plugin_errors(self.context):
            flow.run(self.context, config, self.project_view, info)
        self.context.check_diagnostics()
        self.project_view.check_healthy()

    def _run_v1_generators(self, project, info, builddir):
        for generator in GeneratorFactory.get_generators(self.args, project, builddir, context=self.context):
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
