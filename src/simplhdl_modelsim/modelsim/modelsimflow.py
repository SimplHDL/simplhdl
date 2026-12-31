from __future__ import annotations

import logging
import os
import shlex
import shutil
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from jinja2 import Environment, FileSystemLoader, Template

from simplhdl import Fileset, Project
from simplhdl._compat import resources_files
from simplhdl.plugin import FlowTools, SimulationFlow
from simplhdl.plugin.flow import FlowError
from simplhdl.plugin.siemens_cocotb import SiemensCocotb
from simplhdl.plugin.siemens_simulation import preflight_outputs
from simplhdl.plugin.simulationflow_v1 import SimulationFlowV1
from simplhdl.project.files import ModelsimIniFile
from simplhdl.utils import escape, generate_from_template, same_path, sh

from ..resources.templates import modelsim as modelsimtemplates

logger = logging.getLogger(__name__)


def _make_path(path):
    return (
        str(path).replace("\\", "\\\\").replace("$", "$$").replace("#", "\\#").replace(" ", "\\ ").replace(":", "\\:")
    )


def _make_shell(value):
    return shlex.quote(str(value)).replace("$", "$$")


class Flag(list):
    def add(self, item):
        if item not in self:
            self.append(item)


class _LegacyInspection(SimulationFlow):
    supported_file_types = (*SimulationFlow.supported_file_types, ModelsimIniFile)

    @classmethod
    def parse_args(self, subparsers) -> None:
        parser = subparsers.add_parser("modelsim", help="ModelSim HDL Simulation Flow")
        parser.add_argument(
            "--step",
            action="store",
            choices=["generate", "compile", "elaborate", "simulate"],
            default="simulate",
            help="flow step to run",
        )
        parser.add_argument(
            "-w",
            "--wavedump",
            nargs="?",
            const="wlf",
            choices=["wlf", "vcd", "evcd"],
            help="Dump waveforms using wlf, vcd or evcd format",
        )
        parser.add_argument("--debug", action="store_true", help="Enable full debug capabilities")
        parser.add_argument("--gui", action="store_true", help="Open project in ModelSim GUI")
        parser.add_argument(
            "--vsim-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for ModelSim vsim command",
        )
        parser.add_argument(
            "--vopt-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for ModelSim vopt command",
        )
        parser.add_argument(
            "--vmap-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for ModelSim vmap command",
        )
        parser.add_argument(
            "--vcom-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for ModelSim vcom command",
        )
        parser.add_argument(
            "--vlog-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for ModelSim vlog command",
        )
        parser.add_argument(
            "--seed",
            type=int,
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
            help="Set the simulator timescale for ModelSim",
        )

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.templates = modelsimtemplates
        self.tools.add(FlowTools.MODELSIM)

    def get_globals(self) -> dict[str, Any]:
        globals = super().get_globals()
        globals["vlog_args"] = self.vlog_args()
        globals["vcom_args"] = self.vcom_args()
        globals["vopt_args"] = self.vopt_args()
        globals["vsim_args"] = self.vsim_args()
        globals["wavedump"] = self.args.wavedump
        return globals

    def get_project_templates(self, environment) -> list[Template]:
        return [
            environment.get_template("Makefile.j2"),
            environment.get_template("project.mk.j2"),
            environment.get_template("modelsim.tcl.j2"),
            environment.get_template("run.do.j2"),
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
        return f"-sv -work {library.name}"

    def fileset_vhdl_args(self, fileset: Fileset) -> str:
        library = fileset.library
        return f"-2008 -work {library.name}"

    def vlog_args(self) -> str:
        args = Flag()
        if self.args.verbose == 0:
            args.add("-quiet")
        for library in self.project.defaultDesign.libraries:
            args.add(f"-L {library.name}")
        for name, value in self.project.defines.items():
            args.add(f"+define+{name}={escape(value)}")
        return " ".join(list(args) + [self.args.vlog_args])

    def vcom_args(self) -> str:
        args = Flag()
        if self.args.verbose == 0:
            args.add("-quiet")
        return " ".join(list(args) + [self.args.vcom_args])

    def vmap_args(self) -> str:
        args = Flag()
        return " ".join(list(args) + [self.args.vmap_args])

    def vopt_args(self) -> str:
        args = Flag()
        if self.args.verbose == 0:
            args.add("-quiet")
        for library in self.project.defaultDesign.libraries:
            args.add(f"-L {library.name}")
        if self.args.timescale:
            args.add(f"-timescale {self.args.timescale}")
        for name, value in self.project.generics.items():
            args.add(f"-g{name}={escape(value)}")
        for name, value in self.project.parameters.items():
            args.add(f"-g{name}={escape(value)}")
        if self.args.debug:
            args.add("+acc")
            args.add("-debugdb")
            args.add("-fsmdebug")
        elif self.args.gui or self.args.do or self.args.wavedump or self.cocotb.enabled:
            args.add("+acc=npr")
        return " ".join(list(args) + [self.args.vopt_args])

    def vsim_args(self) -> str:
        args = Flag()
        args.add(f"-sv_seed {self.args.seed}")
        timescale = self.timescale()
        if timescale:
            args.add(timescale)
        if self.args.verbose == 0:
            args.add("-quiet")
        for name, value in self.project.plusargs.items():
            args.add(f"+{name}={escape(value)}")
        if self.args.gui:
            args.add("-onfinish final")
        else:
            args.add("-onfinish exit")
        if self.args.debug:
            args.add("-debugDB")

        return " ".join(list(args) + [self.args.vsim_args])

    def get_library(self, fileset: Fileset) -> str:
        try:
            library = fileset.library.name
        except AttributeError:
            # TODO: This is a workaround The default fileset is FileSet
            #       which is bugged. Because it is empty we don't need it
            #       anyway and can just ignore it.
            library = ""
        return library

    def generate(self):
        super().generate()
        self.copy_modelsim_ini()

    def copy_modelsim_ini(self):
        files = list(self.project.defaultDesign.files(ModelsimIniFile))
        if len(files) > 1:
            logger.warning("Multiple modelsim.ini files found in project. Only the first file will be used.")
        for i, file in enumerate(reversed(files)):
            if i > 0:
                logger.warning(f"ignore {file.path}")
            else:
                logger.debug(f"Copy {file.path} to {self.builddir}")
                logger.info(f"Use {file.path}")
                shutil.copy(file.path.resolve(), self.builddir.resolve())

    def execute(self, step: str) -> None:
        self.run_hooks("pre")

        if step == "generate":
            return

        if step == "compile":
            sh(["make", "compile"], cwd=self.builddir, output=True)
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

    def timescale(self) -> str | None:
        """
        Sets the timescale for VHDL based on the Verilog timescale
        resolution.
        """
        if self.args.timescale.endswith("ps"):
            return "-t ps"
        elif self.args.timescale.endswith("fs"):
            return "-t fs"

    def is_tool_setup(self) -> None:
        if (
            shutil.which("vlog") is None
            or shutil.which("vsim") is None
            or shutil.which("vcom") is None
            or shutil.which("vlib") is None
            or shutil.which("vmap") is None
        ):
            raise Exception("ModelSim is not setup correctly")
        # NOTE: If modelsim's bin directory is appended to the PATH variable,
        #       the vdir command is found in /bin/vdir which is not the
        #       ModelSim vdir command
        vdir = Path(shutil.which("vdir"))
        vsim = Path(shutil.which("vsim"))
        if vdir.parent != vsim.parent:
            logger.warning(
                "ModelSim is not setup correctly. "
                f"The 'vdir' command is pointing to {vdir}, which "
                "is not part of the ModelSim installation. Try to "
                "prepend Modelsim to the PATH environment variable."
            )
            os.environ["PATH"] = f"{vsim.parent}:{os.environ['PATH']}"


class ModelSimFlow(SimulationFlowV1, _LegacyInspection):
    """ModelSim simulation using the shared v1 model."""

    tools = frozenset({"modelsim"})

    def __new__(cls, *args):
        if args:
            return _LegacyInspection(*args)
        return super().__new__(cls)

    def __init__(self):
        pass

    @classmethod
    def add_arguments(cls, parser):
        class Subparsers:
            def add_parser(self, *args, **kwargs):
                return parser

        _LegacyInspection.parse_args(Subparsers())

    def run(self, context, config, project, info):
        self.prepare(context, project, info)
        self.args.seed = self.seed
        if any(shutil.which(tool) is None for tool in ("vlog", "vsim", "vcom", "vlib", "vmap")):
            raise FlowError("ModelSim is not setup correctly")
        files = self.compile_plan("verilogfile", "systemverilogfile", "vhdlfile")
        self.cocotb = SiemensCocotb(self, files)
        self.libraries = list(project.libraries)
        known_libraries = {library.name for library in self.libraries}
        for file in files:
            name = file.library or "work"
            if name not in known_libraries:
                self.libraries.append(SimpleNamespace(name=name, path=name, external=False))
                known_libraries.add(name)
        ini = [file for file in self.files if self.is_type(file, "modelsiminifile")]
        outputs = [self.builddir / name for name in ("Makefile", "modelsim.tcl", "run.do")]
        if ini and not same_path(ini[-1].path, self.builddir / ini[-1].path.name):
            outputs.append(self.builddir / ini[-1].path.name)
        if self.args.step != "generate" and files:
            outputs.extend(self.builddir / f".simplhdl-lib-{index}" for index in range(len(self.libraries)))
            outputs.extend(self.builddir / f".simplhdl-compile-{index}" for index in range(len(files)))
        if self.args.step not in ("generate", "compile"):
            outputs.append(self.builddir / "simvopt")
        preflight_outputs(self, outputs)
        self.copy_memory_files()
        globals_ = {
            "libraries": self.libraries,
            "files": files,
            "incdirs": self.include_dirs(),
            "include_files": [file.path for file in self.files if self.is_type(file, "verilogincludefile")],
            "is_vhdl": lambda file: self.is_type(file, "vhdlfile"),
            "is_systemverilog": lambda file: self.is_type(file, "systemverilogfile"),
            "make_path": _make_path,
            "shell": _make_shell,
            "toplevels": " ".join(_make_shell(top) for top in self.cocotb.toplevels),
            "wavedump": self.args.wavedump,
            "cocotbtop": self.cocotb_top,
            "vlog_args": self.vlog_args(),
            "vcom_args": self.vcom_args(),
            "vmap_args": self.vmap_args(),
            "vopt_args": self.vopt_args(),
            "vsim_args": self.vsim_args(),
        }
        env = Environment(loader=FileSystemLoader(resources_files(modelsimtemplates)))
        generate_from_template(env.get_template("Makefile.v1.j2"), self.builddir / "Makefile", globals_)
        for name in ("modelsim.tcl.j2", "run.do.j2"):
            generate_from_template(env.get_template(name), self.builddir, globals_)
        if ini:
            if len(ini) > 1:
                logger.warning("Multiple modelsim.ini files found in project. Only the first file will be used.")
            if not same_path(ini[-1].path, self.builddir / ini[-1].path.name):
                shutil.copy(ini[-1].path, self.builddir)
        execution_env = self.environment()
        if self.cocotb.enabled:
            execution_env = self.cocotb.environment(execution_env)
            execution_env["COCOTB_FLAGS"] = f"-no_autoacc {self.cocotb.args()}"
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

    def vlog_args(self):
        args = Flag()
        if self.args.verbose == 0:
            args.add("-quiet")
        for library in self.libraries:
            args.add(f"-L {library.name}")
        for name, value in self.project.defines.items():
            args.add(f"+define+{name}={escape(value)}")
        return " ".join(list(args) + [self.args.vlog_args])

    def vopt_args(self):
        args = Flag()
        if self.args.verbose == 0:
            args.add("-quiet")
        for library in self.libraries:
            args.add(f"-L {library.name}")
        if self.args.timescale:
            args.add(f"-timescale {self.args.timescale}")
        for name, value in (*self.project.generics.items(), *self.project.parameters.items()):
            args.add(f"-g{name}={escape(value)}")
        if self.args.debug:
            args.extend(("+acc", "-debugdb", "-fsmdebug"))
        elif self.args.gui or self.args.do or self.args.wavedump or self.cocotb.enabled:
            args.add("+acc=npr")
        return " ".join(list(args) + [self.args.vopt_args])
