from __future__ import annotations

import os
import random
import shutil

from ..api.v1 import Flow, FlowInfo
from ..utils import same_path
from .flow import FlowError


class SimulationFlowV1(Flow):
    """Shared simulation preparation against the API v1 Project Model.

    The legacy SimulationFlow remains available to flows not yet migrated.
    """

    tools: frozenset[str] = frozenset()

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"simulation"}, tools=self.tools, build_dir=build_dir)

    @staticmethod
    def inspection_files(context, config, project, info):
        """Select the simulation inputs checked and prepared by this Flow."""
        return project.files(usage="simulation")

    def prepare(self, context, project, info):
        self.context = context
        self.project = project
        self.builddir = info.build_dir
        self.args = context.cli.args
        self.seed = random.SystemRandom().randrange(1, 2**31) if self.args.random_seed else self.args.seed
        self.files = project.files(usage="simulation")
        self.toplevels = list(project.top_levels)
        if not self.toplevels:
            raise FlowError("Simulation top level is not defined")
        for library in project.libraries:
            if library.external and not library.path.exists():
                raise FlowError(f"External library {library.name} doesn't exist at {library.path}")
        for file in self.files:
            if not file.path.exists():
                raise FileNotFoundError(f"{file.path}: doesn't exist")

        self.python_files = [file for file in self.files if self.is_type(file, "cocotbpythonfile")]
        self.cocotb_top = None
        if self.python_files:
            modules = {file.path.stem for file in self.python_files} & set(self.toplevels)
            if len(modules) != 1:
                raise FlowError("Specify exactly one Cocotb module in the simulation top levels")
            self.cocotb_top = next(iter(modules))
            self.toplevels.remove(self.cocotb_top)
        if not self.toplevels:
            raise FlowError("Simulation HDL top level is not defined")

    def is_type(self, file, kind):
        return file.file_type is not None and self.context.file_types.is_kind_of(file.file_type, kind)

    def compile_plan(self, *types):
        files = [file for file in self.files if any(self.is_type(file, kind) for kind in types)]
        result = self.project.validate_compile_plan(files)
        if not result.can_continue:
            self.context.check_diagnostics()
        return files

    def include_dirs(self):
        paths = []
        for file in self.files:
            if self.is_type(file, "hdlsearchpath"):
                path = file.path
            elif self.is_type(file, "verilogincludefile"):
                path = file.path.parent
            else:
                continue
            if path not in paths:
                paths.append(path)
        return paths

    def copy_memory_files(self):
        copies = [
            (file.path, self.builddir / file.path.name) for file in self.files if self.is_type(file, "memoryfile")
        ]
        sources = [file.path for view in ("source", "active") for file in self.project.files(view=view)]
        for index, (source, destination) in enumerate(copies):
            for other_source, other_destination in copies[:index]:
                if same_path(destination, other_destination) and not same_path(source, other_source):
                    raise FlowError(f"Memory inputs {other_source} and {source} have the same output {destination}")
            if same_path(source, destination):
                continue
            if any(same_path(destination, protected) for protected in sources):
                raise FlowError(f"Memory output {destination} would overwrite a declared project source")
        for source, destination in copies:
            if not same_path(source, destination):
                shutil.copy(source, destination)

    def check_output_destinations(self, destinations):
        """Reject simulation outputs that alias any source or active input."""
        sources = [file.path for view in ("source", "active") for file in self.project.files(view=view)]
        for destination in destinations:
            if any(same_path(destination, source) for source in sources):
                raise FlowError(f"Simulation output {destination} would overwrite a declared project source")

    def environment(self):
        env = os.environ.copy()
        env["RANDOM_SEED"] = env["COCOTB_RANDOM_SEED"] = str(self.seed)
        return env
