from __future__ import annotations

import os
import sys
from dataclasses import FrozenInstanceError
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.attributes import Library
from simplhdl.project.files import SystemVerilogFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl.project.project import ProjectError
from simplhdl_icarus.icarusflow import IcarusFlow


def test_v1_parser_can_set_default_library_for_a_flow(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    default_source = tmp_path / "default.sv"
    override_source = tmp_path / "override.sv"
    default_source.write_text("module default_top; endmodule\n")
    override_source.write_text("module override_top; endmodule\n")
    observed = []

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.set_library("work")
                project.set_library("dut", path=tmp_path / "dut_lib")
                project.default_library = "dut"
                project.add_fileset("default").add_file(default_source)
                project.add_fileset("override", library="other").add_file(override_source)

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"inspection"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append((project.default_library, {file.path.name: file.library for file in project.files()}))
            assert next(library for library in project.libraries if library.name == "dut").path == tmp_path / "dut_lib"
            with pytest.raises(ProjectError, match="edit"):
                project.default_library = "outside"
            with project.edit():
                project.default_library = "created"
            created = next(library for library in project.libraries if library.name == "created")
            assert project.default_library == "created"
            assert created.path.name == "created" and not created.external

    classes = {"parser": Inputs, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert observed == [("dut", {"default.sv": "dut", "override.sv": "other"})]


@pytest.mark.parametrize("exists", [False, True])
def test_external_library_is_checked_before_simulation_tools(tmp_path, monkeypatch, capsys, exists):
    spec = tmp_path / "project.ext"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    missing = tmp_path / "precompiled"
    if exists:
        missing.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("iverilog", "vvp"):
        tool = bindir / name
        tool.write_text(f"#!/bin/sh\ntouch {tmp_path / name}.called\ntouch sim.vvp\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_toplevel("top")
            fileset = Fileset("inputs", library=Library("extlib", missing, external=True))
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

    result = main()
    error = capsys.readouterr().err
    if exists:
        assert result is None
        assert (tmp_path / "iverilog.called").exists()
        assert (tmp_path / "vvp.called").exists()
    else:
        assert result == 1
        assert "External library extlib" in error
        assert str(missing) in error
        assert not (tmp_path / "iverilog.called").exists()
        assert not (tmp_path / "vvp.called").exists()


def test_legacy_library_metadata_is_detached_and_shared_with_any_flow(tmp_path, monkeypatch):
    spec = tmp_path / "project.ext"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    missing = tmp_path / "precompiled"
    observed = []

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            fileset = Fileset("inputs", library=Library("extlib", missing, external=True))
            fileset.add_file(SystemVerilogFile(source))
            return fileset

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"inspection"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            before = project.libraries
            ext = next(lib for lib in before if lib.name == "extlib")
            assert (ext.path, ext.external) == (missing, True)
            with pytest.raises((AttributeError, FrozenInstanceError)):
                ext.path = tmp_path
            with project.edit():
                project.add_fileset("same", library="extlib")
                project.add_fileset("new", library="local")
                assert next(lib for lib in project.libraries if lib.name == "extlib") == ext
            after = project.libraries
            assert "local" not in {lib.name for lib in before}
            assert next(lib for lib in after if lib.name == "local").external is False
            assert next(lib for lib in after if lib.name == "local").path.name == "local"
            assert [file.path for file in project.files(view="source")] == [source]
            assert [file.path for file in project.files(view="active")] == [source]
            assert project.files()[0].library == "extlib"
            observed.append(True)

    classes = {"parser": Inputs, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert observed == [True]
