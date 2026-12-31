from __future__ import annotations

import os
import re
import shlex
import shutil
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from simplhdl._compat import resources_files
from simplhdl.plugin.flow import FlowError, FlowTools
from simplhdl.plugin.simulationflow import SimulationFlow
from simplhdl.plugin.simulationflow_v1 import SimulationFlowV1
from simplhdl.project.files import CocotbPythonFile, HdlSearchPath, SystemVerilogFile, VerilogFile, VerilogIncludeFile
from simplhdl.utils import generate_from_template, same_path, sh

from .resources.templates import icarus as icarustemplates


class _LegacyInspection(SimulationFlow):
    """Temporary adapter for inspection clients that still construct legacy flows."""

    supported_file_types = (VerilogFile, SystemVerilogFile, VerilogIncludeFile, HdlSearchPath, CocotbPythonFile)

    def __init__(self, name, args, project, builddir):
        super().__init__(name, args, project, builddir)
        self.tools.add(FlowTools.ICARUS)

    @classmethod
    def parse_args(cls, subparsers):
        IcarusFlow.parse_args(subparsers)


class IcarusFlow(SimulationFlowV1):
    """Icarus Verilog simulation flow."""

    tools = frozenset({"icarus"})

    def __new__(cls, *args):
        if args:
            return _LegacyInspection(*args)
        return super().__new__(cls)

    @classmethod
    def parse_args(cls, subparsers):
        """Support the legacy inspection argument builder during migration."""
        cls.add_arguments(subparsers.add_parser("icarus", help="Icarus HDL Simulation Flow"))

    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument("--step", choices=["generate", "compile", "elaborate", "simulate"], default="simulate")
        parser.add_argument("-w", "--wavedump", nargs="?", const="fst", choices=["vcd", "fst"])
        parser.add_argument("--debug", action="store_true", help="Enable full debug capabilities")
        parser.add_argument("--gui", action="store_true", help="Open project in GtkWave GUI")
        parser.add_argument("--seed", type=int, default=1, help="Seed to initialize random generator")
        parser.add_argument("--random-seed", action="store_true", help="Generate a random seed")
        parser.add_argument("--do", metavar="COMMAND", help="Do command to start simulation")
        parser.add_argument("--timescale", default="1ns/1ps", help="Set the simulator timescale")

    def run(self, context, config, project, info):
        self.prepare(context, project, info)
        files = self.compile_plan("verilogfile", "systemverilogfile")
        contexts = {}
        for file in files:
            path = file.path.resolve()
            if path in contexts and contexts[path] != file.library:
                raise FlowError(f"Icarus cannot compile {file.path} in multiple HDL libraries")
            contexts[path] = file.library
        if self.args.gui and self.args.wavedump is None:
            self.args.wavedump = "fst"
        libraries = {file.library for file in files if file.library}
        self.toplevels = [
            top.partition(".")[2] if "." in top and top.partition(".")[0] in libraries else top
            for top in self.toplevels
        ]
        if shutil.which("iverilog") is None:
            raise FlowError("Icarus is not setup correctly")
        templates = ["Makefile.j2", "simplhdl_iverilog_dump.v.j2", "cmds.f.j2", "sources.mk.j2"]
        if self.cocotb_top is not None:
            templates.append("cocotb.mk.j2")
        outputs = [self.builddir / Path(name).with_suffix("") for name in templates] + [self.builddir / "sim.vvp"]
        if self.args.wavedump:
            outputs.append(self.builddir / f"waves.{self.args.wavedump}")
        self.check_output_destinations(outputs)
        memory_outputs = [self.builddir / file.path.name for file in self.files if self.is_type(file, "memoryfile")]
        for index, output in enumerate(outputs):
            if any(same_path(output, other) for other in [*outputs[:index], *memory_outputs]):
                raise FlowError(f"Simulation output {output} aliases another output")
        env = Environment(loader=FileSystemLoader(resources_files(icarustemplates)), trim_blocks=True)
        # Icarus expands environment references after tokenizing command files.
        # Use that mechanism where literal paths would be split or substituted.
        bindings = []

        def command_path(value, *, include=False):
            path = str(value)
            if "\n" in path or "\r" in path:
                raise FlowError(f"Icarus input path contains a newline: {path!r}")
            if "$(" in path or "${" in path or (include and any(c.isspace() or c == "+" for c in path)):
                name = f"SIMPLHDL_ICARUS_PATH_{len(bindings)}"
                bindings.append(f"{name}={shlex.quote(path).replace('$', '$$')}")
                return f"$({name})"
            return path

        def make_prerequisite(value):
            path = str(value).replace("$", "$$")
            return re.sub(r"(\\*)([\s#:;|*?\[])", lambda match: match[1] * 2 + "\\" + match[2], path)

        incdirs = [command_path(path, include=True) for path in self.include_dirs()]
        sources = [command_path(file.path) for file in files]
        self.copy_memory_files()
        env.filters["make_prerequisite"] = make_prerequisite
        tops = " ".join(shlex.quote(top) for top in self.toplevels)
        params = " ".join(
            shlex.quote(f"-P{top}.{key}={value}") for top in self.toplevels for key, value in project.parameters.items()
        )
        globals_ = {
            "timescale": self.args.timescale,
            "wavedump": self.args.wavedump,
            "files": files,
            "incdirs": incdirs,
            "sources": sources,
            "path_bindings": " ".join(bindings),
            "defines": [f"+define+{key}={value}" for key, value in project.defines.items()],
            "toplevels": tops,
            "dump_toplevels": ", ".join(self.toplevels),
            "iverilog_args": f"-g2012 {params}",
            "vvp_args": "",
            "plusargs": " ".join(shlex.quote(f"+{key}={value}") for key, value in project.plusargs.items()),
            "waves": f"-{self.args.wavedump}" if self.args.wavedump else "-none",
            "pythonpath": os.pathsep.join(dict.fromkeys(str(file.path.parent) for file in self.python_files)),
            "cocotbtop": self.cocotb_top,
            "cocotbdut": self.toplevels[0],
        }
        for name in templates:
            generate_from_template(env.get_template(name), self.builddir, globals_)
        execution_env = self.environment()
        self.run_hooks("pre", execution_env)
        if self.args.step == "generate":
            return
        if self.args.do:
            command = Path(self.args.do)
            execution_env["DO_CMD"] = f"-do {command.resolve()}" if command.exists() else f"-do '{self.args.do}'"
        step = "gui" if self.args.gui and self.args.step != "compile" else self.args.step
        sh(["make", step], cwd=self.builddir, output=True, env=execution_env)
        if self.args.step == "simulate":
            self.run_hooks("post", execution_env)

    def run_hooks(self, name, env):
        for command in self.project.hooks.get(name, ()):
            sh(command.split(), cwd=self.builddir, output=True, env=env)
