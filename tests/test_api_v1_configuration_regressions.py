from __future__ import annotations

import argparse
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import UNSET, DiagnosticFailure, Flow, FlowInfo, Generator, Parser, RunContext
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.loader import load_plugins
from simplhdl.plugin.parser import ParserFactory


def install_plugins(monkeypatch, tmp_path, classes, flow="test", arguments=()):
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    spec = tmp_path / "project.spec"
    spec.write_text("")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path), flow, *arguments])


class ExampleParser(Parser):
    def recognize(self, context, config, requested):
        return requested.resolve()

    def parse(self, context, config, project, spec_path):
        pass


@pytest.mark.parametrize("stage", ["converter", "validator", "hook"])
def test_unexpected_plugin_failure_is_structured_once_without_fallback(tmp_path, monkeypatch, capsys, caplog, stage):
    contexts = []
    calls = []
    cause = FileNotFoundError("plugin callback missing data")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            contexts.append(context)

            def convert(value):
                calls.append(("convert", value))
                if stage == "converter":
                    raise cause
                return value

            def validate(value):
                calls.append(("validate", value))
                if stage == "validator":
                    raise cause

            if stage == "hook":
                raise cause
            context.options.resolve("test", env="candidate", toml="fallback", convert=convert, validate=validate)
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            calls.append(("run",))

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow})
    assert main() == 1
    (diagnostic,) = contexts[0].diagnostics.diagnostics
    assert diagnostic.identifier == "simplhdl.plugin_error" and diagnostic.severity == "fatal"
    assert diagnostic.cause is cause and cause.__traceback__ is not None
    assert all("fallback" not in call and "run" not in call for call in calls)
    assert capsys.readouterr().err.count("plugin callback missing data") == 1
    assert not any("plugin callback missing data" in record.message for record in caplog.records)


def test_standalone_resolver_preserves_unexpected_failure_when_caught():
    context = RunContext()
    cause = FileNotFoundError("callback failure")

    def convert(value):
        raise cause

    with pytest.raises(FileNotFoundError) as raised:
        context.options.resolve("test", env="candidate", default="fallback", convert=convert)
    assert raised.value is cause
    (diagnostic,) = context.diagnostics.diagnostics
    assert context.diagnostics.failed and diagnostic.identifier == "simplhdl.plugin_error"
    assert diagnostic.cause is cause and cause.__traceback__ is not None


def test_caught_unexpected_converter_failure_still_prevents_flow(tmp_path, monkeypatch, capsys):
    contexts = []
    events = []

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            contexts.append(context)

            def convert(value):
                raise FileNotFoundError("caught converter failure")

            try:
                context.options.resolve("test", env="bad", default="fallback", convert=convert)
            except FileNotFoundError:
                pass
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow ran")

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow})
    assert main() == 1
    assert not events
    assert [item.identifier for item in contexts[0].diagnostics.diagnostics] == ["simplhdl.plugin_error"]
    assert capsys.readouterr().err.count("caught converter failure") == 1


@pytest.mark.parametrize("flow", ["test", "custom"])
def test_non_subclassable_custom_action_does_not_break_flows(tmp_path, monkeypatch, flow):
    events = []

    class FinalAction(argparse.Action):
        def __init_subclass__(cls, **kwargs):
            raise TypeError("action cannot be subclassed")

        def __call__(self, parser, namespace, values, option_string=None):
            setattr(namespace, self.dest, values.upper())

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("test ran")

    class CustomFlow(TestFlow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--custom", action=FinalAction)

        def run(self, context, config, project, info):
            events.append(context.cli.explicit("custom"))

    arguments = ["--custom", "value"] if flow == "custom" else []
    install_plugins(
        monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow, "custom": CustomFlow}, flow, arguments
    )
    assert main() is None
    assert events == (["VALUE"] if flow == "custom" else ["test ran"])


@pytest.mark.parametrize(
    "arguments,explicit,expected", [([], UNSET, "environment"), (["default"], "default", "default"), ([""], "", "")]
)
def test_optional_positional_defaults_do_not_override_environment(tmp_path, monkeypatch, arguments, explicit, expected):
    observed = []

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("value", nargs="?", default="default")

        def describe(self, context, config, project, build_dir):
            value = context.cli.explicit("value")
            result = context.options.resolve("value", cli=value, env="environment", toml="configuration")
            observed.append((value, result.value))
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=arguments)
    assert main() is None
    assert observed == [(explicit, expected)]


@pytest.mark.parametrize("stage", ["recognize", "parse", "generator", "run"])
def test_unexpected_failure_at_each_v1_hook_keeps_its_cause(tmp_path, monkeypatch, capsys, stage):
    contexts = []
    cause = FileNotFoundError(f"failure in {stage}")
    root = ValueError("underlying cause")

    def fail(context, current):
        contexts.append(context)
        if stage == current:
            raise cause from root

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            fail(context, "recognize")
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            fail(context, "parse")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            fail(context, "generator")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            fail(context, "run")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    (diagnostic,) = contexts[0].diagnostics.diagnostics
    assert diagnostic.identifier == "simplhdl.plugin_error"
    assert diagnostic.cause is cause and cause.__cause__ is root and cause.__traceback__ is not None
    assert capsys.readouterr().err.count(f"failure in {stage}") == 1


def test_argument_declaration_failure_is_reported_as_plugin_failure(tmp_path, monkeypatch, capsys):
    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            raise FileNotFoundError("argument hook failed")

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow})
    assert main() == 1
    stderr = capsys.readouterr().err
    assert stderr.count("argument hook failed") == 1 and "simplhdl.plugin_error" in stderr


def test_registration_hook_failure_retains_original_exception(tmp_path, monkeypatch):
    cause = FileNotFoundError("registration hook failed")

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            raise cause

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser})
    context = RunContext()
    with pytest.raises(DiagnosticFailure):
        load_plugins(context)
    (diagnostic,) = context.diagnostics.diagnostics
    assert diagnostic.identifier == "simplhdl.plugin_registration"
    assert diagnostic.cause is cause and cause.__traceback__ is not None


def test_argparse_invalid_input_remains_a_usage_error(tmp_path, monkeypatch, capsys):
    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--count", type=int)

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=["--count", "no"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    stderr = capsys.readouterr().err
    assert "usage:" in stderr and "invalid int value" in stderr and "simplhdl.plugin_error" not in stderr
