import logging
import shutil
from argparse import Namespace
from pathlib import Path
from typing import List

from simplhdl import Project
from simplhdl.api.v1.inspection import Inspector
from simplhdl.plugin import FlowError, FlowTools, ImplementationFlow
from simplhdl.project.files import (
    SystemVerilogFile,
    VerilogFile,
    VerilogIncludeFile,
    VhdlFile,
)
from simplhdl.utils import sh

logger = logging.getLogger(__name__)


VENDORS = ["cadence", "mentor", "synopsys", "spyglass", "dsim", "veloce", "dcfcf"]


class EncryptFlow(ImplementationFlow):
    @classmethod
    def parse_args(self, subparsers) -> None:
        parser = subparsers.add_parser("encrypt", help="Encrypt HDL source for different tool vendors")
        parser.add_argument(
            "--inplace",
            action="store_true",
            help="Place the encrypted file next to the source file",
        )
        parser.add_argument("--no-encrypt", action="store_true", help="Disable encryption")
        parser.add_argument(
            "--vendors",
            action="store",
            nargs="+",
            choices=VENDORS,
            help="Vendor list to support",
        )
        parser.add_argument(
            "--outputdir",
            type=Path,
            dest="outdir",
            action="store",
            help="Output directory",
        )
        parser.add_argument("--info", action="store_true", help="Print project")

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.tools.add(FlowTools.QUARTUS)
        if self.args.inplace and self.args.no_encrypt:
            raise FlowError("Both --inplace and --no-encrypt options are enabled.")

    def _attach_v1_project_view(self, project_view):
        self._inspection_project = project_view

    def run(self) -> None:
        self.configure()
        self.execute()

    def configure(self) -> None:
        self.is_tool_setup()

    def execute(self):
        if self.args.info:
            project = getattr(self, "_inspection_project", None)
            if project is None:
                raise FlowError("Project inspection requires the shared model")
            Inspector(project, protected_outputs=[self.builddir / "simplhdl.log"]).print_info(self.builddir)
            return

        outputdir = self.args.outdir or self.builddir
        outputdir.mkdir(parents=True, exist_ok=True)

        for file in self.project.defaultDesign.files():
            if isinstance(file, (SystemVerilogFile, VerilogIncludeFile)):
                language = "systemverilog"
            elif isinstance(file, VerilogFile):
                language = "verilog"
            elif isinstance(file, VhdlFile):
                language = "vhdl"
            else:
                continue

            if self.args.no_encrypt:
                destFile = outputdir.joinpath(file.path.name)
            elif self.args.inplace:
                destFile = file.path.with_suffix(f"{file.path.suffix}p")
            else:
                destFile = outputdir.joinpath(file.path.name).with_suffix(f"{file.path.suffix}p")

            if self.args.vendors:
                vendors = self.args.vendors
            else:
                vendors = VENDORS

            if self.args.no_encrypt or not file.encrypt:
                shutil.copyfile(file.path.resolve(), destFile.resolve())
            else:
                encrypt(file.path, destFile, language, vendors)

    def is_tool_setup(self) -> None:
        exit: bool = False
        if shutil.which("encrypt_1735") is None:
            logger.error("encrypt_1735: not found in PATH")
            exit = True
        if exit:
            raise FileNotFoundError("Quartus is not setup correctly")


def encrypt(src: Path, dst: Path, language: str, vendors: List[str]) -> Path:
    """
    Encrypt a HDL source file using the 'encrypt_1735' tool.

    Parameters:
        src (Path): The source file path of the HDL file to be encrypted.
        dst (Path): The destination file path or directory for the encrypted file.
                    If dst is a directory, the source file name is appended.
        language (str): The language type of the HDL file (e.g., "systemverilog", "verilog", "vhdl").
        vendors (List[str]): A list of vendor names used to set up the simulation options.

    Returns:
        Path: The absolute path to the encrypted file.

    Example:
        encrypted_path = encrypt(Path("/path/to/source.v"), Path("/path/to/output"), "verilog", ["cadence", "mentor"])
    """
    destFile = dst.joinpath(src.name) if dst.is_dir() else dst
    command = [
        "encrypt_1735",
        str(src.resolve()),
        "--language",
        language,
        "--quartus",
        f"--simulation={','.join(vendors)}",
        "-of",
        f"{destFile.resolve()}",
    ]
    sh(command, output=True)
