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
                target = getattr(self.args, "infoflow", None)
                target_flow = flow
                original_cli = self.context.cli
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
                    if issubclass(FlowFactory.get_flows()[target], V1Flow):
                        self.context.cli = CliArguments(target_args)
                try:
                    if target:
                        target_class = FlowFactory.get_flows()[target]
                        if issubclass(target_class, V1Flow):
                            target_flow = self._v1_inspection_target(target_class, target_args, project, builddir)
                        else:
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
                    if getattr(self.args, "generate", False):
                        self.run_generators(target_flow, flow.generators)
                finally:
                    self.context.cli = original_cli
                if target and issubclass(FlowFactory.get_flows()[target], V1Flow):
                    if self.args.files or self.args.filesets or not (self.args.hooks or self.args.libraries):
                        self._check_legacy_inspection_paths(project, selected=flow.selected_files())
                    if not self.args.files and (self.args.filesets or not (self.args.hooks or self.args.libraries)):
                        self._check_legacy_inspection_hierarchy(project)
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
                info = getattr(flow, "_v1_description", None)
                if info is None:
                    info = FlowInfo(
                        categories={flow.category.name.lower()},
                        tools={tool.name.lower() for tool in flow.tools},
                        build_dir=flow.builddir,
                    )
                self.run_v1_generator(generator, info)
                continue
            if getattr(flow, "_v1_inspection", False) and (flow.category is None or flow.tools is None):
                # A declared type mismatch proves this legacy generator cannot apply;
                # do not pass it a description that the legacy interface cannot express.
                if generator.supported_file_types is not None and not any(
                    isinstance(file, generator.supported_file_types) for file in flow.project.defaultDesign.files()
                ):
                    continue
                raise FlowError("Cannot represent v1 flow purposes or tools for a legacy generator")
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
        config = plugin_config(self.context, "flow", self.args.flow)
        with plugin_errors(self.context):
            flow.run(self.context, config, self.project_view, info)
        self.context.check_diagnostics()
        self.project_view.check_healthy()
        if self.args.flow == "encrypt" and getattr(self.args, "info", False):
            # Temporary core-owned bridge until built-in inspection is migrated (tickets 25/28).
            from simplhdl_encrypt.encrypt.encryptflow import EncryptFlow

            if flow_class is EncryptFlow:
                self._inspect_encryption_project(project, builddir)

    def _inspect_encryption_project(self, project, builddir):
        """Use legacy inspection against the same prepared model, never exposing it to v1 plugins."""
        from .cli.info import Info

        self._check_legacy_inspection_paths(project)
        self._check_legacy_inspection_hierarchy(project)
        args = Namespace(files=False, filesets=False, libraries=False, hooks=False)
        Info("encrypt", args, project, builddir).run()

    def _check_legacy_inspection_paths(self, project, selected=None):
        """Reject references whose declared paths would be rewritten by legacy inspection."""
        references = self.project_view.files()
        files = project.defaultDesign.files()
        if len(references) != len(files) or any(
            ref.path != file.path for ref, file in zip(references, files) if selected is None or file in selected
        ):
            raise FlowError("Cannot faithfully inspect file paths with the legacy inspector")

    @staticmethod
    def _check_legacy_inspection_hierarchy(project):
        """Reject hierarchies which the temporary tree renderer would misrepresent."""
        graph = project.defaultDesign._filesets
        if any(graph.in_degree(node) > 1 for node in graph):
            raise FlowError("Cannot faithfully inspect a shared Fileset hierarchy with the legacy inspector")

    def _v1_inspection_target(self, flow_class, args, project, builddir):
        """Temporarily adapt a v1 Flow for core-owned legacy inspection."""
        target_dir = builddir / args.flow
        config = plugin_config(self.context, "flow", args.flow)
        with plugin_errors(self.context):
            description = flow_class().describe(self.context, config, self.project_view, target_dir)
        self.context.check_diagnostics()
        self.project_view.check_healthy()
        if not isinstance(description, FlowInfo) or description.build_dir != target_dir:
            raise FlowError("A v1 flow must describe the supplied build directory")
        categories = {
            "default": FlowCategory.DEFAULT,
            "simulation": FlowCategory.SIMULATION,
            "implementation": FlowCategory.IMPLEMENTATION,
        }
        category = categories.get(next(iter(description.categories))) if len(description.categories) == 1 else None
        try:
            tools = {FlowTools[name.upper()] for name in description.tools}
        except KeyError:
            tools = None
        return SimpleNamespace(
            name=args.flow,
            args=args,
            project=project,
            builddir=target_dir,
            category=category,
            tools=tools,
            usedin=getattr(flow_class, "_legacy_inspection_usage", None),
            supported_file_types=None,
            _v1_inspection=True,
            _v1_description=description,
        )
