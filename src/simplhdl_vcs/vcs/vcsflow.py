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
from simplhdl.utils import escape, sh

from ..resources.templates import vcs as vcstemplates

logger = logging.getLogger(__name__)


class _LegacyInspection(SimulationFlow):
    @classmethod
    def parse_args(self, subparsers) -> None:
        parser = subparsers.add_parser("vcs", help="Vcs HDL Simulation Flow")
        parser.add_argument(
            "-s",
            "--step",
            action="store",
            choices=["compile", "elaborate", "simulate"],
            default="simulate",
            help="flow step to run",
        )
        parser.add_argument(
            "-w",
            "--wavedump",
            nargs="?",
            const="vpd",
            choices=["vpd", "evcd", "fsdb"],
            help="Dump waveforms using vpd, evcd or fsdb format",
        )
        parser.add_argument("--gui", action="store_true", help="Open project in DVE or Verdi GUI")
        parser.add_argument(
            "--simv-args",
            default="",
            action="store",
            help="Extra args for Vcs simv command",
        )
        parser.add_argument(
            "--vcs-args",
            default="",
            action="store",
            help="Extra args for Vcs vcs command",
        )
        parser.add_argument(
            "--vhdlan-args",
            default="",
            action="store",
            help="Extra args for Vcs vhdlan command",
        )
        parser.add_argument(
            "--vlogan-args",
            default="",
            action="store",
            help="Extra args for Vcs vlogan command",
        )
        parser.add_argument(
            "--seed",
            default="1",
            action="store",
            help="Seed to initialize random generator",
        )
        parser.add_argument(
            "--random-seed",
            action="store_true",
            help="Generate a random seed to initialize random generator",
        )
        parser.add_argument(
            "--timescale",
            default="1ns/1ps",
            action="store",
            help="Set the simulator timescale for Verilog",
        )

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.templates = vcstemplates
        self.tools.add(FlowTools.VCS)

    def get_globals(self) -> dict[str, Any]:
        globals = super().get_globals()
        globals["wavedump"] = self.args.wavedump
        globals["vlogan_args"] = self.vlogan_args()
        globals["vhdlan_args"] = self.vhdlan_args()
        globals["vcs_args"] = self.vcs_args()
        globals["simv_args"] = self.simv_args()
        globals["parameters"] = {**self.project.generics, **self.project.parameters}
        globals["format"] = self.format
        return globals

    def format(self, value: str) -> str:
        """
        Format the parameter value in relation to it's type.
        """
        isformat_a = re.compile(r"^\d+#[0-9a-gA-G]+#")
        isformat_b = re.compile(r"^\d*'(h|d|b)[0-9a-fA-F]+")
        isformat_c = re.compile(r"^\d+\.\d+")

        if value.isnumeric() or isformat_a.match(value) or isformat_b.match(value) or isformat_c.match(value):
            return value
        else:
            return f'"{value}"'

    def get_project_templates(self, environment) -> list[Template]:
        return [
            environment.get_template("Makefile.j2"),
            environment.get_template("synopsys_sim.setup.j2"),
            environment.get_template("project.mk.j2"),
            environment.get_template("vcs.parameters.j2"),
            environment.get_template("simv-run.do.j2"),
        ]

    def get_cocotb_templates(self, environment):
        if self.cocotb.enabled:
            return [
                environment.get_template("cocotb.mk.j2"),
                environment.get_template("pli.tab.j2"),
            ]
        else:
            return list()

    def fileset_verilog_args(self, fileset: Fileset) -> str:
        library = fileset.library
        return f"+v2k -work {library.name}"

    def fileset_systemverilog_args(self, fileset: Fileset) -> str:
        library = fileset.library
        return f"-sverilog -work {library.name}"

    def fileset_vhdl_args(self, fileset: Fileset) -> str:
        library = fileset.library
        return f"-vhdl08 -work {library.name}"

    def vlogan_args(self) -> str:
        args = set()
        for name, value in self.project.defines.items():
            args.add(f"+define+{name}={escape(value)}")
        if self.args.verbose == 0:
            args.add("-q")
        elif self.args.verbose > 1:
            args.add("-V")
        if self.is_uvm():
            args.add("-ntb_opts uvm")
        if self.is_verdi():
            args.add("-kdb")
        return " ".join(list(args) + [self.args.vlogan_args]).strip()

    def vhdlan_args(self) -> str:
        args = set()
        if self.args.verbose == 0:
            args.add("-q")
        elif self.args.verbose > 1:
            args.add("-verbose")
        if self.args.gui and self.is_verdi():
            args.add("-kdb")
        return " ".join(list(args) + [self.args.vhdlan_args]).strip()

    def vcs_args(self) -> str:
        args = set()
        if self.args.verbose == 0:
            args.add("-q")
        if self.args.timescale:
            args.add(f"-timescale={self.args.timescale}")
        if self.is_uvm():
            args.add("-ntb_opts uvm")
        if self.args.gui or self.args.wavedump:
            args.add("-debug_access+all")
            if self.is_verdi():
                args.add("-kdb")
        parameters = {**self.project.generics, **self.project.parameters}
        if parameters:
            args.add("-gfile vcs.parameters -lca")

        return " ".join(list(args) + [self.args.vcs_args])

    def simv_args(self) -> str:
        args = set()
        if self.args.seed != "1":
            args.add(f"+ntb_random_seed={self.args.seed}")
        for name, value in self.project.plusargs.items():
            args.add(f"+{name}={escape(value)}")
        if self.args.wavedump == "vpd":
            args.add("-ucli -do simv-run.do")
        if self.args.wavedump == "evcd" or self.args.wavedump == "fsdb":
            raise NotImplementedError(f"Wavedump for {self.args.wavedump} format is not yet implemented")
        return " ".join(list(args) + [self.args.simv_args])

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
        if shutil.which("vlogan") is None or shutil.which("vhdlan") is None or shutil.which("vcs") is None:
            raise Exception("Vcs is not setup correctly")

    def is_verdi(self) -> bool:
        return os.environ.get("SNPS_SIM_DEFAULT_GUI") == "verdi" or os.environ.get("VERDI_HOME")


class VcsFlow(SimulationFlowV1):
    """VCS simulation on the shared project model."""

    tools = frozenset({"vcs"})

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
        for tool in ("vlogan", "vhdlan", "vcs"):
            if shutil.which(tool) is None:
                raise FlowError("Vcs is not setup correctly")
        outputs = ["Makefile", "synopsys_sim.setup", *(f"input-{index}.f" for index in range(len(files)))]
        if project.generics or project.parameters:
            outputs.append("vcs.parameters")
        if self.args.wavedump == "vpd":
            outputs.append("simv-run.do")
        if self.cocotb_top is not None:
            outputs += ["cocotb.mk", "pli.tab"]
        self.check_output_destinations([self.builddir / name for name in outputs])
        self.copy_memory_files()
        libraries = {library.name: (library.path, library.external) for library in project.libraries}
        libraries.setdefault("work", ("work", False))
        for file in files:
            libraries.setdefault(file.library or "work", (file.library or "work", False))
        setup = "WORK > work\n" + "".join(f"{name}: {path}\n" for name, (path, _) in libraries.items())
        (self.builddir / "synopsys_sim.setup").write_text(setup)
        for path, external in libraries.values():
            if not external:
                (self.builddir / path).mkdir(parents=True, exist_ok=True)
        defines = [f"+define+{name}={value}" for name, value in project.defines.items()]
        commands = []
        uvm_enabled = any(name.startswith("UVM_") for name in project.plusargs)
        uvm_initialized = False
        for index, file in enumerate(files):
            is_vhdl = self.is_type(file, "vhdlfile")
            language = "-vhdl08" if is_vhdl else ("-sverilog" if self.is_type(file, "systemverilogfile") else "+v2k")
            filename = f"input-{index}.f"
            contents = [language, f"-work {file.library or 'work'}"]
            if not is_vhdl:
                contents += [f"+incdir+{path}" for path in self.include_dirs()]
            contents.append(str(file.path))
            (self.builddir / filename).write_text("\n".join(contents) + "\n")
            tool = "vhdlan" if is_vhdl else "vlogan"
            extra = self.args.vhdlan_args if is_vhdl else self.args.vlogan_args
            flags = [] if is_vhdl else list(defines)
            flags += shlex.split(extra)
            if self.args.verbose == 0:
                flags.append("-q")
            elif self.args.verbose > 1:
                flags.append("-verbose" if is_vhdl else "-V")
            if uvm_enabled and not is_vhdl:
                flags += ["-ntb_opts", "uvm"]
            if self.is_verdi() and (not is_vhdl or self.args.gui):
                flags.append("-kdb")
            warnings = ["+warn=noLNX_OS_VERUN"] if not is_vhdl else []
            if uvm_enabled and not is_vhdl and not uvm_initialized:
                # VCS analyzes its bundled UVM package when vlogan is invoked without source files.
                commands.append(make_command([tool, "-full64", *warnings, *flags]))
                uvm_initialized = True
            commands.append(make_command([tool, "-full64", *warnings, *flags, "-f", filename]))
        parameters = {**project.generics, **project.parameters}
        if parameters:
            formatter = _LegacyInspection.format
            (self.builddir / "vcs.parameters").write_text(
                "".join(
                    f"assign {str(value) if type(value) in (int, float) else formatter(self, str(value))} "
                    f"{name.replace('.', '/')}\n"
                    for name, value in parameters.items()
                )
            )
        vcs_args = ["vcs", "-full64", "-licqueue", "+warn=noLINX_KRNL", f"-timescale={self.args.timescale}"]
        if parameters:
            vcs_args += ["-gfile", "vcs.parameters", "-lca"]
        if self.args.gui or self.args.wavedump:
            vcs_args.append("-debug_access+all")
            if self.is_verdi():
                vcs_args.append("-kdb")
        if self.args.verbose == 0:
            vcs_args.append("-q")
        if uvm_enabled:
            vcs_args += ["-ntb_opts", "uvm"]
        vcs_args += shlex.split(self.args.vcs_args)
        simv_args = ["./simv", "-licqueue"]
        if str(self.seed) != "1":
            simv_args.append(f"+ntb_random_seed={self.seed}")
        simv_args += [f"+{name}={value}" for name, value in project.plusargs.items()]
        if self.args.wavedump:
            if self.args.wavedump != "vpd":
                raise NotImplementedError(f"Wavedump for {self.args.wavedump} format is not yet implemented")
            (self.builddir / "simv-run.do").write_text(
                "set fid [dump -file waves.vpd -type VPD]\ndump -add . -aggregates -fid $fid\nrun\nquit\n"
            )
            simv_args += ["-ucli", "-do", "simv-run.do"]
        simv_args += shlex.split(self.args.simv_args)
        cocotb_include = ""
        cocotb_flags = ""
        if self.cocotb_top is not None:
            write_cocotb_environment(self)
            (self.builddir / "pli.tab").write_text("acc+=rw,wn:*\n")
            cocotb_include = "include cocotb.mk\n"
            cocotb_flags = " +warn=noVPI-CT-NS +vpi -P pli.tab -load $(shell cocotb-config --lib-name-path vpi vcs) -debug_access+r+w+nomemcbk -debug_region+cell+encrypt -debug_acc+pp+f+dmptf"
        makefile = cocotb_include + ".PHONY: compile elaborate simulate gui\ncompile:\n"
        makefile += "".join(f"\t{command}\n" for command in commands) or "\t@:\n"
        makefile += f"elaborate: compile\n\t{make_command(vcs_args)}{cocotb_flags} {make_command(self.toplevels)}\n"
        makefile += f"simulate: elaborate\n\t{make_command(simv_args)}\n"
        makefile += f"gui: elaborate\n\t{make_command([*simv_args, '-gui'])}\n"
        (self.builddir / "Makefile").write_text(makefile)
        env = self.environment()
        for command in project.hooks.get("pre", ()):
            sh(shlex.split(command), cwd=self.builddir, output=True, env=env)
        step = "gui" if self.args.gui and self.args.step != "compile" else self.args.step
        sh(["make", step], cwd=self.builddir, output=True, env=env)
        if self.args.step == "simulate":
            for command in project.hooks.get("post", ()):
                sh(shlex.split(command), cwd=self.builddir, output=True, env=env)

    def is_verdi(self):
        return bool(os.environ.get("SNPS_SIM_DEFAULT_GUI") == "verdi" or os.environ.get("VERDI_HOME"))
