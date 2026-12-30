from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint
from pathlib import Path

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.files import File
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl_chisel.chisel import ChiselGenerator


def run_project(monkeypatch, spec, source, output_dir, *, categories=None, usage=None):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, usage=usage)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories=categories or {"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(
                (ref.path.name, frozenset(ref.usage), ref.path.read_text(), ref.inputs[0].path)
                for ref in project.files(generated=True)
            )

    classes = {"parser": TestParser, "chisel_generator": ChiselGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    File._cache.clear()
    Fileset._cache.clear()
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output_dir), "test"])
    assert main() is None
    return observed


def prepare_project(tmp_path, monkeypatch, script):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    source = project_dir / "build.sbt"
    source.write_text("build")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sbt = bin_dir / "sbt"
    sbt.write_text("#!/bin/sh\nset -eu\n" + script)
    sbt.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:" + os.environ["PATH"])
    return project_dir, source, spec


def test_build_nested_inside_source_preserves_sibling_scala(tmp_path, monkeypatch):
    directory, source, spec = prepare_project(
        tmp_path, monkeypatch, "test -f src/Main.scala\necho generated > Output.v\n"
    )
    (directory / "src").mkdir()
    scala = directory / "src" / "Main.scala"
    scala.write_text("original scala")

    result = run_project(monkeypatch, spec, source, directory / "src" / "_build")

    assert [entry[0] for entry in result] == ["Output.v"]
    assert scala.read_text() == "original scala"
    assert source.read_text() == "build"


def test_existing_source_directory_as_output_root_keeps_its_inputs(tmp_path, monkeypatch):
    directory, source, spec = prepare_project(
        tmp_path, monkeypatch, "test -f src/Main.scala\necho generated > Output.v\n"
    )
    (directory / "src").mkdir()
    scala = directory / "src" / "Main.scala"
    scala.write_text("original scala")
    sentinel = directory / "src" / "user-file"
    sentinel.write_text("keep")

    result = run_project(monkeypatch, spec, source, directory / "src")

    assert [entry[0] for entry in result] == ["Output.v"]
    assert scala.read_text() == "original scala"
    assert sentinel.read_text() == "keep"
    assert source.read_text() == "build"


def test_existing_flow_directory_keeps_user_sources_outside_generator_workspace(tmp_path, monkeypatch):
    directory, source, spec = prepare_project(
        tmp_path, monkeypatch, "test -f src/test/Main.scala\necho generated > Output.v\n"
    )
    flow_dir = directory / "src" / "test"
    flow_dir.mkdir(parents=True)
    scala = flow_dir / "Main.scala"
    scala.write_text("original scala")

    result = run_project(monkeypatch, spec, source, directory / "src")

    assert [entry[0] for entry in result] == ["Output.v"]
    assert scala.read_text() == "original scala"


def test_source_symlink_to_nested_build_output_is_not_copied(tmp_path, monkeypatch):
    directory, source, spec = prepare_project(
        tmp_path, monkeypatch, "test ! -e build_alias\necho generated > Output.v\n"
    )
    build = directory / "src" / "_build"
    (directory / "src").mkdir()
    (directory / "src" / "Main.scala").write_text("original scala")
    (directory / "build_alias").symlink_to(build / "test" / "chisel_generator", target_is_directory=True)

    result = run_project(monkeypatch, spec, source, build)

    assert [entry[0] for entry in result] == ["Output.v"]
    assert (directory / "build_alias").is_symlink()


def test_source_symlink_to_external_build_root_is_not_copied(tmp_path, monkeypatch):
    directory, source, spec = prepare_project(
        tmp_path, monkeypatch, "test ! -e build_alias\necho generated > Output.v\n"
    )
    build = tmp_path / "build"
    (directory / "build_alias").symlink_to(build, target_is_directory=True)

    result = run_project(monkeypatch, spec, source, build)

    assert [entry[0] for entry in result] == ["Output.v"]
    assert (directory / "build_alias").is_symlink()


def test_repeat_runs_exclude_stale_outputs_and_deleted_sources_without_deleting_workspace_data(tmp_path, monkeypatch):
    directory, source, spec = prepare_project(
        tmp_path,
        monkeypatch,
        'pwd > "$WORKSPACE_FILE"\n'
        'if [ "$(cat build.sbt)" = New ]; then test ! -e src/Removed.scala; fi\n'
        'cp build.sbt "$(cat build.sbt).v"\n',
    )
    (directory / "src").mkdir()
    removed = directory / "src" / "Removed.scala"
    removed.write_text("old source")
    workspace_file = tmp_path / "workspace.txt"
    monkeypatch.setenv("WORKSPACE_FILE", str(workspace_file))
    source.write_text("Old")
    first = run_project(monkeypatch, spec, source, tmp_path / "build")
    previous_workspace = Path(workspace_file.read_text().strip())
    unrelated = previous_workspace / "unrelated-user-file"
    unrelated.write_text("keep")
    removed.unlink()
    source.write_text("New")

    second = run_project(monkeypatch, spec, source, tmp_path / "build")

    assert [entry[0] for entry in first] == ["Old.v"]
    assert [entry[0] for entry in second] == ["New.v"]
    assert second[0][2:] == ("New", source)
    assert unrelated.read_text() == "keep"
    assert source.read_text() == "New"


def test_sbt_state_does_not_overwrite_unknown_existing_data(tmp_path, monkeypatch):
    _, source, spec = prepare_project(
        tmp_path, monkeypatch, 'mkdir -p "$2"\necho changed > "$2/state"\necho generated > Output.v\n'
    )
    build = tmp_path / "build"
    existing = build / "test" / "chisel_generator" / "sbt" / "state"
    existing.parent.mkdir(parents=True)
    existing.write_text("user data")

    result = run_project(monkeypatch, spec, source, build)

    assert [entry[0] for entry in result] == ["Output.v"]
    assert existing.read_text() == "user data"


def test_unchanged_copied_verilog_is_not_registered_as_generated(tmp_path, monkeypatch):
    directory, source, spec = prepare_project(
        tmp_path, monkeypatch, "echo changed > Modified.v\necho generated > Output.v\n"
    )
    unchanged = directory / "BlackBox.v"
    unchanged.write_text("source black box")
    modified = directory / "Modified.v"
    modified.write_text("original contents")

    result = run_project(monkeypatch, spec, source, tmp_path / "build")

    assert [(entry[0], entry[2]) for entry in result] == [("Modified.v", "changed\n"), ("Output.v", "generated\n")]
    assert all(entry[3] == source for entry in result)
    assert unchanged.read_text() == "source black box"
    assert modified.read_text() == "original contents"


def test_identical_rewrite_is_registered_without_registering_untouched_source(tmp_path, monkeypatch, caplog):
    directory, source, spec = prepare_project(tmp_path, monkeypatch, "printf 'module X; endmodule\\n' > Output.v\n")
    rewritten = directory / "Output.v"
    rewritten.write_text("module X; endmodule\n")
    os.utime(rewritten, (946684800, 946684800))
    untouched = directory / "BlackBox.v"
    untouched.write_text("module BlackBox; endmodule\n")

    result = run_project(monkeypatch, spec, source, tmp_path / "build", usage="simulation")

    assert result == [("Output.v", frozenset({"simulation"}), "module X; endmodule\n", source)]
    assert rewritten.read_text() == "module X; endmodule\n"
    assert untouched.read_text() == "module BlackBox; endmodule\n"
    assert "Cannot determine whether sbt emitted" in caplog.text
    assert "BlackBox.v" in caplog.text


def test_combined_flow_does_not_broaden_chisel_output_usage(tmp_path, monkeypatch):
    _, source, spec = prepare_project(tmp_path, monkeypatch, "echo generated > Output.v\n")

    result = run_project(
        monkeypatch, spec, source, tmp_path / "build", categories={"simulation", "implementation"}, usage="simulation"
    )

    assert result == [("Output.v", frozenset({"simulation"}), "generated\n", source)]
    assert source.read_text() == "build"
