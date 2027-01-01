from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Generator
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.attributes import Library
from simplhdl.project.files import CocotbPythonFile, SystemVerilogFile, VhdlFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl_jinja2.jinja2 import Jinja2Generator
from simplhdl_modelsim.modelsim.modelsimflow import ModelSimFlow
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_questasim.questasim.questasimflow import QuestaSimFlow


def test_questasim_cli_uses_generated_inputs_and_shared_simulation_model(tmp_path, monkeypatch):
    (tmp_path / "child.yml").write_text("#%SimplAPI=1.0\nfiles: [child.v]\n")
    (tmp_path / "child.v").write_text("module child; endmodule\n")
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "defs.vh").write_text("`define LOCAL 1\n")
    (tmp_path / "image.hex").write_text("01\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top\ndependencies: [child.yml]\nfiles: [defs.vh, top.sv.j2, image.hex]\n"
        "defines: {FEATURE: 1}\nparameters: {WIDTH: 8}\ngenerics: {DEPTH: 4}\nplusargs: {TEST: smoke}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    qrun = bindir / "qrun"
    qrun.write_text(
        '#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; else printf "%s\\n" "$@" > qrun.args; fi\n'
    )
    qrun.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)

    class CheckFlow(Generator):
        inspection_input_type = "vhdlfile"

        def accepts_inspection_input(self, file, flow):
            return False

        def run(self, context, config, project, flow, generator_dir):
            assert flow.categories == {"simulation"}
            assert flow.tools == {"questasim"}
            child = next(file for file in project.files() if file.path.name == "child.v")
            output = generator_dir / "extra.sv"
            output.write_text("module extra; endmodule\n")
            with project.edit():
                project.add_generated_file(
                    output, fileset=child.fileset, file_type="systemverilogfile", library="extra", after=[child]
                )

    classes = {
        "simplhdl_parser": SimplHdlParser,
        "check": CheckFlow,
        "jinja2": Jinja2Generator,
        "questasim": QuestaSimFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "questasim", "--seed", "42"]
    )

    assert main() is None
    build = tmp_path / "build/questasim"
    command_file = (build / "project.qrun").read_text()
    assert command_file.index(str(tmp_path / "child.v")) < command_file.index(str(build / "jinja2/top.sv"))
    assert f"+incdir+{tmp_path}" in command_file
    for setting in ('+define+FEATURE="1"', '-gWIDTH="8"', '-gDEPTH="4"', '+TEST="smoke"', "-sv_seed 42"):
        assert setting in command_file
    assert '-makelib extra:"extra"' in command_file
    assert str(build / "check/extra.sv") in command_file
    assert (build / "qrun.args").is_file()
    assert (build / "image.hex").read_text() == "01\n"


def test_questasim_info_prints_the_prepared_project(tmp_path, monkeypatch, capsys):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: smoke\ntop: top\nfiles: [top.sv]\ndefines: {FEATURE: 1}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    qrun = bindir / "qrun"
    qrun.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
    qrun.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "questasim": QuestaSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "questasim", "--info"]
    )

    assert main() is None
    output = capsys.readouterr().out
    assert "smoke" in output
    assert "top" in output
    assert "FEATURE" in output


def test_questasim_info_keeps_literal_symlink_path_in_narrow_output(tmp_path, monkeypatch, capsys):
    actual = tmp_path / "actual.sv"
    actual.write_text("module top; endmodule\n")
    selected = tmp_path / ("[bold]" + "long_" * 12 + "top.sv")
    selected.symlink_to(actual.name)
    spec = tmp_path / "project.yml"
    spec.write_text(f'#%SimplAPI=1.0\ntop: top\nfiles: ["{selected.name}"]\n')
    bindir = tmp_path / "bin"
    bindir.mkdir()
    qrun = bindir / "qrun"
    qrun.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
    qrun.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("COLUMNS", "32")
    classes = {"simplhdl_parser": SimplHdlParser, "questasim": QuestaSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "questasim", "--info"]
    )

    assert main() is None
    output = capsys.readouterr().out
    assert str(selected) in output
    assert str(actual) not in output
    assert selected.is_symlink()
    assert actual.read_text() == "module top; endmodule\n"


def test_questasim_info_inspects_generated_views_without_repeating_generators(tmp_path, monkeypatch, capsys):
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: smoke\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    qrun = bindir / "qrun"
    qrun.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; else touch tool-invoked; fi\n')
    qrun.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    calls = []

    class Replace(Generator):
        def run(self, context, config, project, flow, generator_dir):
            calls.append("run")
            original = project.files()[0]
            generated = generator_dir / "generated.sv"
            generated.write_text("module top; endmodule\n")
            with project.edit():
                project.add_generated_file(
                    generated,
                    fileset=original.fileset,
                    file_type="systemverilogfile",
                    replaces=original,
                    inputs=[original],
                )

    classes = {"simplhdl_parser": SimplHdlParser, "replace": Replace, "questasim": QuestaSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "questasim", "--info"]
    )

    assert main() is None
    output = "".join(capsys.readouterr().out.split())
    build = tmp_path / "build/questasim"
    assert "SOURCEFILES:" in output and "ACTIVEFILES:" in output
    source_view, active_view = output.split("ACTIVEFILES:", 1)
    assert str(source) in source_view
    assert str(build / "replace/generated.sv") in active_view
    assert str(source) not in active_view
    assert calls == ["run"]
    assert source.read_text() == "module top; endmodule\n"
    assert (build / "files.png").is_file() and (build / "filesets.png").is_file()
    assert (build / "simplhdl.log").is_file()
    assert not (build / "tool-invoked").exists()


def test_questasim_clean_takes_precedence_over_info(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    qrun = bindir / "qrun"
    qrun.write_text(
        '#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; else printf "%s\\n" "$@" > qrun.args; fi\n'
    )
    qrun.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "questasim": QuestaSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "questasim", "--info", "--clean"],
    )

    assert main() is None
    build = tmp_path / "build/questasim"
    assert (build / "qrun.args").read_text().splitlines() == ["-clean"]
    assert not (build / "files.png").exists()


def test_modelsim_cli_compiles_ordered_generated_inputs_and_settings(tmp_path, monkeypatch):
    (tmp_path / "child.yml").write_text("#%SimplAPI=1.0\nlibrary: first\nfiles: [child.vhd]\n")
    (tmp_path / "child.vhd").write_text("entity child is end;\n")
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "defs.vh").write_text("`define LOCAL 1\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top\nlibrary: second\ndependencies: [child.yml]\nfiles: [defs.vh, top.sv.j2]\n"
        "defines: {FEATURE: 1}\nparameters: {WIDTH: 8}\ngenerics: {DEPTH: 4}\nplusargs: {TEST: smoke}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = '#!/bin/sh\nprintf "%s %s\\n" "$(basename "$0")" "$*" >> events\nwhile [ "$#" -gt 0 ]; do if [ "$1" = -f ]; then shift; cat "$1" >> events; fi; shift; done\n'
    for name in ("vlib", "vmap", "vcom", "vlog", "vopt", "vsim", "vdir"):
        tool = bindir / name
        tool.write_text(script)
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "modelsim": ModelSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "modelsim", "--seed", "42"]
    )

    assert main() is None
    build = tmp_path / "build/modelsim"
    events = (build / "events").read_text()
    assert events.index(str(tmp_path / "child.vhd")) < events.index(str(build / "jinja2/top.sv"))
    for setting in (
        "-work first",
        "-work second",
        f"+incdir+{tmp_path}",
        "FEATURE",
        "WIDTH",
        "DEPTH",
        "+TEST=",
        "-sv_seed 42",
    ):
        assert setting in events


def test_modelsim_cli_still_passes_do_to_the_simulator(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlib", "vmap", "vcom", "vlog", "vopt", "vsim", "vdir"):
        tool = bindir / name
        script = 'printf "%s\\n" "$@" > vsim.args' if name == "vsim" else "exit 0"
        tool.write_text(f"#!/bin/sh\n{script}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "modelsim": ModelSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "modelsim", "--do", "run -all"],
    )

    assert main() is None
    args = (tmp_path / "build/modelsim/vsim.args").read_text().splitlines()
    assert args[args.index("-do") + 1] == "run -all"


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
def test_named_target_uses_parsed_simulation_options(tmp_path, monkeypatch, flow, flow_class):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\ntargets:\n  smoke: {flow} --step generate --seed 23\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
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
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "run", "-t", "smoke"]
    )

    assert main() is None
    build = tmp_path / "build" / flow
    artifact = (build / ("project.qrun" if flow == "questasim" else "Makefile")).read_text()
    assert "-sv_seed 23" in artifact
    assert str(tmp_path / "top.sv") in artifact


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
@pytest.mark.parametrize("output_args,root", [([], "_build"), (["-o", "relative-build"], "relative-build")])
def test_relative_and_default_output_roots_preserve_generated_inputs(
    tmp_path, monkeypatch, flow, flow_class, output_args, root
):
    (tmp_path / "child.yml").write_text("#%SimplAPI=1.0\nlibrary: childlib\nfiles: [child.v]\n")
    (tmp_path / "child.v").write_text("module child; endmodule\n")
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "image.hex").write_text("01\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top\nlibrary: toplib\ndependencies: [child.yml]\nfiles: [top.sv.j2, image.hex]\n"
        "defines: {FEATURE: 1}\nparameters: {WIDTH: 8}\nplusargs: {TEST: smoke}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text(
            '#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; '
            'else printf "%s %s\\n" "$(basename "$0")" "$*" >> events; fi\n'
        )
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
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), *output_args, flow, "--step", "compile"])

    assert main() is None
    build = tmp_path / root / flow
    generated = build / "jinja2/top.sv"
    assert generated.read_text() == "module top; endmodule"
    artifact = (build / ("project.qrun" if flow == "questasim" else "Makefile")).read_text()
    assert artifact.index(str(tmp_path / "child.v")) < artifact.index(str(generated))
    for setting in ("childlib", "toplib", "FEATURE", "WIDTH", "TEST"):
        assert setting in artifact
    assert (build / "image.hex").read_text() == "01\n"
    assert (tmp_path / "image.hex").read_text() == "01\n"
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"
    assert (build / "events").exists()


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
@pytest.mark.parametrize("output_args,root", [([], "_build"), (["-o", "relative-build"], "relative-build")])
def test_named_target_relative_output_root_uses_target_directory(
    tmp_path, monkeypatch, flow, flow_class, output_args, root
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    template = project_dir / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = project_dir / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2]\ntargets:\n  smoke: {flow} --step compile\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text(
            '#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; '
            'else printf "%s %s\\n" "$(basename "$0")" "$*" >> events; fi\n'
        )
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
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), *output_args, "run", "-t", "smoke"])

    assert main() is None
    build = project_dir / root / flow
    generated = build / "jinja2/top.sv"
    assert generated.read_text() == "module top; endmodule"
    artifact = (build / ("project.qrun" if flow == "questasim" else "Makefile")).read_text()
    assert str(generated) in artifact
    assert (build / "events").exists()
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
def test_external_library_mappings_survive_legacy_parser_with_v1_flow(tmp_path, monkeypatch, flow, flow_class):
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    external = tmp_path / "precompiled"
    external.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vopt", "vsim", "vdir"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_toplevel("top")
            project.defaultDesign.add_library(Library("vendor", external, external=True))
            fileset = Fileset("inputs")
            fileset.add_file(SystemVerilogFile(source))
            return fileset

    classes = {"parser": Inputs, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "generate"]
    )

    assert main() is None
    build = tmp_path / "build" / flow
    artifact = (build / ("project.qrun" if flow == "questasim" else "Makefile")).read_text()
    assert str(external) in artifact
    assert "vendor" in artifact


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
def test_v1_generator_library_metadata_reaches_simulator(tmp_path, monkeypatch, flow, flow_class):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    external = tmp_path / "external-library"
    external.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class RegisterLibrary(Generator):
        def run(self, context, config, project, flow_info, generator_dir):
            with project.edit():
                project.set_library("vendor", path=external, external=True)

    classes = {"simplhdl_parser": SimplHdlParser, "library": RegisterLibrary, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "generate"]
    )

    assert main() is None
    build = tmp_path / "build" / flow
    artifact = (build / ("project.qrun" if flow == "questasim" else "Makefile")).read_text()
    assert "vendor" in artifact
    assert str(external) in artifact


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
def test_missing_external_library_is_reported_before_simulator_runs(tmp_path, monkeypatch, capsys, flow, flow_class):
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    missing = tmp_path / "missing-library"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\ntouch simulator-invoked\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_toplevel("top")
            project.defaultDesign.add_library(Library("vendor", missing, external=True))
            fileset = Fileset("inputs")
            fileset.add_file(SystemVerilogFile(source))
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
    assert "vendor" in error
    assert str(missing) in error
    assert not (tmp_path / "build" / flow / "simulator-invoked").exists()


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
@pytest.mark.parametrize("language", ["verilog", "vhdl", "header"])
def test_cocotb_environment_reaches_fake_simulator(tmp_path, monkeypatch, flow, flow_class, language):
    hdl = "top.vhd" if language == "vhdl" else "top.sv"
    (tmp_path / hdl).write_text("module top; endmodule\n" if language == "verilog" else "entity top is end;\n")
    if language == "header":
        (tmp_path / hdl).write_text('`include "top.svh"\n')
        (tmp_path / "top.svh").write_text("module top; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        f"#%SimplAPI=1.0\ntop: top test_top\nfiles: [{hdl}, {'top.svh, ' if language == 'header' else ''}test_top.py]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    lib = tmp_path / "libcocotb.so"
    lib.touch()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vopt", "vsim", "vdir", "cocotb-config"):
        tool = bindir / name
        if name == "cocotb-config":
            script = f'case "$1" in --lib-name-path|--libpython) echo "{lib}";; --python-bin) echo "{sys.executable}";; --pygpi-entry-point) echo entry;; esac'
        elif name == "qrun":
            script = 'if [ "$1" = "-version" ]; then echo "qrun 2024.1"; else printf "%s\\n" "$COCOTB_TEST_MODULES" "$COCOTB_TOPLEVEL" "$COCOTB_RANDOM_SEED" > cocotb.env; fi'
        elif name == "vsim":
            script = 'printf "%s\\n" "$COCOTB_TEST_MODULES" "$COCOTB_TOPLEVEL" "$COCOTB_RANDOM_SEED" > cocotb.env; printf "%s\\n" "$@" > simulator.args'
        else:
            script = ":"
        tool.write_text(f"#!/bin/sh\n{script}\n")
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
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--seed", "42"]
    )

    assert main() is None
    build = tmp_path / "build" / flow
    assert (build / "cocotb.env").read_text().splitlines() == ["test_top", "top", "42"]
    simulator_options = (build / ("project.qrun" if flow == "questasim" else "simulator.args")).read_text()
    assert ("-foreign" if language == "vhdl" else "-pli") in simulator_options
    assert str(lib) in simulator_options
    if language == "header":
        if flow == "questasim":
            assert str(tmp_path / "top.svh") not in simulator_options
        else:
            recipes = [line for line in (build / "Makefile").read_text().splitlines() if line.startswith("\t$(VLOG)")]
            assert all("top.svh" not in line for line in recipes)


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
@pytest.mark.parametrize("default_library", ["work", "custom"])
@pytest.mark.parametrize("mode", ["default", "qualified", "sole", "ambiguous"])
def test_cocotb_top_library_resolution(tmp_path, monkeypatch, capsys, flow, flow_class, default_library, mode):
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    (tmp_path / "top.vhd").write_text("entity top is end;\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "third.sv").write_text("module top; endmodule\n")
    (tmp_path / "glbl.sv").write_text("module glbl; endmodule\n")
    (tmp_path / "test_top.py").write_text("# cocotb test\n")
    lib = tmp_path / "libcocotb.so"
    lib.touch()
    other_library = "work" if default_library == "custom" else "other"
    declared_top = f"{other_library}.top" if mode == "qualified" else "top"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vopt", "vsim", "cocotb-config"):
        tool = bindir / name
        if name == "cocotb-config":
            script = f'case "$1" in --lib-name-path|--libpython) echo "{lib}";; --python-bin) echo "{sys.executable}";; --pygpi-entry-point) echo entry;; esac'
        elif name == "qrun":
            script = 'if [ "$1" = "-version" ]; then echo "qrun 2024.1"; else printf "%s\\n" "$COCOTB_TOPLEVEL" "$TOPLEVEL" > top.env; fi'
        elif name == "vopt":
            script = 'printf "%s\\n" "$@" > vopt.args'
        elif name == "vsim":
            script = 'printf "%s\\n" "$@" > simulator.args; printf "%s\\n" "$COCOTB_TOPLEVEL" "$TOPLEVEL" > top.env'
        else:
            script = ":"
        tool.write_text(f"#!/bin/sh\n{script}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            default = Library(default_library)
            project.defaultDesign.defaultLibrary = default
            project.defaultDesign.toplevels = [declared_top, "test_top", "glbl"]
            root = Fileset("root", library=default)
            if mode in ("default", "qualified"):
                root.add_file(VhdlFile(tmp_path / "top.vhd"))
            root.add_file(CocotbPythonFile(tmp_path / "test_top.py"))
            root.add_file(SystemVerilogFile(tmp_path / "glbl.sv"))
            other = Fileset("other", library=Library(other_library))
            other.add_file(SystemVerilogFile(tmp_path / "top.sv"))
            root.add_fileset(other)
            if mode == "ambiguous":
                third = Fileset("third", library=Library("third"))
                third.add_file(SystemVerilogFile(tmp_path / "third.sv"))
                root.add_fileset(third)
            return root

    seen = []

    class Observe(Generator):
        def run(self, context, config, project, flow_info, generator_dir):
            seen.append(project)

    classes = {"parser": Inputs, "observe": Observe, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow])

    assert main() == (1 if mode == "ambiguous" else None)
    if mode == "ambiguous":
        assert "ambiguous" in capsys.readouterr().err.lower()
        return
    artifact = tmp_path / "build" / flow / ("project.qrun" if flow == "questasim" else "simulator.args")
    assert ("-foreign" if mode == "default" else "-pli") in artifact.read_text()
    build = tmp_path / "build" / flow
    expected_top = f"{default_library if mode == 'default' else other_library}.top"
    if flow == "questasim":
        assert f"-top {expected_top}" in artifact.read_text().splitlines()
        assert "-top glbl" in artifact.read_text().splitlines()
    else:
        assert expected_top in (build / "vopt.args").read_text().splitlines()
        assert "glbl" in (build / "vopt.args").read_text().splitlines()
    assert (build / "top.env").read_text().splitlines() == [declared_top, declared_top]
    assert seen[0].top_levels == [declared_top, "test_top", "glbl"]


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
def test_memory_staging_does_not_overwrite_declared_inputs(tmp_path, monkeypatch, flow, flow_class):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "input").mkdir()
    (tmp_path / "input/image.hex").write_text("source\n")
    build = tmp_path / "build" / flow
    build.mkdir(parents=True)
    protected = build / "image.hex"
    protected.write_text("protected\n")
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, input/image.hex, build/{flow}/image.hex]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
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
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "generate"]
    )

    assert main() == 1
    assert protected.read_text() == "protected\n"


@pytest.mark.parametrize(
    "flow,flow_class,output", [("questasim", QuestaSimFlow, "project.qrun"), ("modelsim", ModelSimFlow, "Makefile")]
)
@pytest.mark.parametrize("alias", ["dangling", "symlink", "hardlink"])
def test_generated_output_cannot_alias_future_memory_destination(
    tmp_path, monkeypatch, flow, flow_class, output, alias
):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    memory = tmp_path / "image.hex"
    memory.write_text("01\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, image.hex]\n")
    build = tmp_path / "build" / flow
    build.mkdir(parents=True)
    staged = build / "image.hex"
    if alias != "dangling":
        staged.write_text("previous output\n")
    if alias == "hardlink":
        os.link(staged, build / output)
    else:
        (build / output).symlink_to("image.hex")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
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
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "generate"]
    )

    assert main() == 1
    assert memory.read_text() == "01\n"
    if alias == "dangling":
        assert not staged.exists()
    else:
        assert staged.read_text() == "previous output\n"
    assert (build / output).is_symlink() == (alias != "hardlink")


@pytest.mark.parametrize(
    "flow,flow_class,output,other",
    [("questasim", QuestaSimFlow, "project.qrun", "vsim-run.do"), ("modelsim", ModelSimFlow, "Makefile", "run.do")],
)
def test_generated_scripts_cannot_alias_one_another(tmp_path, monkeypatch, flow, flow_class, output, other):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    build = tmp_path / "build" / flow
    build.mkdir(parents=True)
    (build / output).symlink_to(other)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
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
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "generate"]
    )

    assert main() == 1
    assert (build / output).is_symlink()
    assert not (build / other).exists()


def test_modelsim_compile_stamp_cannot_alias_memory_destination(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "image.hex").write_text("01\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, image.hex]\n")
    build = tmp_path / "build/modelsim"
    build.mkdir(parents=True)
    (build / ".simplhdl-compile-0").symlink_to("image.hex")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "modelsim": ModelSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "modelsim", "--step", "compile"],
    )

    assert main() == 1
    assert not (build / "image.hex").exists()
    assert (build / ".simplhdl-compile-0").is_symlink()


@pytest.mark.parametrize(
    "flow,flow_class,output",
    [("questasim", QuestaSimFlow, "project.qrun"), ("modelsim", ModelSimFlow, "Makefile")],
)
@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_generated_simulation_output_does_not_overwrite_declared_source(
    tmp_path, monkeypatch, flow, flow_class, output, alias
):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    build = tmp_path / "build" / flow
    build.mkdir(parents=True)
    protected = build / output
    source = protected if alias == "direct" else tmp_path / "protected.txt"
    source.write_text("protected source\n")
    if alias == "symlink":
        protected.symlink_to(source)
    elif alias == "hardlink":
        os.link(source, protected)
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, {source.relative_to(tmp_path)}]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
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
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "generate"]
    )

    assert main() == 1
    assert protected.read_text() == "protected source\n"
    assert source.read_text() == "protected source\n"


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
@pytest.mark.parametrize("mode", ["copy", "self", "conflict"])
def test_modelsim_ini_is_copied_safely(tmp_path, monkeypatch, flow, flow_class, mode):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    build = tmp_path / "build" / flow
    build.mkdir(parents=True)
    protected = build / "modelsim.ini"
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    source = inputs / "modelsim.ini"
    source.write_text("source ini\n")
    if mode in ("self", "conflict"):
        protected.write_text("protected ini\n")
    files = f"build/{flow}/modelsim.ini" if mode == "self" else "inputs/modelsim.ini"
    if mode == "conflict":
        files = f"build/{flow}/modelsim.ini, {files}"
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, {files}]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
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
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--step", "generate"]
    )

    assert main() == (1 if mode == "conflict" else None)
    assert protected.read_text() == ("source ini\n" if mode == "copy" else "protected ini\n")
    assert source.read_text() == "source ini\n"


def test_modelsim_recompiles_after_project_settings_change(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\ndefines: {FEATURE: 1}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$(basename "$0")" = vlog ]; then printf "%s\\n" "$*" >> compiles; fi\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "modelsim": ModelSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "modelsim", "--step", "compile"],
    )

    for value in (1, 2):
        spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\ndefines: {{FEATURE: {value}}}\n")
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        assert main() is None
    lines = (tmp_path / "build/modelsim/compiles").read_text().splitlines()
    assert len(lines) == 2
    assert "FEATURE=1" in lines[0]
    assert "FEATURE=2" in lines[1]


def test_modelsim_compiles_inputs_with_spaces_in_paths(tmp_path, monkeypatch):
    project_dir = tmp_path / "design with spaces"
    project_dir.mkdir()
    (project_dir / "top file.sv").write_text("module top; endmodule\n")
    spec = project_dir / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top file.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$(basename "$0")" = vlog ]; then printf "%s\\n" "$@" > compile.args; fi\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "modelsim": ModelSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "modelsim", "--step", "compile"],
    )

    assert main() is None
    assert str(project_dir / "top file.sv") in (tmp_path / "build/modelsim/compile.args").read_text().splitlines()


def test_questasim_quotes_include_paths_with_spaces(tmp_path, monkeypatch):
    project_dir = tmp_path / "design with spaces"
    project_dir.mkdir()
    (project_dir / "top.sv").write_text("module top; endmodule\n")
    (project_dir / "defs.vh").write_text("`define A 1\n")
    spec = project_dir / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [defs.vh, top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    qrun = bindir / "qrun"
    qrun.write_text('#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; fi\n')
    qrun.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "questasim": QuestaSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "questasim", "--step", "generate"],
    )

    assert main() is None
    command_file = (tmp_path / "build/questasim/project.qrun").read_text()
    assert f'+incdir+"{project_dir}"' in command_file


def test_modelsim_plain_simulation_ignores_stale_legacy_cocotb_makefile(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    build = tmp_path / "build/modelsim"
    build.mkdir(parents=True)
    (build / "cocotb.mk").write_text("export COCOTB_TEST_MODULES := stale_test\nCOCOTB_FLAGS := -stale\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlib", "vmap", "vcom", "vlog", "vopt", "vsim"):
        tool = bindir / name
        tool.write_text(
            '#!/bin/sh\nif [ "$(basename "$0")" = vsim ]; then '
            'printf "%s\\n" "${COCOTB_TEST_MODULES-unset}" "$*" > simulator.env; fi\n'
        )
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.delenv("COCOTB_TEST_MODULES", raising=False)
    monkeypatch.delenv("COCOTB_FLAGS", raising=False)
    classes = {"simplhdl_parser": SimplHdlParser, "modelsim": ModelSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "modelsim"])

    assert main() is None
    environment = (build / "simulator.env").read_text().splitlines()
    assert environment[0] == "unset"
    assert "-stale" not in environment[1]


def test_modelsim_updates_external_library_mapping_on_rebuild(tmp_path, monkeypatch):
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    paths = [tmp_path / "vendor1", tmp_path / "vendor2"]
    for path in paths:
        path.mkdir()
        (path / "top.sv").write_text("module top; endmodule\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("vlib", "vmap", "vcom", "vlog", "vsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nif [ "$(basename "$0")" = vmap ]; then printf "%s\\n" "$*" >> maps; fi\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    current = [paths[0]]

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_toplevel("top")
            project.defaultDesign.add_library(Library("vendor", current[0], external=True))
            fileset = Fileset(f"inputs-{current[0].name}")
            fileset.add_file(SystemVerilogFile(current[0] / "top.sv"))
            return fileset

    classes = {"parser": Inputs, "modelsim": ModelSimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "modelsim", "--step", "compile"],
    )
    for path in paths:
        current[0] = path
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        assert main() is None
    maps = (tmp_path / "build/modelsim/maps").read_text()
    assert f"vendor {paths[0]}" in maps
    assert f"vendor {paths[1]}" in maps


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
def test_elaborate_and_existing_options_reach_fake_tools(tmp_path, monkeypatch, flow, flow_class):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vopt", "vsim"):
        tool = bindir / name
        tool.write_text(
            '#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; '
            'else printf "%s %s\\n" "$(basename "$0")" "$*" >> events; fi\n'
        )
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
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            flow,
            "--step",
            "elaborate",
            "--seed",
            "19",
            "--wavedump",
            "vcd",
            "--timescale",
            "10ns/10fs",
            "--debug",
            "--vlog-args=-custom-vlog",
            "--vopt-args=-custom-vopt",
            "--vsim-args=-custom-vsim",
        ],
    )

    assert main() is None
    build = tmp_path / "build" / flow
    artifact = (build / ("project.qrun" if flow == "questasim" else "Makefile")).read_text()
    for value in ("-sv_seed 19", "10ns/10fs", "-t fs", "+acc", "-custom-vlog", "-custom-vopt", "-custom-vsim"):
        assert value in artifact
    assert "vcd file vsim.vcd" in (build / ("vsim-run.do" if flow == "questasim" else "run.do")).read_text()
    events = (build / "events").read_text()
    if flow == "questasim":
        assert "-optimize" in events
    else:
        assert "vopt " in events
        assert "vsim " not in events


@pytest.mark.parametrize("flow,flow_class", [("questasim", QuestaSimFlow), ("modelsim", ModelSimFlow)])
def test_project_hooks_receive_simulation_seed(tmp_path, monkeypatch, flow, flow_class):
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("qrun", "vlib", "vmap", "vcom", "vlog", "vopt", "vsim", "before", "after"):
        tool = bindir / name
        tool.write_text(
            '#!/bin/sh\nif [ "$1" = "-version" ]; then echo "qrun 2024.1"; '
            'elif [ "$(basename "$0")" = before ] || [ "$(basename "$0")" = after ]; '
            'then printf "%s %s\\n" "$(basename "$0")" "$RANDOM_SEED" >> hooks; fi\n'
        )
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.delenv("RANDOM_SEED", raising=False)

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

    classes = {"parser": Inputs, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow, "--seed", "17"]
    )

    assert main() is None
    assert (tmp_path / "build" / flow / "hooks").read_text().splitlines() == ["before 17", "after 17"]
