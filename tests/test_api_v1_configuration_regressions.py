from __future__ import annotations

import argparse
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import UNSET, DiagnosticFailure, Flow, FlowInfo, Generator, InvalidOptionValue, Parser, RunContext
from simplhdl.cli.arguments import parse_arguments
from simplhdl.plugin.flow import FlowBase, FlowFactory
from simplhdl.plugin.generator import GeneratorBase, GeneratorFactory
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


def test_v1_argparse_converter_failure_is_structured(tmp_path, monkeypatch):
    cause = FileNotFoundError("argument converter failed")
    root = RuntimeError("underlying cause")
    observed = []

    def convert(value):
        raise cause from root

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--value", type=convert)

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=["--value", "x"])
    context = RunContext(sink=observed.append)
    load_plugins(context)
    with pytest.raises(DiagnosticFailure):
        parse_arguments(context=context)
    (diagnostic,) = context.diagnostics.diagnostics
    assert observed == [diagnostic]
    assert diagnostic.identifier == "simplhdl.plugin_error" and diagnostic.severity == "fatal"
    assert diagnostic.cause is cause and cause.__cause__ is root and cause.__traceback__ is not None


def test_v1_argparse_converter_failure_is_displayed_once(tmp_path, monkeypatch, capsys, caplog):
    events = []

    def convert(value):
        events.append(value)
        raise FileNotFoundError("argument converter failed")

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--value", type=convert)

        def run(self, context, config, project, info):
            events.append("flow ran")

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=["--value", "x"])
    assert main() == 1
    output = capsys.readouterr().err
    assert output.count("argument converter failed") == 1 and "simplhdl.plugin_error" in output
    assert events == ["x"]
    assert not any("argument converter failed" in record.message for record in caplog.records)


def test_v1_custom_action_failure_is_structured(tmp_path, monkeypatch):
    cause = FileNotFoundError("argument action failed")

    class FinalAction(argparse.Action):
        def __init_subclass__(cls, **kwargs):
            raise TypeError("action cannot be subclassed")

        def __call__(self, parser, namespace, values, option_string=None):
            raise cause

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--value", action=FinalAction)

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=["--value", "x"])
    context = RunContext()
    load_plugins(context)
    with pytest.raises(DiagnosticFailure):
        parse_arguments(context=context)
    (diagnostic,) = context.diagnostics.diagnostics
    assert diagnostic.identifier == "simplhdl.plugin_error" and diagnostic.cause is cause
    assert cause.__traceback__ is not None


def test_v1_custom_action_keeps_argparse_semantics(tmp_path, monkeypatch, capsys):
    events = []

    class FinalAction(argparse.Action):
        def __init_subclass__(cls, **kwargs):
            raise TypeError("action cannot be subclassed")

        def __call__(self, parser, namespace, values, option_string=None):
            events.append((parser.get_default(self.dest), self.option_strings, option_string))
            setattr(namespace, self.dest, values.upper())

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            group = parser.add_mutually_exclusive_group(required=True)
            group.add_argument("--custom", action=FinalAction, default="default", help="default: %(default)s")
            group.add_argument("--other", action="store_true")

        def describe(self, context, config, project, build_dir):
            events.append(context.cli.explicit("custom"))
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=["--custom", "x"])
    assert main() is None
    assert events == [("default", ["--custom"], "--custom"), "X"]

    with pytest.raises(SystemExit) as exc:
        parse_arguments(["test", "--help"], context=RunContext())
    assert exc.value.code == 0 and "default: default" in capsys.readouterr().out


def test_custom_action_argument_error_remains_a_usage_error(tmp_path, monkeypatch, capsys):
    class RejectingAction(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            raise argparse.ArgumentError(self, "invalid action input")

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--value", action=RejectingAction)

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=["--value", "x"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    output = capsys.readouterr().err
    assert "usage:" in output and "invalid action input" in output and "simplhdl.plugin_error" not in output


@pytest.mark.parametrize(
    "error",
    [ValueError("invalid"), TypeError("invalid"), argparse.ArgumentTypeError("invalid"), InvalidOptionValue("invalid")],
)
def test_expected_argparse_converter_errors_remain_usage_errors(tmp_path, monkeypatch, capsys, error):
    def convert(value):
        raise error

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--value", type=convert)

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=["--value", "x"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    output = capsys.readouterr().err
    assert "usage:" in output and "simplhdl.plugin_error" not in output


def test_nested_v1_registered_type_failure_is_structured(tmp_path, monkeypatch):
    cause = FileNotFoundError("nested type failed")

    def convert(value):
        raise cause

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            nested = parser.add_subparsers().add_parser("nested")
            nested.register("type", "custom", convert)
            nested.add_argument("value", type="custom")

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=["nested", "x"])
    context = RunContext()
    load_plugins(context)
    with pytest.raises(DiagnosticFailure):
        parse_arguments(context=context)
    (diagnostic,) = context.diagnostics.diagnostics
    assert diagnostic.identifier == "simplhdl.plugin_error" and diagnostic.cause is cause


def test_v1_registered_default_type_failure_is_structured(tmp_path, monkeypatch):
    cause = FileNotFoundError("default type failed")

    def convert(value):
        raise cause

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.register("type", None, convert)
            parser.add_argument("--value")

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow}, arguments=["--value", "x"])
    context = RunContext()
    load_plugins(context)
    with pytest.raises(DiagnosticFailure):
        parse_arguments(context=context)
    (diagnostic,) = context.diagnostics.diagnostics
    assert diagnostic.identifier == "simplhdl.plugin_error" and diagnostic.cause is cause


def test_legacy_argparse_converter_failure_is_not_classified_as_v1(tmp_path, monkeypatch):
    cause = FileNotFoundError("legacy converter failure")

    def convert(value):
        raise cause

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy").add_argument("--value", type=convert)

        def run(self):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "legacy": LegacyFlow}, "legacy", ["--value", "x"])
    context = RunContext()
    load_plugins(context)
    with pytest.raises(FileNotFoundError) as exc:
        parse_arguments(context=context)
    assert exc.value is cause and not context.diagnostics.diagnostics


def test_legacy_custom_action_failure_is_not_classified_as_v1(tmp_path, monkeypatch):
    cause = FileNotFoundError("legacy action failure")

    class LegacyAction(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            raise cause

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy").add_argument("--value", action=LegacyAction)

        def run(self):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "legacy": LegacyFlow}, "legacy", ["--value", "x"])
    context = RunContext()
    load_plugins(context)
    with pytest.raises(FileNotFoundError) as exc:
        parse_arguments(context=context)
    assert exc.value is cause and not context.diagnostics.diagnostics


def test_core_argparse_failure_is_not_classified_as_v1(tmp_path, monkeypatch):
    cause = FileNotFoundError("core namespace failure")

    class BrokenNamespace(argparse.Namespace):
        def __setattr__(self, name, value):
            if name == "value" and value == "x":
                raise cause
            super().__setattr__(name, value)

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--value")

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "test": TestFlow})
    context = RunContext()
    load_plugins(context)
    with pytest.raises(FileNotFoundError) as exc:
        parse_arguments(["test", "--value", "x"], namespace=BrokenNamespace(), context=context)
    assert exc.value is cause and not context.diagnostics.diagnostics


def test_v1_generator_constructor_failure_is_structured(tmp_path, monkeypatch, capsys):
    contexts = []
    events = []
    cause = FileNotFoundError("generator constructor failed")
    root = RuntimeError("underlying cause")

    class TestGenerator(Generator):
        def __init__(self):
            raise cause from root

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            contexts.append(context)
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow ran")

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    (diagnostic,) = contexts[0].diagnostics.diagnostics
    assert diagnostic.identifier == "simplhdl.plugin_error" and diagnostic.severity == "fatal"
    assert diagnostic.cause is cause and cause.__cause__ is root and cause.__traceback__ is not None
    assert not events
    assert capsys.readouterr().err.count("generator constructor failed") == 1


@pytest.mark.parametrize("flow", ["legacy", "info"])
def test_v1_generator_constructor_failure_is_structured_in_legacy_flows(tmp_path, monkeypatch, capsys, flow):
    contexts = []
    cause = FileNotFoundError("v1 generator constructor failed")

    class TestParser(ExampleParser):
        def recognize(self, context, config, requested):
            contexts.append(context)
            return requested.resolve()

    class TestGenerator(Generator):
        def __init__(self):
            raise cause

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("the flow must not run")

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow}
    install_plugins(monkeypatch, tmp_path, classes, flow, arguments=("-g",) if flow == "info" else ())
    assert main() == 1
    (diagnostic,) = contexts[0].diagnostics.diagnostics
    assert diagnostic.identifier == "simplhdl.plugin_error" and diagnostic.cause is cause
    assert capsys.readouterr().err.count("v1 generator constructor failed") == 1


def test_legacy_generator_constructor_failure_is_not_classified_as_v1(tmp_path, monkeypatch, caplog):
    contexts = []

    class LegacyGenerator(GeneratorBase):
        def __init__(self, name, args, project, builddir):
            raise FileNotFoundError("legacy generator failed")

        def run(self, flow):
            pass

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            contexts.append(context)
            return FlowInfo(categories={"test"}, build_dir=build_dir)

    install_plugins(monkeypatch, tmp_path, {"parser": ExampleParser, "generator": LegacyGenerator, "test": TestFlow})
    assert main() == 1
    assert not contexts[0].diagnostics.diagnostics
    assert "legacy generator failed" in caplog.text
