from __future__ import annotations

import sys
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import UNSET, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory


def test_selected_target_runs_flow_with_parsed_arguments_and_working_context(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    working_dir = tmp_path / "work"
    working_dir.mkdir()
    output = tmp_path / "build"
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            seen.append(("parse", project))
            with project.edit():
                project.add_target("smoke", flow="test", args=["--count", "0"], cwd=working_dir)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            seen.append(("generate", project, Path.cwd(), context.cli.args.count, context.cli.explicit("count")))
            assert context.cli.explicit("omitted") is UNSET
            assert flow.build_dir == output / "test"
            assert generator_dir == output / "test" / "generator"

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--count", type=int, default=5)
            parser.add_argument("--omitted", default="fallback")

        def describe(self, context, config, project, build_dir):
            seen.append(("describe", project, Path.cwd(), context.cli.args.count, context.cli.explicit("count")))
            resolved = context.options.resolve("count", cli=context.cli.explicit("count"), env=7, toml=8, default=9)
            assert (resolved.value, resolved.source) == (0, "cli")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            seen.append(("flow", project, Path.cwd(), context.cli.args.count, context.cli.explicit("count")))
            assert context.cli.args.omitted == "fallback"
            assert context.cli.explicit("outputdir") == output

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "run", "-t", "smoke"])

    assert main() is None
    assert [entry[0] for entry in seen] == ["parse", "describe", "generate", "flow"]
    project = seen[0][1]
    assert all(entry[1:] == (project, working_dir, 0, 0) for entry in seen[1:])


def test_target_flow_arguments_can_be_overridden_on_the_command_line(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_target("smoke", flow="test", args=["--count", "2"], cwd=tmp_path)

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--count", type=int, default=5)

        def describe(self, context, config, project, build_dir):
            observed.append((context.cli.args.count, context.cli.explicit("count")))
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "project.spec"
    spec.write_text("")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "run", "-t", "smoke", "--", "--count", "9"])
    assert main() is None
    assert observed == [(9, 9)]


@pytest.mark.parametrize("flow_arguments, expected", [([], (5, UNSET)), (["--count", "0"], (0, 0))])
def test_direct_flow_invocation_without_targets(tmp_path, monkeypatch, flow_arguments, expected):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--count", type=int, default=5)

        def describe(self, context, config, project, build_dir):
            observed.append((context.cli.args.count, context.cli.explicit("count")))
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "project.spec"
    spec.write_text("")
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path), "test", *flow_arguments]
    )
    assert main() is None
    assert observed == [expected]


def test_invalid_cli_override_does_not_fall_back_to_target_value(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_target("smoke", flow="test", args=["--count", "2"], cwd=tmp_path)

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--count", type=int)

        def describe(self, context, config, project, build_dir):
            observed.append("describe")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "project.spec"
    spec.write_text("")
    before = Path.cwd()
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "run", "-t", "smoke", "--", "--count", "bad"]
    )
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert not observed
    assert Path.cwd() == before


def test_target_flow_parser_keeps_normal_subcommand_destination_precedence(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_target("smoke", flow="test", args=["--outputdir", str(tmp_path / "inner")], cwd=tmp_path)

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--outputdir", type=Path)

        def describe(self, context, config, project, build_dir):
            observed.append((context.cli.args.outputdir, context.cli.explicit("outputdir"), build_dir))
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "project.spec"
    spec.write_text("")
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "outer"), "run", "-t", "smoke"]
    )
    assert main() is None
    assert observed == [(tmp_path / "inner", tmp_path / "inner", tmp_path / "inner/test")]
