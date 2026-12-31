from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import UNSET, Generator
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_jinja2.jinja2 import Jinja2Generator
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_vivado.xsim.xsimflow import XsimFlow


@pytest.mark.parametrize("named_target", [False, True])
@pytest.mark.parametrize("view", ["--files", "--filesets"])
def test_xsim_generated_inspection_uses_selected_context_and_declared_paths(
    tmp_path, monkeypatch, capsys, named_target, view
):
    actual = tmp_path / "actual.sv"
    actual.write_text("module actual; endmodule\n")
    declared = tmp_path / "rtl[bold].sv"
    declared.symlink_to(actual)
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    constraint = tmp_path / "timing.xdc"
    constraint.write_text("# implementation only\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top\nfiles: ['rtl[bold].sv', top.sv.j2, timing.xdc]\n"
        f"targets: {{show: 'info --flow xsim {view} --generate'}}\n"
    )
    output = tmp_path / "build"
    calls = tmp_path / "vendor-called"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\ntouch "{calls}"\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("COLUMNS", "32")
    monkeypatch.chdir(tmp_path)
    observed = []

    class Probe(Generator):
        @staticmethod
        def inspection_applies(flow):
            return False

        def run(self, context, config, project, flow, generator_dir):
            observed.append(
                (
                    context.cli.args.flow,
                    context.cli.args.step,
                    context.cli.args.seed,
                    context.cli.explicit("step"),
                    context.cli.explicit("infoflow"),
                    context.cli.explicit("outputdir"),
                    flow.categories,
                    flow.tools,
                    Path.cwd(),
                )
            )

    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "probe": Probe, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    invocation = ["run", "-t", "show"] if named_target else ["info", "--flow", "xsim", view, "--generate"]
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), *invocation])

    assert main() is None
    assert observed == [("xsim", "simulate", "1", UNSET, UNSET, output, {"simulation"}, {"xsim"}, tmp_path)]
    printed = capsys.readouterr().out
    source_view, active_view = printed.split("ACTIVE FILES:")
    assert str(declared) in source_view and str(template) in source_view
    assert str(declared) in active_view and str(actual) not in printed
    generated = output / "info/xsim/jinja2/top.sv"
    assert str(generated) in active_view
    assert str(constraint) not in active_view
    assert generated.read_text() == "module top; endmodule"
    assert (output / "info/files.png").is_file()
    assert not calls.exists()
    assert declared.is_symlink() and actual.read_text() == "module actual; endmodule\n"
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_xsim_inspection_graph_cannot_overwrite_project_source(tmp_path, monkeypatch, capsys, alias):
    output = tmp_path / "build"
    graph = output / "info/files.png"
    graph.parent.mkdir(parents=True)
    source = graph if alias == "direct" else tmp_path / "protected.dat"
    source.write_text("protected\n")
    if alias == "symlink":
        graph.symlink_to(source)
    elif alias == "hardlink":
        os.link(source, graph)
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2, {source.relative_to(tmp_path)}]\n")
    calls = tmp_path / "vendor-called"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\ntouch "{calls}"\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "info", "--flow", "xsim", "--files", "-g"]
    )

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert source.read_text() == graph.read_text() == "protected\n"
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"
    assert not calls.exists()


@pytest.mark.parametrize("alias", ["dangling-symlink", "symlink", "hardlink"])
def test_xsim_inspection_graph_cannot_alias_flow_log(tmp_path, monkeypatch, capsys, alias):
    output = tmp_path / "build"
    directory = output / "info"
    directory.mkdir(parents=True)
    log, graph = directory / "simplhdl.log", directory / "files.png"
    if alias != "dangling-symlink":
        log.write_text("old log\n")
    if alias == "hardlink":
        os.link(log, graph)
    else:
        graph.symlink_to(log.name)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    calls = tmp_path / "vendor-called"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\ntouch "{calls}"\n')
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
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "info", "--flow", "xsim", "--filesets"]
    )

    assert main() == 1
    error = capsys.readouterr().err.lower()
    assert "graph" in error and "simplhdl.log" in error
    assert not log.read_bytes().startswith(b"\x89PNG")
    assert not (directory / "filesets.png").exists()
    assert not calls.exists()


@pytest.mark.parametrize("named_target", [False, True])
@pytest.mark.parametrize("alias", ["symlink", "hardlink", "dangling", "reverse-dangling", "distinct"])
def test_xsim_single_graph_inspection_preserves_other_graph(tmp_path, monkeypatch, capsys, named_target, alias):
    output = tmp_path / "build"
    directory = output / "info"
    directory.mkdir(parents=True)
    graph, other = directory / "files.png", directory / "filesets.png"
    if alias in {"symlink", "hardlink", "distinct"}:
        other.write_text("existing graph\n")
    if alias == "hardlink":
        os.link(other, graph)
    elif alias in {"symlink", "dangling"}:
        graph.symlink_to(other.name)
    elif alias == "reverse-dangling":
        other.symlink_to(graph.name)
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2]\ntargets: {show: 'info --flow xsim --files --generate'}\n"
    )
    calls = tmp_path / "vendor-called"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvhdl", "xvlog", "xsim"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\ntouch "{calls}"\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    invocation = ["run", "-t", "show"] if named_target else ["info", "--flow", "xsim", "--files", "--generate"]
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), *invocation])

    assert main() == (None if alias == "distinct" else 1)
    if alias == "distinct":
        assert graph.read_bytes().startswith(b"\x89PNG")
        assert other.read_text() == "existing graph\n"
    else:
        error = capsys.readouterr().err.lower()
        assert "files.png" in error and "filesets.png" in error
        if alias in {"symlink", "hardlink"}:
            assert graph.read_text() == other.read_text() == "existing graph\n"
        else:
            assert not graph.exists() and not other.exists()
            assert (graph if alias == "dangling" else other).is_symlink()
    assert (output / "info/xsim/jinja2/top.sv").read_text() == "module top; endmodule"
    assert not calls.exists()
