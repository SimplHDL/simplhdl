from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Parser
from simplhdl.plugin.flow import FlowBase, FlowCategory, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_chisel.chisel import ChiselGenerator


def test_chisel_generates_ordered_typed_outputs_without_modifying_inputs(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    chisel = tmp_path / "chisel-project"
    (chisel / "src").mkdir(parents=True)
    sbt = chisel / "build.sbt"
    sbt.write_text("original build")
    scala = chisel / "src" / "Main.scala"
    scala.write_text("original scala")
    before = tmp_path / "before.v"
    after = tmp_path / "after.v"
    before.write_text("before")
    after.write_text("after")
    config = tmp_path / "config.toml"
    config.write_text('[file_types.extensions]\n".v" = "systemverilogfile"\n')
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_sbt = bin_dir / "sbt"
    fake_sbt.write_text(
        "#!/bin/sh\nset -eu\n"
        '[ "$1" = "--sbt-dir" ] && [ "$3" = "run" ]\n'
        "echo changed > build.sbt\n"
        "echo changed > src/Main.scala\n"
        "mkdir -p generated\n"
        "echo module-a > generated/A.v\n"
        "echo module-b > generated/B.v\n"
    )
    fake_sbt.chmod(0o755)
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs", library="custom")
                fileset.add_file(before, file_type="verilogfile", order=10)
                fileset.add_file(sbt, file_type="chiselbuildfile", order=10)
                fileset.add_file(after, file_type="verilogfile", order=20)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            refs = project.files()
            assert [ref.path.name for ref in refs] == ["before.v", "build.sbt", "A.v", "B.v", "after.v"]
            outputs = project.files(generated=True)
            assert [ref.file_type for ref in outputs] == ["verilogfile", "verilogfile"]
            assert all(ref.fileset.name == "inputs" and ref.library == "custom" for ref in outputs)
            assert all([source.path for source in ref.inputs] == [sbt] and not ref.inputs_complete for ref in outputs)
            assert [ref.path.name for ref in project.files(view="source")] == ["before.v", "build.sbt", "after.v"]
            assert sbt.read_text() == "original build"
            assert scala.read_text() == "original scala"
            observed.append(True)

    classes = {"parser": TestParser, "chisel_generator": ChiselGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", f"{bin_dir}:" + os.environ["PATH"])
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert observed == [True]


def test_chisel_projects_with_colliding_directory_names_remain_distinct(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    sources = []
    for parent, name, contents in (("one", "foo", "one"), ("two", "foo", "two"), ("three", "foo-0", "three")):
        directory = tmp_path / parent / name
        directory.mkdir(parents=True)
        source = directory / "build.sbt"
        source.write_text(contents)
        sources.append(source)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_sbt = bin_dir / "sbt"
    fake_sbt.write_text("#!/bin/sh\nset -eu\ncp build.sbt Result.v\n")
    fake_sbt.chmod(0o755)
    downstream = tmp_path / "downstream.v"
    downstream.write_text("dependent")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                for source in sources:
                    fileset.add_file(source)
                dependent = project.add_fileset("dependent")
                dependent.add_file(downstream)
                dependent.depends_on(fileset)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outputs = project.files(generated=True)
            assert len(outputs) == 3
            assert {ref.inputs[0].path: ref.path.read_text() for ref in outputs} == {
                source: contents for source, contents in zip(sources, ("one", "two", "three"))
            }
            assert {(ref.inputs[0].path, ref.fileset.name) for ref in outputs} == {
                (source, "inputs") for source in sources
            }
            assert project.files()[-1].path == downstream
            assert project.validate_compile_plan(project.files(file_type="verilogfile")).can_continue
            observed.append(True)

    classes = {"parser": TestParser, "chisel_generator": ChiselGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", f"{bin_dir}:" + os.environ["PATH"])
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert observed == [True]


def test_chisel_output_is_visible_to_a_legacy_flow_with_build_inside_source(tmp_path, monkeypatch):
    source_dir = tmp_path / "project"
    source_dir.mkdir()
    sbt = source_dir / "build.sbt"
    sbt.write_text("build")
    spec = source_dir / "project.spec"
    spec.write_text("project")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_sbt = bin_dir / "sbt"
    fake_sbt.write_text("#!/bin/sh\nset -eu\necho generated > Output.v\n")
    fake_sbt.chmod(0o755)
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(sbt)

    class LegacyFlow(FlowBase):
        def __init__(self, *args):
            super().__init__(*args)
            self.category = FlowCategory.SIMULATION

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            observed.extend((file.path.name, type(file).__name__, file.generated) for file in self.get_files())

    classes = {"parser": TestParser, "chisel_generator": ChiselGenerator, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", f"{bin_dir}:" + os.environ["PATH"])
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(source_dir / "_build"), "legacy"])

    assert main() is None
    assert observed == [("build.sbt", "ChiselBuildFile", False), ("Output.v", "VerilogFile", True)]
    assert sbt.read_text() == "build"


def test_chisel_skips_inputs_not_used_by_the_flow(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "build.sbt"
    source.write_text("build")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_sbt = bin_dir / "sbt"
    fake_sbt.write_text('#!/bin/sh\necho invoked > "$0.invoked"\nexit 1\n')
    fake_sbt.chmod(0o755)
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, usage="implementation")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert not project.files(generated=True)
            observed.append(True)

    classes = {"parser": TestParser, "chisel_generator": ChiselGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", f"{bin_dir}:" + os.environ["PATH"])
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert observed == [True]
    assert not (bin_dir / "sbt.invoked").exists()
