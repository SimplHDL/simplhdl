from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import EditSession, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowBase, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.files import FileFactory, UnknownFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject


def test_v1_plugins_share_a_core_created_model_through_cli(tmp_path, monkeypatch):
    events = []
    spec = tmp_path / "example.spec"
    source = tmp_path / "input.txt"
    spec.write_text("example")
    source.write_text("source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            events.append("recognize")
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            assert spec_path == spec
            events.append(("parse", project, context))
            with project.edit() as edit:
                assert isinstance(edit, EditSession)
                fileset = project.add_fileset("inputs")
                fileset.add_file(source)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            events.append(("generate", project, context, flow))
            assert [file.path for file in project.files()] == [source]
            output = generator_dir / "generated.sv"
            output.write_text("generated")
            with project.edit():
                project.add_generated_file(output, fileset=project.files()[0].fileset, file_type=None)

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--message", default="default")

        def describe(self, context, config, project, build_dir):
            events.append(("describe", project, context))
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append(("flow", project, context, info))
            assert context.cli.args.message == "hello"
            files = project.files()
            assert [file.path for file in files] == [source, tmp_path / "build/test/generator/generated.sv"]
            assert [file.generated for file in files] == [False, True]
            assert files[1].path.read_text() == "generated"
            assert files[1].file_type is None

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test", "--message", "hello"]
    )

    assert main() is None
    assert [event if isinstance(event, str) else event[0] for event in events] == [
        "recognize",
        "parse",
        "describe",
        "generate",
        "flow",
    ]
    assert all(event[1] is events[1][1] and event[2] is events[1][2] for event in events[2:])
    assert events[3][3] is events[4][3]


@pytest.mark.parametrize("named_target", [False, True])
@pytest.mark.parametrize("failure", [None, "exception", "diagnostic"])
def test_v1_flow_preflight_runs_before_generator_construction(tmp_path, monkeypatch, named_target, failure):
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    source = tmp_path / "input.txt"
    source.write_text("source")
    config_file = tmp_path / "config.toml"
    config_file.write_text('[plugins.flow.test]\nlabel = "configured"\n')
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)
                project.add_target("selected", flow="test", args=["--message", "hello"], cwd=tmp_path)

    class TestGenerator(Generator):
        def __init__(self):
            events.append("constructed")

        def run(self, context, config, project, flow, generator_dir):
            assert project.defines["PREFLIGHT"] == "enabled"
            events.append("generate")

    class TestFlow(Flow):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("test.preflight", default_severity="error")

        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--message")

        def describe(self, context, config, project, build_dir):
            events.append("describe")
            self.info = FlowInfo(categories={"test"}, build_dir=build_dir)
            self.project = project
            self.context = context
            return self.info

        def preflight(self, context, config, project, info):
            events.append("preflight")
            assert context.cli.args.message == "hello"
            assert config["label"] == "configured"
            assert info is self.info and project is self.project and context is self.context
            assert [ref.path for ref in project.files()] == [source]
            if failure == "exception":
                raise ValueError("preflight stopped the run")
            if failure == "diagnostic":
                context.diagnostics.emit("test.preflight", message="preflight stopped the run")
                return
            with project.edit():
                project.defines["PREFLIGHT"] = "enabled"

        def run(self, context, config, project, info):
            assert info is self.info and project is self.project and context is self.context
            events.append("flow")

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config_file))
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    invocation = ["run", "-t", "selected"] if named_target else ["test", "--message", "hello"]
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), *invocation])

    assert main() == (1 if failure else None)
    assert events == (
        ["describe", "preflight"] if failure else ["describe", "preflight", "constructed", "generate", "flow"]
    )


def test_legacy_inspection_can_list_inputs_with_a_v1_generator(tmp_path, monkeypatch, capsys):
    source = tmp_path / "input.txt"
    source.write_text("source")
    spec = tmp_path / "example.spec"
    spec.write_text("example")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without --generate must not run generators")

    class LegacyFlow(FlowBase):
        supported_file_types = (UnknownFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            pass

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "legacy", "--files"],
    )

    assert main() is None
    assert str(source) in capsys.readouterr().out


def test_v1_generator_and_legacy_plugins_see_the_same_model(tmp_path, monkeypatch):
    source = tmp_path / "legacy.txt"
    source.write_text("source")
    spec = tmp_path / "legacy.spec"
    spec.write_text("example")
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            fileset = Fileset("legacy-inputs")
            fileset.add_file(FileFactory.create(source))
            return fileset

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert [file.path for file in project.files()] == [source]
            output = generator_dir / "output.txt"
            output.write_text("generated")
            with project.edit():
                project.add_generated_file(output, fileset=project.files()[0].fileset, file_type=None)

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            observed.extend((file.path, file.generated) for file in self.get_files())

    classes = {"parser": LegacyParser, "generator": TestGenerator, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy"])

    assert main() is None
    assert observed == [(source, False), (tmp_path / "build/legacy/generator/output.txt", True)]


def test_caught_exception_from_edit_stops_the_flow(tmp_path, monkeypatch):
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    ran_flow = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class FailingGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            try:
                with project.edit():
                    project.add_fileset("partial")
                    raise ValueError("bad edit")
            except ValueError:
                pass

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            ran_flow.append(True)

    classes = {"parser": TestParser, "generator": FailingGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() == 1
    assert not ran_flow


def test_v1_run_does_not_silently_ignore_configuration(tmp_path, monkeypatch):
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    config = tmp_path / "config.toml"
    config.write_text("[plugins.parser\ninvalid")
    called = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            called.append(True)
            return requested.resolve()

    class TestFlow(Flow):
        pass

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() == 1
    assert not called
