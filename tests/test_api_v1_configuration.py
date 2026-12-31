from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import (
    UNSET,
    Flow,
    FlowInfo,
    Generator,
    InvalidOptionValue,
    InvalidPluginDefaultError,
    Parser,
    RunContext,
)
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory


def test_option_resolver_prefers_explicit_cli_over_other_sources():
    context = RunContext()
    result = context.options.resolve("workers", cli=0, env="2", toml=3, default=4)
    assert (result.value, result.source, result.is_set, result.can_continue) == (0, "cli", True, True)


def test_invalid_user_values_warn_and_fall_back_after_conversion():
    context = RunContext()
    seen = []

    def convert(value):
        seen.append(value)
        if value == "bad":
            raise InvalidOptionValue("not a number")
        return int(value)

    result = context.options.resolve("workers", env="bad", toml="5", default=10, convert=convert)
    assert (result.value, result.source, result.can_continue) == (5, "toml", True)
    assert seen == ["bad", "5"]
    assert len(context.diagnostics.diagnostics) == 1
    diagnostic = context.diagnostics.diagnostics[0]
    assert diagnostic.severity == "warning" and "workers" in diagnostic.message and "not a number" in diagnostic.message


def test_invalid_cli_cannot_fall_back_and_stops_run():
    context = RunContext()

    def reject(value):
        raise InvalidOptionValue("bad input")

    result = context.options.resolve("workers", cli="bad", env="good", convert=reject)
    assert not result.is_set and not result.can_continue
    assert context.diagnostics.failed
    assert context.diagnostics.diagnostics[0].severity == "error"


def test_unexpected_errors_and_invalid_plugin_defaults_are_plugin_failures():
    context = RunContext()

    def broken(value):
        raise ValueError("unexpected")

    with pytest.raises(ValueError, match="unexpected"):
        context.options.resolve("x", env="bad", default=0, convert=broken)

    def invalid(value):
        raise InvalidOptionValue("bad default")

    with pytest.raises(InvalidPluginDefaultError) as error:
        context.options.resolve("x", default=None, validate=invalid)
    assert error.value.option == "x"
    assert isinstance(error.value.__cause__, InvalidOptionValue)


@pytest.mark.parametrize("value", [0, False, "", None])
@pytest.mark.parametrize("source", ["cli", "env", "toml", "default"])
def test_present_falsey_values_are_not_absent(source, value):
    result = RunContext().options.resolve("option", **{source: value})
    assert result.is_set and result.value == value and result.source == source


def test_absent_optional_and_required_values():
    context = RunContext()
    optional = context.options.resolve("optional", cli=UNSET)
    assert not optional.is_set and optional.can_continue
    required = context.options.resolve("required", required=True)
    assert not required.is_set and not required.can_continue
    assert context.diagnostics.diagnostics[-1].severity == "fatal"


@pytest.mark.parametrize("arguments,explicit", [([], False), (["--message", "same"], True)])
def test_cli_exposes_explicit_values_separately_from_parser_defaults(tmp_path, monkeypatch, arguments, explicit):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--message", default="same")

        def describe(self, context, config, project, build_dir):
            observed.append((context.cli.args.message, context.cli.explicit("message")))
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "test.spec"
    spec.write_text("")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path), "test", *arguments])
    assert main() is None
    assert observed == [("same", "same" if explicit else UNSET)]


def test_toml_sections_reach_each_registered_plugin_hook(tmp_path, monkeypatch):
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            seen.append(("recognize", dict(config)))
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            seen.append(("parse", dict(config)))

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            seen.append(("generate", dict(config)))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            seen.append(("describe", dict(config)))
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            seen.append(("run", dict(config)))

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "test.spec"
    spec.write_text("")
    config = tmp_path / "config.toml"
    config.write_text(
        "[plugins.parser.parser]\nvalue = 0\n[plugins.generator.generator]\nvalue = false\n"
        '[plugins.flow.test]\nvalue = ""\n'
    )
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path), "test"])
    assert main() is None
    assert seen == [
        ("recognize", {"value": 0}),
        ("parse", {"value": 0}),
        ("describe", {"value": ""}),
        ("generate", {"value": False}),
        ("run", {"value": ""}),
    ]


def test_flow_can_report_unknown_config_keys_through_run_context(tmp_path, monkeypatch, capsys):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            result = context.options.check_unknown_keys(
                config, known_keys={"known"}, section_path=("plugins", "flow", "test.with.dot")
            )
            observed.append(result)
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append("ran")

    classes = {"parser": TestParser, "test.with.dot": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "test.spec"
    spec.write_text("")
    config = tmp_path / "config.toml"
    config.write_text('[plugins.flow."test.with.dot"]\nknown = 1\ntypo = 2\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path), "test.with.dot"])

    assert main() is None
    result, ran = observed
    assert ran == "ran" and result.can_continue
    assert len(result.diagnostics) == 1
    assert result.diagnostics[0].severity == "warning"
    assert "'test.with.dot'" in result.diagnostics[0].message and "typo" in result.diagnostics[0].message
    assert capsys.readouterr().err.count("simplhdl.unknown_config_key") == 1


def test_unknown_config_key_severity_and_result_reflect_run_state():
    context = RunContext(severity_overrides={"simplhdl.unknown_config_key": "error"})
    result = context.options.check_unknown_keys(
        {"known": {"nested_typo": True}, "typo": False}, known_keys={"known"}, section_path=("section",)
    )
    assert not result.can_continue
    assert len(result.diagnostics) == 1
    assert result.diagnostics[0].severity == "error"
    assert "'section'.'typo'" in result.diagnostics[0].message
    assert tuple(context.diagnostics.diagnostics) == tuple(result.diagnostics)

    later = context.options.check_unknown_keys({"known": 1}, known_keys={"known"})
    assert not later.can_continue and not later.diagnostics


def test_argparse_actions_report_explicit_final_values(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--zero", type=int, default=9)
            parser.add_argument("--off", action="store_false", default=True)
            parser.add_argument("--empty")
            parser.add_argument("--null", action="store_const", const=None, default="default")
            parser.add_argument("-a", "--add", action="append", default=[])
            parser.add_argument("-q", action="count", default=0)
            parser.add_argument("--omitted", default="fallback")

        def describe(self, context, config, project, build_dir):
            observed.extend(
                context.cli.explicit(name) for name in ("zero", "off", "empty", "null", "add", "q", "omitted")
            )
            with pytest.raises(ValueError):
                context.cli.explicit("unknown")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "test.spec"
    spec.write_text("")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path),
            "test",
            "--zero=0",
            "--off",
            "--empty",
            "",
            "--null",
            "-a",
            "x",
            "--add",
            "y",
            "-qq",
        ],
    )
    assert main() is None
    assert observed == [0, False, "", None, ["x", "y"], 2, UNSET]


def test_warning_promoted_to_error_prevents_fallback():
    context = RunContext(severity_overrides={"simplhdl.invalid_config_option": "error"})
    calls = []

    def convert(value):
        calls.append(value)
        raise InvalidOptionValue("rejected")

    result = context.options.resolve("example", env="invalid", toml="unreached", convert=convert)
    assert not result.can_continue and not result.is_set
    assert calls == ["invalid"]
    assert result.diagnostics[0].severity == "error"


@pytest.mark.parametrize(
    "config_text", ["plugins = 1\n", "[plugins]\nparser = 1\n", "[plugins.flow]\ntest = 3\n", "[plugins\n"]
)
def test_bad_configuration_is_a_structured_fatal_before_plugin_hooks(tmp_path, monkeypatch, capsys, config_text):
    calls = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            calls.append("recognize")
            return requested.resolve()

    class TestFlow(Flow):
        pass

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    config = tmp_path / "config.toml"
    config.write_text(config_text)
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.setattr(sys, "argv", ["simpl", "-o", str(tmp_path), "test"])
    assert main() == 1
    assert not calls
    assert capsys.readouterr().err.count("simplhdl.invalid_plugin_config") == 1


@pytest.mark.parametrize(
    "cli,env,toml,expected",
    [
        ([], "2", "3", (2, "env")),
        (["--workers", "1"], "2", "3", (1, "cli")),
        ([], None, "3", (3, "toml")),
        ([], None, None, (4, "default")),
        (["--workers", "bad"], "2", "3", None),
    ],
)
def test_flow_resolves_real_configuration_sources(tmp_path, monkeypatch, cli, env, toml, expected):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--workers", default="parser-default")

        def describe(self, context, config, project, build_dir):
            def convert(value):
                try:
                    return int(value)
                except ValueError as exc:
                    raise InvalidOptionValue("expected integer") from exc

            result = context.options.resolve(
                "workers",
                cli=context.cli.explicit("workers"),
                env=os.environ.get("TEST_WORKERS", UNSET),
                toml=config.get("workers", UNSET),
                default=4,
                convert=convert,
            )
            observed.append((result.value, result.source, result.can_continue))
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append("run")

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    if env is None:
        monkeypatch.delenv("TEST_WORKERS", raising=False)
    else:
        monkeypatch.setenv("TEST_WORKERS", env)
    config = tmp_path / "config.toml"
    config.write_text("[plugins.flow.test]\n" + (f'workers = "{toml}"\n' if toml is not None else ""))
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    spec = tmp_path / "test.spec"
    spec.write_text("")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path), "test", *cli])
    assert main() == (None if expected else 1)
    assert observed == ([(*expected, True), "run"] if expected else [(None, None, False)])
