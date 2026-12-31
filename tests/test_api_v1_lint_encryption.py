from __future__ import annotations

import json
import os
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileType, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorBase, GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.attributes import Library
from simplhdl.project.files import SystemVerilogFile, VhdlFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl_encrypt.encrypt.encryptflow import EncryptFlow, encrypt
from simplhdl_lint.flake8.flake8flow import Flake8Flow
from simplhdl_lint.lint.lintflow import LintFlow
from simplhdl_lint.verible.veribleflow import VeribleFlow
from simplhdl_lint.vsg.vsgflow import VsgFlow


def run_flow(tmp_path, monkeypatch, parser, flow_name, flow, args, generator=None, cli_flow=None):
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
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), cli_flow or flow_name, *args]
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


@pytest.mark.parametrize("reverse", [False, True])
def test_encrypt_rejects_flattened_source_collision_before_writing(tmp_path, monkeypatch, reverse):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    first, second = tmp_path / "a/x.v", tmp_path / "b/x.v"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text("first source")
    second.write_text("second source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                declarations = [(first, "simulation"), (second, "implementation")]
                for path, usage in reversed(declarations) if reverse else declarations:
                    fileset.add_file(path, file_type="verilogfile", usage=[usage])

    assert (
        run_flow(
            tmp_path,
            monkeypatch,
            TestParser,
            "encrypt",
            EncryptFlow,
            ["--no-encrypt", "--outputdir", str(second.parent)],
        )
        == 1
    )
    assert first.read_text() == "first source"
    assert second.read_text() == "second source"
    assert not log.exists()


@pytest.mark.parametrize("artifact", ["rules.cfg", "files.json", "rules.yml", "setup.cfg"])
@pytest.mark.parametrize("fix", [False, True])
def test_lint_rejects_auxiliary_output_colliding_with_source_before_tools(tmp_path, monkeypatch, artifact, fix):
    log = fake_tools(tmp_path, monkeypatch, ["verible-verilog-lint", "vsg", "flake8", "black"])
    source = tmp_path / "build/lint" / artifact
    source.parent.mkdir(parents=True)
    source.write_text("original source")
    vhdl = tmp_path / "source.vhd"
    vhdl.write_text("vhdl source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source)
                fileset.add_file(vhdl, file_type="vhdlfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, ["--fix"] if fix else []) == 1
    assert source.read_text() == "original source"
    assert vhdl.read_text() == "vhdl source"
    assert not log.exists()
    assert not ({"rules.cfg", "files.json", "rules.yml", "setup.cfg"} - {artifact}) & {
        path.name for path in source.parent.iterdir()
    }


def test_encrypt_passes_declared_symlink_path_to_fake_tool(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "actual.sv"
    source.write_text("source")
    declared = tmp_path / "declared.sv"
    declared.symlink_to(source)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(declared, file_type="systemverilogfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, []) is None
    call = log.read_text().splitlines()[0]
    assert call.startswith(f"encrypt_1735 {declared} --language systemverilog")
    assert call.endswith(f"-of {tmp_path / 'build/encrypt/declared.svp'}")
    assert declared.is_symlink() and source.read_text() == "source"


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink", "dangling"])
@pytest.mark.parametrize("inplace", [False, True])
@pytest.mark.parametrize("directory_symlink", [False, True])
def test_encrypt_directory_destination_cannot_overwrite_declared_input(
    tmp_path, monkeypatch, alias, inplace, directory_symlink
):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    tool = tmp_path / "bin/encrypt_1735"
    tool.write_text(
        f'#!/bin/sh\nprintf "called\\n" >> "{log}"\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "-of" ]; then shift; printf "overwritten" > "$1"; break; fi\n'
        "  shift\ndone\n"
    )
    source = tmp_path / "x.v"
    source.write_text("source")
    early = tmp_path / "early.sv"
    early.write_text("early source")
    out = tmp_path if inplace else tmp_path / "output"
    out.mkdir(exist_ok=True)
    directory = out / "x.vp"
    if directory_symlink:
        target_directory = tmp_path / "redirected-directory"
        target_directory.mkdir()
        directory.symlink_to(target_directory, target_is_directory=True)
    else:
        directory.mkdir()
    redirected = out / "x.vp" / "x.v"
    guard = redirected if alias == "direct" else tmp_path / "protected.txt"
    if alias != "dangling":
        guard.write_text("protected input")
    if alias == "hardlink":
        os.link(guard, redirected)
    elif alias in ("symlink", "dangling"):
        redirected.symlink_to(guard)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(early, file_type="systemverilogfile", usage=["simulation"])
                fileset.add_file(source, file_type="verilogfile")
                fileset.add_file(guard, file_type="file")

    options = ["--inplace"] if inplace else ["--outputdir", str(out)]
    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, options) == 1
    assert source.read_text() == "source" and early.read_text() == "early source"
    assert (guard.read_text() == "protected input") if alias != "dangling" else not guard.exists()
    assert not log.exists()
    assert not (out / "early.svp").exists()


def test_encrypt_directory_destination_keeps_legacy_output_location(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    tool = tmp_path / "bin/encrypt_1735"
    tool.write_text(
        f'#!/bin/sh\nprintf "called\\n" >> "{log}"\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "-of" ]; then shift; printf "tool output" > "$1"; break; fi\n'
        "  shift\ndone\n"
    )
    source = tmp_path / "x.v"
    source.write_text("source")
    out = tmp_path / "output"
    redirected = out / "x.vp" / "x.v"
    redirected.parent.mkdir(parents=True)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="verilogfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--outputdir", str(out)]) is None
    assert redirected.read_text() == "tool output"
    assert source.read_text() == "source" and log.read_text().splitlines() == ["called"]


def test_encrypt_directory_destination_protects_replaced_original(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "x.v"
    source.write_text("source")
    out = tmp_path / "output"
    original = out / "x.vp" / "x.v"
    original.parent.mkdir(parents=True)
    original.write_text("declared original")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source, file_type="verilogfile")
                fileset.add_file(original, file_type="file")

    class ReplacingGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            ref = next(file for file in project.files() if file.path == original)
            with project.edit():
                project.add_generated_file(
                    generator_dir / "replacement.txt", fileset=ref.fileset, file_type=None, replaces=ref
                )

    assert (
        run_flow(
            tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--outputdir", str(out)], ReplacingGenerator
        )
        == 1
    )
    assert original.read_text() == "declared original" and source.read_text() == "source"
    assert not log.exists()


def test_encrypt_directory_destination_cannot_alias_flow_log(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "x.v"
    source.write_text("source")
    out = tmp_path / "output"
    redirected = out / "x.vp" / "x.v"
    redirected.parent.mkdir(parents=True)
    flow_log = tmp_path / "build/encrypt/simplhdl.log"
    redirected.symlink_to(flow_log)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="verilogfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--outputdir", str(out)]) == 1
    assert source.read_text() == "source" and redirected.is_symlink() and not log.exists()
    assert "overwrite" in flow_log.read_text().lower()


def test_encrypt_rejects_directory_at_final_tool_output(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "x.v"
    source.write_text("source")
    out = tmp_path / "output"
    nested_directory = out / "x.vp" / "x.v"
    nested_directory.mkdir(parents=True)
    (nested_directory / "unrelated.txt").write_text("leave intact")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="verilogfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--outputdir", str(out)]) == 1
    assert source.read_text() == "source"
    assert (nested_directory / "unrelated.txt").read_text() == "leave intact"
    assert not log.exists()


def test_encrypt_helper_retains_directory_output_and_declared_source(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "actual.v"
    source.write_text("source")
    declared = tmp_path / "declared.v"
    declared.symlink_to(source)
    output = tmp_path / "output"
    output.mkdir()

    encrypt(declared, output, "verilog", ["mentor"])
    assert log.read_text().splitlines() == [
        f"encrypt_1735 {declared} --language verilog --quartus --simulation=mentor -of {output / 'declared.v'}"
    ]
    assert source.read_text() == "source" and declared.is_symlink()


def test_encrypt_copy_directory_destination_fails_before_earlier_copy(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    first, second = tmp_path / "first.v", tmp_path / "second.v"
    first.write_text("first")
    second.write_text("second")
    out = tmp_path / "output"
    (out / "second.v").mkdir(parents=True)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(first, file_type="verilogfile")
                fileset.add_file(second, file_type="verilogfile")

    assert (
        run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--no-encrypt", "--outputdir", str(out)])
        == 1
    )
    assert first.read_text() == "first" and second.read_text() == "second"
    assert not (out / "first.v").exists() and not log.exists()


@pytest.mark.parametrize("alias", ["symlink", "hardlink", "dangling"])
def test_encrypt_redirected_directory_output_cannot_alias_another_output(tmp_path, monkeypatch, alias):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    first, second = tmp_path / "x.v", tmp_path / "y.v"
    first.write_text("first")
    second.write_text("second")
    out = tmp_path / "output"
    redirected = out / "x.vp" / "x.v"
    redirected.parent.mkdir(parents=True)
    if alias != "dangling":
        redirected.write_text("previous output")
    second_output = out / "y.vp"
    if alias == "hardlink":
        os.link(redirected, second_output)
    else:
        second_output.symlink_to(redirected)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(first, file_type="verilogfile")
                fileset.add_file(second, file_type="verilogfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--outputdir", str(out)]) == 1
    assert (redirected.read_text() == "previous output") if alias != "dangling" else not redirected.exists()
    assert first.read_text() == "first" and second.read_text() == "second" and not log.exists()


def test_encrypt_inplace_uses_declared_alias_directory(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    real_dir, alias_dir = tmp_path / "real", tmp_path / "aliases"
    real_dir.mkdir()
    alias_dir.mkdir()
    source = real_dir / "actual.sv"
    source.write_text("source")
    declared = alias_dir / "alias.sv"
    declared.symlink_to(source)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(declared, file_type="systemverilogfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--inplace"]) is None
    call = log.read_text().splitlines()[0]
    assert call.startswith(f"encrypt_1735 {declared} --language systemverilog")
    assert call.endswith(f"-of {alias_dir / 'alias.svp'}")
    assert source.read_text() == "source" and declared.is_symlink()


@pytest.mark.parametrize("alias", ["symlink", "hardlink", "dangling"])
@pytest.mark.parametrize("copy", [False, True])
def test_encrypt_rejects_output_alias_of_other_input(tmp_path, monkeypatch, alias, copy):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "source.sv"
    source.write_text("source")
    guard = tmp_path / "other.txt"
    if alias != "dangling":
        guard.write_text("protected input")
    out = tmp_path / "output"
    out.mkdir()
    destination = out / ("source.sv" if copy else "source.svp")
    if alias == "hardlink":
        os.link(guard, destination)
    else:
        destination.symlink_to(guard)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source, file_type="systemverilogfile")
                fileset.add_file(guard)

    options = (["--no-encrypt"] if copy else []) + ["--outputdir", str(out)]
    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, options) == 1
    assert source.read_text() == "source"
    assert (guard.read_text() == "protected input") if alias != "dangling" else not guard.exists()
    assert not log.exists()


@pytest.mark.parametrize("alias", ["symlink", "hardlink", "dangling"])
def test_encrypt_rejects_aliased_destinations_before_tool(tmp_path, monkeypatch, alias):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    first, second = tmp_path / "first.sv", tmp_path / "second.sv"
    first.write_text("first")
    second.write_text("second")
    out = tmp_path / "output"
    out.mkdir()
    target = out / "shared"
    if alias != "dangling":
        target.write_text("existing output")
    for destination in (out / "first.svp", out / "second.svp"):
        if alias == "hardlink":
            os.link(target, destination)
        else:
            destination.symlink_to(target)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(first, file_type="systemverilogfile")
                fileset.add_file(second, file_type="systemverilogfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--outputdir", str(out)]) == 1
    assert first.read_text() == "first" and second.read_text() == "second"
    assert (target.read_text() == "existing output") if alias != "dangling" else not target.exists()
    assert not log.exists()


@pytest.mark.parametrize("alias", [False, True])
def test_encrypt_copy_to_own_source_is_a_safe_noop(tmp_path, monkeypatch, alias):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "source.sv"
    source.write_text("source")
    declared = tmp_path / "declared.sv" if alias else source
    if alias:
        declared.symlink_to(source)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(declared, file_type="systemverilogfile")

    assert (
        run_flow(
            tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--no-encrypt", "--outputdir", str(tmp_path)]
        )
        is None
    )
    assert source.read_text() == "source" and not log.exists()
    if alias:
        assert declared.is_symlink()


def test_encrypt_inplace_cannot_overwrite_another_declared_input(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source, existing = tmp_path / "source.sv", tmp_path / "source.svp"
    source.write_text("source")
    existing.write_text("another input")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source, file_type="systemverilogfile")
                fileset.add_file(existing)

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--inplace"]) == 1
    assert source.read_text() == "source" and existing.read_text() == "another input"
    assert not log.exists()


@pytest.mark.parametrize("artifact", ["rules.cfg", "files.json", "rules.yml", "setup.cfg"])
@pytest.mark.parametrize("alias", ["symlink", "hardlink", "dangling"])
def test_lint_rejects_auxiliary_alias_of_declared_input(tmp_path, monkeypatch, artifact, alias):
    log = fake_tools(tmp_path, monkeypatch, ["verible-verilog-lint", "vsg", "flake8"])
    source = tmp_path / "protected.txt"
    if alias != "dangling":
        source.write_text("protected source")
    build = tmp_path / "build/lint"
    build.mkdir(parents=True)
    destination = build / artifact
    if alias == "hardlink":
        os.link(source, destination)
    else:
        destination.symlink_to(source)
    vhdl = tmp_path / "input.vhd"
    vhdl.write_text("vhdl")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source)
                fileset.add_file(vhdl, file_type="vhdlfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, []) == 1
    assert (source.read_text() == "protected source") if alias != "dangling" else not source.exists()
    assert vhdl.read_text() == "vhdl" and not log.exists()


def test_lint_allows_safe_symlinked_build_under_directory_input(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["verible-verilog-lint", "vsg", "flake8"])
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "unrelated.txt").write_text("leave intact")
    (tmp_path / "build").symlink_to(workspace, target_is_directory=True)
    vhdl = tmp_path / "input.vhd"
    vhdl.write_text("vhdl")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(workspace)
                fileset.add_file(vhdl, file_type="vhdlfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, []) is None
    assert (workspace / "lint/files.json").is_file()
    assert (workspace / "unrelated.txt").read_text() == "leave intact"
    assert log.exists()


def test_encrypt_allows_safe_symlinked_output_under_directory_input(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    workspace = tmp_path / "workspace"
    output = workspace / "output"
    output.mkdir(parents=True)
    (workspace / "unrelated.txt").write_text("leave intact")
    alias = tmp_path / "output-alias"
    alias.symlink_to(output, target_is_directory=True)
    source = tmp_path / "source.sv"
    source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(workspace)
                fileset.add_file(source, file_type="systemverilogfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--outputdir", str(alias)]) is None
    assert f"-of {output / 'source.svp'}" in log.read_text()
    assert source.read_text() == "source" and (workspace / "unrelated.txt").read_text() == "leave intact"


@pytest.mark.parametrize(
    ("flow_name", "flow", "artifact", "tool"),
    [
        ("verible", VeribleFlow, "rules.cfg", "verible-verilog-lint"),
        ("vsg", VsgFlow, "files.json", "vsg"),
        ("flake8", Flake8Flow, "setup.cfg", "flake8"),
    ],
)
def test_individual_lint_flow_protects_auxiliary_inputs(tmp_path, monkeypatch, flow_name, flow, artifact, tool):
    log = fake_tools(tmp_path, monkeypatch, [tool])
    source = tmp_path / "build" / flow_name / artifact
    source.parent.mkdir(parents=True)
    source.write_text("protected source")
    vhdl = tmp_path / "input.vhd"
    vhdl.write_text("vhdl")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source)
                fileset.add_file(vhdl, file_type="vhdlfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, flow_name, flow, []) == 1
    assert source.read_text() == "protected source" and vhdl.read_text() == "vhdl" and not log.exists()


@pytest.mark.parametrize(
    ("artifact", "variable"),
    [("rules.cfg", "SIMPLHDL_VERIBLE_CONFIG"), ("rules.yml", "SIMPLHDL_VSG_CONFIG")],
)
def test_lint_allows_input_at_unused_default_config_path(tmp_path, monkeypatch, artifact, variable):
    log = fake_tools(tmp_path, monkeypatch, ["verible-verilog-lint", "vsg", "flake8"])
    source = tmp_path / "build/lint" / artifact
    source.parent.mkdir(parents=True)
    source.write_text("unrelated source")
    override = tmp_path / "custom-rules"
    override.write_text("rules")
    monkeypatch.setenv(variable, str(override))
    vhdl = tmp_path / "input.vhd"
    vhdl.write_text("vhdl")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source)
                fileset.add_file(vhdl, file_type="vhdlfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, []) is None
    assert source.read_text() == "unrelated source" and log.exists()


def test_lint_protects_manually_selected_files_from_auxiliary_output(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["verible-verilog-lint", "vsg", "flake8"])
    source = tmp_path / "build/lint/files.json"
    source.parent.mkdir(parents=True)
    source.write_text("manual source")
    vhdl = tmp_path / "input.vhd"
    vhdl.write_text("vhdl")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs")

    assert run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, ["--files", str(source), str(vhdl)]) == 1
    assert source.read_text() == "manual source" and not log.exists()


@pytest.mark.parametrize("alias", ["symlink", "hardlink", "dangling"])
def test_lint_rejects_aliased_auxiliary_destinations(tmp_path, monkeypatch, alias):
    log = fake_tools(tmp_path, monkeypatch, ["verible-verilog-lint", "vsg", "flake8"])
    build = tmp_path / "build/lint"
    build.mkdir(parents=True)
    target = build / "shared"
    if alias != "dangling":
        target.write_text("previous output")
    for destination in (build / "rules.cfg", build / "rules.yml"):
        if alias == "hardlink":
            os.link(target, destination)
        else:
            destination.symlink_to(target)
    vhdl = tmp_path / "input.vhd"
    vhdl.write_text("vhdl")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(vhdl, file_type="vhdlfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, []) == 1
    assert (target.read_text() == "previous output") if alias != "dangling" else not target.exists()
    assert vhdl.read_text() == "vhdl" and not log.exists()


@pytest.mark.parametrize(
    "flow_name,flow,artifact",
    [
        ("lint", LintFlow, "files.json"),
        ("encrypt", EncryptFlow, "source.svp"),
    ],
)
def test_flows_protect_replaced_original_inputs(tmp_path, monkeypatch, flow_name, flow, artifact):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735", "verible-verilog-lint", "vsg", "flake8"])
    source = tmp_path / "source.sv"
    source.write_text("source")
    output = tmp_path / ("build/lint" if flow_name == "lint" else "output")
    output.mkdir(parents=True)
    original = output / artifact
    original.write_text("declared original")
    vhdl = tmp_path / "source.vhd"
    vhdl.write_text("vhdl")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source, file_type="systemverilogfile")
                fileset.add_file(vhdl, file_type="vhdlfile")
                fileset.add_file(original)

    class ReplacingGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            ref = next(file for file in project.files() if file.path == original)
            with project.edit():
                project.add_generated_file(
                    generator_dir / "replacement.txt", fileset=ref.fileset, file_type=None, replaces=ref
                )

    options = [] if flow_name == "lint" else ["--outputdir", str(output)]
    assert run_flow(tmp_path, monkeypatch, TestParser, flow_name, flow, options, ReplacingGenerator) == 1
    assert original.read_text() == "declared original" and source.read_text() == "source"
    assert not log.exists()


@pytest.mark.parametrize("mode", ["inspect", "normal", "copy", "inplace"])
def test_encrypt_processes_and_inspects_both_usages(tmp_path, monkeypatch, capsys, mode):
    monkeypatch.setenv("COLUMNS", "240")
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    sim = tmp_path / "simulation.sv"
    sim_plain = tmp_path / "simulation_plain.vhd"
    implementation = tmp_path / "implementation.sv"
    both = tmp_path / "both.vhd"
    implementation_plain = tmp_path / "implementation_plain.vhd"
    unrelated = tmp_path / "unrelated.txt"
    constraint = tmp_path / "timing.sdc"
    sources = (sim, sim_plain, implementation, both, implementation_plain)
    for source in (*sources, unrelated, constraint):
        source.write_text(f"source:{source.name}")
    out = tmp_path / "output"

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(sim, file_type="systemverilogfile", usage=["simulation"])
                plain_sim_ref = fileset.add_file(sim_plain, file_type="vhdlfile", usage=["simulation"])
                fileset.add_file(implementation, file_type="systemverilogfile", usage=["implementation"])
                fileset.add_file(both, file_type="vhdlfile", usage=["simulation", "implementation"])
                plain_impl_ref = fileset.add_file(implementation_plain, file_type="vhdlfile", usage=["implementation"])
                fileset.add_file(unrelated, usage=["implementation"])
                fileset.add_file(constraint, file_type="sdcfile", usage=["implementation"])
                project.update_file(plain_sim_ref, properties={"encrypt": False})
                project.update_file(plain_impl_ref, properties={"encrypt": False})

    options = {
        "inspect": ["--flow", "encrypt", "--files"],
        "normal": ["--vendors", "mentor", "--outputdir", str(out)],
        "copy": ["--no-encrypt", "--outputdir", str(out)],
        "inplace": ["--inplace", "--vendors", "mentor"],
    }[mode]
    assert (
        run_flow(
            tmp_path,
            monkeypatch,
            TestParser,
            "encrypt",
            EncryptFlow,
            options,
            cli_flow="info" if mode == "inspect" else None,
        )
        is None
    )
    calls = log.read_text().splitlines() if log.exists() else []
    if mode == "inspect":
        output = capsys.readouterr().out.split("ACTIVE FILES:")[-1]
        for source in sources:
            assert str(source) in output
        assert str(unrelated) not in output and str(constraint) not in output
        assert calls == []
    elif mode == "copy":
        assert calls == []
        assert {file.name for file in out.iterdir()} == {source.name for source in sources}
        for source in sources:
            assert (out / source.name).read_text() == f"source:{source.name}"
    else:
        destination = out if mode == "normal" else tmp_path
        assert calls == [
            f"encrypt_1735 {sim} --language systemverilog --quartus --simulation=mentor -of {destination / 'simulation.svp'}",
            f"encrypt_1735 {implementation} --language systemverilog --quartus --simulation=mentor -of {destination / 'implementation.svp'}",
            f"encrypt_1735 {both} --language vhdl --quartus --simulation=mentor -of {destination / 'both.vhdp'}",
        ]
        assert (destination / "implementation_plain.vhdp").read_text() == "source:implementation_plain.vhd"
        assert (destination / "simulation_plain.vhdp").read_text() == "source:simulation_plain.vhd"
    for source in (*sources, unrelated, constraint):
        assert source.read_text() == f"source:{source.name}"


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


def test_encrypt_info_shows_legacy_metadata_and_generated_hierarchy(tmp_path, monkeypatch, capsys):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "source.sv"
    source.write_text("source")
    resource = tmp_path / "precompiled"
    resource.mkdir()

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.name = "inspection-project"
            project.part = "part-123"
            project.defaultDesign.add_toplevel("top_unit")
            project.add_hook("before_build", "prepare")
            project.defaultDesign.add_library(Library("external_lib", path=resource, external=True))
            fileset = Fileset("legacy-inputs")
            fileset.add_file(SystemVerilogFile(source))
            return fileset

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            output = generator_dir / "generated.sv"
            output.write_text("generated")
            with project.edit():
                generated = project.add_fileset("generated-hierarchy")
                generated.depends_on(project.files()[0].fileset)
                project.add_generated_file(output, fileset=generated, file_type=None)

    assert run_flow(tmp_path, monkeypatch, LegacyParser, "encrypt", EncryptFlow, ["--info"], TestGenerator) is None
    output = capsys.readouterr().out
    for text in (
        "inspection-project",
        "part-123",
        "top_unit",
        "before_build",
        "prepare",
        "external_lib",
        str(resource),
        "legacy-inputs",
        "generated-hierarchy",
        "generated.sv",
        "(generated)",
    ):
        assert text in output
    assert (tmp_path / "build/encrypt/files.png").is_file()
    assert (tmp_path / "build/encrypt/filesets.png").is_file()
    assert not log.exists()


def test_info_flow_encrypt_lists_generated_files(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source.sv"
    source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="systemverilogfile")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert flow.categories == {"implementation"}
            assert flow.tools == {"quartus"}
            assert context.cli.args.flow == "encrypt"
            output = generator_dir / "generated.sv"
            output.write_text("generated")
            with project.edit():
                project.add_generated_file(output, fileset=project.files()[0].fileset, file_type="systemverilogfile")

    assert (
        run_flow(
            tmp_path,
            monkeypatch,
            TestParser,
            "encrypt",
            EncryptFlow,
            ["--flow", "encrypt", "--files", "--generate"],
            TestGenerator,
            cli_flow="info",
        )
        is None
    )
    output = capsys.readouterr().out
    assert str(source) in output
    assert "generated.sv (generated)" in output
    assert (tmp_path / "build/info/files.png").is_file()


def test_info_flow_encrypt_without_generate_keeps_original_inputs(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source.sv"
    source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="systemverilogfile")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without --generate must not run generators")

    assert (
        run_flow(
            tmp_path,
            monkeypatch,
            TestParser,
            "encrypt",
            EncryptFlow,
            ["--flow", "encrypt", "--files"],
            TestGenerator,
            cli_flow="info",
        )
        is None
    )
    assert str(source) in capsys.readouterr().out
    assert (tmp_path / "build/info/files.png").is_file()


@pytest.mark.parametrize("inspection", ["encrypt", "info"])
def test_encrypt_info_renders_shared_hierarchy(tmp_path, monkeypatch, capsys, inspection):
    monkeypatch.setenv("COLUMNS", "240")
    fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                first = project.add_fileset("first")
                second = project.add_fileset("second")
                shared = project.add_fileset("shared")
                first.depends_on(shared)
                second.depends_on(shared)
                shared.add_file(tmp_path / "source.sv", file_type="systemverilogfile")

    options = ["--info"] if inspection == "encrypt" else ["--flow", "encrypt", "--filesets"]
    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, options, cli_flow=inspection) is None
    output = capsys.readouterr().out
    assert str(tmp_path / "source.sv") in output
    assert "shared (shared)" in output
    assert (tmp_path / "build" / inspection / "filesets.png").is_file()


def test_info_flow_encrypt_preserves_declared_symlink_path(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source.sv"
    source.write_text("source")
    alias = tmp_path / "alias.sv"
    alias.symlink_to(source)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(alias, file_type="systemverilogfile")

    assert (
        run_flow(
            tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--flow", "encrypt", "--files"], cli_flow="info"
        )
        is None
    )
    output = capsys.readouterr().out
    assert str(alias) in output
    assert str(source) not in output
    assert (tmp_path / "build/info/files.png").is_file()


@pytest.mark.parametrize("generate", [False, True])
def test_info_flow_encrypt_includes_both_usages(tmp_path, monkeypatch, capsys, generate):
    simulation, implementation, both = (tmp_path / name for name in ("sim.sv", "impl.sv", "both.sv"))
    ran = []
    for source in (simulation, implementation, both):
        source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(simulation, file_type="systemverilogfile", usage=["simulation"])
                fileset.add_file(implementation, file_type="systemverilogfile", usage=["implementation"])
                fileset.add_file(both, file_type="systemverilogfile")

    class TestGenerator(Generator):
        @staticmethod
        def inspection_applies(flow):
            return False

        def run(self, context, config, project, flow, generator_dir):
            assert flow.categories == {"implementation"}
            ran.append(True)

    options = ["--flow", "encrypt", "--files"] + (["--generate"] if generate else [])
    assert (
        run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, options, TestGenerator, cli_flow="info")
        is None
    )
    output = capsys.readouterr().out
    if generate:
        output = output.split("ACTIVE FILES:", 1)[1]
    assert str(implementation) in output
    assert str(both) in output
    assert str(simulation) in output
    assert ran == ([True] if generate else [])


@pytest.mark.parametrize("generate", [False, True])
def test_info_flow_encrypt_selects_only_consumed_hdl_types(tmp_path, monkeypatch, capsys, generate):
    implementation = tmp_path / "implementation.sv"
    specialized = tmp_path / "special.custom"
    unrelated = tmp_path / "unrelated.txt"
    sim = tmp_path / "simulation.vhd"
    for source in (implementation, specialized, unrelated, sim):
        source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("custom.sv", parents=["systemverilogfile"]))
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(implementation, file_type="systemverilogfile", usage=["implementation"])
                fileset.add_file(specialized, file_type="custom.sv", usage=["simulation", "implementation"])
                fileset.add_file(unrelated, usage=["implementation"])
                fileset.add_file(sim, file_type="vhdlfile", usage=["simulation"])

    options = ["--flow", "encrypt", "--files"] + (["--generate"] if generate else [])
    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, options, cli_flow="info") is None
    output = capsys.readouterr().out
    if generate:
        output = output.split("ACTIVE FILES:", 1)[1]
    assert str(implementation) in output and str(specialized) in output
    assert str(sim) in output and str(unrelated) not in output


def test_info_flow_encrypt_preserves_simulation_alias(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source.sv"
    source.write_text("source")
    simulation = tmp_path / "sim.sv"
    simulation.write_text("simulation")
    alias = tmp_path / "sim_alias.sv"
    alias.symlink_to(simulation)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source, file_type="systemverilogfile", usage=["implementation"])
                fileset.add_file(alias, file_type="systemverilogfile", usage=["simulation"])

    assert (
        run_flow(
            tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--flow", "encrypt", "--files"], cli_flow="info"
        )
        is None
    )
    output = capsys.readouterr().out
    assert str(source) in output
    assert str(alias) in output and str(simulation) not in output


def test_info_flow_encrypt_includes_unknown_generator_inputs_conservatively(tmp_path, monkeypatch, capsys, caplog):
    simulation, implementation = tmp_path / "sim.sv", tmp_path / "impl.sv"
    possible_input = tmp_path / "possible.txt"
    simulation.write_text("simulation")
    implementation.write_text("implementation")
    possible_input.write_text("possible Generator input")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(simulation, file_type="systemverilogfile", usage=["simulation"])
                fileset.add_file(implementation, file_type="systemverilogfile", usage=["implementation"])
                fileset.add_file(possible_input)

    class TestGenerator(Generator):
        def __init__(self):
            raise AssertionError("inspection must not construct Generators")

    assert (
        run_flow(
            tmp_path,
            monkeypatch,
            TestParser,
            "encrypt",
            EncryptFlow,
            ["--flow", "encrypt", "--files"],
            TestGenerator,
            cli_flow="info",
        )
        is None
    )
    output = capsys.readouterr().out
    assert str(implementation) in output and str(simulation) in output and str(possible_input) in output
    assert "conservative view" in caplog.text
    assert "may be incomplete" in caplog.text and "possible inputs" in caplog.text


def test_info_flow_lint_lists_project_files(tmp_path, monkeypatch, capsys):
    vhdl, python = tmp_path / "design.vhd", tmp_path / "test.py"
    for source in (vhdl, python):
        source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(vhdl, file_type="vhdlfile")
                fileset.add_file(python, file_type="cocotbpythonfile", usage=["simulation"])

    assert (
        run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, ["--flow", "lint", "--files"], cli_flow="info")
        is None
    )
    output = capsys.readouterr().out
    assert str(vhdl) in output
    assert str(python) in output
    assert (tmp_path / "build/info/files.png").is_file()


def test_info_flow_preserves_generic_v1_description_for_generator(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source.sv"
    source.write_text("source")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="systemverilogfile")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation", "implementation"}, tools={"custom-tool"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the target flow")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            observed.append((flow.categories, flow.tools, context.cli.args.flow))

    assert (
        run_flow(
            tmp_path,
            monkeypatch,
            TestParser,
            "custom",
            TestFlow,
            ["--flow", "custom", "--files", "--generate"],
            TestGenerator,
            cli_flow="info",
        )
        is None
    )
    assert observed == [({"simulation", "implementation"}, {"custom-tool"}, "custom")]
    assert str(source) in capsys.readouterr().out


def test_generic_v1_inspection_skips_inapplicable_legacy_generator(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source.sv"
    source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="systemverilogfile")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation", "implementation"}, tools={"custom-tool"}, build_dir=build_dir)

    class UnrelatedGenerator(GeneratorBase):
        supported_file_types = (VhdlFile,)

        def run(self, flow):
            raise AssertionError("a generator without matching inputs must not run")

    assert (
        run_flow(
            tmp_path,
            monkeypatch,
            TestParser,
            "custom",
            TestFlow,
            ["--flow", "custom", "--files", "--generate"],
            UnrelatedGenerator,
            cli_flow="info",
        )
        is None
    )
    assert str(source) in capsys.readouterr().out


@pytest.mark.parametrize("inspection", ["encrypt", "info"])
def test_inspection_renders_distinct_filesets_with_same_name(tmp_path, monkeypatch, capsys, inspection):
    fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    first, second = tmp_path / "first.sv", tmp_path / "second.sv"
    first.write_text("first")
    second.write_text("second")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("same").add_file(first, file_type="systemverilogfile")
                project.add_fileset("same").add_file(second, file_type="systemverilogfile")

    options = ["--info"] if inspection == "encrypt" else ["--flow", "encrypt", "--filesets"]
    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, options, cli_flow=inspection) is None
    output = capsys.readouterr().out
    assert output.count("same (work)") == 2
    assert str(first) in output and str(second) in output
    assert (tmp_path / "build" / inspection / "filesets.png").is_file()


@pytest.mark.parametrize("inspection", ["encrypt", "info-encrypt", "info-lint"])
def test_inspection_keeps_diamond_aliases_and_model_unchanged(tmp_path, monkeypatch, capsys, inspection):
    monkeypatch.setenv("COLUMNS", "240")
    fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "source.sv"
    source.write_text("original source")
    alias = tmp_path / "declared.sv"
    alias.symlink_to(source)
    extra_a, extra_b = tmp_path / "first.sv", tmp_path / "second.sv"
    extra_a.write_text("first")
    extra_b.write_text("second")
    retained = []

    def snapshot(project):
        return (
            [(fs, fs.name, tuple(fs.dependencies)) for fs in project.filesets()],
            [(ref.path, ref.fileset, ref.usage) for ref in project.files()],
        )

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                root = project.add_fileset("root")
                left = project.add_fileset("left")
                right = project.add_fileset("right")
                shared = project.add_fileset("shared")
                root.depends_on(left)
                root.depends_on(right)
                left.depends_on(shared)
                right.depends_on(shared)
                shared.add_file(alias, file_type="systemverilogfile")
                project.add_fileset("same").add_file(extra_a, file_type="systemverilogfile")
                project.add_fileset("same").add_file(extra_b, file_type="systemverilogfile")
            retained.append((project, snapshot(project)))

    flow_name, flow = ("lint", LintFlow) if inspection == "info-lint" else ("encrypt", EncryptFlow)
    options = ["--info"] if inspection == "encrypt" else ["--flow", flow_name, "--filesets"]
    cli_flow = "encrypt" if inspection == "encrypt" else "info"
    assert run_flow(tmp_path, monkeypatch, TestParser, flow_name, flow, options, cli_flow=cli_flow) is None
    output = capsys.readouterr().out
    assert str(alias) in output and str(source) not in output
    assert "shared (shared)" in output
    assert output.count("same (work)") == 2
    assert str(extra_a) in output and str(extra_b) in output
    assert (tmp_path / "build" / cli_flow / "files.png").is_file()
    assert (tmp_path / "build" / cli_flow / "filesets.png").is_file()
    project, before = retained[0]
    assert snapshot(project) == before
    assert source.read_text() == "original source" and alias.is_symlink()


@pytest.mark.parametrize("flow_name,flow", [("encrypt", EncryptFlow), ("lint", LintFlow)])
def test_inspection_without_generate_does_not_construct_generators(tmp_path, monkeypatch, capsys, flow_name, flow):
    source = tmp_path / "input.sv"
    source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="systemverilogfile")

    class TestGenerator(Generator):
        def __init__(self):
            raise AssertionError("inspection must not construct Generators")

        @staticmethod
        def inspection_applies(info):
            return False

    assert (
        run_flow(
            tmp_path,
            monkeypatch,
            TestParser,
            flow_name,
            flow,
            ["--flow", flow_name, "--files"],
            TestGenerator,
            cli_flow="info",
        )
        is None
    )
    assert str(source) in capsys.readouterr().out


def test_encrypt_info_does_not_overwrite_a_graph_named_source(tmp_path, monkeypatch):
    log = fake_tools(tmp_path, monkeypatch, ["encrypt_1735"])
    source = tmp_path / "build/encrypt/files.png"
    source.parent.mkdir(parents=True)
    source.write_text("original source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    assert run_flow(tmp_path, monkeypatch, TestParser, "encrypt", EncryptFlow, ["--info"]) == 1
    assert source.read_text() == "original source"
    assert not (source.parent / "filesets.png").exists()
    assert not log.exists()


def test_lint_fix_can_intentionally_modify_selected_source(tmp_path, monkeypatch):
    fake_tools(tmp_path, monkeypatch, ["verible-verilog-lint", "vsg", "black"])
    black = tmp_path / "bin/black"
    black.write_text('#!/bin/sh\nprintf "formatted\\n" > "$1"\n')
    black.chmod(0o755)
    vhdl, python = tmp_path / "source.vhd", tmp_path / "test.py"
    vhdl.write_text("vhdl")
    python.write_text("original")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(vhdl, file_type="vhdlfile")
                fileset.add_file(python, file_type="cocotbpythonfile")

    assert run_flow(tmp_path, monkeypatch, TestParser, "lint", LintFlow, ["--fix"]) is None
    assert python.read_text() == "formatted\n"
    assert vhdl.read_text() == "vhdl"
