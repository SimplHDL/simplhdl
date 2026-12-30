from __future__ import annotations

import logging
import os
import re
import shutil
import shlex
from argparse import Namespace
from pathlib import Path
from typing import Any

from jinja2 import Template

from simplhdl import Fileset, Project
from simplhdl.plugin import FlowTools, SimulationFlow
from simplhdl.plugin.flow import FlowError
from simplhdl.plugin.simulationflow_v1 import SimulationFlowV1
from simplhdl.plugin.vendor_sim_v1 import make_command, write_cocotb_environment
from simplhdl.utils import escape, same_path, sh

from ..resources.templates import rivierapro as rivieraprotemplates

logger = logging.getLogger(__name__)


class _LegacyInspection(SimulationFlow):
    @classmethod
    def parse_args(self, subparsers) -> None:
        parser = subparsers.add_parser("rivierapro", help="Riviera PRO HDL Simulation Flow")
        parser.add_argument(
            "--step",
            action="store",
            choices=["compile", "elaborate", "simulate"],
            default="simulate",
            help="flow step to run",
        )
        parser.add_argument("-w", "--wave", action="store_true", help="Dump waveforms")
        parser.add_argument("--gui", action="store_true", help="Open project in Riviera PRO GUI")
        parser.add_argument(
            "--vsim-args",
            default="",
            action="store",
            metavar="args",
            help="Extra args for Riviera PRO vsim command",
        )
        parser.add_argument(
            "--vopt-args",
            default="",
            action="store",
            metavar="args",
            help="Extra args for Riviera PRO vopt command",
        )
        parser.add_argument(
            "--vmap-args",
            default="",
            action="store",
            metavar="args",
            help="Extra args for Riviera PRO vmap command",
        )
        parser.add_argument(
            "--vcom-args",
            default="",
            action="store",
            metavar="args",
            help="Extra args for Riviera PRO vcom command",
        )
        parser.add_argument(
            "--vlog-args",
            default="",
            action="store",
            metavar="args",
            help="Extra args for Riviera PRO vlog command",
        )
        parser.add_argument(
            "--seed",
            default=1,
            action="store",
            help="Seed to initialize random generator",
        )
        parser.add_argument(
            "--random-seed",
            action="store_true",
            help="Generate a random seed to initialize random generator",
        )
        parser.add_argument(
            "--do",
            metavar="COMMAND",
            action="store",
            help="Do command to start simulation",
        )
        parser.add_argument(
            "--timescale",
            default="1ns/1ps",
            action="store",
            help="Set the simulator timescale for Riviera PRO",
        )

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.templates = rivieraprotemplates
        self.tools.add(FlowTools.RIVIERAPRO)

    def get_globals(self) -> dict[str, Any]:
        globals = super().get_globals()
        globals["vlog_args"] = self.vlog_args()
        globals["vcom_args"] = self.vcom_args()
        globals["vopt_args"] = self.vopt_args()
        globals["vsim_args"] = self.vsim_args()
        return globals

    def get_project_templates(self, environment) -> list[Template]:
        return [
            environment.get_template("Makefile.j2"),
            environment.get_template("project.mk.j2"),
        ]

    def get_cocotb_templates(self, environment):
        if self.cocotb.enabled:
            return [environment.get_template("cocotb.mk.j2")]
        else:
            return list()

    def fileset_verilog_args(self, fileset: Fileset) -> str:
        library = fileset.library
        return f"-work {library.name}"

    def fileset_systemverilog_args(self, fileset: Fileset) -> str:
        library = fileset.library
        return f"-sv2k17 -work {library.name}"

    def fileset_vhdl_args(self, fileset: Fileset) -> str:
        library = fileset.library
        return f"-2008 -work {library.name}"

    def vlog_args(self) -> str:
        args = set()
        if self.args.verbose == 0:
            args.add("-quiet")
        if self.args.timescale:
            args.add(f"-timescale {self.args.timescale}")
        for name in self.get_libraries().keys():
            args.add(f"-l {name}")
        if self.args.gui:
            args.add("-dbg")
        for name, value in self.project.defines.items():
            args.add(f"+define+{name}={escape(value)}")
        return " ".join(list(args) + [self.args.vlog_args])

    def vcom_args(self) -> str:
        args = set()
        if self.args.verbose == 0:
            args.add("-quiet")
        if self.args.gui:
            args.add("-dbg")
        return " ".join(list(args) + [self.args.vcom_args])

    def vmap_args(self) -> str:
        args = set()
        return " ".join(list(args) + [self.args.vmap_args])

    def vopt_args(self) -> str:
        return ""

    def vsim_args(self) -> str:
        args = set()
        if self.args.verbose == 0:
            args.add("-quiet")
        for name in self.get_libraries().keys():
            args.add(f"-L {name}")
        for name, value in self.project.generics.items():
            args.add(f"-g{name}={escape(value)}")
        for name, value in self.project.parameters.items():
            args.add(f"-g{name}={escape(value)}")
        for name, value in self.project.plusargs.items():
            args.add(f"+{name}={escape(value)}")
        if self.args.gui:
            args.add("-dbg +access +r")
        if self.cocotb.enabled:
            args.add("+access +w_nets+p+*")
            # args.add('+access +w')
        args.add(f"-sv_seed {self.args.seed}")
        args.add(f"-random_seed {self.args.random_seed}")
        return " ".join(list(args) + [self.args.vopt_args])

    def get_library(self, fileset: Fileset) -> str:
        try:
            library = fileset.library.name
        except AttributeError:
            # TODO: This is a workaround The default fileset is FileSet
            #       which is bugged. Because it is empty we don't need it
            #       anyway and can just ignore it.
            library = ""
        return library

    def execute(self, step: str) -> None:
        self.run_hooks("pre")
        sh(["make", "compile"], cwd=self.builddir, output=True)
        if step == "compile":
            return

        if self.args.do:
            if Path(self.args.do).exists():
                os.environ["DO_CMD"] = f"-do {Path(self.args.do).resolve()}"
            else:
                os.environ["DO_CMD"] = f"-do '{self.args.do}'"

        if self.args.gui:
            command = ["make", "gui"]
        else:
            command = ["make", step]
        sh(command, cwd=self.builddir, output=True)
        if step == "simulate":
            self.run_hooks("post")

    def run_hooks(self, name):
        try:
            for command in self.project.hooks[name]:
                logger.info(f"Running {name} hook: {command}")
                sh(command.split(), cwd=self.builddir, output=True)
        except KeyError:
            # NOTE: Continue if no hook is registret
            pass

    def is_tool_setup(self) -> None:
        if (
            shutil.which("vlog") is None
            or shutil.which("vsim") is None
            or shutil.which("vcom") is None
            or shutil.which("vlib") is None
            or shutil.which("vmap") is None
        ):
            raise Exception("Riviera PRO is not setup correctly")
        # NOTE: If rivierapro's bin directory is appended to the PATH variable,
        #       the vdir command is found in /bin/vdir which is not the
        #       Riviera PRO vdir command
        vdir = Path(shutil.which("vdir"))
        vsim = Path(shutil.which("vsim"))
        if vdir.parent != vsim.parent:
            logger.warning(
                "Riviera PRO is not setup correctly. "
                f"The 'vdir' command is pointing to {vdir}, which "
                "is not part of the Riviera PRO installation. Try to "
                "prepend Riviera PRO to the PATH environment variable."
            )
            os.environ["PATH"] = f"{vsim.parent}:{os.environ['PATH']}"


class RivieraProFlow(SimulationFlowV1):
    """Riviera-PRO simulation on the shared project model."""

    tools = frozenset({"rivierapro"})

    def __new__(cls, *args):
        if args:
            return _LegacyInspection(*args)
        return super().__new__(cls)

    @classmethod
    def parse_args(cls, subparsers):
        _LegacyInspection.parse_args(subparsers)

    @classmethod
    def add_arguments(cls, parser):
        class ExistingParser:
            def add_parser(self, *args, **kwargs):
                return parser

        _LegacyInspection.parse_args(ExistingParser())

    def run(self, context, config, project, info):
        self.prepare(context, project, info)
        files = self.compile_plan("verilogfile", "systemverilogfile", "vhdlfile")
        for tool in ("vlog", "vsim", "vcom", "vlib", "vmap"):
            if shutil.which(tool) is None:
                raise FlowError("Riviera PRO is not setup correctly")
        outputs = ["Makefile", *(f"input-{index}.f" for index in range(len(files)))]
        if self.cocotb_top is not None:
            outputs.append("cocotb.mk")
        self.check_output_destinations([self.builddir / name for name in outputs])
        self.copy_memory_files()
        libraries = {library.name: (library.path, library.external) for library in project.libraries}
        libraries.setdefault("work", ("work", False))
        for file in files:
            libraries.setdefault(file.library or "work", (file.library or "work", False))
        commands = []
        for library, (path, external) in libraries.items():
            if not external:
                commands.append(f"test -e {make_command([path])} || {make_command(['vlib', path])}")
            commands.append(make_command(["vmap", *shlex.split(self.args.vmap_args), library, path]))
        for index, file in enumerate(files):
            is_vhdl = self.is_type(file, "vhdlfile")
            language = "-2008" if is_vhdl else ("-sv2k17" if self.is_type(file, "systemverilogfile") else "")
            filename = f"input-{index}.f"
            contents = [language, f"-work {file.library or 'work'}"]
            if not is_vhdl:
                contents += [f"+incdir+{path}" for path in self.include_dirs()]
            contents.append(str(file.path))
            (self.builddir / filename).write_text("\n".join(contents) + "\n")
            if is_vhdl:
                args = ["vcom", *shlex.split(self.args.vcom_args)]
            else:
                args = ["vlog", "-timescale", self.args.timescale]
                for library in libraries:
                    args += ["-l", library]
                args += [f"+define+{name}={value}" for name, value in project.defines.items()]
                if self.cocotb_top is not None:
                    args += ["-pli", "libgpi"]
                args += shlex.split(self.args.vlog_args)
            if self.args.verbose == 0:
                args.append("-quiet")
            if self.args.gui:
                args.append("-dbg")
            commands.append(make_command([*args, "-f", filename]))
        args = ["vsim"]
        for library in libraries:
            args += ["-L", library]
        args += [f"-g{name}={value}" for name, value in {**project.generics, **project.parameters}.items()]
        args += [f"+{name}={value}" for name, value in project.plusargs.items()]
        args += ["-sv_seed", str(self.seed)]
        args += shlex.split(self.args.vsim_args) + shlex.split(self.args.vopt_args)
        if self.args.verbose == 0:
            args.append("-quiet")
        if self.args.wave:
            args += ["+access", "+r"]
        elaborate_args = [*args, "-c", "-do", "quit"]
        sim_args = [*args, "-c"]
        gui_args = [*args, "-dbg", "+access", "+r", "-gui"]
        if self.args.do:
            command = Path(self.args.do)
            script = str(command.resolve()) if command.exists() else self.args.do
            if self.args.wave:
                script = f"log -rec [env]/*; do {{{script}}}" if command.exists() else f"log -rec [env]/*; {script}"
            sim_args += ["-do", script]
            gui_args += ["-do", script]
        elif self.args.wave:
            sim_args += ["-do", "log -rec [env]/*; run -all"]
            gui_args += ["-do", "log -rec [env]/*"]
        else:
            sim_args += ["-do", "run -all"]
        cocotb_include = ""
        cocotb_flags = ""
        simulator_toplevels = list(self.toplevels)
        if self.cocotb_top is not None:
            write_cocotb_environment(self)
            cocotb_include = "include cocotb.mk\n"
            library, separator, top = self.toplevels[0].partition(".")
            if not separator:
                top = library
            matches = []
            for file in files:
                if separator and file.library != library:
                    continue
                text = file.path.read_text(errors="replace")
                vhdl = self.is_type(file, "vhdlfile")
                ignored = (
                    r'"(?:""|[^"])*"|--[^\n]*|/\*[\s\S]*?\*/'
                    if vhdl
                    else (r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/')
                )
                text = re.sub(ignored, " ", text)
                pattern = rf"\bentity\s+{re.escape(top)}\s+is\b" if vhdl else rf"\bmodule\s+{re.escape(top)}\b"
                if re.search(pattern, text, re.IGNORECASE if vhdl else 0):
                    if not any(
                        name == file.library and language == vhdl and same_path(path, file.path)
                        for name, path, language in matches
                    ):
                        matches.append((file.library, file.path, vhdl))
            if not separator and project.default_library is not None:
                defaults = [match for match in matches if match[0] == project.default_library]
                if defaults:
                    matches = defaults
            if not matches:
                raise FlowError(f"Could not determine Cocotb HDL top language for {top}")
            if len(matches) > 1:
                locations = ", ".join(f"{name}: {path}" for name, path, _ in matches)
                raise FlowError(f"Ambiguous Cocotb HDL top {top}: {locations}")
            matched_library, _, dut_vhdl = matches[0]
            if not separator:
                if not matched_library:
                    raise FlowError(f"Could not determine library for Cocotb HDL top {top}")
                # Qualify only the simulator argument, not the Project Model or Cocotb environment.
                simulator_toplevels[0] = f"{matched_library}.{top}"
            if dut_vhdl:
                cocotb_flags = (
                    " -loadvhpi $(shell cocotb-config --lib-name-path vhpi riviera):vhpi_startup_routines_bootstrap"
                )
            else:
                cocotb_flags = " -pli $(shell cocotb-config --lib-name-path vpi riviera)"
            cocotb_flags += " +access +w_nets+p+*"
            if any(self.is_type(file, "vhdlfile") for file in files) and any(
                self.is_type(file, "verilogfile") or self.is_type(file, "systemverilogfile") for file in files
            ):
                other = "vpi" if dut_vhdl else "vhpi"
                with (self.builddir / "cocotb.mk").open("a") as fp:
                    fp.write(
                        f"export GPI_EXTRA := $(shell cocotb-config --lib-name-path {other} riviera):"
                        f"cocotb{other}_entry_point\n"
                    )
        makefile = cocotb_include + ".PHONY: compile elaborate simulate gui\ncompile:\n"
        makefile += "".join(f"\t{command}\n" for command in commands) or "\t@:\n"
        makefile += f"elaborate: compile\n\t{make_command([*elaborate_args, *simulator_toplevels])}\n"
        makefile += f"simulate: compile\n\t{make_command(sim_args)}{cocotb_flags} {make_command(simulator_toplevels)}\n"
        makefile += f"gui: compile\n\t{make_command(gui_args)}{cocotb_flags} {make_command(simulator_toplevels)}\n"
        (self.builddir / "Makefile").write_text(makefile)
        env = self.environment()
        for command in project.hooks.get("pre", ()):
            sh(shlex.split(command), cwd=self.builddir, output=True, env=env)
        step = "gui" if self.args.gui and self.args.step != "compile" else self.args.step
        sh(["make", step], cwd=self.builddir, output=True, env=env)
        if self.args.step == "simulate":
            for command in project.hooks.get("post", ()):
                sh(shlex.split(command), cwd=self.builddir, output=True, env=env)
