from __future__ import annotations

import shlex
import shutil
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from simplhdl._compat import resources_files
from simplhdl.plugin import FlowTools, SimulationFlow
from simplhdl.plugin.flow import FlowError
from simplhdl.plugin.simulationflow_v1 import SimulationFlowV1
from simplhdl.utils import generate_from_template, sh

from ..resources.templates import xsim as xsimtemplates


class _LegacyInspection(SimulationFlow):
    """Temporary adapter for inspection clients that still construct legacy flows."""

    def __init__(self, name, args, project, builddir):
        super().__init__(name, args, project, builddir)
        self.tools.add(FlowTools.XSIM)

    @classmethod
    def parse_args(cls, subparsers):
        XsimFlow.parse_args(subparsers)


class XsimFlow(SimulationFlowV1):
    """Xilinx Xsim simulation flow."""

    tools = frozenset({"xsim"})

    def __new__(cls, *args):
        if args:
            return _LegacyInspection(*args)
        return super().__new__(cls)

    @classmethod
    def parse_args(cls, subparsers):
        cls.add_arguments(subparsers.add_parser("xsim", help="Xilinx Xsim HDL Simulation Flow"))

    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument("-s", "--step", choices=["compile", "elaborate", "simulate"], default="simulate")
        parser.add_argument("-w", "--wave", action="store_true", help="Dump waveforms")
        parser.add_argument("--gui", action="store_true", help="Open project in GUI")
        for tool in ("xsim", "xelab", "xvhdl", "xvlog"):
            parser.add_argument(f"--{tool}-args", default="", help=f"Extra args for Xsim {tool} command")
        parser.add_argument("--seed", default="1", help="Seed to initialize random generator")
        parser.add_argument("--random-seed", action="store_true", help="Generate a random seed")
        parser.add_argument("--timescale", default="1ns/1ps", help="Set the simulator timescale for Xsim")

    def run(self, context, config, project, info):
        self.prepare(context, project, info)
        if self.cocotb_top is not None:
            raise FlowError("Xsim currently doesn't support cocotb")
        files = self.compile_plan("verilogfile", "systemverilogfile", "vhdlfile")
        if any(shutil.which(tool) is None for tool in ("xvlog", "xvhdl", "xsim")):
            raise FlowError("Xsim is not setup correctly")
        self.check_output_destinations([self.builddir / "Makefile"])
        self.copy_memory_files()
        verbosity = str(min(self.args.verbose, 2))
        vlog_options = ["-v", verbosity]
        for name, value in project.defines.items():
            vlog_options.extend(["-d", f"{name}={value}"])
        if any(name.startswith("UVM_") for name in project.plusargs):
            vlog_options.extend(["-L", "uvm"])
        include_options = [arg for path in self.include_dirs() for arg in ("-i", str(path))]
        external_libraries = {library.name for library in project.libraries if library.external}
        libraries = dict.fromkeys(
            file.library or "work" for file in files if (file.library or "work") not in external_libraries
        )
        commands = [self.command(["mkdir", "-p", "--", library], "") for library in libraries]
        for file in files:
            library = file.library or "work"
            if self.is_type(file, "vhdlfile"):
                args = ["xvhdl", "-v", verbosity, "--2008", "-work", library]
                extra = self.args.xvhdl_args
            else:
                args = ["xvlog", *vlog_options]
                if self.is_type(file, "systemverilogfile"):
                    args.append("-sv")
                args.extend(["-work", library, *include_options])
                extra = self.args.xvlog_args
            commands.append(self.command(args, extra, [str(file.path)]))
        elaboration = ["xelab", "-v", verbosity]
        if self.args.timescale:
            elaboration.append(f"--timescale={self.args.timescale}")
        for values in (project.generics, project.parameters):
            for name, value in values.items():
                elaboration.extend(["--generic_top", f"{name}={value}"])
        if self.args.wave or self.args.gui:
            elaboration.extend(["-debug", "all"])
        simulation = ["xsim", "-sv_seed", str(self.seed)]
        for name, value in project.plusargs.items():
            simulation.extend(["--testplusarg", f"{name}={value}"])
        env = Environment(loader=FileSystemLoader(resources_files(xsimtemplates)), trim_blocks=True)
        generate_from_template(
            env.get_template("Makefile.j2"),
            self.builddir,
            compile_commands=commands,
            elaborate_command=self.command(elaboration, self.args.xelab_args, self.toplevels),
            simulate_command=self.command([*simulation, "--runall"], self.args.xsim_args, self.toplevels),
            gui_command=self.command(simulation, self.args.xsim_args, [*self.toplevels, "-gui"]),
        )
        execution_env = self.environment()
        self.run_hooks("pre", execution_env)
        step = "gui" if self.args.gui and self.args.step != "compile" else self.args.step
        sh(["make", step], cwd=self.builddir, output=True, env=execution_env)
        if self.args.step == "simulate":
            self.run_hooks("post", execution_env)

    @staticmethod
    def command(args, extra, tail=()):
        # Dollar signs must survive make's expansion before the shell handles them.
        parts = [" ".join(shlex.quote(str(arg)) for arg in args), extra]
        parts.extend(shlex.quote(str(arg)) for arg in tail)
        return " ".join(part for part in parts if part).replace("$", "$$")

    def run_hooks(self, name, env):
        for command in self.project.hooks.get(name, ()):
            sh(command.split(), cwd=self.builddir, output=True, env=env)


def get_hdl_language(name: str, directory: Path = Path.cwd()) -> str:
    """Get the language of a compiled HDL module."""
    info = sh(["vdir", "-prop", "top", name], cwd=directory)
    if info.startswith("ENTITY"):
        return "vhdl"
    if info.startswith("MODULE"):
        return "verilog"
    raise Exception(f"Unknown info: {info}")
