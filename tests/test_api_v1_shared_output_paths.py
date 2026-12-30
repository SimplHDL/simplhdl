from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_jinja2.jinja2 import Jinja2Generator
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_vivado.xsim.xsimflow import XsimFlow


@pytest.mark.parametrize("output_args, root", [([], "_build"), (["-o", "relative-build"], "relative-build")])
@pytest.mark.parametrize("inspect", [False, True])
def test_xsim_generated_input_with_relative_output_root(tmp_path, monkeypatch, capsys, output_args, root, inspect):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("xvlog", "xvhdl", "xsim"):
        tool = bindir / name
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > tool.args\n')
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
    command = ["info", "--flow", "xsim", "--generate", "--files"] if inspect else ["xsim", "--step", "compile"]
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), *output_args, *command])

    assert main() is None
    build = tmp_path / root / ("info/xsim" if inspect else "xsim")
    generated = build / "jinja2/top.sv"
    assert generated.read_text() == "module top; endmodule"
    if inspect:
        assert str(generated) in capsys.readouterr().out.replace("\n", "")
    else:
        assert (build / "tool.args").exists()
        assert any(str(generated) in file.read_text() for file in build.glob("*.fileset"))
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"
