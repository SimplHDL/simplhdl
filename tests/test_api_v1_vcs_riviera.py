from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.attributes import Library
from simplhdl.project.files import CocotbPythonFile, SystemVerilogFile, VhdlFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl_jinja2.jinja2 import Jinja2Generator
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_rivierapro.rivierapro.rivieraproflow import RivieraProFlow
from simplhdl_vcs.vcs.vcsflow import VcsFlow


def test_vcs_cli_compiles_parsed_and_generated_inputs_in_order(tmp_path, monkeypatch):
    (tmp_path / "child.yml").write_text("#%SimplAPI=1.0\nlibrary: libchild\nfiles: [child.vhd]\n")
    (tmp_path / "child.vhd").write_text("entity child is end;\n")
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "defs.vh").write_text("`define LOCAL 1\n")
    (tmp_path / "image.hex").write_text("01\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: libtop.top\nlibrary: libtop\ndependencies: [child.yml]\n"
        "files: [defs.vh, top.sv.j2, image.hex]\ndefines: {FEATURE: 1, SPECIAL: 'a#b'}\n"
        "parameters: {WIDTH: 8}\ngenerics: {DEPTH: 4}\nplusargs: {TEST: smoke}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, script in {
        "vhdlan": 'echo vhdl >> order; printf "%s\\n" "$@" > vhdlan.args; while [ "$1" != -f ]; do shift; done; cat "$2" > vhdlan.inputs',
        "vlogan": 'echo verilog >> order; printf "%s\\n" "$@" > vlogan.args; while [ "$1" != -f ]; do shift; done; cat "$2" > vlogan.inputs',
        "vcs": 'printf "%s\\n" "$@" > vcs.args; printf "#!/bin/sh\\nprintf \\"%%s\\\\n\\" \\"\\$@\\" > simv.args\\n" > simv; chmod +x simv',
    }.items():
        executable = bindir / name
        executable.write_text(f"#!/bin/sh\n{script}\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "vcs": VcsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "vcs",
            "--seed",
            "42",
            "--vlogan-args=-vlogextra",
            "--vhdlan-args=-vhdlextra",
            "--vcs-args=-vcsextra",
            "--simv-args=+simextra",
        ],
    )

    assert main() is None
    build = tmp_path / "build/vcs"
    assert (build / "order").read_text().splitlines() == ["vhdl", "verilog"]
    assert str(tmp_path / "child.vhd") in (build / "vhdlan.inputs").read_text()
    assert "-work libchild" in (build / "vhdlan.inputs").read_text()
    assert str(build / "jinja2/top.sv") in (build / "vlogan.inputs").read_text()
    assert "-work libtop" in (build / "vlogan.inputs").read_text()
    assert f"+incdir+{tmp_path}" in (build / "vlogan.inputs").read_text()
    assert "+define+FEATURE=1" in (build / "vlogan.args").read_text()
    assert "+define+SPECIAL=a#b\n" in (build / "vlogan.args").read_text()
    assert "-vlogextra" in (build / "vlogan.args").read_text()
    assert "-vhdlextra" in (build / "vhdlan.args").read_text()
    assert "-vcsextra" in (build / "vcs.args").read_text()
    assert "libtop.top" in (build / "vcs.args").read_text()
    assert "assign 8 WIDTH" in (build / "vcs.parameters").read_text()
    assert "assign 4 DEPTH" in (build / "vcs.parameters").read_text()
    assert "+TEST=smoke" in (build / "simv.args").read_text()
    assert "+simextra" in (build / "simv.args").read_text()
    assert (build / "image.hex").read_text() == "01\n"


def test_vcs_initializes_uvm_before_compiling_testbench(tmp_path, monkeypatch):
    (tmp_path / "test.pkg.sv").write_text('`include "uvm_macros.svh"\npackage test; import uvm_pkg::*; endpackage\n')
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [test.pkg.sv, top.sv]\nplusargs: {UVM_TESTNAME: test_sanity}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    vlogan = bindir / "vlogan"
    vlogan.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with Path('vlogan.calls').open('a') as calls:\n"
        "    calls.write(' '.join(args) + '\\n')\n"
        "if '-f' not in args and '-ntb_opts' in args and 'uvm' in args:\n"
        "    Path('uvm.ready').touch()\n"
        "elif not Path('uvm.ready').exists():\n"
        "    print('uvm_pkg was not analyzed before the testbench', file=sys.stderr)\n"
        "    sys.exit(1)\n"
    )
    vlogan.chmod(0o755)
    for name in ("vhdlan", "vcs"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "vcs": VcsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vcs", "-s", "compile"],
    )

    assert main() is None
    calls = (tmp_path / "build/vcs/vlogan.calls").read_text().splitlines()
    assert len(calls) == 3
    assert "-ntb_opts uvm" in calls[0] and " -f " not in f" {calls[0]} "
    assert "-f input-0.f" in calls[1]
    assert "-f input-1.f" in calls[2]


@pytest.mark.parametrize("flow,flow_class", [("vcs", VcsFlow), ("rivierapro", RivieraProFlow)])
def test_simulators_keep_cocotb_environment_and_build_files(tmp_path, monkeypatch, flow, flow_class):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "child.vhd").write_text("entity child is end;\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top test_top\nfiles: [child.vhd, top.sv, test_top.py]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vlib", "vmap", "vlog", "vcom", "vdir"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    for name in ("vsim", "simv"):
        tool = bindir / name
        tool.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$COCOTB_TEST_MODULES" "$COCOTB_TOPLEVEL" > cocotb.env\n'
            'printf "%s\\n" "$@" > simulator.args\n'
            'printf "%s" "$GPI_EXTRA" > gpi_extra\n'
        )
        tool.chmod(0o755)
    compiler = bindir / "vcs"
    compiler.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > vcs.args\ncp {bindir / "simv"} simv\n')
    compiler.chmod(0o755)
    config = bindir / "cocotb-config"
    config.write_text('#!/bin/sh\nprintf "%s\\n" /dev/null\n')
    config.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow])

    assert main() is None
    build = tmp_path / "build" / flow
    assert (build / "cocotb.env").read_text().splitlines() == ["test_top", "top"]
    assert (build / "Makefile").exists()
    if flow == "vcs":
        assert "-vpi" in (build / "vcs.args").read_text() or "+vpi" in (build / "vcs.args").read_text()
        assert "-load\n/dev/null\n" in (build / "vcs.args").read_text()
    else:
        assert "-pli\n/dev/null\n" in (build / "simulator.args").read_text()
        assert (build / "gpi_extra").read_text() == "/dev/null:cocotbvhpi_entry_point"


def test_riviera_cli_compiles_parsed_and_generated_inputs_in_order(tmp_path, monkeypatch):
    (tmp_path / "child.yml").write_text("#%SimplAPI=1.0\nlibrary: libchild\nfiles: [child.vhd]\n")
    (tmp_path / "child.vhd").write_text("entity child is end;\n")
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "defs.vh").write_text("`define LOCAL 1\n")
    (tmp_path / "image.hex").write_text("01\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: libtop.top\nlibrary: libtop\ndependencies: [child.yml]\n"
        "files: [defs.vh, top.sv.j2, image.hex]\ndefines: {FEATURE: 1, SPECIAL: 'a#b'}\n"
        "parameters: {WIDTH: 8}\ngenerics: {DEPTH: 4}\nplusargs: {TEST: smoke}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, script in {
        "vcom": 'echo vhdl >> order; printf "%s\\n" "$@" > vcom.args; while [ "$1" != -f ]; do shift; done; cat "$2" > vcom.inputs',
        "vlog": 'echo verilog >> order; printf "%s\\n" "$@" > vlog.args; while [ "$1" != -f ]; do shift; done; cat "$2" > vlog.inputs',
        "vsim": 'printf "%s\\n" "$@" > vsim.args',
        "vlib": 'printf "%s\\n" "$@" >> vlib.args',
        "vmap": 'printf "%s\\n" "$@" >> vmap.args',
        "vdir": "exit 0",
    }.items():
        executable = bindir / name
        executable.write_text(f"#!/bin/sh\n{script}\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "rivierapro",
            "--seed",
            "42",
            "--vlog-args=-vlogextra",
            "--vcom-args=-vcomextra",
            "--vmap-args=-vmapextra",
            "--vsim-args=-simextra",
            "--wave",
        ],
    )

    assert main() is None
    build = tmp_path / "build/rivierapro"
    assert (build / "order").read_text().splitlines() == ["vhdl", "verilog"]
    assert str(tmp_path / "child.vhd") in (build / "vcom.inputs").read_text()
    assert "-work libchild" in (build / "vcom.inputs").read_text()
    assert str(build / "jinja2/top.sv") in (build / "vlog.inputs").read_text()
    assert "-work libtop" in (build / "vlog.inputs").read_text()
    assert f"+incdir+{tmp_path}" in (build / "vlog.inputs").read_text()
    assert "+define+FEATURE=1" in (build / "vlog.args").read_text()
    assert "+define+SPECIAL=a#b\n" in (build / "vlog.args").read_text()
    assert "-vlogextra" in (build / "vlog.args").read_text()
    assert "-vcomextra" in (build / "vcom.args").read_text()
    args = (build / "vsim.args").read_text()
    assert "-gWIDTH=8" in args
    assert "-gDEPTH=4" in args
    assert "+TEST=smoke" in args
    assert "-sv_seed\n42\n" in args
    assert "-simextra" in args
    assert "libtop.top" in args
    assert "+access\n+r\n" in args
    assert "log -rec" in args
    assert "-vmapextra" in (build / "vmap.args").read_text()
    assert "libchild" in (build / "vmap.args").read_text()
    assert "libtop" in (build / "vmap.args").read_text()
    assert (build / "image.hex").read_text() == "01\n"


@pytest.mark.parametrize("flow,flow_class", [("vcs", VcsFlow), ("rivierapro", RivieraProFlow)])
def test_simulators_refuse_memory_copy_over_declared_source(tmp_path, monkeypatch, capsys, flow, flow_class):
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs/image.hex").write_text("memory\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    build = tmp_path / "build" / flow
    build.mkdir(parents=True)
    protected = build / "image.hex"
    protected.write_text("protected\n")
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, inputs/image.hex, build/{flow}/image.hex]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vcs", "vlib", "vmap", "vlog", "vcom", "vsim"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\ntouch executed\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow])

    assert main() == 1
    assert "memory" in capsys.readouterr().err.lower()
    assert protected.read_text() == "protected\n"
    assert (tmp_path / "inputs/image.hex").read_text() == "memory\n"
    assert not (build / "executed").exists()


@pytest.mark.parametrize("flow,flow_class", [("vcs", VcsFlow), ("rivierapro", RivieraProFlow)])
@pytest.mark.parametrize("output_name", ["Makefile", "input-0.f"])
def test_simulators_do_not_overwrite_declared_source_with_generated_outputs(
    tmp_path, monkeypatch, capsys, flow, flow_class, output_name
):
    build = tmp_path / "build" / flow
    build.mkdir(parents=True)
    destination = build / output_name
    destination.write_text("module protected; endmodule\n")
    source = tmp_path / "protected.sv"
    os.link(destination, source)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, protected.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vcs", "vlib", "vmap", "vlog", "vcom", "vsim"):
        tool = bindir / name
        tool.write_text(f"#!/bin/sh\ntouch {tmp_path / 'tool-called'}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "compile"]
    )

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert source.read_text() == destination.read_text() == "module protected; endmodule\n"
    assert not (tmp_path / "tool-called").exists()


@pytest.mark.parametrize(
    "flow,flow_class,output_name",
    [
        ("vcs", VcsFlow, "synopsys_sim.setup"),
        ("vcs", VcsFlow, "vcs.parameters"),
        ("vcs", VcsFlow, "simv-run.do"),
        ("vcs", VcsFlow, "cocotb.mk"),
        ("vcs", VcsFlow, "pli.tab"),
        ("rivierapro", RivieraProFlow, "cocotb.mk"),
    ],
)
def test_simulators_protect_sources_from_optional_generated_outputs(
    tmp_path, monkeypatch, capsys, flow, flow_class, output_name
):
    build = tmp_path / "build" / flow
    build.mkdir(parents=True)
    destination = build / output_name
    destination.write_text("module protected; endmodule\n")
    source = tmp_path / "protected.sv"
    os.link(destination, source)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top test_top\nfiles: [top.sv, protected.sv, test_top.py]\nparameters: {WIDTH: 8}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vcs", "vlib", "vmap", "vlog", "vcom", "vsim"):
        tool = bindir / name
        tool.write_text(f"#!/bin/sh\ntouch {tmp_path / 'tool-called'}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    args = ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "compile"]
    if flow == "vcs":
        args += ["--wavedump", "vpd"]
    monkeypatch.setattr(sys, "argv", args)

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert source.read_text() == destination.read_text() == "module protected; endmodule\n"
    assert not (tmp_path / "tool-called").exists()


def test_riviera_elaborate_initializes_design_without_running_it(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {name}.args\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro", "--step", "elaborate"],
    )

    assert main() is None
    args = (tmp_path / "build/rivierapro/vsim.args").read_text().splitlines()
    assert "top" in args
    assert args[args.index("-do") + 1] == "quit"


def test_riviera_reuses_existing_library_on_second_run(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        script = 'mkdir "$1"' if name == "vlib" else "exit 0"
        tool.write_text(f"#!/bin/sh\n{script}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro", "--step", "compile"],
    )
    for _ in range(2):
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        assert main() is None


@pytest.mark.parametrize("flow,flow_class", [("vcs", VcsFlow), ("rivierapro", RivieraProFlow)])
def test_simulators_use_search_directories_and_run_generators_despite_inspection_hints(
    tmp_path, monkeypatch, flow, flow_class
):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    top = tmp_path / "top.sv"
    top.write_text("module top; endmodule\n")
    search = tmp_path / "includes"
    search.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vcs", "vlib", "vmap", "vlog", "vcom", "vsim"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs", library="custom")
                fileset.add_file(search, file_type="hdlsearchpath", usage="simulation")
                fileset.add_file(top, usage="simulation")
                project.top_levels = ["custom.top"]

    class HintedGenerator(Generator):
        inspection_input_type = "memoryfile"

        def accepts_inspection_input(self, file, flow):
            return False

        def run(self, context, config, project, info, generator_dir):
            (generator_dir / "executed").write_text("yes")

    classes = {"parser": Inputs, "hinted": HintedGenerator, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "compile"]
    )

    assert main() is None
    build = tmp_path / "build" / flow
    assert (build / "hinted/executed").read_text() == "yes"
    inputs = (build / "input-0.f").read_text()
    assert f"+incdir+{search}" in inputs
    assert "-work custom" in inputs
    assert str(top) in inputs


@pytest.mark.parametrize("flow,flow_class", [("vcs", VcsFlow), ("rivierapro", RivieraProFlow)])
def test_simulators_keep_legacy_precompiled_library_mapping(tmp_path, monkeypatch, flow, flow_class):
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    top = tmp_path / "top.sv"
    top.write_text("module top; endmodule\n")
    precompiled = tmp_path / "vendorlib"
    precompiled.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vcs", "vlib", "vmap", "vlog", "vcom", "vsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {name}.args\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_toplevel("top")
            project.defaultDesign.add_library(Library("vendor", path=precompiled, external=True))
            fileset = Fileset("inputs")
            fileset.add_file(SystemVerilogFile(top))
            return fileset

    classes = {"parser": Inputs, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "elaborate"]
    )

    assert main() is None
    build = tmp_path / "build" / flow
    if flow == "vcs":
        assert f"vendor: {precompiled}" in (build / "synopsys_sim.setup").read_text()
    else:
        assert f"vendor\n{precompiled}\n" in (build / "vmap.args").read_text()
        assert "vendor" not in (build / "vlib.args").read_text()
        assert "-L\nvendor\n" in (build / "vsim.args").read_text()


def test_vcs_does_not_accumulate_compiler_options_between_sources(tmp_path, monkeypatch):
    (tmp_path / "first.v").write_text("module first; endmodule\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [first.v, top.sv]\ndefines: {FEATURE: 1}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vcs"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> compile.args\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "vcs": VcsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "vcs",
            "--step",
            "compile",
            "--vlogan-args=-extra",
        ],
    )

    assert main() is None
    args = (tmp_path / "build/vcs/compile.args").read_text().splitlines()
    assert args.count("+define+FEATURE=1") == 2
    assert args.count("-extra") == 2
    assert args.count("-q") == 2


@pytest.mark.parametrize("flow,flow_class", [("vcs", VcsFlow), ("rivierapro", RivieraProFlow)])
def test_missing_external_library_stops_before_simulator_tools(tmp_path, monkeypatch, capsys, flow, flow_class):
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    top = tmp_path / "top.sv"
    top.write_text("module top; endmodule\n")
    precompiled = tmp_path / "missing-vendorlib"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vcs", "vlib", "vmap", "vlog", "vcom", "vsim"):
        tool = bindir / name
        tool.write_text(f"#!/bin/sh\ntouch {tmp_path / 'tool-called'}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_toplevel("top")
            project.defaultDesign.add_library(Library("vendor", path=precompiled, external=True))
            fileset = Fileset("inputs")
            fileset.add_file(SystemVerilogFile(top))
            return fileset

    classes = {"parser": Inputs, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow])

    assert main() == 1
    error = capsys.readouterr().err
    assert "External library vendor" in error
    assert str(precompiled) in error
    assert not (tmp_path / "tool-called").exists()


def test_riviera_cocotb_selects_the_qualified_top_library(tmp_path, monkeypatch):
    (tmp_path / "child.yml").write_text("#%SimplAPI=1.0\nlibrary: libv\nfiles: [top.vhd]\n")
    (tmp_path / "top.vhd").write_text("entity top is end;\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: libv.top test_top\nlibrary: libother\n"
        "dependencies: [child.yml]\nfiles: [top.sv, test_top.py]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {name}.args\n')
        tool.chmod(0o755)
    config = bindir / "cocotb-config"
    config.write_text('#!/bin/sh\nprintf "%s\\n" /dev/null\n')
    config.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro"])

    assert main() is None
    args = (tmp_path / "build/rivierapro/vsim.args").read_text()
    assert "-loadvhpi\n/dev/null:vhpi_startup_routines_bootstrap\n" in args
    assert args.splitlines().count("libv.top") == 1


def test_riviera_unqualified_cocotb_top_prefers_default_library(tmp_path, monkeypatch):
    (tmp_path / "other.yml").write_text("#%SimplAPI=1.0\nlibrary: other\nfiles: [other.sv]\n")
    (tmp_path / "top.vhd").write_text("entity top is end;\n")
    (tmp_path / "other.sv").write_text("module top; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top test_top\ndependencies: [other.yml]\nfiles: [top.vhd, test_top.py]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {name}.args\n')
        tool.chmod(0o755)
    config = bindir / "cocotb-config"
    config.write_text('#!/bin/sh\nprintf "%s\\n" /dev/null\n')
    config.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro"])

    assert main() is None
    args = (tmp_path / "build/rivierapro/vsim.args").read_text()
    assert "-loadvhpi\n/dev/null:vhpi_startup_routines_bootstrap\n" in args
    assert args.splitlines().count("work.top") == 1


@pytest.mark.parametrize("flow_args", [[], ["--gui"], ["--step", "elaborate"]], ids=["simulate", "gui", "elaborate"])
def test_riviera_prefers_nonwork_default_without_changing_library_metadata(tmp_path, monkeypatch, flow_args):
    (tmp_path / "top.vhd").write_text("entity top is end;\n")
    (tmp_path / "other.sv").write_text("module top; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    library_path = tmp_path / "dut-library"
    library_path.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        script = f'printf "%s\\n" "$@" >> {name}.args\n'
        if name == "vsim":
            script += 'printf "%s\\n" "$COCOTB_TOPLEVEL" > cocotb-top\n'
        tool.write_text(f"#!/bin/sh\n{script}")
        tool.chmod(0o755)
    config = bindir / "cocotb-config"
    config.write_text('#!/bin/sh\nprintf "%s\\n" /dev/null\n')
    config.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            default = Library("dut", path=library_path, external=True)
            project.defaultDesign.defaultLibrary = default
            project.defaultDesign.add_toplevel("top")
            project.defaultDesign.add_toplevel("test_top")
            root = Fileset("root", library=default)
            root.add_file(VhdlFile(tmp_path / "top.vhd"))
            root.add_file(CocotbPythonFile(tmp_path / "test_top.py"))
            other = Fileset("other", library=Library("work"))
            other.add_file(SystemVerilogFile(tmp_path / "other.sv"))
            root.add_fileset(other)
            return root

    class CheckMetadata(Generator):
        def run(self, context, config, project, info, generator_dir):
            assert project.default_library == "dut"
            assert list(project.top_levels) == ["top", "test_top"]
            default = next(library for library in project.libraries if library.name == "dut")
            assert default.path == library_path
            assert default.external is True

    classes = {"parser": Inputs, "check": CheckMetadata, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro", *flow_args]
    )

    assert main() is None
    build = tmp_path / "build/rivierapro"
    args = (build / "vsim.args").read_text().splitlines()
    if "elaborate" not in flow_args:
        assert "-loadvhpi" in args
        assert "/dev/null:vhpi_startup_routines_bootstrap" in args
    assert "dut.top" in args
    assert "top" not in args
    assert (build / "cocotb-top").read_text().strip() == "top"
    assert f"dut\n{library_path}\n" in (build / "vmap.args").read_text()


def test_riviera_cocotb_finds_unqualified_top_in_named_library(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nlibrary: dut\ntop: top test_top\nfiles: [top.sv, test_top.py]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {name}.args\n')
        tool.chmod(0o755)
    config = bindir / "cocotb-config"
    config.write_text('#!/bin/sh\nprintf "%s\\n" /dev/null\n')
    config.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro"])

    assert main() is None
    args = (tmp_path / "build/rivierapro/vsim.args").read_text()
    assert "-pli\n/dev/null\n" in args
    assert args.splitlines().count("dut.top") == 1


def test_riviera_cocotb_does_not_treat_source_aliases_as_ambiguous(tmp_path, monkeypatch):
    top = tmp_path / "top.vhd"
    top.write_text("entity top is end;\n")
    os.link(top, tmp_path / "alias.vhd")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top test_top\nfiles: [top.vhd, alias.vhd, test_top.py]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {name}.args\n')
        tool.chmod(0o755)
    config = bindir / "cocotb-config"
    config.write_text('#!/bin/sh\nprintf "%s\\n" /dev/null\n')
    config.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro"])

    assert main() is None
    assert (
        "-loadvhpi\n/dev/null:vhpi_startup_routines_bootstrap\n"
        in (tmp_path / "build/rivierapro/vsim.args").read_text()
    )


def test_riviera_cocotb_reports_unavailable_top(tmp_path, monkeypatch, capsys):
    (tmp_path / "helper.sv").write_text("module helper; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: missing test_top\nfiles: [helper.sv, test_top.py]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        tool.write_text(f"#!/bin/sh\ntouch {tmp_path / 'tool-called'}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro"])

    assert main() == 1
    error = capsys.readouterr().err.lower()
    assert "could not determine" in error and "missing" in error
    assert not (tmp_path / "tool-called").exists()


@pytest.mark.parametrize("default_library", [False, True])
def test_riviera_cocotb_rejects_ambiguous_unqualified_top(tmp_path, monkeypatch, capsys, default_library):
    child_library = "" if default_library else "library: first\n"
    root_library = "" if default_library else "library: second\n"
    (tmp_path / "child.yml").write_text(f"#%SimplAPI=1.0\n{child_library}files: [top.vhd]\n")
    (tmp_path / "top.vhd").write_text("entity top is end;\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        f"#%SimplAPI=1.0\n{root_library}top: top test_top\ndependencies: [child.yml]\nfiles: [top.sv, test_top.py]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        tool.write_text(f"#!/bin/sh\ntouch {tmp_path / 'tool-called'}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro"])

    assert main() == 1
    error = capsys.readouterr().err.lower()
    assert "ambiguous" in error
    if default_library:
        assert "top.sv" in error and "top.vhd" in error
    else:
        assert "first" in error and "second" in error
    assert not (tmp_path / "tool-called").exists()


def test_riviera_cocotb_ignores_commented_and_quoted_declarations(tmp_path, monkeypatch):
    (tmp_path / "top.vhd").write_text("entity top is end;\n")
    (tmp_path / "helper.vhd").write_text(
        "-- entity top is a comment\nentity helper is end;\n"
        'architecture rtl of helper is constant s : string := "entity top is"; begin end;\n'
    )
    (tmp_path / "helper.sv").write_text(
        "// module top is mentioned in a comment\n/* module top; */\nmodule helper;\n"
        'string text = "module top; // not a declaration";\nendmodule\n'
    )
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top test_top\nfiles: [top.vhd, helper.vhd, helper.sv, test_top.py]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlog", "vcom", "vlib", "vmap", "vsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {name}.args\n')
        tool.chmod(0o755)
    config = bindir / "cocotb-config"
    config.write_text('#!/bin/sh\nprintf "%s\\n" /dev/null\n')
    config.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "rivierapro": RivieraProFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "rivierapro"])

    assert main() is None
    args = (tmp_path / "build/rivierapro/vsim.args").read_text()
    assert "-loadvhpi\n/dev/null:vhpi_startup_routines_bootstrap\n" in args


def test_vcs_preserves_negative_numeric_parameters_and_string_values(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n"
        "parameters: {OFFSET: -1, MESSAGE: hello, TEXT_NEG: '-3', FLOAT: -0.25, LEGACY: '7'}\n"
        "generics: {MIN: -2}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vcs"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "vcs": VcsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vcs", "--step", "elaborate"]
    )

    assert main() is None
    lines = (tmp_path / "build/vcs/vcs.parameters").read_text().splitlines()
    assert "assign -1 OFFSET" in lines
    assert "assign -2 MIN" in lines
    assert "assign -0.25 FLOAT" in lines
    assert 'assign "hello" MESSAGE' in lines
    assert 'assign "-3" TEXT_NEG' in lines
    assert "assign 7 LEGACY" in lines


@pytest.mark.parametrize("flow,flow_class", [("vcs", VcsFlow), ("rivierapro", RivieraProFlow)])
def test_default_output_directory_supports_generated_inputs(tmp_path, monkeypatch, flow, flow_class):
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlogan", "vhdlan", "vcs", "vlib", "vmap", "vlog", "vcom", "vsim"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), flow, "--step", "compile"])

    assert main() is None
    build = tmp_path / "_build" / flow
    assert str(build / "jinja2/top.sv") in (build / "input-0.f").read_text()
