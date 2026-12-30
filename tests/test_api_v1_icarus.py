from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileType, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.files import SystemVerilogFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl_icarus.icarusflow import IcarusFlow
from simplhdl_jinja2.jinja2 import Jinja2Generator
from simplhdl_parser.simplhdlparser import SimplHdlParser


@pytest.mark.parametrize("output_args, root", [([], "_build"), (["-o", "relative-build"], "relative-build")])
def test_icarus_generated_input_with_relative_output_root(tmp_path, monkeypatch, output_args, root):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\ncp cmds.f compiler.inputs\ntouch sim.vvp\n")
    compiler.chmod(0o755)
    simulator = bindir / "vvp"
    simulator.write_text("#!/bin/sh\ntouch simulated\n")
    simulator.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), *output_args, "icarus"])

    assert main() is None
    build = tmp_path / root / "icarus"
    assert (build / "jinja2/top.sv").read_text() == "module top; endmodule"
    assert str(build / "jinja2/top.sv") in (build / "compiler.inputs").read_text()
    assert (build / "simulated").exists()
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


@pytest.mark.parametrize("output_args, root", [([], "_build"), (["-o", "relative-build"], "relative-build")])
def test_icarus_target_resolves_output_in_selected_spec_working_context(tmp_path, monkeypatch, output_args, root):
    selected = tmp_path / "selected"
    actual = tmp_path / "actual"
    selected.mkdir()
    actual.mkdir()
    (actual / "project.yml").write_text(
        '#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2]\ntargets: {smoke: "icarus --step generate"}\n'
    )
    (selected / "project.yml").symlink_to(actual / "project.yml")
    (selected / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\nexit 0\n")
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(selected / "project.yml"), *output_args, "run", "-t", "smoke"]
    )

    assert main() is None
    build = selected / root / "icarus"
    assert (build / "jinja2/top.sv").read_text() == "module top; endmodule"
    assert str(build / "jinja2/top.sv") in (build / "cmds.f").read_text()
    assert not (tmp_path / root / "icarus").exists()
    assert (selected / "top.sv.j2").read_text() == "module {{ 'top' }}; endmodule\n"


def test_icarus_cli_runs_parsed_project_with_generated_ordered_inputs_and_settings(tmp_path, monkeypatch):
    (tmp_path / "child.yml").write_text("#%SimplAPI=1.0\nfiles: [child.v]\n")
    (tmp_path / "child.v").write_text("module child; endmodule\n")
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "defs.vh").write_text("`define LOCAL 1\n")
    (tmp_path / "image.hex").write_text("01\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top\ndependencies: [child.yml]\nfiles: [defs.vh, top.sv.j2, image.hex]\n"
        "defines: {FEATURE: 1}\nparameters: {WIDTH: 8}\nplusargs: {TEST: smoke}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > compiler.args\ncp cmds.f compiler.inputs\ntouch sim.vvp\n')
    compiler.chmod(0o755)
    simulator = bindir / "vvp"
    simulator.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > simulator.args\n')
    simulator.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus", "--seed", "42"]
    )

    assert main() is None
    build = tmp_path / "build/icarus"
    command_file = (build / "compiler.inputs").read_text()
    assert command_file.index(str(tmp_path / "child.v")) < command_file.index(str(build / "jinja2/top.sv"))
    assert f"+incdir+{tmp_path}" in command_file
    assert "+define+FEATURE=1" in command_file
    assert "-Ptop.WIDTH=8" in (build / "compiler.args").read_text()
    assert "+TEST=smoke" in (build / "simulator.args").read_text()
    assert (build / "jinja2/top.sv").read_text() == "module top; endmodule"
    assert (build / "image.hex").read_text() == "01\n"


def test_icarus_target_selects_specialized_simulation_files_and_search_directory(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    search = tmp_path / "includes"
    search.mkdir()
    (tmp_path / "top.custom").write_text("module top; endmodule\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\nexit 0\n")
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(Parser):
        @classmethod
        def register_file_types(cls, registry):
            registry.register(FileType("custom.hdl", parents=["systemverilogfile"]), extensions=[".custom"])

        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs", library="mylib")
                fileset.add_file(search, file_type="hdlsearchpath", usage="simulation")
                fileset.add_file(tmp_path / "top.custom", usage="simulation")
                fileset.add_file(tmp_path / "not_simulated.sv", usage="implementation")
                project.top_levels = ["mylib.top"]
                project.add_target("smoke", flow="icarus", args=["--step", "generate"], cwd=tmp_path)

    class CheckFlow(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert flow.categories == {"simulation"}
            assert flow.tools == {"icarus"}
            assert project.files(file_type="custom.hdl")[0].library == "mylib"

    classes = {"parser": Inputs, "check": CheckFlow, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "run", "-t", "smoke"]
    )

    assert main() is None
    build = tmp_path / "build/icarus"
    command_file = (build / "cmds.f").read_text()
    assert f"+incdir+{search}" in command_file
    assert str(tmp_path / "top.custom") in command_file
    assert "not_simulated" not in command_file
    assert "-s top " in (build / "Makefile").read_text()


def test_icarus_cocotb_environment_is_not_reused_for_later_plain_simulation(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top test_top\nfiles: [top.sv, test_top.py]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, script in {
        "iverilog": "touch sim.vvp",
        "cocotb-config": "echo fake",
        "vvp": 'printf "%s\\n" "${COCOTB_TEST_MODULES-unset}" "${COCOTB_TOPLEVEL-unset}" > cocotb.env',
    }.items():
        executable = bindir / name
        executable.write_text(f"#!/bin/sh\n{script}\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.delenv("COCOTB_TEST_MODULES", raising=False)
    monkeypatch.delenv("COCOTB_TOPLEVEL", raising=False)
    classes = {"simplhdl_parser": SimplHdlParser, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus", "--seed", "42"]
    )

    def run():
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        assert main() is None

    run()
    build = tmp_path / "build/icarus"
    assert (build / "cocotb.env").read_text().splitlines() == ["test_top", "top"]
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    run()
    assert (build / "cocotb.env").read_text().splitlines() == ["unset", "unset"]


@pytest.mark.parametrize("random_seed", [False, True])
def test_icarus_elaborate_option_runs_compiler_without_simulator(tmp_path, monkeypatch, random_seed):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "other.sv").write_text("module other; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top other\nfiles: [top.sv, other.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text('#!/bin/sh\nprintf "%s" "$RANDOM_SEED" > seed\ntouch sim.vvp\n')
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "icarus": IcarusFlow}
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
            "icarus",
            "--step",
            "elaborate",
            "--seed",
            "-1" if random_seed else "42",
            "--wavedump",
            "vcd",
        ]
        + (["--random-seed"] if random_seed else []),
    )

    assert main() is None
    build = tmp_path / "build/icarus"
    actual_seed = int((build / "seed").read_text())
    assert actual_seed > 0 if random_seed else actual_seed == 42
    assert "waves.vcd" in (build / "simplhdl_iverilog_dump.v").read_text()
    assert "$dumpvars(0, top, other);" in (build / "simplhdl_iverilog_dump.v").read_text()
    assert "-s top -s other" in (build / "Makefile").read_text()


def test_icarus_gui_runs_simulation_and_opens_waveform(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, script in {
        "iverilog": "touch sim.vvp",
        "vvp": "touch simulated",
        "gtkwave": 'printf "%s" "$1" > opened',
    }.items():
        executable = bindir / name
        executable.write_text(f"#!/bin/sh\n{script}\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus", "--gui"]
    )

    assert main() is None
    build = tmp_path / "build/icarus"
    assert (build / "simulated").exists()
    assert (build / "opened").read_text() == "waves.fst"


def test_icarus_rejects_same_source_in_different_libraries(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\ntouch compiled\ntouch sim.vvp\n")
    compiler.chmod(0o755)
    simulator = bindir / "vvp"
    simulator.write_text("#!/bin/sh\nexit 0\n")
    simulator.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("first", library="one").add_file(source)
                project.add_fileset("second", library="two").add_file(source)
                project.top_levels = ["one.top"]

    classes = {"parser": Inputs, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus"])

    assert main() == 1
    assert "librar" in capsys.readouterr().err.lower()
    assert not (tmp_path / "build/icarus/compiled").exists()


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_icarus_can_use_memory_file_already_in_build_directory(tmp_path, monkeypatch, alias):
    build = tmp_path / "build/icarus"
    build.mkdir(parents=True)
    destination = build / "image.hex"
    if alias == "direct":
        memory = destination
    else:
        (tmp_path / "inputs").mkdir()
        memory = tmp_path / "inputs/image.hex"
    memory.write_text("01\n")
    if alias == "symlink":
        destination.symlink_to(memory)
    elif alias == "hardlink":
        os.link(memory, destination)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, {memory.relative_to(tmp_path)}]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\nexit 0\n")
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", "build", "icarus", "--step", "generate"]
    )

    assert main() is None
    assert memory.read_text() == "01\n"
    assert destination.read_text() == "01\n"


def test_icarus_preflights_memory_copies_before_touching_declared_sources(tmp_path, monkeypatch, capsys):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "safe.hex").write_text("safe\n")
    source = inputs / "image.hex"
    source.write_text("source\n")
    build = tmp_path / "build/icarus"
    build.mkdir(parents=True)
    declared_destination = build / "image.hex"
    declared_destination.write_text("protected\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, inputs/safe.hex, inputs/image.hex, build/icarus/image.hex]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\nexit 0\n")
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus", "--step", "generate"],
    )

    assert main() == 1
    assert "memory" in capsys.readouterr().err.lower()
    assert source.read_text() == "source\n"
    assert declared_destination.read_text() == "protected\n"
    assert not (build / "safe.hex").exists()


def test_icarus_rejects_distinct_memory_inputs_with_the_same_output_name(tmp_path, monkeypatch, capsys):
    for dirname, content in (("first", "first\n"), ("second", "second\n")):
        (tmp_path / dirname).mkdir()
        (tmp_path / dirname / "image.hex").write_text(content)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, first/image.hex, second/image.hex]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\nexit 0\n")
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus", "--step", "generate"],
    )

    assert main() == 1
    assert "memory" in capsys.readouterr().err.lower()
    assert (tmp_path / "first/image.hex").read_text() == "first\n"
    assert (tmp_path / "second/image.hex").read_text() == "second\n"
    assert not (tmp_path / "build/icarus/image.hex").exists()


@pytest.mark.parametrize("alias", ["symlink", "hardlink"])
def test_icarus_rejects_memory_destinations_that_alias_one_another(tmp_path, monkeypatch, capsys, alias):
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs/one.hex").write_text("one\n")
    (tmp_path / "inputs/two.hex").write_text("two\n")
    build = tmp_path / "build/icarus"
    build.mkdir(parents=True)
    first, second = build / "one.hex", build / "two.hex"
    first.write_text("existing\n")
    if alias == "symlink":
        second.symlink_to(first)
    else:
        os.link(first, second)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, inputs/one.hex, inputs/two.hex]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\nexit 0\n")
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus", "--step", "generate"],
    )

    assert main() == 1
    assert "memory" in capsys.readouterr().err.lower()
    assert first.read_text() == second.read_text() == "existing\n"


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_icarus_protects_implementation_only_sources_from_memory_destination_aliases(
    tmp_path, monkeypatch, capsys, alias
):
    (tmp_path / "inputs").mkdir()
    memory = tmp_path / "inputs/image.hex"
    memory.write_text("memory\n")
    build = tmp_path / "build/icarus"
    build.mkdir(parents=True)
    destination = build / "image.hex"
    protected = destination if alias == "direct" else tmp_path / "protected.dat"
    protected.write_text("protected\n")
    if alias == "symlink":
        destination.symlink_to(protected)
    elif alias == "hardlink":
        os.link(protected, destination)
    top = tmp_path / "top.sv"
    top.write_text("module top; endmodule\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\nexit 0\n")
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(top)
                fileset.add_file(memory, usage="simulation")
                fileset.add_file(protected, usage="implementation")
                project.top_levels = ["top"]

    classes = {"parser": Inputs, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus", "--step", "generate"],
    )

    assert main() == 1
    assert "memory" in capsys.readouterr().err.lower()
    assert protected.read_text() == "protected\n"
    assert destination.read_text() == "protected\n"
    assert memory.read_text() == "memory\n"


def test_icarus_protects_replaced_source_from_memory_destination(tmp_path, monkeypatch, capsys):
    (tmp_path / "inputs").mkdir()
    memory = tmp_path / "inputs/image.hex"
    memory.write_text("memory\n")
    protected = tmp_path / "protected.dat"
    protected.write_text("original\n")
    top = tmp_path / "top.sv"
    top.write_text("module top; endmodule\n")
    build = tmp_path / "build/icarus"
    build.mkdir(parents=True)
    destination = build / "image.hex"
    os.link(protected, destination)
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\nexit 0\n")
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(top)
                fileset.add_file(memory, usage="simulation")
                fileset.add_file(protected, usage="implementation")
                project.top_levels = ["top"]

    class Replace(Generator):
        def run(self, context, config, project, flow, generator_dir):
            source = next(file for file in project.files() if file.path == protected)
            output = generator_dir / "replacement.dat"
            output.write_text("generated\n")
            with project.edit():
                project.add_generated_file(
                    output,
                    fileset=source.fileset,
                    file_type=None,
                    usage="implementation",
                    inputs=[source],
                    replaces=source,
                )

    classes = {"parser": Inputs, "replace": Replace, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus", "--step", "generate"],
    )

    assert main() == 1
    assert "memory" in capsys.readouterr().err.lower()
    assert protected.read_text() == "original\n"
    assert destination.read_text() == "original\n"
    assert memory.read_text() == "memory\n"


def test_icarus_rejects_a_missing_required_compile_predecessor(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    predecessor = tmp_path / "implementation_only.sv"
    predecessor.write_text("module dependency; endmodule\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\ntouch compiled\n")
    compiler.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(predecessor, usage="implementation")
                project.top_levels = ["top"]

    class Output(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (dependency,) = project.files()
            output = generator_dir / "top.sv"
            output.write_text("module top; endmodule\n")
            with project.edit():
                project.add_generated_file(
                    output,
                    fileset=dependency.fileset,
                    file_type="systemverilogfile",
                    usage="simulation",
                    after=[dependency],
                )

    classes = {"parser": Inputs, "output": Output, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus"])

    assert main() == 1
    assert "missing required predecessor" in capsys.readouterr().err
    assert not (tmp_path / "build/icarus/compiled").exists()


def test_icarus_runs_project_hooks_before_and_after_simulation(tmp_path, monkeypatch):
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, script in {
        "before": "echo pre >> events",
        "iverilog": "echo compile >> events; touch sim.vvp",
        "vvp": "echo simulate >> events",
        "after": "echo post >> events",
    }.items():
        executable = bindir / name
        executable.write_text(f"#!/bin/sh\n{script}\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_toplevel("top")
            project.add_hook("pre", "before")
            project.add_hook("post", "after")
            fileset = Fileset("inputs")
            fileset.add_file(SystemVerilogFile(source))
            return fileset

    classes = {"parser": Inputs, "icarus": IcarusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "icarus"])

    assert main() is None
    assert (tmp_path / "build/icarus/events").read_text().splitlines() == ["pre", "compile", "simulate", "post"]
