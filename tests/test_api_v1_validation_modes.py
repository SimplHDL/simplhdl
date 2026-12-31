from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.project.project import ProjectError

from tests.test_api_v1_diagnostics import install_plugins


@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize("inspection", [False, True])
def test_full_validation_stops_at_the_selected_generator_boundary(tmp_path, monkeypatch, debug, inspection):
    events = []
    contexts = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            contexts.append(context)
            with project.edit():
                project.get_or_create_fileset(source_id="shared", name="inputs", library="work")

    class InvalidGenerator(Generator):
        priority = 100

        def run(self, context, config, project, flow, generator_dir):
            with project.edit() as outer:
                with project.edit() as inner:
                    project.get_or_create_fileset(source_id="shared", name="inputs", library="other")
                assert inner.result is None
            assert outer.result.can_continue and not outer.result.diagnostics
            events.append("first")

    class NoopGenerator(Generator):
        priority = 50

        def run(self, context, config, project, flow, generator_dir):
            events.append("noop")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a model validation error must stop the flow")

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "first": InvalidGenerator, "noop": NoopGenerator, "test": TestFlow},
    )
    if inspection:
        monkeypatch.setattr(sys, "argv", sys.argv[:-1] + ["info", "--flow", "test", "--files", "-g"])
    if debug:
        monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--validate-after-each-generator"] + sys.argv[1:])
    assert main() == 1
    assert events == (["first"] if debug else ["first", "noop"])
    assert any(
        item.identifier == "simplhdl.model_validation" and item.severity == "error"
        for item in contexts[0].diagnostics.diagnostics
    )


@pytest.mark.parametrize("debug", [False, True])
def test_worker_and_sequential_edits_are_validated_at_generator_boundaries(tmp_path, monkeypatch, debug):
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class EditingGenerator(Generator):
        priority = 100

        def run(self, context, config, project, flow, generator_dir):
            with project.edit() as first:
                project.add_fileset("first").add_file(tmp_path / "source.sv")
            assert first.result.can_continue and not first.result.diagnostics

            def worker():
                with project.edit() as second:
                    project.add_fileset("second").add_file(tmp_path / "source.sv")
                return second.result

            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(worker).result(timeout=5)
            assert result.can_continue and not result.diagnostics

    class NoopGenerator(Generator):
        priority = 50

        def run(self, context, config, project, flow, generator_dir):
            seen.append([item.identifier for item in context.diagnostics.diagnostics])

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            seen.append([item.identifier for item in context.diagnostics.diagnostics])

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "first": EditingGenerator, "noop": NoopGenerator, "test": TestFlow},
    )
    if debug:
        monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--validate-after-each-generator"] + sys.argv[1:])
    assert main() is None
    assert seen == [(["simplhdl.duplicate_reference"] if debug else []), ["simplhdl.duplicate_reference"]]


@pytest.mark.parametrize("debug", [False, True])
def test_noop_generator_is_checked_at_the_configured_boundary(tmp_path, monkeypatch, debug):
    original = tmp_path / "original.sv"
    other = tmp_path / "other.sv"
    original.write_text("original")
    other.write_text("other")
    first, second = tmp_path / "first.sv", tmp_path / "second.sv"
    first.symlink_to(original)
    second.symlink_to(other)
    requested, changed = Event(), Event()
    seen = []

    def retarget():
        assert requested.wait(5)
        try:
            second.unlink()
            second.symlink_to(original)
        finally:
            changed.set()

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(first)
                fileset.add_file(second)

    class FirstGenerator(Generator):
        priority = 100

        def run(self, context, config, project, flow, generator_dir):
            requested.set()
            assert changed.wait(5)

    class SecondGenerator(Generator):
        priority = 50

        def run(self, context, config, project, flow, generator_dir):
            seen.append([item.identifier for item in context.diagnostics.diagnostics])

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            seen.append([item.identifier for item in context.diagnostics.diagnostics])

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "first": FirstGenerator, "second": SecondGenerator, "test": TestFlow},
    )
    if debug:
        monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--validate-after-each-generator"] + sys.argv[1:])
    with ThreadPoolExecutor(max_workers=1) as pool:
        external_change = pool.submit(retarget)
        try:
            assert main() is None
        finally:
            requested.set()
        external_change.result(timeout=5)
    assert seen == [(["simplhdl.duplicate_reference"] if debug else []), ["simplhdl.duplicate_reference"]]


@pytest.mark.parametrize("debug", [False, True])
def test_joined_generator_workers_finish_before_the_next_priority(tmp_path, monkeypatch, debug):
    first_done = Event()
    captured = {}
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                captured["parent"] = project.add_fileset("parent")
                captured["dependency"] = project.add_fileset("dependency")
                captured["parent"].depends_on(captured["dependency"])

    class FirstGenerator(Generator):
        priority = 100

        def run(self, context, config, project, flow, generator_dir):
            def first():
                with project.edit():
                    captured["parent"].add_file(tmp_path / "parent.sv")
                events.append("first")
                first_done.set()

            def second():
                assert first_done.wait(5)
                with project.edit():
                    captured["dependency"].add_file(tmp_path / "dependency.sv")
                events.append("second")

            with ThreadPoolExecutor(max_workers=2) as pool:
                first_result = pool.submit(first)
                second_result = pool.submit(second)
                first_result.result(timeout=5)
                second_result.result(timeout=5)

    class SecondGenerator(Generator):
        priority = 50

        def run(self, context, config, project, flow, generator_dir):
            assert [ref.path.name for ref in project.files()] == ["dependency.sv", "parent.sv"]
            events.append("later")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "first": FirstGenerator, "second": SecondGenerator, "test": TestFlow},
    )
    if debug:
        monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--validate-after-each-generator"] + sys.argv[1:])
    assert main() is None
    assert events == ["first", "second", "later", "flow"]


@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize("severity", ["error", "fatal"])
def test_effective_error_in_edit_stops_the_run_immediately(tmp_path, monkeypatch, debug, severity):
    events = []

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.stop", default_severity=severity)

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class FailingGenerator(Generator):
        priority = 100

        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                context.diagnostics.emit("example.stop", message="stop immediately")
                with pytest.raises(ProjectError):
                    project.defines["after-error"] = True
            events.append("reported")

    class LaterGenerator(Generator):
        priority = 50

        def run(self, context, config, project, flow, generator_dir):
            events.append("later")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "first": FailingGenerator, "later": LaterGenerator, "test": TestFlow},
    )
    if debug:
        monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--validate-after-each-generator"] + sys.argv[1:])
    assert main() == 1
    assert events == ["reported"]
