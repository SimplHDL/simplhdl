from __future__ import annotations

import json
import os
import sys
from importlib.metadata import EntryPoint

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileType, Flow, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_encrypt.encrypt.encryptflow import EncryptFlow
from simplhdl_lint.lint.lintflow import LintFlow


def run_flow(tmp_path, monkeypatch, parser, flow_name, flow, args, generator=None):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    classes = {"parser": parser, flow_name: flow}
    if generator:
        classes["generator"] = generator
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow_name, *args]
    )
    return main()


def fake_tools(tmp_path, monkeypatch, names):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "tools.log"
    for name in names:
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >> "{log}"\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    return log


def test_lint_lifecycle_uses_shared_types_and_fix_option(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["verible-verilog-lint", "vsg", "black"])
    sv, vhdl, py = (tmp_path / name for name in ("source.custom", "source.vhd", "test.py"))
    for source in (sv, vhdl, py):
        source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("custom.sv", parents=["systemverilogfile"]))
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(sv, file_type="custom.sv")
                fileset.add_file(vhdl, file_type="vhdlfile")
                fileset.add_file(py, file_type="cocotbpythonfile")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert context.cli.args.fix is True
            assert flow.categories == {"default"}

    assert run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, ["--fix"], TestGenerator) is None
    calls = log.read_text().splitlines()
    assert any(
        line.startswith("verible-verilog-lint ") and "--autofix=inplace" in line and str(sv) in line for line in calls
    )
    assert any(line.startswith("vsg ") and "--fix" in line for line in calls)
    assert f"black {py}" in calls
    files = json.loads((tmp_path / "build/lint/files.json").read_text())
    assert files["file_list"] == [str(vhdl)]


def test_encrypt_lifecycle_uses_type_and_encrypt_property(tmp_path, monkeypatch):
    assert issubclass(EncryptFlow, Flow)
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    protected = tmp_path / "protected.custom"
    plain = tmp_path / "plain.vhd"
    protected.write_text("protected source")
    plain.write_text("plain source")
    out = tmp_path / "output"

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("custom.sv", parents=["systemverilogfile"]))
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(protected, file_type="custom.sv")
                ref = fileset.add_file(plain, file_type="vhdlfile")
                project.update_file(ref, properties={"encrypt": False})

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert flow.categories == {"implementation"}
            assert flow.tools == {"quartus"}

    assert (
        run_flow(
            tmp_path,
            monkeypatch,
            TestParser,
            "encrypt",
            EncryptFlow,
            ["--vendors", "mentor", "--outputdir", str(out)],
            TestGenerator,
        )
        is None
    )
    assert log.read_text().splitlines() == [
        f"encrypt_1735 {protected} --language systemverilog --quartus --simulation=mentor -of {out / 'protected.customp'}"
    ]
    assert (out / "plain.vhdp").read_text() == "plain source"


def test_lint_explicit_files_and_environment_configs(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["verible-verilog-lint", "vsg", "flake8"])
    sv, vhdl, py = (tmp_path / name for name in ("manual.sv", "manual.vhd", "manual.py"))
    for source in (sv, vhdl, py):
        source.write_text("source")
    verible_rules = tmp_path / "verible rules.cfg"
    vsg_rules = tmp_path / "vsg rules.yml"
    flake_config = tmp_path / "flake8.cfg"
    for config in (verible_rules, vsg_rules, flake_config):
        config.write_text("config")
    monkeypatch.setenv("SIMPLHDL_VERIBLE_CONFIG", str(verible_rules))
    monkeypatch.setenv("SIMPLHDL_VSG_CONFIG", str(vsg_rules))
    monkeypatch.setenv("SIMPLHDL_FLAKE8_CONFIG", str(flake_config))

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs")

    assert (
        run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, ["--files", str(sv), str(vhdl), str(py)]) is None
    )
    calls = log.read_text().splitlines()
    assert any(
        line.startswith("verible-verilog-lint ") and str(verible_rules) in line and str(sv) in line for line in calls
    )
    assert any(line.startswith("vsg ") and str(vsg_rules) in line and str(vhdl) in line for line in calls)
    assert f"flake8 {py}" in calls
    assert (tmp_path / "build/lint/setup.cfg").read_text() == "config"


def test_encrypt_no_encrypt_copies_sources_with_normal_names(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "design.v"
    source.write_text("source")
    out = tmp_path / "output"

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="verilogfile")

    assert (
        run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--no-encrypt", "--outputdir", str(out)])
        is None
    )
    assert (out / "design.v").read_text() == "source"
    assert not log.exists()


def test_encrypt_inplace_preserves_source(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "design.v"
    source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="verilogfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--inplace"]) is None
    assert "-of " + str(tmp_path / "design.vp") in log.read_text()
    assert source.read_text() == "source"


def test_encrypt_rejects_conflicting_options_before_generation(tmp_path, monkeypatch):
    calls = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            calls.append(True)

    assert (
        run_flow(
            tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--inplace", "--no-encrypt"], TestGenerator
        )
        == 1
    )
    assert not calls
