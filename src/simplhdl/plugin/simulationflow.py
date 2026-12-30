from __future__ import annotations

import logging
import os
import shutil
from argparse import Namespace
from pathlib import Path
from typing import Any, Generator

from jinja2 import Environment, FileSystemLoader

from .._compat import resources_files
from ..cocotb import (
    Cocotb,
    get_gpi_extra,
    get_gpi_users,
    get_lib_entry,
    get_lib_name_path,
    get_libpython,
    get_pygpi_entry_point,
    get_pythonbin,
)
from ..project.files import (
    CFile,
    CppFile,
    CocotbPythonFile,
    File,
    HdlSearchPath,
    MemoryFile,
    SystemVerilogFile,
    UsedIn,
    VerilogFile,
    VerilogIncludeFile,
    VhdlFile,
)
from ..project.fileset import FileOrder, Fileset, FilesetOrder
from ..project.project import Project
from ..utils import (
    append_suffix,
    generate_from_template,
    md5check,
    md5sum,
    md5write,
    same_path,
)
from .flow import FlowBase, FlowCategory, FlowError

__all__ = ["SimulationFlow"]

logger = logging.getLogger(__name__)


class SimulationFlow(FlowBase):
    usedin = UsedIn.SIMULATION
    supported_file_types = (
        VerilogFile,
        SystemVerilogFile,
        VhdlFile,
        VerilogIncludeFile,
        HdlSearchPath,
        CFile,
        CppFile,
        CocotbPythonFile,
        MemoryFile,
    )

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.category = FlowCategory.SIMULATION
        self.hdl_language = None
        self.templates = None
        self.hashfile = self.builddir.joinpath("filesets.hash")

    def run(self) -> None:
        self.cocotb = Cocotb(self.project, self.args.seed)
        self.validate()
        self.configure()
        self.generate()
        self.execute(self.args.step)

    def validate(self):
        if not self.project.defaultDesign.toplevels:
            raise FlowError("Simulation top level is not defined")
        for file in self.project.defaultDesign.files():
            if not file.path.exists():
                raise FileNotFoundError(f"{file.path}: doesn't exits")

    def configure(self):
        os.makedirs(self.builddir, exist_ok=True)
        self.is_tool_setup()
        os.environ["RANDOM_SEED"] = str(self.args.seed)
        os.environ["COCOTB_RANDOM_SEED"] = str(self.args.seed)

    def get_globals(self) -> dict[str, Any]:
        libraries = [lib for lib in self.project.defaultDesign.libraries if not lib.external]
        external_libraries = [lib for lib in self.project.defaultDesign.libraries if lib.external]
        incdirs = [f for f in self.get_files() if isinstance(f, (HdlSearchPath, VerilogIncludeFile))]
        incdirpaths = {f.includeDir for f in incdirs}
        globals = dict()
        globals["libraries"] = libraries
        globals["external_libraries"] = external_libraries
        globals["defaultlib"] = "work"
        globals["toplevels"] = " ".join(self.cocotb.toplevels)
        globals["pythonpath"] = self.cocotb.pythonpath
        globals["get_gpi_users"] = get_gpi_users
        globals["get_gpi_extra"] = get_gpi_extra
        globals["get_lib_entry"] = get_lib_entry
        globals["get_lib_name_path"] = get_lib_name_path
        globals["get_libpython"] = get_libpython
        globals["get_pythonbin"] = get_pythonbin
        globals["get_pygpi_entry_point"] = get_pygpi_entry_point
        globals["cocotbtop"] = self.cocotb.top
        globals["cocotbhdltype"] = self.cocotb.duttype
        globals["cocotbdut"] = self.cocotb.dut
        globals["has_verilog"] = self.cocotb.has_verilog
        globals["has_vhdl"] = self.cocotb.has_vhdl
        globals["incdirs"] = incdirpaths
        globals["VerilogFile"] = VerilogFile
        globals["SystemVerilogFile"] = SystemVerilogFile
        globals["VhdlFile"] = VhdlFile
        globals["CppFile"] = CppFile
        globals["CFile"] = CFile
        globals["uvm"] = self.is_uvm()
        globals["isinstance"] = isinstance
        globals["UsedIn"] = UsedIn
        globals["FileOrder"] = FileOrder
        globals["FilesetOrder"] = FilesetOrder
        return globals

    def check_libraries(self):
        for library in self.project.defaultDesign.libraries:
            if library.external:
                if not library.path.exists():
                    raise FlowError(f"External library {library.name} doesn't exist at {library.path}")

    def generate(self):
        self.check_libraries()
        templatedir = resources_files(self.templates)
        env = Environment(loader=FileSystemLoader(templatedir), trim_blocks=True)
        templates = self.get_project_templates(env) + self.get_cocotb_templates(env)
        outputs = [self.builddir / Path(template.filename).name.removesuffix(".j2") for template in templates]
        outputs.extend([self.builddir / "dependencies.mk", self.hashfile])
        for fileset in self.project.defaultDesign.filesets(order=FilesetOrder.COMPILE):
            for language in ("verilog", "systemverilog", "vhdl"):
                files = self._fileset_language_files(language, fileset)
                if any(not isinstance(file, VerilogIncludeFile) for file in files):
                    base = self.builddir / f"{md5sum(fileset.name)}-{language}"
                    outputs.extend([base.with_suffix(".files"), base.with_suffix(".fileset")])
        self._check_output_destinations(outputs, "Simulation output")
        for template in templates:
            generate_from_template(template, self.builddir, self.get_globals())
        self.generate_make_rules(env)
        self.copy_memory_files()
        self.is_filesets_changed()

    def generate_make_rules(self, environment):
        fileset_makefiles: list[str] = list()
        for fileset in self.project.defaultDesign.filesets(order=FilesetOrder.COMPILE):
            for language in ["verilog", "systemverilog", "vhdl"]:
                fileset_makefiles += self.generate_fileset_makefiles(environment, language, fileset)
        rules = self.generate_fileset_dependencies(fileset_makefiles)
        template = environment.get_template("dependencies.mk.j2")
        generate_from_template(template, self.builddir, rules=rules)

    def generate_fileset_dependencies(self, filelist: list[Path]):
        """Generate a dependency makefile for filesets. There a two type of
           make rules.
           1. the vhdl fileset depends in the verilog fileset, i.e. the verilog
              filesets needs to be compiled first.
           2. A fileset depends on its children filesets.

        Args:
            filelist (List[str]): List of generated makefile filesets.
        """
        rules: dict[str, list[str]] = dict()
        for fileset in self.project.defaultDesign.filesets(order=FilesetOrder.HIERARCHY):
            name = md5sum(fileset.name)
            dependencies = []
            for language_fileset in [f for f in filelist if f.stem.startswith(name)]:
                for child in fileset.filesets:
                    child_name = md5sum(child.name)
                    dependencies += [append_suffix(f, ".com").name for f in filelist if f.stem.startswith(child_name)]
                    if dependencies:
                        rules[append_suffix(language_fileset, ".com").name] = dependencies
        return rules

    def _fileset_language_files(self, language: str, fileset: Fileset) -> list[File]:
        filetypes = {
            "verilog": (VerilogFile, VerilogIncludeFile),
            "systemverilog": (SystemVerilogFile, VerilogIncludeFile),
            "vhdl": (VhdlFile,),
        }[language]
        return [file for file in self.get_files(fileset) if isinstance(file, filetypes)]

    def generate_fileset_makefiles(self, environment: Environment, language: str, fileset: Fileset) -> list[Path]:
        args = {
            "verilog": self.fileset_verilog_args(fileset),
            "systemverilog": self.fileset_systemverilog_args(fileset),
            "vhdl": self.fileset_vhdl_args(fileset),
        }[language]
        files = self._fileset_language_files(language, fileset)
        name = md5sum(fileset.name)
        base = self.builddir.joinpath(f"{name}-{language}")
        generated: list[str] = list()
        template = environment.get_template("files.j2")
        if not [f for f in files if not isinstance(f, VerilogIncludeFile)]:
            return generated
        generate_from_template(
            template,
            base.with_suffix(".files"),
            target=base.with_suffix(".fileset").name,
            files=[f.path.absolute() for f in files],
            hashfile=self.hashfile.name,
        )
        template = environment.get_template("fileset.j2")
        output = base.with_suffix(".fileset")
        if language == "vhdl":
            includes = []
        else:
            includes = self.get_globals()["incdirs"]
        files = [f.path.absolute() for f in files if not isinstance(f, VerilogIncludeFile)]
        generate_from_template(template, output, args=args, includes=includes, files=files)
        generated.append(output)
        return generated

    def copy_memory_files(self):
        copies = [
            (file.path, self.builddir / file.path.name) for file in self.get_files() if isinstance(file, MemoryFile)
        ]
        sources = self._protected_input_paths()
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

    def is_uvm(self):
        for plusarg in self.project.plusargs.keys():
            if plusarg.startswith("UVM_"):
                return True
        return False

    def has_verilog(self) -> bool:
        if list(self.project.defaultDesign.files(VerilogFile)):
            return True
        if list(self.project.defaultDesign.files(SystemVerilogFile)):
            return True
        return False

    def has_vhdl(self) -> bool:
        if list(self.project.defaultDesign.files(VhdlFile)):
            return True
        return False

    def is_filesets_changed(self) -> bool:
        """
        Check if there are any changes in filesets since last run.
        """
        filesets = []
        for fileset in self.project.defaultDesign.filesets():
            filesets += [Path(f.name) for f in FileSetWalker().walk(fileset) if Path(f.name).is_file()]
        if self.hashfile.is_file() and md5check(*filesets, filename=self.hashfile):
            return True
        else:
            md5write(*filesets, filename=self.hashfile)
            return False


class FileSetWalker:
    def __init__(self):
        self.__visited: list = list()

    def walk(self, fileset: Fileset, reverse=False) -> Generator[Fileset, None, None]:
        if fileset.name not in self.__visited:
            self.__visited.append(fileset.name)
            if reverse is False:
                yield fileset
            for child in fileset.filesets:
                yield from self.walk(child, reverse)
            if reverse:
                yield fileset
