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
