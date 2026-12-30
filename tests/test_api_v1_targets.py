from __future__ import annotations

import sys
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import UNSET, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowBase, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.attributes import Target
from simplhdl.project.files import UnknownFile
from simplhdl.project.fileset import Fileset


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


def test_target_flow_destination_collision_behavior_is_provisional(tmp_path, monkeypatch):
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


def test_implicit_v1_target_stops_before_flow_or_generator_side_effects(tmp_path, monkeypatch, caplog):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_target("smoke", flow="test", cwd=tmp_path)

    class TestGenerator(Generator):
        def __init__(self):
            observed.append("generator constructed")

        def run(self, context, config, project, flow, generator_dir):
            observed.append("generate")

    class TestFlow(Flow):
        def __init__(self):
            observed.append("flow constructed")

        def describe(self, context, config, project, build_dir):
            observed.append("describe")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append("flow")

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "project.spec"
    spec.write_text("")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "run"])

    assert main() == 1
    assert not observed
    assert "select" in caplog.text.lower() and "-t" in caplog.text
    assert not (tmp_path / "build" / "run").exists()


def test_missing_target_stops_before_flow_or_generator_side_effects(tmp_path, monkeypatch, caplog):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestGenerator(Generator):
        def __init__(self):
            observed.append("generator constructed")

        def run(self, context, config, project, flow, generator_dir):
            observed.append("generate")

    classes = {"parser": TestParser, "generator": TestGenerator}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "project.spec"
    spec.write_text("")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "run"])

    assert main() == 1
    assert "No target defined" in caplog.text
    assert not observed
    assert not (tmp_path / "build" / "run").exists()


def test_empty_target_list_remains_available(tmp_path, monkeypatch, capsys):
    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "project.spec"
    spec.write_text("")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "run", "-l"])

    assert main() is None
    assert "TARGETS:" in capsys.readouterr().out


@pytest.mark.parametrize("generate, forwarded", [(False, False), (True, False), (True, True)])
def test_selected_info_target_uses_normal_inspection_lifecycle(tmp_path, monkeypatch, capsys, generate, forwarded):
    spec = tmp_path / "project.spec"
    source = tmp_path / "source.txt"
    spec.write_text("")
    source.write_text("source")
    work = tmp_path / "work"
    work.mkdir()
    output = tmp_path / "build"
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            seen.append(("parse", project))
            with project.edit():
                project.add_fileset("inputs").add_file(source)
                arguments = ["--flow", "legacy"] + ([] if forwarded else ["--files"] + (["-g"] if generate else []))
                project.add_target("inspect", flow="info", args=arguments, cwd=work)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            seen.append(("generate", project, Path.cwd()))
            assert context.cli.args.flow == "legacy"
            assert context.cli.explicit("infoflow") is UNSET
            assert context.cli.explicit("generate") is UNSET
            assert context.cli.explicit("files") is UNSET
            assert context.cli.explicit("libraries") is UNSET
            assert generator_dir == output / "info" / "legacy" / "generator"
            generated = generator_dir / "generated.txt"
            generated.write_text("generated")
            with project.edit():
                project.add_generated_file(generated, fileset=project.files()[0].fileset, file_type=None)

    class LegacyFlow(FlowBase):
        supported_file_types = (UnknownFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    argv = ["simpl", "--projectspec", str(spec), "-o", str(output), "run", "-t", "inspect"]
    if forwarded:
        argv.extend(["--", "--files", "-g"])
    monkeypatch.setattr(sys, "argv", argv)

    assert main() is None
    expected = [("parse", seen[0][1])]
    if generate:
        expected.append(("generate", seen[0][1], work))
    assert seen == expected
    printed = capsys.readouterr().out.replace("\n", "")
    assert str(source) in printed
    assert (str(output / "info" / "legacy" / "generator" / "generated.txt") in printed) == generate


@pytest.mark.parametrize("named_target", [False, True])
@pytest.mark.parametrize("fails", [False, True])
def test_info_generate_for_legacy_flow_uses_selected_cli_context(tmp_path, monkeypatch, named_target, fails):
    from simplhdl_vivado.xsim.xsimflow import XsimFlow

    spec = tmp_path / "project.spec"
    source = tmp_path / "source.sv"
    work = tmp_path / "work"
    output = tmp_path / "build"
    spec.write_text("")
    source.write_text("module top; endmodule\n")
    work.mkdir()
    contexts = []
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            contexts.append(context)
            with project.edit():
                project.add_fileset("inputs").add_file(source)
                if named_target:
                    project.add_target("inspect", flow="info", args=["--flow", "xsim", "--files", "-g"], cwd=work)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            observed.append(
                (
                    context.cli.args.flow,
                    context.cli.args.step,
                    context.cli.explicit("step"),
                    context.cli.explicit("outputdir"),
                    context.cli.explicit("projectspec"),
                    context.cli.explicit("infoflow"),
                    flow.categories,
                    flow.tools,
                    Path.cwd(),
                )
            )
            if fails:
                raise ValueError("generator failed")

    classes = {"parser": TestParser, "generator": TestGenerator, "xsim": XsimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    invocation = ["run", "--target", "inspect"] if named_target else ["info", "--flow", "xsim", "--files", "-g"]
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), *invocation])

    assert main() == (1 if fails else None)
    cwd = work if named_target else Path.cwd()
    assert observed == [("xsim", "simulate", UNSET, output, spec, UNSET, {"simulation"}, {"xsim"}, cwd)]
    assert contexts[0].cli.args.flow == "info"
    assert contexts[0].cli.explicit("infoflow") == "xsim"
    assert contexts[0].cli.explicit("generate") is True


def test_legacy_implicit_target_selection_remains_available(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            from simplhdl.__main__ import parse_arguments

            project.add_target(Target(name="first", args=parse_arguments(["info", "--libraries"]), cwd=tmp_path))
            project.add_target(Target(name="second", args=parse_arguments(["info", "--hooks"]), cwd=tmp_path))
            return Fileset("legacy")

    entries = [EntryPoint(name="legacy_parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: LegacyParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["simpl", "run"])

    assert main() is None
    printed = capsys.readouterr().out
    assert "LIBRARIES:" in printed
    assert "HOOKS:" not in printed
