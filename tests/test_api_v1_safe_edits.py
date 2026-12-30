from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.generator import GeneratorBase
from simplhdl.project.project import ProjectError

from tests.test_api_v1_diagnostics import install_plugins


def test_nested_edits_share_the_outer_validation(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit() as outer:
                project.defines["before"] = 1
                with project.edit() as inner:
                    project.defines["after"] = project.defines["before"] + 1
                assert inner.result is None
                assert project.defines["after"] == 2
            results.append(outer.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert project.defines["after"] == 2

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() is None
    assert results[0].can_continue and not results[0].diagnostics


def test_generator_cannot_open_two_outer_edits(tmp_path, monkeypatch):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                project.defines["first"] = 1
            with project.edit():
                project.defines["second"] = 2

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    assert not events


def test_concurrent_edits_and_reads_do_not_expose_partial_changes(tmp_path, monkeypatch):
    source = tmp_path / "source.sv"
    destination = tmp_path / "moved.sv"
    opened, release, attempting = Event(), Event(), Event()
    observations = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.defines["state"] = "old"
                project.add_fileset("inputs").add_file(source)
            settings = project.defines
            reference = project.files()[0]

            def writer():
                with project.edit():
                    settings["state"] = "partial"
                    assert settings["state"] == "partial"
                    opened.set()
                    assert release.wait(5)
                    settings["state"] = "complete"
                    project.relocate_file(reference, path=destination)

            def reader():
                assert opened.wait(5)
                with pytest.raises(ProjectError):
                    settings["illegal"] = True
                attempting.set()
                observations.append((settings["state"], reference.path))
                with project.edit():
                    observations.append((settings["state"], reference.path))

            with ThreadPoolExecutor(max_workers=2) as pool:
                write = pool.submit(writer)
                read = pool.submit(reader)
                try:
                    assert attempting.wait(5)
                finally:
                    release.set()
                write.result(timeout=5)
                read.result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert observations == [("complete", destination), ("complete", destination)]


def test_caught_nested_edit_exception_retains_its_traceback_and_aborts(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            try:
                with project.edit():
                    try:
                        with project.edit():
                            raise ValueError("nested edit failed")
                    except ValueError:
                        pass
            except ProjectError:
                pass
            with pytest.raises(ProjectError):
                with project.edit():
                    pass
            observed.extend(context.diagnostics.diagnostics)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    (diagnostic,) = [item for item in observed if isinstance(item.cause, ValueError)]
    assert diagnostic.severity == "fatal"
    assert diagnostic.cause.__traceback__ is not None


def test_caught_inactive_reference_failure_stops_subsequent_edits(tmp_path, monkeypatch):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("input").add_file(tmp_path / "source.sv")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            old = project.files()[0]
            with project.edit():
                project.add_generated_file(
                    generator_dir / "new.sv", fileset=old.fileset, file_type=None, replaces=old
                )
                with pytest.raises(ProjectError, match="inactive"):
                    project.update_file(old, library="other")
                with pytest.raises(ProjectError):
                    project.defines["after-failure"] = 1
            events.extend(context.diagnostics.diagnostics)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("inactive-reference misuse must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    assert any("inactive" in diagnostic.message and diagnostic.severity == "fatal" for diagnostic in events)


def test_deferred_generator_validation_still_checks_before_flow(tmp_path, monkeypatch):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit() as edit:
                project.get_or_create_fileset(source_id="shared", name="inputs", library="work")
            assert edit.result.can_continue

    class InvalidGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit() as edit:
                project.get_or_create_fileset(source_id="shared", name="inputs", library="different")
            events.append(edit.result)

    class LaterGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            events.append("later")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("deferred errors must stop the flow")

    install_plugins(
        monkeypatch, tmp_path, {"parser": TestParser, "first": InvalidGenerator, "later": LaterGenerator, "test": TestFlow}
    )
    monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--defer-model-validation"] + sys.argv[1:])
    assert main() == 1
    assert events == [None, "later"]


def test_failed_edit_rejects_a_waiting_peer(tmp_path, monkeypatch):
    failure_published = Event()
    peer_finished = Event()

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            def failing_worker():
                try:
                    with project.edit():
                        raise ValueError("abandon run")
                except ValueError:
                    failure_published.set()

            def peer():
                assert failure_published.wait(5)
                try:
                    with pytest.raises(ProjectError):
                        with project.edit():
                            project.defines["too-late"] = True
                finally:
                    peer_finished.set()

            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(failing_worker)
                second = pool.submit(peer)
                first.result(timeout=5)
                second.result(timeout=5)
            assert peer_finished.is_set()

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    assert peer_finished.is_set()


def test_legacy_generator_dispatch_excludes_concurrent_v1_readers(tmp_path, monkeypatch):
    attempted = Event()
    state = {}

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                project.defines["state"] = "old"

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            self.project.defines["state"] = "partial"

            def read():
                attempted.set()
                return state["project"].defines["state"]

            state["future"] = state["pool"].submit(read)
            assert attempted.wait(5)
            self.project.defines["state"] = "complete"

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            state["observed"] = state["future"].result(timeout=5)

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() is None
    assert state["observed"] == "complete"


def test_target_preserves_deferred_validation_mode(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_target("smoke", flow="test", cwd=tmp_path)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit() as edit:
                project.defines["ready"] = True
            results.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert project.defines["ready"] is True

    spec = install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "--defer-model-validation", "run", "-t", "smoke"]
    )
    assert main() is None
    assert results == [None]


def test_edit_validation_result_excludes_another_workers_diagnostic(tmp_path, monkeypatch):
    validating, reported = Event(), Event()
    results = []

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.peer", default_severity="warning")

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            original_sink = context.diagnostics.sink

            def sink(diagnostic):
                if diagnostic.identifier == "simplhdl.order_override":
                    validating.set()
                    assert reported.wait(5)
                if original_sink is not None:
                    original_sink(diagnostic)

            def peer():
                assert validating.wait(5)
                try:
                    context.diagnostics.emit("example.peer", message="independent worker")
                finally:
                    reported.set()

            context.diagnostics.sink = sink
            try:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    worker = pool.submit(peer)
                    with project.edit() as edit:
                        fileset = project.add_fileset("inputs")
                        fileset.add_file(tmp_path / "first.txt", order=90)
                        fileset.add_file(tmp_path / "second.txt", order=10)
                    worker.result(timeout=5)
                results.append((edit.result, tuple(context.diagnostics.diagnostics)))
            finally:
                context.diagnostics.sink = original_sink

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    result, all_diagnostics = results[0]
    assert result.can_continue
    assert [item.identifier for item in result.diagnostics] == ["simplhdl.order_override"]
    assert {item.identifier for item in all_diagnostics} == {"simplhdl.order_override", "example.peer"}


@pytest.mark.xfail(strict=True, reason="Generator execution is not yet associated with worker-thread edits")
def test_generator_worker_threads_share_one_outer_edit_allowance(tmp_path, monkeypatch):
    first_done, release_first = Event(), Event()
    outcomes = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            def first():
                try:
                    with project.edit():
                        project.defines["first"] = 1
                        with project.edit():
                            project.defines["nested"] = 2
                    first_done.set()
                    assert release_first.wait(5)
                finally:
                    first_done.set()

            def second():
                assert first_done.wait(5)
                try:
                    with project.edit():
                        project.defines["second"] = 3
                except ProjectError:
                    outcomes.append("rejected")
                else:
                    outcomes.append("accepted")

            with ThreadPoolExecutor(max_workers=2) as pool:
                one = pool.submit(first)
                try:
                    assert first_done.wait(5)
                    pool.submit(second).result(timeout=5)
                finally:
                    release_first.set()
                one.result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outcomes.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    assert outcomes == ["rejected"]


@pytest.mark.xfail(strict=True, reason="Generator execution is not yet associated with worker-thread edits")
def test_generator_worker_edit_uses_deferred_validation_mode(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            def worker():
                with project.edit() as edit:
                    project.defines["ready"] = True
                results.append(edit.result)

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(worker).result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert project.defines["ready"] is True

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--defer-model-validation"] + sys.argv[1:])
    assert main() is None
    assert results == [None]


@pytest.mark.xfail(strict=True, reason="Generator execution is not yet associated with worker-thread edits")
def test_generator_workers_using_parser_captured_project_share_one_edit_allowance(tmp_path, monkeypatch):
    captured = {}
    outcomes = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            captured["project"] = project
            with project.edit():
                captured["reference"] = project.add_fileset("input").add_file(tmp_path / "input.sv")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            def first():
                with captured["project"].edit():
                    project.update_file(captured["reference"], library="work")
                    assert project.files()[0].library == "work"

            def second():
                try:
                    with captured["project"].edit():
                        captured["project"].defines["late"] = True
                except ProjectError:
                    outcomes.append("rejected")
                else:
                    outcomes.append("accepted")

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(first).result(timeout=5)
                pool.submit(second).result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outcomes.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    assert outcomes == ["rejected"]


def test_parser_worker_edit_is_not_charged_to_running_generator(tmp_path, monkeypatch):
    allow_parser_worker = Event()
    captured = {}

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                captured["reference"] = project.add_fileset("input").add_file(tmp_path / "input.sv")

            def worker():
                assert allow_parser_worker.wait(5)
                with project.edit():
                    project.defines["parser-worker"] = True

            captured["worker"] = captured["pool"].submit(worker)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                project.update_file(captured["reference"], library="work")
            allow_parser_worker.set()
            captured["worker"].result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert project.files()[0].library == "work"
            assert project.defines["parser-worker"] is True

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    with ThreadPoolExecutor(max_workers=1) as pool:
        captured["pool"] = pool
        try:
            assert main() is None
        finally:
            allow_parser_worker.set()


def test_compile_plan_result_excludes_another_workers_diagnostic(tmp_path, monkeypatch):
    validating, reported = Event(), Event()
    results = []

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.peer", default_severity="warning")

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.rdl")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            source = project.files()[0]
            with project.edit():
                predecessor = project.add_generated_file(
                    generator_dir / "package.sv", fileset=source.fileset, file_type=None
                )
                project.add_generated_file(
                    generator_dir / "module.sv", fileset=source.fileset, file_type=None, after=[predecessor]
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            original_sink = context.diagnostics.sink

            def sink(diagnostic):
                if diagnostic.identifier == "simplhdl.model_validation":
                    validating.set()
                    assert reported.wait(5)
                if original_sink is not None:
                    original_sink(diagnostic)

            def peer():
                assert validating.wait(5)
                try:
                    context.diagnostics.emit("example.peer", message="independent worker")
                finally:
                    reported.set()

            context.diagnostics.sink = sink
            try:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    worker = pool.submit(peer)
                    result = project.validate_compile_plan([project.files(generated=True)[1]])
                    worker.result(timeout=5)
                results.append((result, tuple(context.diagnostics.diagnostics)))
            finally:
                context.diagnostics.sink = original_sink

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    result, all_diagnostics = results[0]
    assert not result.can_continue
    assert [item.identifier for item in result.diagnostics] == ["simplhdl.model_validation"]
    assert {item.identifier for item in all_diagnostics} == {"simplhdl.model_validation", "example.peer"}
