from __future__ import annotations

import os
import sys
from types import SimpleNamespace

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_chisel.chisel import ChiselGenerator
from simplhdl_peakrdl.systemrdl import PeakRdlGenerator


def test_chisel_and_peakrdl_share_model_order_and_provenance(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    rdl = tmp_path / "registers.rdl"
    rdl_text = "addrmap registers { reg { field { sw = rw; } value[31:0]; } control; };\n"
    rdl.write_text(rdl_text)
    chisel = tmp_path / "chisel"
    chisel.mkdir()
    sbt = chisel / "build.sbt"
    sbt.write_text("original chisel project")
    before = tmp_path / "before.sv"
    after = tmp_path / "after.sv"
    before.write_text("module before; endmodule\n")
    after.write_text("module after; endmodule\n")
    config = tmp_path / "config.toml"
    config.write_text("[plugins.generator.peakrdl_generator.html]\nenable = false\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_sbt = bin_dir / "sbt"
    fake_sbt.write_text('#!/bin/sh\nset -eu\necho changed > build.sbt\necho "module generated; endmodule" > Output.v\n')
    fake_sbt.chmod(0o755)
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs", library="custom")
                fileset.add_file(before)
                fileset.add_file(rdl)
                fileset.add_file(sbt, usage="simulation")
                fileset.add_file(after)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation", "implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert [ref.path.name for ref in project.files()] == [
                "before.sv",
                "registers_pkg.sv",
                "registers.sv",
                "registers.rdl",
                "build.sbt",
                "Output.v",
                "after.sv",
            ]
            package, module, generated = project.files(generated=True)
            assert [ref.file_type for ref in (package, module, generated)] == [
                "systemverilogfile",
                "systemverilogfile",
                "verilogfile",
            ]
            assert all(ref.library == "custom" and ref.fileset.name == "inputs" for ref in (package, module, generated))
            assert all(
                [item.path for item in ref.inputs] == [rdl] and not ref.inputs_complete for ref in (package, module)
            )
            assert [item.path for item in generated.inputs] == [sbt] and not generated.inputs_complete
            assert generated.usage == {"simulation"}
            assert project.validate_compile_plan(project.files(file_type="hdlfile")).can_continue
            assert [ref.path for ref in project.files(view="source")] == [before, rdl, sbt, after]
            observed.append(True)

    classes = {
        "parser": TestParser,
        "chisel_generator": ChiselGenerator,
        "peakrdl_generator": PeakRdlGenerator,
        "test": TestFlow,
    }
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", f"{bin_dir}:" + os.environ["PATH"])
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert observed == [True]
    assert sbt.read_text() == "original chisel project"
    assert rdl.read_text() == rdl_text
