from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import (
    DiagnosticLocation,
    DiagnosticRegistry,
    DiagnosticReporter,
    Fileset,
    Flow,
    FlowInfo,
    Parser,
    RunContext,
    SourceLocation,
)
from simplhdl.api.v1 import DiagnosticFailure
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.loader import load_plugins
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject


def install_plugins(monkeypatch, tmp_path, classes):
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])
    return spec


def test_registered_warning_is_reported_once_and_remains_structured(tmp_path, monkeypatch, capsys):
    observed = []

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.notice", default_severity="warning")

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            location = DiagnosticLocation(source_location=SourceLocation(spec_path, line=4))
            observed.append(
                context.diagnostics.emit("example.notice", message="distinct warning", locations=[location])
            )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append("flow ran")

    spec = install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    output = capsys.readouterr()
    assert (output.out + output.err).count("distinct warning") == 1
    assert f"{spec}:4" in output.err
    diagnostic, event = observed
    assert (diagnostic.identifier, diagnostic.severity, diagnostic.message) == (
        "example.notice",
        "warning",
        "distinct warning",
    )
    assert diagnostic.locations[0].source_location.path == spec
    assert diagnostic.locations[0].source_location.line == 4
    assert event == "flow ran"


def test_severity_overrides_are_specific_and_respect_unsafe_errors():
    context = RunContext(
        severity_overrides={"example.*": "error", "example.nested.*": "info", "example.nested.one": "warning"}
    )
    registry = context.diagnostic_registry
    registry.register("example.nested.one", default_severity="warning")
    registry.register("example.nested.two", default_severity="warning")
    registry.register("example.other", default_severity="warning")
    registry.register("example.unsafe", default_severity="error")
    registry.register("example.fatal", default_severity="fatal")
    context.diagnostics.configure({"example.unsafe": "info", "example.fatal": "info"})
    reporter = context.diagnostics

    assert reporter.emit("example.nested.one", message="one").severity == "warning"
    assert reporter.emit("example.nested.two", message="two").severity == "info"
    assert reporter.emit("example.other", message="other").severity == "error"
    assert reporter.emit("example.unsafe", message="unsafe").severity == "error"
    assert reporter.emit("example.unsafe", message="safe", allow_error_demotion=True).severity == "info"
    assert reporter.emit("example.fatal", message="fatal", allow_error_demotion=True).severity == "fatal"


def test_diagnostic_scopes_register_and_configure_independently():
    first = RunContext(severity_overrides={"example.*": "error"})
    second = RunContext(severity_overrides={"example.*": "info"})
    for context in (first, second):
        context.diagnostic_registry.register("example.notice", default_severity="warning")
    assert first.diagnostics.emit("example.notice", message="first").severity == "error"
    assert second.diagnostics.emit("example.notice", message="second").severity == "info"
    with pytest.raises(DiagnosticFailure):
        first.check_diagnostics()
    second.check_diagnostics()
    assert [item.message for item in second.diagnostics.diagnostics] == ["second"]


def test_unmatched_overrides_warn_after_diagnostic_registration():
    context = RunContext(severity_overrides={"missing.id": "info", "absent.*": "warning", "late.*": "error"})
    assert not context.diagnostics.diagnostics
    context.diagnostic_registry.register("late.found", default_severity="warning")
    result = context.diagnostics.validate_overrides()
    assert result.can_continue
    assert len(result.diagnostics) == 2
    assert all(item.severity == "warning" for item in result.diagnostics)
    assert {item.message for item in result.diagnostics} == {
        "No registered diagnostic matches severity override 'missing.id'",
        "No registered diagnostic matches severity override 'absent.*'",
    }


def test_standalone_diagnostic_scope_can_promote_unmatched_override_warning():
    registry = DiagnosticRegistry()
    reporter = DiagnosticReporter(
        registry, severity_overrides={"unknown.*": "warning", "simplhdl.unmatched_severity_override": "error"}
    )
    result = reporter.validate_overrides()
    assert not result.can_continue
    assert len(result.diagnostics) == 1
    assert result.diagnostics[0].severity == "error"
    assert "unknown.*" in result.diagnostics[0].message


def test_cli_promotion_prevents_later_lifecycle_stages(tmp_path, monkeypatch, capsys):
    events = []

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.warning", default_severity="warning")

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            events.append(context.diagnostics.emit("example.warning", message="promoted message"))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            events.append("describe")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--diagnostic-severity", "example.*=error"] + sys.argv[1:])
    assert main() == 1
    output = capsys.readouterr()
    assert (output.out + output.err).count("promoted message") == 1
    assert len(events) == 1 and events[0].severity == "error"


def test_toml_diagnostic_severity_applies_to_the_public_lifecycle(tmp_path, monkeypatch, capsys):
    events = []
    config = tmp_path / "simplhdl.toml"
    config.write_text('[diagnostics.severity]\n"example.warning" = "error"\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.warning", default_severity="warning")

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            events.append(context.diagnostics.emit("example.warning", message="configured warning"))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    assert len(events) == 1 and events[0].severity == "error"
    assert "error: example.warning: configured warning" in capsys.readouterr().err


@pytest.mark.parametrize("pattern", ["example.warning", "example.*"])
def test_cli_severity_overrides_toml_setting(tmp_path, monkeypatch, pattern):
    events = []
    config = tmp_path / "simplhdl.toml"
    config.write_text('[diagnostics.severity]\n"example.warning" = "error"\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.warning", default_severity="warning")

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            events.append(context.diagnostics.emit("example.warning", message="configured warning").severity)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--diagnostic-severity", f"{pattern}=warning"] + sys.argv[1:])
    assert main() is None
    assert events == ["warning", "flow"]


def test_invalid_toml_diagnostic_severity_stops_the_run(tmp_path, monkeypatch, capsys):
    events = []
    config = tmp_path / "simplhdl.toml"
    config.write_text('[diagnostics.severity]\n"example.warning" = 42\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            events.append("recognize")
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            events.append("parse")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    assert "diagnostics.severity" in capsys.readouterr().err
    assert not events


@pytest.mark.parametrize("promotion", [None, "simplhdl.unmatched_severity_override", "simplhdl.*"])
def test_cli_reports_unmatched_overrides_and_can_promote_them(tmp_path, monkeypatch, capsys, promotion):
    events = []

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("known.late", default_severity="warning")

        def recognize(self, context, config, requested):
            events.append("recognize")
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    options = [
        "--diagnostic-severity",
        "unknown.id=info",
        "--diagnostic-severity",
        "unknown.namespace.*=warning",
        "--diagnostic-severity",
        "known.*=info",
    ]
    if promotion:
        options += ["--diagnostic-severity", f"{promotion}=error"]
    monkeypatch.setattr(sys, "argv", sys.argv[:1] + options + sys.argv[1:])
    assert main() == (1 if promotion else None)
    output = capsys.readouterr().err
    assert output.count("severity override 'unknown.id'") == 1
    assert output.count("severity override 'unknown.namespace.*'") == 1
    assert "severity override 'known.*'" not in output
    assert ("error:" if promotion else "warning:") in output
    assert events == ([] if promotion else ["recognize", "flow"])


def test_unrelated_entry_point_import_failure_does_not_block_healthy_flow(tmp_path, monkeypatch, caplog):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            events.append("parse")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    entries = [
        EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in ("broken", "parser", "test")
    ]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    load_healthy = EntryPoint.load

    def load(entry):
        if entry.name == "broken":
            raise ImportError("missing optional dependency")
        return load_healthy(entry)

    monkeypatch.setattr(EntryPoint, "load", load)
    assert main() is None
    assert events == ["parse", "flow"]
    assert "missing optional dependency" in caplog.text


def test_nonclass_entry_point_does_not_block_healthy_plugins(tmp_path, monkeypatch, caplog, capsys):
    events = []

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.notice", default_severity="warning")

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.diagnostics.emit("example.notice", message="healthy plugin warning")
            events.append("parse")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    entries = [
        EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in ("invalid", "parser", "test")
    ]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    load_healthy = EntryPoint.load
    monkeypatch.setattr(
        EntryPoint, "load", lambda entry: (lambda: None) if entry.name == "invalid" else load_healthy(entry)
    )

    assert main() is None
    assert events == ["parse", "flow"]
    assert "invalid" in caplog.text and "not a valid" in caplog.text
    assert capsys.readouterr().err.count("healthy plugin warning") == 1


def test_duplicate_registration_fails_before_project_creation(tmp_path, monkeypatch, capsys):
    events = []

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.duplicate", default_severity="warning")
            registry.register("example.duplicate", default_severity="error")

        def recognize(self, context, config, requested):
            events.append("recognize")

    class TestFlow(Flow):
        pass

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr("simplhdl.simplhdl.Simplhdl.create_project", lambda *args: events.append("project created"))
    assert main() == 1
    output = capsys.readouterr()
    assert (output.out + output.err).count("example.duplicate") == 1
    assert not events


def test_model_validation_result_reports_cycle_and_stops_flow(tmp_path, monkeypatch, capsys):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit() as edit:
                assert edit.result is None
                first = project.add_fileset("first")
                second = project.add_fileset("second")
                first.depends_on(second)
                second.depends_on(first)
            observed.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            observed.append("flow ran")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    output = capsys.readouterr()
    assert (output.out + output.err).count("Cyclic dependency found") == 1
    assert len(observed) == 1
    result = observed[0]
    assert not result.can_continue
    assert len(result.diagnostics) == 1
    assert result.diagnostics[0].severity == "error"
    assert "Cyclic dependency found" in result.diagnostics[0].message
    locations = result.diagnostics[0].locations
    assert all(isinstance(location.model_object, Fileset) for location in locations)
    assert {location.model_object.name for location in locations} == {"first", "second"}
    assert all(location.source_location is None for location in locations)


def test_model_cycle_cannot_be_demoted_by_cli(tmp_path, monkeypatch, capsys):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit() as edit:
                fileset = project.add_fileset("cycle")
                fileset.depends_on(fileset)
            results.append(edit.result)

    class TestFlow(Flow):
        pass

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr(
        sys, "argv", sys.argv[:1] + ["--diagnostic-severity", "simplhdl.model_validation=info"] + sys.argv[1:]
    )
    assert main() == 1
    output = capsys.readouterr()
    assert "cannot demote error diagnostic" in output.err
    assert not results[0].can_continue
    assert results[0].diagnostics[0].severity == "error"


def test_unregistered_emission_is_a_reported_plugin_failure(tmp_path, monkeypatch, capsys):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.diagnostics.emit("example.missing", message="not registered")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            events.append("flow ran")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    output = capsys.readouterr()
    assert (output.out + output.err).count("Unregistered diagnostic identifier: example.missing") == 1
    assert not events


def test_plugin_registration_failure_has_structured_pre_project_diagnostic(monkeypatch):
    entry = EntryPoint(name="broken", value="tests:broken", group="simplhdl.plugins")
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: [entry])
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})

    class BrokenParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            raise RuntimeError("registration failed")

    monkeypatch.setattr(EntryPoint, "load", lambda entry: BrokenParser)
    context = RunContext()
    with pytest.raises(DiagnosticFailure):
        load_plugins(context)
    (diagnostic,) = context.diagnostics.diagnostics
    assert diagnostic.severity == "fatal"
    assert "broken" in diagnostic.message and "registration failed" in diagnostic.message


def test_edit_success_exposes_empty_validation_result(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit() as edit:
                project.add_fileset("valid")
            results.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert results[0].can_continue and not results[0].diagnostics


def test_unexpected_plugin_exception_is_reported_as_fatal(tmp_path, monkeypatch, capsys):
    class TestParser(Parser):
        def recognize(self, context, config, requested):
            raise RuntimeError("unexpected recognition failure")

    class TestFlow(Flow):
        pass

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    output = capsys.readouterr()
    assert (output.out + output.err).count("unexpected recognition failure") == 1
