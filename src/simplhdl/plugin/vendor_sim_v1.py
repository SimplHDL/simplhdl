from __future__ import annotations

import os
import shlex


def make_command(args):
    """Quote an argument vector for a make recipe."""
    return shlex.join(str(arg) for arg in args).replace("$", "$$")


def write_cocotb_environment(flow):
    """Write run-scoped Cocotb exports shared by the vendor Makefiles."""
    if flow.cocotb_top is None:
        return
    pythonpath = os.pathsep.join(dict.fromkeys(str(file.path.parent) for file in flow.python_files))
    content = (
        f"export PYTHONPATH := {pythonpath}:$(PYTHONPATH)\n"
        f"export COCOTB_TEST_MODULES := {flow.cocotb_top}\n"
        f"export MODULE := {flow.cocotb_top}\n"
        f"export COCOTB_TOPLEVEL := {flow.toplevels[0]}\n"
        f"export TOPLEVEL := {flow.toplevels[0]}\n"
        "export PYTHONPYCACHEPREFIX := ./pycache\n"
        "export LIBPYTHON_LOC := $(shell cocotb-config --libpython)\n"
        "export PYGPI_PYTHON_BIN := $(shell cocotb-config --python-bin)\n"
        "export GPI_USERS := $(shell cocotb-config --libpython);$(shell cocotb-config --pygpi-entry-point)\n"
    )
    (flow.builddir / "cocotb.mk").write_text(content)
