from __future__ import annotations

import logging
import os
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Parser
from simplhdl.plugin import SimulationFlow
from simplhdl.plugin.flow import FlowBase, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_encrypt.encrypt.encryptflow import EncryptFlow
from simplhdl_icarus.icarusflow import IcarusFlow
from simplhdl_jinja2.jinja2 import Jinja2Generator
from simplhdl_modelsim.modelsim.modelsimflow import ModelSimFlow
from simplhdl_modelsim.resources.templates import modelsim as modelsimtemplates
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_quartus.quartusdse.quartusdseflow import QuartusDseFlow
from simplhdl_quartus.quartusexport.quartusexportflow import QuartusExportFlow
from simplhdl_questasim.questasim.questasimflow import QuestaSimFlow
from simplhdl_vivado.xsim.xsimflow import XsimFlow


class LegacySimulation(SimulationFlow):
    """Exercise the legacy simulation workflow through the normal CLI."""

    @classmethod
    def parse_args(cls, subparsers):
        parser = subparsers.add_parser("modelsim")
        parser.add_argument("--step", default="compile")
        parser.add_argument("--seed", type=int, default=1)

    def __init__(self, name, args, project, builddir):
        super().__init__(name, args, project, builddir)
        self.templates = modelsimtemplates

    def get_globals(self):
        values = super().get_globals()
        values.update(vmap_args="", vcom_args="", vlog_args="", vopt_args="", vsim_args="", wavedump=None)
        return values

    def get_project_templates(self, environment):
        return [
            environment.get_template(name) for name in ("Makefile.j2", "project.mk.j2", "modelsim.tcl.j2", "run.do.j2")
        ]

    def get_cocotb_templates(self, environment):
        return []

    def fileset_verilog_args(self, fileset):
        return f"-work {fileset.library.name}"

    def fileset_systemverilog_args(self, fileset):
        return f"-sv -work {fileset.library.name}"

    def fileset_vhdl_args(self, fileset):
        return f"-2008 -work {fileset.library.name}"

    def is_tool_setup(self):
        pass

    def execute(self, step):
        pass


def configure_cli(tmp_path, monkeypatch, flow, *, parser=SimplHdlParser, flow_class=None):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in (
        "iverilog",
        "xvlog",
        "xvhdl",
        "xsim",
        "vlog",
        "vcom",
        "vsim",
        "vlib",
        "vmap",
        "vdir",
        "encrypt_1735",
        "quartus",
        "quartus_sh",
        "quartus_dse",
    ):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    qrun = bindir / "qrun"
    qrun.write_text("#!/bin/sh\necho 'qrun 2024.1'\n")
    qrun.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    classes = {
        "simplhdl_parser": parser,
        "jinja2": Jinja2Generator,
        flow: flow_class
        or {
            "icarus": IcarusFlow,
            "xsim": XsimFlow,
            "modelsim": ModelSimFlow,
            "encrypt": EncryptFlow,
            "questasim": QuestaSimFlow,
            "quartus-dse": QuartusDseFlow,
            "quartus-export": QuartusExportFlow,
        }[flow],
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)


@pytest.mark.parametrize("graph_name", ["files.png", "filesets.png"])
@pytest.mark.parametrize("alias", ["dangling-symlink", "symlink", "hardlink"])
def test_questasim_info_rejects_graph_aliasing_flow_log(tmp_path, monkeypatch, capsys, graph_name, alias):
    build = tmp_path / "_build/questasim"
    build.mkdir(parents=True)
    log = build / "simplhdl.log"
    graph = build / graph_name
    if alias != "dangling-symlink":
        log.write_text("old log\n")
    if alias == "hardlink":
        os.link(log, graph)
    else:
        graph.symlink_to(log.name)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    configure_cli(tmp_path, monkeypatch, "questasim")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", "questasim", "--info"])

    assert main() == 1
    error = capsys.readouterr().err.lower()
    assert "graph" in error and "simplhdl.log" in error
    assert not log.read_bytes().startswith(b"\x89PNG")
    assert not (build / ("filesets.png" if graph_name == "files.png" else "files.png")).exists()


@pytest.mark.parametrize("alias", ["dangling-symlink", "symlink", "hardlink"])
def test_questasim_info_rejects_aliasing_graph_destinations(tmp_path, monkeypatch, capsys, alias):
    build = tmp_path / "_build/questasim"
    build.mkdir(parents=True)
    first, second = build / "files.png", build / "filesets.png"
    if alias != "dangling-symlink":
        first.write_text("previous output\n")
    if alias == "hardlink":
        os.link(first, second)
    else:
        second.symlink_to(first.name)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    configure_cli(tmp_path, monkeypatch, "questasim")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", "questasim", "--info"])

    assert main() == 1
    error = capsys.readouterr().err.lower()
    assert "files.png" in error and "filesets.png" in error
    if alias == "dangling-symlink":
        assert not first.exists() and second.is_symlink()
    else:
        assert first.read_text() == second.read_text() == "previous output\n"


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
@pytest.mark.parametrize("name", ["simplhdl_iverilog_dump.v", "Makefile", "cmds.f", "sources.mk"])
def test_icarus_rejects_template_output_overwriting_declared_source(tmp_path, monkeypatch, capsys, alias, name):
    destination = tmp_path / "_build/icarus" / name
    destination.parent.mkdir(parents=True)
    destination.write_text("module protected; endmodule\n")
    source = destination if alias == "direct" else tmp_path / "protected.sv"
    if alias == "symlink":
        source.symlink_to(destination)
    elif alias == "hardlink":
        os.link(destination, source)
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "project.yml").write_text(
        f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2, {source.relative_to(tmp_path)}]\n"
    )
    configure_cli(tmp_path, monkeypatch, "icarus")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", "icarus", "--step", "generate"])

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert source.read_text() == destination.read_text() == "module protected; endmodule\n"
    if name != "Makefile":
        assert not (destination.parent / "Makefile").exists()
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_legacy_flow_log_cannot_overwrite_declared_source(tmp_path, monkeypatch, caplog, alias):
    destination = tmp_path / "_build/modelsim/simplhdl.log"
    destination.parent.mkdir(parents=True)
    destination.write_text("module protected; endmodule\n")
    source = destination if alias == "direct" else tmp_path / "protected.sv"
    if alias == "symlink":
        source.symlink_to(destination)
    elif alias == "hardlink":
        os.link(destination, source)
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text(
        f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, {source.relative_to(tmp_path)}]\n"
    )
    configure_cli(tmp_path, monkeypatch, "modelsim", flow_class=LegacySimulation)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", "modelsim", "--step", "compile"])

    assert main() == 1
    assert "overwrite" in caplog.text.lower()
    assert source.read_text() == destination.read_text() == "module protected; endmodule\n"


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
@pytest.mark.parametrize("name", ["Makefile", "project.mk", "dependencies.mk", "filesets.hash"])
def test_legacy_simulation_outputs_cannot_overwrite_declared_source(tmp_path, monkeypatch, caplog, alias, name):
    destination = tmp_path / "_build/modelsim" / name
    destination.parent.mkdir(parents=True)
    destination.write_text("module protected; endmodule\n")
    source = destination if alias == "direct" else tmp_path / "protected.sv"
    if alias == "symlink":
        source.symlink_to(destination)
    elif alias == "hardlink":
        os.link(destination, source)
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "project.yml").write_text(
        f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2, {source.relative_to(tmp_path)}]\n"
    )
    configure_cli(tmp_path, monkeypatch, "modelsim", flow_class=LegacySimulation)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", "modelsim", "--step", "compile"])

    assert main() == 1
    assert "overwrite" in caplog.text.lower()
    assert source.read_text() == destination.read_text() == "module protected; endmodule\n"
    if name != "Makefile":
        assert not (destination.parent / "Makefile").exists()


@pytest.mark.parametrize("alias", ["direct", "hardlink"])
@pytest.mark.parametrize("name", ["project.qrun", "vsim-run.do", "modelsim.tcl", "visualizer.tcl"])
def test_questasim_templates_cannot_overwrite_declared_source(tmp_path, monkeypatch, capsys, alias, name):
    destination = tmp_path / "_build/questasim" / name
    destination.parent.mkdir(parents=True)
    destination.write_text("protected source\n")
    source = destination if alias == "direct" else tmp_path / "protected.sv"
    if alias == "hardlink":
        os.link(destination, source)
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "project.yml").write_text(
        f"#%SimplAPI=1.0\ntop: top\nfiles: [top.sv.j2, {source.relative_to(tmp_path)}]\n"
    )
    configure_cli(tmp_path, monkeypatch, "questasim")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", "questasim", "--step", "generate"])

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert source.read_text() == destination.read_text() == "protected source\n"
    if name != "project.qrun":
        assert not (destination.parent / "project.qrun").exists()


@pytest.mark.parametrize("used", [False, True])
def test_legacy_simulator_preflights_only_generated_fileset_outputs(tmp_path, monkeypatch, caplog, used):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    configure_cli(tmp_path, monkeypatch, "modelsim", flow_class=LegacySimulation)
    make = tmp_path / "bin/make"
    make.write_text("#!/bin/sh\nexit 0\n")
    make.chmod(0o755)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", "modelsim", "--step", "compile"])
    assert main() is None
    build = tmp_path / "_build/modelsim"
    (systemverilog,) = build.glob("*-systemverilog.fileset")
    destination = (
        systemverilog if used else systemverilog.with_name(systemverilog.name.replace("-systemverilog", "-vhdl"))
    )
    destination.write_text("module protected; endmodule\n")
    source = tmp_path / "protected.sv"
    os.link(destination, source)
    spec.write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv, protected.sv]\n")
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)

    assert main() == (1 if used else None)
    if used:
        assert "overwrite" in caplog.text.lower()
    assert source.read_text() == destination.read_text() == "module protected; endmodule\n"


@pytest.mark.parametrize("self_copy", [False, True])
def test_legacy_simulation_memory_copy_respects_declared_sources(tmp_path, monkeypatch, caplog, self_copy):
    build = tmp_path / "_build/modelsim"
    build.mkdir(parents=True)
    destination = build / "image.hex"
    destination.write_text("protected\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    if not self_copy:
        (tmp_path / "inputs").mkdir()
        (tmp_path / "inputs/image.hex").write_text("input\n")
    names = "top.sv, _build/modelsim/image.hex" + ("" if self_copy else ", inputs/image.hex")
    (tmp_path / "project.yml").write_text(f"#%SimplAPI=1.0\ntop: top\nfiles: [{names}]\n")
    configure_cli(tmp_path, monkeypatch, "modelsim", flow_class=LegacySimulation)
    make = tmp_path / "bin/make"
    make.write_text("#!/bin/sh\nexit 0\n")
    make.chmod(0o755)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", "modelsim", "--step", "compile"])

    assert main() == (None if self_copy else 1)
    if not self_copy:
        assert "memory" in caplog.text.lower()
        assert (tmp_path / "inputs/image.hex").read_text() == "input\n"
    assert destination.read_text() == "protected\n"


@pytest.mark.parametrize("flow", ["icarus", "xsim"])
def test_output_root_symlink_nested_in_search_directory_is_safe(tmp_path, monkeypatch, flow):
    search = tmp_path / "inputs"
    search.mkdir()
    output = search / "build"
    output.mkdir()
    (tmp_path / "build-link").symlink_to(output, target_is_directory=True)
    template = search / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(search, file_type="hdlsearchpath", usage="simulation")
                fileset.add_file(template)
                project.top_levels = ["top"]

    configure_cli(tmp_path, monkeypatch, flow, parser=Inputs)
    make = tmp_path / "bin/make"
    make.write_text("#!/bin/sh\nexit 0\n")
    make.chmod(0o755)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            "-o",
            "build-link",
            flow,
            "--step",
            "generate" if flow == "icarus" else "compile",
        ],
    )

    assert main() is None
    assert (output / flow / "jinja2/top.sv").read_text() == "module top; endmodule"
    assert (output / flow / ("simplhdl_iverilog_dump.v" if flow == "icarus" else "Makefile")).is_file()
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


def test_repeated_legacy_flow_runs_write_one_log_record_per_run(tmp_path, monkeypatch):
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: []\n")

    class LogFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("logflow")

        def run(self):
            logging.getLogger(__name__).warning("unique flow log record")

    classes = {"simplhdl_parser": SimplHdlParser, "logflow": LogFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "logflow"])
    for _ in range(2):
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        assert main() is None
        text = (tmp_path / "_build/logflow/simplhdl.log").read_text()
        assert text.count("unique flow log record") == 1


@pytest.mark.parametrize("flow", ["encrypt", "questasim"])
def test_nested_inspection_leaves_no_flow_log_handler_after_cli_returns(tmp_path, monkeypatch, flow):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\ntop: top\nfiles: [top.sv]\n")
    configure_cli(tmp_path, monkeypatch, flow)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", flow, "--info"])

    assert main() is None
    log = tmp_path / "_build" / flow / "simplhdl.log"
    before = log.read_text()
    logging.getLogger(__name__).warning("unrelated message after flow")
    assert log.read_text() == before


def test_failed_flow_construction_does_not_leave_log_handler(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv]\n")
    configure_cli(tmp_path, monkeypatch, "encrypt")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", "encrypt", "--inplace", "--no-encrypt"])

    assert main() == 1
    log = tmp_path / "_build/encrypt/simplhdl.log"
    before = log.read_text()
    assert "Both --inplace and --no-encrypt" in before
    logging.getLogger(__name__).warning("unrelated message after failed flow")
    assert log.read_text() == before


@pytest.mark.parametrize("flow", ["quartus-dse", "quartus-export"])
def test_nested_quartus_flow_closes_log_after_cli_returns(tmp_path, monkeypatch, flow):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "other.sv").write_text("module other; endmodule\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, other.sv]\n"
    )
    configure_cli(tmp_path, monkeypatch, flow)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", "project.yml", flow])

    assert main() is None
    log = tmp_path / "_build" / flow / "simplhdl.log"
    before = log.read_text()
    logging.getLogger(__name__).warning("unrelated message after quartus flow")
    assert log.read_text() == before
