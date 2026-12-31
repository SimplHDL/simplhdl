from __future__ import annotations

import sys
from threading import Barrier, Event

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.generator import GeneratorBase
from simplhdl.project.project import ProjectError

from tests.test_api_v1_diagnostics import install_plugins


def test_equal_priority_generators_run_in_registered_name_order(tmp_path, monkeypatch):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            events.append((generator_dir.name, flow.build_dir))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append(("flow", info.build_dir))

    install_plugins(
        monkeypatch, tmp_path, {"parser": TestParser, "zebra": TestGenerator, "alpha": TestGenerator, "test": TestFlow}
    )
    assert main() is None
    assert events == [
        ("alpha", tmp_path / "build/test"),
        ("zebra", tmp_path / "build/test"),
        ("flow", tmp_path / "build/test"),
    ]


def test_parallel_peers_finish_before_lower_priority_starts(tmp_path, monkeypatch):
    barrier = Barrier(2, timeout=5)
    finished = set()

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class Peer(Generator):
        priority = 100

        def run(self, context, config, project, flow, generator_dir):
            barrier.wait()
            with project.edit():
                project.add_fileset(generator_dir.name)
            finished.add(generator_dir.name)

    class Later(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert finished == {"alpha", "zebra"}
            assert {fileset.name for fileset in project.filesets()} >= finished

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            finished.add("flow")

    install_plugins(
        monkeypatch, tmp_path, {"parser": TestParser, "zebra": Peer, "alpha": Peer, "later": Later, "test": TestFlow}
    )
    monkeypatch.setattr(
        sys, "argv", sys.argv[:1] + ["--parallel-generators", "--generator-workers", "2"] + sys.argv[1:]
    )
    assert main() is None
    assert finished == {"alpha", "zebra", "flow"}


def test_fatal_edit_waits_for_peer_and_prevents_later_edits_and_hooks(tmp_path, monkeypatch):
    both_started = Barrier(2, timeout=5)
    failed = Event()
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class Failing(Generator):
        def run(self, context, config, project, flow, generator_dir):
            both_started.wait()
            try:
                with project.edit():
                    raise ValueError("fatal edit")
            finally:
                failed.set()

    class Peer(Generator):
        def run(self, context, config, project, flow, generator_dir):
            both_started.wait()
            assert failed.wait(5)
            with pytest.raises(ProjectError), project.edit():
                project.add_fileset("too late")
            events.append("peer joined")

    class Queued(Generator):
        def run(self, context, config, project, flow, generator_dir):
            events.append("queued")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "a-fail": Failing, "b-peer": Peer, "z-queued": Queued, "test": TestFlow},
    )
    monkeypatch.setattr(
        sys, "argv", sys.argv[:1] + ["--parallel-generators", "--generator-workers", "2"] + sys.argv[1:]
    )
    assert main() == 1
    assert events == ["peer joined"]


def test_parallel_read_waits_for_a_complete_edit(tmp_path, monkeypatch):
    edit_started, read_started = Event(), Event()
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class Writer(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                project.add_fileset("first")
                edit_started.set()
                assert read_started.wait(5)
                project.add_fileset("second")

    class Reader(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert edit_started.wait(5)
            read_started.set()
            observed.extend(item.name for item in project.filesets())

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "reader": Reader, "writer": Writer, "test": TestFlow})
    monkeypatch.setattr(
        sys, "argv", sys.argv[:1] + ["--parallel-generators", "--generator-workers", "2"] + sys.argv[1:]
    )
    assert main() is None
    assert set(observed) >= {"first", "second"}


def test_fatal_diagnostic_stops_mutation_inside_an_active_peer_edit(tmp_path, monkeypatch):
    edit_started, fatal_reported = Event(), Event()
    events = []

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("test.stop", default_severity="fatal")

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class Writer(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                project.add_fileset("before")
                edit_started.set()
                assert fatal_reported.wait(5)
                with pytest.raises(ProjectError):
                    project.add_fileset("after")
            events.append("writer stopped")

    class Reporter(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert edit_started.wait(5)
            context.diagnostics.emit("test.stop", message="stop")
            fatal_reported.set()

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(
        monkeypatch, tmp_path, {"parser": TestParser, "reporter": Reporter, "writer": Writer, "test": TestFlow}
    )
    monkeypatch.setattr(
        sys, "argv", sys.argv[:1] + ["--parallel-generators", "--generator-workers", "2"] + sys.argv[1:]
    )
    assert main() == 1
    assert events == ["writer stopped"]


def test_mixed_legacy_and_v1_peers_can_run_concurrently(tmp_path, monkeypatch):
    barrier = Barrier(2, timeout=5)
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class Legacy(GeneratorBase):
        def run(self, flow):
            barrier.wait()
            assert self.builddir == tmp_path / "build/test/legacy"
            assert self.builddir.is_dir()
            assert flow.builddir == tmp_path / "build/test"
            events.append("legacy")

    class V1(Generator):
        def run(self, context, config, project, flow, generator_dir):
            barrier.wait()
            with project.edit():
                project.add_fileset("v1")
            events.append("v1")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert sorted(events) == ["legacy", "v1"]
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": Legacy, "v1": V1, "test": TestFlow})
    monkeypatch.setattr(
        sys, "argv", sys.argv[:1] + ["--parallel-generators", "--generator-workers", "2"] + sys.argv[1:]
    )
    assert main() is None
    assert events[-1] == "flow"


def test_priority_override_uses_registered_name(tmp_path, monkeypatch):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class SharedClass(Generator):
        def run(self, context, config, project, flow, generator_dir):
            events.append(generator_dir.name)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    config = tmp_path / "config.toml"
    config.write_text("[generator.priority]\nzebra = 90\nSharedClass = 100\n")
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    install_plugins(
        monkeypatch, tmp_path, {"parser": TestParser, "alpha": SharedClass, "zebra": SharedClass, "test": TestFlow}
    )
    assert main() is None
    assert events == ["zebra", "alpha", "flow"]


def test_debug_validation_serializes_parallel_peers(tmp_path, monkeypatch):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.get_or_create_fileset(source_id="shared", name="inputs", library="work")

    class Invalid(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                project.get_or_create_fileset(source_id="shared", name="inputs", library="other")
            events.append("invalid")

    class Later(Generator):
        def run(self, context, config, project, flow, generator_dir):
            events.append("later")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "a": Invalid, "b": Later, "test": TestFlow})
    monkeypatch.setattr(
        sys,
        "argv",
        sys.argv[:1]
        + ["--parallel-generators", "--generator-workers", "2", "--validate-after-each-generator"]
        + sys.argv[1:],
    )
    assert main() == 1
    assert events == ["invalid"]


@pytest.mark.parametrize("workers", ["0", "-1", "abc"])
def test_invalid_worker_limit_is_rejected(tmp_path, monkeypatch, workers):
    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

    class TestFlow(Flow):
        pass

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr(sys, "argv", sys.argv[:1] + ["--generator-workers", workers] + sys.argv[1:])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
