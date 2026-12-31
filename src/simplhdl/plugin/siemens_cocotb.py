from __future__ import annotations

import os
import re

from ..cocotb import get_gpi_extra, get_gpi_users, get_lib_name_path, get_libpython, get_pythonbin
from .flow import FlowError


class SiemensCocotb:
    """Prepare Questa/ModelSim Cocotb settings from v1 File References."""

    def __init__(self, flow, files):
        self.flow = flow
        self.enabled = flow.cocotb_top is not None
        self.toplevels = list(flow.toplevels)
        if not self.enabled:
            return
        dut = self.toplevels[0]
        library, _, name = dut.rpartition(".")
        name = name or dut
        matches = []
        candidates = [
            file
            for file in flow.files
            if any(
                flow.is_type(file, kind)
                for kind in ("verilogfile", "systemverilogfile", "vhdlfile", "verilogincludefile")
            )
            and not flow.is_type(file, "hdlsearchpath")
        ]
        for file in candidates:
            file_library = file.library if file.library is not None else flow.project.default_library
            if library and file_library != library:
                continue
            if flow.is_type(file, "vhdlfile"):
                pattern = rf"^\s*entity\s+{re.escape(name)}\s+is\b"
                interface = "fli"
                flags = re.IGNORECASE | re.MULTILINE
            else:
                pattern = rf"^\s*module\s+{re.escape(name)}(?:\s|#\s*\(|\(|;|$)"
                interface = "vpi"
                flags = re.MULTILINE
            if re.search(pattern, file.path.read_text(errors="replace"), flags):
                matches.append((file_library, interface))
        if not matches:
            raise FlowError(f"Could not find HDL entity/module '{name}'")
        if not library:
            default_matches = [match for match in matches if match[0] == flow.project.default_library]
            if default_matches:
                matches = default_matches
        libraries = {match[0] for match in matches}
        if len(libraries) != 1:
            raise FlowError(f"Ambiguous HDL library for Cocotb top '{dut}'")
        interfaces = {match[1] for match in matches}
        if len(interfaces) != 1:
            raise FlowError(f"Ambiguous HDL language for Cocotb top '{dut}'")
        resolved_library = next(iter(libraries))
        if not library and resolved_library is not None:
            self.toplevels[0] = f"{resolved_library}.{name}"
        self.interface = next(iter(interfaces))
        self.has_verilog = any(
            flow.is_type(file, "verilogfile") or flow.is_type(file, "systemverilogfile") for file in files
        )
        self.has_vhdl = any(flow.is_type(file, "vhdlfile") for file in files)

    def args(self):
        library = get_lib_name_path(self.interface, "questa")
        if self.interface == "fli":
            return f'-foreign "cocotb_init {library}"'
        return f"-pli {library}"

    def environment(self, env):
        flow = self.flow
        env.update(
            COCOTB_TEST_MODULES=flow.cocotb_top,
            COCOTB_TOPLEVEL=flow.toplevels[0],
            MODULE=flow.cocotb_top,
            TOPLEVEL=flow.toplevels[0],
            LIBPYTHON_LOC=str(get_libpython()),
            PYGPI_PYTHON_BIN=str(get_pythonbin()),
            GPI_USERS=get_gpi_users(),
            PYTHONPYCACHEPREFIX="./pycache",
            GPI_EXTRA="",
        )
        if self.has_verilog and self.has_vhdl:
            other = "vpi" if self.interface == "fli" else "fli"
            env["GPI_EXTRA"] = get_gpi_extra(other, "questa")
        paths = list(dict.fromkeys(str(file.path.parent) for file in flow.python_files))
        if env.get("PYTHONPATH"):
            paths.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(paths)
        return env
