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
from .plugin.flow import FlowCategory, FlowError, FlowFactory, FlowTools, inspection_files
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
            fileset = parser.parse(spec_path, project, self.args)
            project.defaultDesign.add_fileset(fileset)
        if isinstance(parser, V1Parser):
            if not self.project_view.validated_edits:
                self.project_view.validate()
                self.context.check_diagnostics()
        else:
            project.elaborate()
            project.validate()
        return project

    def run(self):
        builddir = self.builddir.joinpath(self.args.flow)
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
        try:
            if self.args.flow == "info":
                # The built-in inspection command reads the same public model as v1 plugins.
                flow.model = self.project_view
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
                    target_args.diagnostic_severity = self.args.diagnostic_severity
                    target_args._simplhdl_explicit.update(
                        self.args._simplhdl_explicit.intersection(
                            {"projectspec", "outputdir", "verbose", "diagnostic_severity"}
                        )
                    )
                    target_class = FlowFactory.get_flows()[target]
                    if issubclass(target_class, V1Flow):
                        self.inspect_v1_flow(flow, target_class, target_args, project, builddir / target)
                        return
                    target_flow = FlowFactory.get_flow(target, target_args, project, builddir / target)
                    if target_flow.supported_file_types is None:
                        logger.warning(
                            "Flow '%s' has not declared file selection; the inspection may be incomplete", target
                        )
                flow.view_flow = target_flow if target else None
                flow.generators = list(
                    GeneratorFactory.get_generators(
                        target_flow.args, project, target_flow.builddir, context=self.context
                    )
                )
                if target:
                    flow.legacy_selection = lambda: self.project_view._references_for_core_selection(
                        inspection_files(
                            project,
                            flow=target_flow,
                            generators=flow.generators,
                            include_generator_inputs=not getattr(self.args, "generate", False),
                        )
                    )
                if getattr(self.args, "generate", False):
                    self.run_generators(target_flow, flow.generators)
            else:
                self.run_generators(flow)
            flow.run()

        except nx.NetworkXUnfeasible:
            project.defaultDesign.validate()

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
            global_names = ("projectspec", "outputdir", "verbose", "diagnostic_severity")
            namespace = Namespace(**{name: getattr(self.args, name) for name in global_names})
            args = parse_arguments([target.flow, *target.args, *flow_args], namespace=namespace, context=self.context)
            for name in global_names:
                if name in self.args._simplhdl_explicit:
                    args._simplhdl_explicit.add(name)
            self.args = args
            self.context.cli = CliArguments(args)
            builddir = args.outputdir / args.flow
            project.buildDir = builddir
            self.run_prepared_flow(project, builddir)

    def run_generators(self, flow, generators=None):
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
            if generator.supported_file_types is not None and not generator.get_files(flow):
                continue
            generator.run(flow)
            try:
                flow.project.elaborate()
                flow.project.validate()
            except ProjectError as exc:
                raise GeneratorError(exc) from exc
        flow.project.elaborate()

    def run_v1_generator(self, generator, info):
        generator_dir = info.build_dir / generator.name
        generator_dir.mkdir(parents=True, exist_ok=True)
        previous_edits = self.project_view.validated_edits
        config = plugin_config(self.context, "generator", generator.name)
        with plugin_errors(self.context):
            generator.run(self.context, config, self.project_view, info, generator_dir)
        self.context.check_diagnostics()
        self.project_view.check_healthy()
        if previous_edits == self.project_view.validated_edits:
            self.project_view.validate()
            self.context.check_diagnostics()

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

    def inspect_v1_flow(self, inspection, flow_class, target_args, project, builddir):
        # A Flow description and its Generators receive the same parsed context
        # as an ordinary invocation, not the inspection command's arguments.
        original_args, original_cli = self.args, self.context.cli
        self.args = target_args
        self.context.cli = CliArguments(target_args)
        try:
            _, info = self.describe_v1_flow(flow_class, builddir)
            if inspection.args.generate:
                self.run_v1_generators(project, builddir, info)
        finally:
            self.args, self.context.cli = original_args, original_cli
        inspection.run()

    def run_v1_flow(self, flow_class, project, builddir):
        flow, info = self.describe_v1_flow(flow_class, builddir)
        self.run_v1_generators(project, builddir, info)
        config = plugin_config(self.context, "flow", self.args.flow)
        with plugin_errors(self.context):
            flow.run(self.context, config, self.project_view, info)
        self.context.check_diagnostics()
        self.project_view.check_healthy()

    def run_v1_generators(self, project, builddir, info):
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
                if generator.supported_file_types is None or generator.get_files(legacy_flow):
                    generator.run(legacy_flow)
                project.elaborate()
                project.validate()
