from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import List

from simplhdl.api.v1 import Flow, FlowInfo
from simplhdl.api.v1.inspection import Inspector
from simplhdl.plugin import FlowError
from simplhdl.utils import sh

logger = logging.getLogger(__name__)

VENDORS = ["cadence", "mentor", "synopsys", "spyglass", "dsim", "veloce", "dcfcf"]


def _hdl_sources(context, project):
    """Select the HDL references the Flow can process and their tool languages."""
    types = context.file_types
    for file in project.files():
        kind = file.file_type
        if kind is None:
            continue
        if types.is_kind_of(kind, "systemverilogfile") or types.is_kind_of(kind, "verilogincludefile"):
            language = "systemverilog"
        elif types.is_kind_of(kind, "verilogfile"):
            language = "verilog"
        elif types.is_kind_of(kind, "vhdlfile"):
            language = "vhdl"
        else:
            continue
        yield file, language


class EncryptFlow(Flow):
    @classmethod
    def parse_args(cls, subparsers):
        # Temporary bridge for the legacy MCP argument introspector (ticket 27).
        cls.add_arguments(subparsers.add_parser("encrypt", help="Encrypt HDL source for different tool vendors"))

    @classmethod
    def add_arguments(cls, parser) -> None:
        parser.add_argument("--inplace", action="store_true", help="Place the encrypted file next to the source file")
        parser.add_argument("--no-encrypt", action="store_true", help="Disable encryption")
        parser.add_argument("--vendors", nargs="+", choices=VENDORS, help="Vendor list to support")
        parser.add_argument("--outputdir", type=Path, dest="outdir", help="Output directory")
        parser.add_argument("--info", action="store_true", help="Print project")

    def describe(self, context, config, project, build_dir):
        if context.cli.args.inplace and context.cli.args.no_encrypt:
            raise FlowError("Both --inplace and --no-encrypt options are enabled.")
        return FlowInfo(categories={"implementation"}, tools={"quartus"}, build_dir=build_dir)

    @staticmethod
    def inspection_files(context, config, project, info):
        return [file for file, _ in _hdl_sources(context, project)]

    def run(self, context, config, project, info):
        args = context.cli.args
        if shutil.which("encrypt_1735") is None:
            logger.error("encrypt_1735: not found in PATH")
            raise FileNotFoundError("Quartus is not setup correctly")
        if args.info:
            Inspector(project, protected_outputs=[info.build_dir / "simplhdl.log"]).print_info(info.build_dir)
            return
        outputdir = args.outdir or info.build_dir
        outputdir.mkdir(parents=True, exist_ok=True)
        for file, language in _hdl_sources(context, project):
            if args.no_encrypt:
                dest = outputdir / file.path.name
            elif args.inplace:
                dest = file.path.with_suffix(f"{file.path.suffix}p")
            else:
                dest = (outputdir / file.path.name).with_suffix(f"{file.path.suffix}p")
            if args.no_encrypt or not file.properties.get("encrypt", True):
                shutil.copyfile(file.path.resolve(), dest.resolve())
            else:
                encrypt(file.path, dest, language, args.vendors or VENDORS)


def encrypt(src: Path, dst: Path, language: str, vendors: List[str]) -> Path:
    """Invoke the existing external HDL encryption tool."""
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
