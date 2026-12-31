from __future__ import annotations

import os
import subprocess
import sys
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.attributes import Library
from simplhdl.project.files import SystemVerilogFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl.project.project import ProjectError
from simplhdl_jinja2.jinja2 import Jinja2Generator
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_vivado.xsim.xsimflow import XsimFlow


@pytest.mark.parametrize("output_root", ["absolute", "default", "relative"])
def test_xsim_cli_runs_parsed_project_with_generated_ordered_inputs_and_settings(tmp_path, monkeypatch, output_root):
    (tmp_path / "child.yml").write_text("#%SimplAPI=1.0\nlibrary: rtl\nfiles: [child.vhd, child.v]\n")
    (tmp_path / "child.vhd").write_text("entity child is end;\n")
    (tmp_path / "child.v").write_text("module child_v; endmodule\n")
    (tmp_path / "defs.vh").write_text("`define LOCAL 1\n")
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "image.hex").write_text("01\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top\ndependencies: [child.yml]\nfiles: [defs.vh, top.sv.j2, image.hex]\n"
        "defines: {FEATURE: 1}\nparameters: {WIDTH: 8}\ngenerics: {DEPTH: 4}\nplusargs: {TEST: smoke}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xelab", "xsim"):
        tool = bindir / name
        tool.write_text(
            '#!/bin/sh\nprintf "BEGIN %s\\n" "$(basename "$0")" >> tool.log\n'
            'for arg in "$@"; do\n printf "%s\\n" "$arg" >> tool.log\n'
            ' if [ "$prev" = -f ]; then cat "$arg" >> tool.log; fi\n prev="$arg"\ndone\n'
        )
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    output_args = {
        "absolute": ["-o", str(tmp_path / "build")],
        "default": [],
        "relative": ["-o", "relative-build"],
    }[output_root]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            *output_args,
            "xsim",
            "--seed",
            "42",
            "--wave",
            "--xvhdl-args=--vhdl-extra",
        ],
    )

    assert main() is None
    build = tmp_path / {"absolute": "build", "default": "_build", "relative": "relative-build"}[output_root] / "xsim"
    log = (build / "tool.log").read_text()
    assert log.index(f"{tmp_path / 'child.vhd'}\n") < log.index(f"{tmp_path / 'child.v'}\n")
    assert log.index(f"{tmp_path / 'child.v'}\n") < log.index(f"{build / 'jinja2/top.sv'}\n")
    assert "-work\nrtl\n" in log
    assert "--vhdl-extra" in log
    assert str(tmp_path) in log
    assert "FEATURE=1" in log
    assert "WIDTH=8" in log and "DEPTH=4" in log
    assert "TEST=smoke" in log
    assert "42" in log and "-debug" in log
    assert (build / "image.hex").read_text() == "01\n"


@pytest.mark.parametrize(
    "step,gui,expected",
    [
        ("compile", False, ["xvlog"]),
        ("elaborate", False, ["xvlog", "xelab"]),
        ("simulate", True, ["xvlog", "xelab", "xsim"]),
    ],
)
def test_xsim_steps_and_tool_options(tmp_path, monkeypatch, step, gui, expected):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nlibrary: rtl\ntop: rtl.top\nfiles: [top.sv]\nplusargs: {UVM_TESTNAME: test}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xelab", "xsim"):
        tool = bindir / name
        tool.write_text(
            '#!/bin/sh\nprintf "BEGIN %s\\n" "$(basename "$0")" >> tool.log\nprintf "%s\\n" "$@" >> tool.log\n'
        )
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    args = [
        "--step",
        step,
        "--timescale",
        "10ns/1ns",
        "--xvlog-args=--vlog-extra",
        "--xelab-args=--elab-extra",
        "--xsim-args=--sim-extra",
    ]
    if gui:
        args.append("--gui")
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "xsim", *args]
    )

    assert main() is None
    build = tmp_path / "build/xsim"
    log = (build / "tool.log").read_text()
    assert [line.split()[1] for line in log.splitlines() if line.startswith("BEGIN ")] == expected
    assert (build / "rtl").is_dir()
    assert "--vlog-extra" in log and "-L\nuvm\n" in log
    if step != "compile":
        assert "--elab-extra" in log and "--timescale=10ns/1ns" in log
    if gui:
        assert "--sim-extra" in log and "-gui" in log and "--runall" not in log


def test_xsim_v1_runs_unfiltered_generator_and_uses_search_paths_and_library_contexts(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "source.sv"
    source.write_text("module top; endmodule\n")
    search = tmp_path / "includes"
    search.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nprintf "BEGIN\\n%s\\n" "$*" >> tool.log\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                first = project.add_fileset("first", library="first")
                first.add_file(search, file_type="hdlsearchpath", usage="simulation")
                first.add_file(source)
                project.add_fileset("second", library="second").add_file(source)
                project.top_levels = ["first.top"]

    class Output(Generator):
        inspection_input_type = "vhdlfile"

        def run(self, context, config, project, flow, generator_dir):
            assert flow.categories == {"simulation"} and flow.tools == {"xsim"}
            output = generator_dir / "generated.sv"
            output.write_text("module generated; endmodule\n")
            with project.edit():
                project.add_generated_file(output, fileset=project.files()[0].fileset, file_type="systemverilogfile")

    classes = {"parser": Inputs, "output": Output, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "xsim", "-s", "compile"]
    )

    assert main() is None
    log = (tmp_path / "build/xsim/tool.log").read_text()
    assert f"-work first -i {search} {source}" in log
    assert f"-work second -i {search} {source}" in log
    assert str(tmp_path / "build/xsim/output/generated.sv") in log


def test_xsim_rejects_cocotb_without_running_tools(tmp_path, monkeypatch, capsys):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top test_top\nfiles: [top.sv, test_top.py]\n")
    classes = {"simplhdl_parser": SimplHdlParser, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "xsim"])

    assert main() == 1
    assert "doesn't support cocotb" in capsys.readouterr().err.lower()


def test_xsim_preserves_declared_sources_during_memory_staging(tmp_path, monkeypatch, capsys):
    (tmp_path / "inputs").mkdir()
    memory = tmp_path / "inputs/image.hex"
    memory.write_text("input\n")
    build = tmp_path / "build/xsim"
    build.mkdir(parents=True)
    protected = build / "image.hex"
    protected.write_text("protected\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, inputs/image.hex, build/xsim/image.hex]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\ntouch compiled\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "xsim"])

    assert main() == 1
    assert "memory" in capsys.readouterr().err.lower()
    assert protected.read_text() == "protected\n" and memory.read_text() == "input\n"
    assert not (build / "compiled").exists()


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_xsim_preflights_makefile_before_memory_copy_or_tool_execution(tmp_path, monkeypatch, capsys, alias):
    build = tmp_path / "build/xsim"
    build.mkdir(parents=True)
    destination = build / "Makefile"
    source = destination if alias == "direct" else tmp_path / "protected.sv"
    source.write_text("protected source\n")
    if alias == "symlink":
        destination.symlink_to(source)
    elif alias == "hardlink":
        os.link(source, destination)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "image.hex").write_text("memory\n")
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, image.hex, {source.relative_to(tmp_path)}]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\ntouch compiled\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "xsim", "--step", "compile"]
    )

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert source.read_text() == destination.read_text() == "protected source\n"
    assert not (build / "image.hex").exists()
    assert not (build / "compiled").exists()


def test_xsim_named_target_with_installed_plugins(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\ntargets: {smoke: 'xsim --step compile --xvlog-args=--extra'}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > tool.args\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "run", "-t", "smoke"],
        cwd=tmp_path,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    arguments = (tmp_path / "_build/xsim/tool.args").read_text()
    assert "--extra" in arguments and str(tmp_path / "top.sv") in arguments


def test_xsim_runs_legacy_project_hooks_and_random_seed(tmp_path, monkeypatch):
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, script in {
        "before": "echo pre >> events",
        "xvlog": "echo compile >> events",
        "xvhdl": "exit 0",
        "xelab": "echo elaborate >> events",
        "xsim": 'echo simulate >> events; printf "%s\\n" "$RANDOM_SEED" "$@" > seed.args',
        "after": "echo post >> events",
    }.items():
        tool = bindir / name
        tool.write_text(f"#!/bin/sh\n{script}\n")
        tool.chmod(0o755)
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

    classes = {"parser": Inputs, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "xsim", "--random-seed"],
    )

    assert main() is None
    build = tmp_path / "build/xsim"
    assert (build / "events").read_text().splitlines() == ["pre", "compile", "elaborate", "simulate", "post"]
    seed, flag, passed_seed, *_ = (build / "seed.args").read_text().splitlines()
    assert int(seed) > 0 and flag == "-sv_seed" and passed_seed == seed


def test_xsim_remains_available_to_cli_inspection(tmp_path, monkeypatch):
    (tmp_path / "top.sv.j2").write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2]\n")
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "-o",
            str(tmp_path / "build"),
            "info",
            "--flow",
            "xsim",
            "--files",
            "--generate",
        ],
        cwd=tmp_path,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "top.sv (generated)" in result.stdout


@pytest.mark.parametrize("exists", [False, True])
def test_xsim_checks_v1_external_library_metadata_before_tools(tmp_path, monkeypatch, capsys, exists):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    original = tmp_path / "original"
    external = tmp_path / "external"
    if exists:
        external.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\ntouch compiled\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.set_library("extlib", path=original, external=True)
                project.add_fileset("inputs", library="extlib").add_file(source)
                project.top_levels = ["extlib.top"]

    class Update(Generator):
        def run(self, context, config, project, flow, generator_dir):
            before = next(lib for lib in project.libraries if lib.name == "extlib")
            assert (before.name, before.path, before.external) == ("extlib", original, True)
            with project.edit():
                project.set_library("extlib", path=external)
                project.set_library("extlib", external=True)
                project.add_fileset("also", library="extlib")
                after = next(lib for lib in project.libraries if lib.name == "extlib")
                assert (after.path, after.external) == (external, True)
                assert before.path == original

    classes = {"parser": Inputs, "update": Update, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "xsim", "--step", "compile"]
    )

    result = main()
    build = tmp_path / "build/xsim"
    if exists:
        assert result is None
        assert (build / "compiled").exists()
        assert not (build / "extlib").exists()
    else:
        assert result == 1
        error = capsys.readouterr().err
        assert "External library extlib" in error and str(external) in error
        assert not (build / "compiled").exists()


def test_v1_flow_can_update_legacy_library_metadata_inside_edit(tmp_path, monkeypatch):
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    library_path = tmp_path / "external"
    observed = []

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            fileset = Fileset("inputs", library=Library("extlib", library_path, external=True))
            fileset.add_file(SystemVerilogFile(source))
            return fileset

    class Update(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"inspection"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            before = next(lib for lib in project.libraries if lib.name == "extlib")
            with pytest.raises(ProjectError):
                project.set_library("extlib", external=False)
            with project.edit():
                project.set_library("extlib", external=False)
                current = next(lib for lib in project.libraries if lib.name == "extlib")
                assert (current.path, current.external) == (library_path, False)
                project.set_library("extlib", path=None, external=True)
                updated = next(lib for lib in project.libraries if lib.name == "extlib")
                assert (updated.path, updated.external) == (Path("extlib"), True)
                assert (before.path, before.external) == (library_path, True)
                assert project.files()[0].library == "extlib"
            observed.append(True)

    classes = {"parser": Inputs, "inspect": Update}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert observed == [True]


@pytest.mark.parametrize("exists", [False, True])
def test_xsim_checks_legacy_external_library_before_tools(tmp_path, monkeypatch, capsys, exists):
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    external = tmp_path / "external"
    if exists:
        external.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\ntouch compiled\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_toplevel("extlib.top")
            fileset = Fileset("inputs", library=Library("extlib", external, external=True))
            fileset.add_file(SystemVerilogFile(source))
            return fileset

    classes = {"parser": Inputs, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "xsim", "--step", "compile"]
    )

    result = main()
    build = tmp_path / "build/xsim"
    if exists:
        assert result is None
        assert (build / "compiled").exists()
        assert not (build / "extlib").exists()
    else:
        assert result == 1
        error = capsys.readouterr().err
        assert "External library extlib" in error and str(external) in error
        assert not (build / "compiled").exists()


def test_library_update_reaches_equivalent_legacy_fileset_and_file_libraries(tmp_path, monkeypatch):
    from simplhdl.plugin.flow import FlowBase

    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    other_source = tmp_path / "other.sv"
    other_source.write_text("module other; endmodule\n")
    before_path, after_path = tmp_path / "old", tmp_path / "new"
    observed = []

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_library(Library("extlib", before_path, external=True))
            project.defaultDesign.defaultLibrary = Library("extlib", before_path, external=True)
            fileset = Fileset("inputs", library=Library("extlib", before_path, external=True))
            fileset.add_file(SystemVerilogFile(source))
            fileset.add_file(SystemVerilogFile(other_source, library=Library("extlib", before_path, external=True)))
            project.defaultDesign.add_library(Library("unrelated", tmp_path / "keep", external=True))
            return fileset

    class Update(Generator):
        def run(self, context, config, project, flow, generator_dir):
            snapshot = next(lib for lib in project.libraries if lib.name == "extlib")
            with project.edit():
                project.set_library("extlib", path=after_path, external=False)
                current = next(lib for lib in project.libraries if lib.name == "extlib")
                assert (current.path, current.external) == (after_path, False)
                assert (snapshot.path, snapshot.external) == (before_path, True)
                assert all(file.library == "extlib" for file in project.files())

    class Inspect(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            design = self.project.defaultDesign
            files = {file.path: file for file in design.files()}
            for library in (
                design.defaultLibrary,
                files[source].parent.library,
                files[source].library,
                files[other_source].library,
            ):
                assert (library.name, library.path, library.external) == ("extlib", after_path, False)
            other = next(lib for lib in design.libraries if lib.name == "unrelated")
            assert (other.path, other.external) == (tmp_path / "keep", True)
            observed.append(True)

    classes = {"parser": Inputs, "update": Update, "legacy": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy"])

    assert main() is None
    assert observed == [True]


@pytest.mark.parametrize("conflict", ["path", "external", "file"])
def test_library_update_rejects_conflicting_legacy_metadata_without_partial_changes(
    tmp_path, monkeypatch, capsys, conflict
):
    from simplhdl.plugin.flow import FlowBase

    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    before_path, other_path = tmp_path / "old", tmp_path / "different"
    objects = []
    ran = []

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            registered = Library("extlib", before_path, external=True)
            fileset_library = Library(
                "extlib", other_path if conflict == "path" else before_path, external=conflict != "external"
            )
            file_library = Library("extlib", other_path if conflict == "file" else before_path, external=True)
            objects.extend([registered, fileset_library, file_library])
            project.defaultDesign.add_library(registered)
            fileset = Fileset("inputs", library=fileset_library)
            fileset.add_file(SystemVerilogFile(source, library=file_library))
            return fileset

    class Update(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                project.set_library("extlib", path=tmp_path / "new", external=False)

    class Inspect(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            ran.append(True)

    classes = {"parser": Inputs, "update": Update, "legacy": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy"])

    assert main() == 1
    assert "Conflicting metadata for library 'extlib'" in capsys.readouterr().err
    assert (objects[0].path, objects[0].external) == (before_path, True)
    assert (objects[1].path, objects[1].external) == (
        other_path if conflict == "path" else before_path,
        conflict != "external",
    )
    assert (objects[2].path, objects[2].external) == (other_path if conflict == "file" else before_path, True)
    assert not ran
