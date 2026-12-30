from __future__ import annotations

try:
    from importlib.resources import files as resources_files
except ImportError:
    from importlib_resources import files as resources_files

import logging
import os
import re
import shutil
from argparse import Namespace
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, Template

from simplhdl import FilesetOrder, Project
from simplhdl.api.v1.inspection import Inspector
from simplhdl.plugin import FlowTools, SimulationFlow
from simplhdl.plugin.flow import FlowError
from simplhdl.plugin.siemens_cocotb import SiemensCocotb
from simplhdl.plugin.siemens_simulation import preflight_outputs
from simplhdl.plugin.simulationflow_v1 import SimulationFlowV1
from simplhdl.project.files import ModelsimIniFile
from simplhdl.utils import escape, generate_from_template, same_path, sh

from ..resources.templates import questasim as questasimtemplates

logger = logging.getLogger(__name__)

qrunfile = "project.qrun"


def _include_arg(path):
    text = str(path)
    if any(char.isspace() or char in '\\"' for char in text):
        text = '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"+incdir+{text}"


class Flag(list):
    def add(self, item):
        if item not in self:
            self.append(item)


class _LegacyInspection(SimulationFlow):
    supported_file_types = (*SimulationFlow.supported_file_types, ModelsimIniFile)

    @classmethod
    def parse_args(self, subparsers) -> None:
        parser = subparsers.add_parser("questasim", help="QuestaSim HDL Simulation Flow")
        parser.add_argument(
            "--step",
            action="store",
            choices=["generate", "compile", "elaborate", "simulate"],
            default="",
            help="flow step to run",
        )
        parser.add_argument("--info", action="store_true", help="Print project")
        parser.add_argument(
            "-w",
            "--wavedump",
            nargs="?",
            const="wlf",
            choices=["wlf", "vcd", "evcd"],
            help="Dump waveforms using wlf, vcd or evcd format",
        )
        parser.add_argument("--debug", action="store_true", help="Enable full debug capabilities")
        parser.add_argument("--clean", action="store_true", help="Clean project")
        parser.add_argument(
            "--gui",
            nargs="?",
            const=os.getenv("SIMPLHDL_QUESTASIM_GUI", "vsim"),
            choices=["vsim", "visualizer"],
            help="Open project in QuestaSim GUI using vsim or visualizer",
        )
        parser.add_argument(
            "--qrun-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for QuestaSim qrun command",
        )
        parser.add_argument(
            "--vsim-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for QuestaSim vsim command",
        )
        parser.add_argument(
            "--vopt-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for QuestaSim vopt command",
        )
        parser.add_argument(
            "--vcom-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for QuestaSim vcom command",
        )
        parser.add_argument(
            "--vlog-args",
            default="",
            action="store",
            metavar="ARGS",
            help="Extra arguments for QuestaSim vlog command",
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
            help="Set the simulator timescale for QuestaSim",
        )

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.templates = questasimtemplates
        self.tools.add(FlowTools.QUESTASIM)

    def _attach_v1_project_view(self, project_view):
        self._inspection_project = project_view

    def get_globals(self) -> dict[str, Any]:
        globals = super().get_globals()
        globals["qrunfile"] = qrunfile
        globals["wavedump"] = self.args.wavedump
        globals["filesets"] = self.project.defaultDesign.filesets(order=FilesetOrder.COMPILE)
        globals["flow_files"] = self.get_files
        globals["vlog_args"] = self.vlog_args()
        globals["vcom_args"] = self.vcom_args()
        globals["vopt_args"] = self.vopt_args()
        globals["vsim_args"] = self.vsim_args()
        globals["qrun_args"] = self.qrun_args()
        return globals

    def vlog_args(self) -> str:
        args = Flag()
        args.add("-sv")
        args.add("-suppress vlog-2720")
        for name, value in self.project.defines.items():
            args.add(f"+define+{name}={escape(value)}")
        return " ".join(list(args) + [self.args.vlog_args])

    def vcom_args(self) -> str:
        args = Flag()
        args.add("-2008")
        return " ".join(list(args) + [self.args.vcom_args])

    def vopt_args(self) -> str:
        args = Flag()
        if self.args.timescale:
            args.add(f"-timescale {self.args.timescale}")
        for name, value in self.project.generics.items():
            args.add(f"-g{name}={escape(value)}")
        for name, value in self.project.parameters.items():
            args.add(f"-g{name}={escape(value)}")
        if self.args.gui or self.args.debug:
            args.add("+acc")
            args.add("-debugdb")
            args.add("-fsmdebug")
        elif self.args.do or self.args.wavedump or self.cocotb.enabled:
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
        if self.cocotb.enabled:
            args.add(self.cocotb.args())
        if self.args.gui:
            args.add("-onfinish final")
        else:
            args.add("-onfinish exit")
        return " ".join(list(args) + [self.args.vsim_args])

    def qrun_args(self) -> str:
        args = Flag()
        for top in self.cocotb.toplevels:
            if self.args.verbose > 0:
                args.add("-verbose")
            if self.version > 2023.0:
                args.add("-defaultHDLCompiler=vcom")
                args.add("-noautoorder")
            if self.is_uvm():
                args.add("-uvm")
            args.add(f"-top {top}")
        return list(args) + [self.args.qrun_args]

    def execute(self, step: str) -> None:
        """
        Execute the QuestaSim simulation flow.

        Parameters
        ----------
        step : str
            The step to execute. If not provided, the flow will execute
            the 'simulate' step.

        Returns
        -------
        None
        """
        if self.args.clean:
            sh(["qrun", "-clean"], cwd=self.builddir, output=True)
            return

        if self.args.info:
            project = getattr(self, "_inspection_project", None)
            if project is None:
                raise FlowError("Project inspection requires the shared model")
            Inspector(project, protected_outputs=[self.builddir / "simplhdl.log"]).print_info(self.builddir)
            return

        self.run_hooks("pre")

        if step == "generate":
            return

        command = self.get_command(step)
        env = self.get_environment(command)

        sh(command, cwd=self.builddir, output=True, env=env)
        if step in ["simulate", ""]:
            self.run_hooks("post")

    def get_command(self, step: str) -> list[str]:
        """
        Construct the command list to run qrun based on the given step and any command line arguments.

        Parameters
        ----------
        step : str
            The step to run. If None or not given, the default step is used.

        Returns
        -------
        command : List[str]
            The command list to execute qrun with.
        """
        command = ["qrun", "-f", qrunfile]

        if self.args.gui:
            if self.use_visualizer():
                command.append("-visualizer")
            command.append("-gui")
        elif self.args.step:
            if step == "elaborate":
                command.append("-optimize")
                return command
            command.append(f"-{step}")

        if self.args.do:
            if Path(self.args.do).exists():
                command += ["-do", str(Path(self.args.do).absolute())]
            else:
                command += ["-do", self.args.do]
        elif not self.use_visualizer() and not self.args.gui:
            command += ["-do", "vsim-run.do"]
        return command

    def get_environment(self, command: list[str]) -> dict[str, str]:
        """
        Construct the environment for running qrun based on the given command and any
        enabled cocotb features.

        Parameters
        ----------
        command : List[str]
            The command to run qrun with.

        Returns
        -------
        env : Dict[str, str]
            A dictionary of environment variables to run qrun with.
        """
        if self.cocotb.enabled:
            env = self.cocotb.env()
        else:
            env = os.environ.copy()

        # Add the command  as environment variables for use in the
        # QuestaSim GUI and Tcl scripts
        env["SIMPLHDL_QUESTASIM_VSIM_COMMAND"] = " ".join(command)
        return env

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
        if shutil.which("qrun") is None:
            raise Exception("QuestaSim is not setup correctly")
        self.version = self.get_qrun_version()

    def has_visualizer(self) -> bool:
        if shutil.which("visualizer") is None:
            return False
        else:
            return True

    def use_visualizer(self) -> bool:
        if self.args.gui == "visualizer":
            if self.has_visualizer():
                return True
            else:
                logger.warning("Visualizer is not setup correctly")
        return False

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
                shutil.copy(file.path.absolute(), self.builddir.absolute())

    def generate(self):
        self.check_libraries()
        templatedir = resources_files(self.templates)
        env = Environment(loader=FileSystemLoader(templatedir), trim_blocks=True)
        templates: list[Template] = [
            env.get_template(f"{qrunfile}.j2"),
            env.get_template("vsim-run.do.j2"),
            env.get_template("modelsim.tcl.j2"),
            env.get_template("visualizer.tcl.j2"),
        ]
        self._check_output_destinations(
            [self.builddir / Path(template.filename).name.removesuffix(".j2") for template in templates],
            "Simulation output",
        )
        for template in templates:
            generate_from_template(template, self.builddir, self.get_globals())
        self.copy_memory_files()
        self.copy_modelsim_ini()

    def get_qrun_version(self) -> float:
        output = sh(["qrun", "-version"], self.builddir)
        m = re.search(r"qrun\s+([\d.]+)", output)
        return float(m.group(1))


class QuestaSimFlow(SimulationFlowV1, _LegacyInspection):
    """QuestaSim simulation using the shared v1 model."""

    tools = frozenset({"questasim"})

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
        if shutil.which("qrun") is None:
            raise FlowError("QuestaSim is not setup correctly")
        self.version = self.get_qrun_version()
        files = self.compile_plan("verilogfile", "systemverilogfile", "vhdlfile", "cfile", "cppfile")
        self.cocotb = SiemensCocotb(self, files)
        if self.args.info and not self.args.clean:
            Inspector(project, protected_outputs=[self.builddir / "simplhdl.log"]).print_info(self.builddir)
            return
        ini = [file for file in self.files if self.is_type(file, "modelsiminifile")]
        outputs = [self.builddir / name for name in (qrunfile, "vsim-run.do", "modelsim.tcl", "visualizer.tcl")]
        if ini and not same_path(ini[-1].path, self.builddir / ini[-1].path.name):
            outputs.append(self.builddir / ini[-1].path.name)
        preflight_outputs(self, outputs)
        self.copy_memory_files()
        external_libraries = [library for library in project.libraries if library.external]
        libraries = list(
            dict.fromkeys(
                [library.name for library in project.libraries if not library.external]
                + [file.library or "work" for file in files]
            )
        )
        groups = []
        for file in files:
            library = file.library or "work"
            if not groups or groups[-1][0] != library:
                groups.append((library, []))
            groups[-1][1].append(file)
        globals_ = {
            "qrunfile": qrunfile,
            "wavedump": self.args.wavedump,
            "vlog_args": self.vlog_args(),
            "vcom_args": self.vcom_args(),
            "vopt_args": self.vopt_args(),
            "vsim_args": self.vsim_args(),
            "qrun_args": self.qrun_args(),
            "incdirs": self.include_dirs(),
            "include_arg": _include_arg,
            "libraries": libraries,
            "external_libraries": external_libraries,
            "groups": groups,
            "cocotbtop": self.cocotb_top,
        }
        env = Environment(loader=FileSystemLoader(resources_files(questasimtemplates)), trim_blocks=True)
        generate_from_template(env.get_template("project.v1.qrun.j2"), self.builddir / qrunfile, globals_)
        for name in ("vsim-run.do.j2", "modelsim.tcl.j2", "visualizer.tcl.j2"):
            generate_from_template(env.get_template(name), self.builddir, globals_)
        if ini:
            if len(ini) > 1:
                logger.warning("Multiple modelsim.ini files found in project. Only the first file will be used.")
            if not same_path(ini[-1].path, self.builddir / ini[-1].path.name):
                shutil.copy(ini[-1].path, self.builddir)
        if self.args.clean:
            sh(["qrun", "-clean"], cwd=self.builddir, output=True)
            return
        execution_env = self.environment()
        self.run_hooks("pre", execution_env)
        if self.args.step == "generate":
            return
        command = self.get_command(self.args.step)
        if self.cocotb.enabled:
            execution_env = self.cocotb.environment(execution_env)
        execution_env["SIMPLHDL_QUESTASIM_VSIM_COMMAND"] = " ".join(command)
        sh(command, cwd=self.builddir, output=True, env=execution_env)
        if self.args.step in ("", "simulate"):
            self.run_hooks("post", execution_env)

    def run_hooks(self, name, env):
        for command in self.project.hooks.get(name, ()):
            sh(command.split(), cwd=self.builddir, output=True, env=env)
