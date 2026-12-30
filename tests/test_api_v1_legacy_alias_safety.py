from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.generator import GeneratorBase
from simplhdl.plugin.parser import ParserBase
from simplhdl.project.attributes import Library
from simplhdl.project.attributes import Target as LegacyTarget
from simplhdl.project.design import Design
from simplhdl.project.files import UnknownFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl.project.project import ProjectError

from tests.test_api_v1_diagnostics import install_plugins


@pytest.mark.parametrize("category", ["defines", "parameters", "generics", "plusargs"])
def test_legacy_nested_mutable_settings_are_guarded_and_isolated(tmp_path, monkeypatch, category):
    state = {}
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            mapping = getattr(project, category)
            supplied = {"items": ["original"], "flags": {"a"}, "blob": bytearray(b"a"), "tuple": ([1],)}
            cycle = []
            cycle.append(cycle)
            mapping["payload"] = supplied
            mapping["cycle"] = cycle
            supplied["items"].append("external")
            supplied["flags"].add("external")
            supplied["blob"].append(120)
            mapping["payload"]["items"].append("legacy")
            mapping["payload"]["flags"].add("legacy")
            mapping["payload"]["blob"].append(98)
            mapping["payload"]["tuple"][0].append(2)
            state["read_alias"] = mapping["payload"]["items"]
            return Fileset("legacy-settings")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            mapping = getattr(project, category)
            observed.append(mapping["payload"])
            cycle = mapping["cycle"]
            assert cycle[0] is cycle
            with project.edit():
                mapping["marker"] = True

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            state["read_alias"].append("guarded")
            observed.append(getattr(project, category)["payload"])

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "generator": TestGenerator, "test": TestFlow})
    assert main() is None
    assert observed == [
        {"items": ["original", "legacy"], "flags": {"a", "legacy"}, "blob": bytearray(b"ab"), "tuple": ([1, 2],)},
        {
            "items": ["original", "legacy", "guarded"],
            "flags": {"a", "legacy"},
            "blob": bytearray(b"ab"),
            "tuple": ([1, 2],),
        },
    ]


@pytest.mark.parametrize("category", ["defines", "parameters", "generics", "plusargs"])
def test_legacy_retained_assignment_value_cannot_change_active_edit(tmp_path, monkeypatch, category):
    edit_open, attempted = Event(), Event()
    state = {}

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project

    class LegacyGenerator(GeneratorBase):
        priority = 100

        def run(self, flow):
            supplied = {"items": ["original"]}
            getattr(self.project, category)["shared"] = supplied

            def worker():
                assert edit_open.wait(5)
                supplied["items"].append("intrusion")
                attempted.set()

            state["worker"] = state["pool"].submit(worker)
            project = state["project"]
            with project.edit():
                getattr(project, category)["working"] = True
                edit_open.set()
                assert attempted.wait(5)
                assert getattr(project, category)["shared"] == {"items": ["original"]}
            state["worker"].result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert getattr(project, category)["shared"] == {"items": ["original"]}

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow},
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        try:
            assert main() is None
        finally:
            edit_open.set()
        state["worker"].result(timeout=5)


def test_legacy_setting_alias_obtained_before_run_remains_coordinated(tmp_path, monkeypatch):
    core = CoreProject("preexisting")
    supplied = {"items": ["original"]}
    core.defines["shared"] = supplied
    retained = core.defines["shared"]["items"]
    supplied["items"].append("outside")
    attempted = Event()
    state = {}

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            def worker():
                try:
                    retained.append("intrusion")
                except ProjectError:
                    pass
                finally:
                    attempted.set()

            with project.edit():
                project.defines["working"] = True
                state["worker"] = state["pool"].submit(worker)
                assert attempted.wait(5)
                state["inside"] = project.defines["shared"]
            state["worker"].result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            pytest.fail("a conflicting legacy write must stop the run")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr(CoreProject, "_instance", core)
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() == 1
        state["worker"].result(timeout=5)
    assert state["inside"] == {"items": ["original"]}


def test_legacy_top_levels_alias_from_before_attachment_is_coordinated(tmp_path, monkeypatch):
    core = CoreProject("preexisting")
    design = Design("preexisting")
    retained = design.toplevels
    retained.append("original")
    core.add_design(design)
    attempted = Event()
    state = {}

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            def worker():
                try:
                    retained.append("intrusion")
                except ProjectError:
                    pass
                finally:
                    attempted.set()

            with project.edit():
                project.defines["working"] = True
                state["worker"] = state["pool"].submit(worker)
                assert attempted.wait(5)
                state["inside"] = project.top_levels
            state["worker"].result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            pytest.fail("a conflicting legacy write must stop the run")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr(CoreProject, "_instance", core)
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() == 1
        state["worker"].result(timeout=5)
    assert state["inside"] == ["original"]


def test_legacy_hook_alias_obtained_before_run_is_coordinated(tmp_path, monkeypatch):
    core = CoreProject("preexisting")
    core.hooks["build"] = ["original"]
    retained = core.hooks["build"]
    attempted = Event()
    state = {}

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            def worker():
                try:
                    retained.append("intrusion")
                except ProjectError:
                    pass
                finally:
                    attempted.set()

            with project.edit():
                project.defines["working"] = True
                state["worker"] = state["pool"].submit(worker)
                assert attempted.wait(5)
                state["inside"] = project.hooks
            state["worker"].result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            pytest.fail("a conflicting legacy write must stop the run")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr(CoreProject, "_instance", core)
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() == 1
        state["worker"].result(timeout=5)
    assert state["inside"] == {"build": ("original",)}


def test_v1_hook_snapshot_does_not_expose_nested_legacy_aliases(tmp_path, monkeypatch):
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.hooks["build"] = [["original"]]
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            snapshot = project.hooks
            snapshot["build"][0].append("outside")
            observed.append(project.hooks)

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() is None
    assert observed == [{"build": (["original"],)}]


def test_v1_name_does_not_expose_a_mutable_legacy_value(tmp_path, monkeypatch):
    events = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.name = ["legacy"]
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            with pytest.raises(ProjectError, match="name.*text"):
                project.name
            events.append("rejected")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() is None
    assert events == ["rejected"]


def test_v1_name_rejects_non_text_without_mutating_the_model(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                with pytest.raises(ProjectError, match="name.*text"):
                    project.name = ["not-text"]
                assert project.name == "default"
                project.name = "valid"

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append(project.name)

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert observed == ["valid"]


def test_legacy_top_levels_alias_survives_in_place_update(tmp_path, monkeypatch):
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            tops = project.defaultDesign.toplevels
            project.defaultDesign.toplevels += ["first"]
            tops.append("second")
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(project.top_levels)

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() is None
    assert observed == ["first", "second"]


def test_legacy_setdefault_preserves_synchronous_nested_mutation(tmp_path, monkeypatch):
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defines.setdefault("records", []).append({"values": []})
            project.defines["records"][0].setdefault("values", []).extend([1, 2])
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append(project.defines["records"])

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() is None
    assert observed == [[{"values": [1, 2]}]]


def test_legacy_builtin_container_operations_remain_usable(tmp_path, monkeypatch):
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            mapping = project.defines
            mapping.update({"nested": {"items": [2, 1], "flags": {"old"}, "blob": bytearray(b"a")}})
            mapping["nested"]["items"].extend([3])
            mapping["nested"]["items"].reverse()
            retained = mapping["nested"]["items"]
            mapping["nested"]["items"] += [4]
            retained.append(5)
            mapping["nested"]["items"][1:2] = iter([7, 8])
            mapping["nested"]["flags"].update({"new"})
            mapping["nested"]["flags"].difference_update({"old"})
            mapping["nested"]["flags"].intersection_update({"new", "unused"})
            mapping["nested"]["flags"].symmetric_difference_update({"flag"})
            mapping["nested"]["blob"].extend(b"bc")
            mapping["repeated"] = [5]
            mapping["repeated"] *= 2
            mapping |= {"enabled": True}
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append(dict(project.defines))

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() is None
    assert observed == [
        {
            "nested": {"items": [3, 7, 8, 2, 4, 5], "flags": {"flag", "new"}, "blob": bytearray(b"abc")},
            "repeated": [5, 5],
            "enabled": True,
        }
    ]


def test_legacy_safe_immutable_values_remain_available(tmp_path, monkeypatch):
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defines["bounds"] = range(1, 10, 2)
            project.defines["path"] = tmp_path / "input.sv"
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append((project.defines["bounds"], project.defines["path"]))

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() is None
    assert observed == [(range(1, 10, 2), tmp_path / "input.sv")]


def test_unsafe_legacy_value_is_reported_even_if_plugin_catches_error(tmp_path, monkeypatch, capsys):
    events = []

    class UnsafeValue:
        def __deepcopy__(self, memo):
            return self

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            try:
                project.defines["unsafe"] = {"nested": UnsafeValue()}
            except ProjectError as exc:
                events.append(str(exc))
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            events.append("flow")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() == 1
    assert len(events) == 1 and "safely isolate" in events[0]
    assert "simplhdl.plugin_error" in capsys.readouterr().err


def test_unsafe_legacy_top_level_value_is_reported_even_if_caught(tmp_path, monkeypatch, capsys):
    events = []

    class UnsafeList(list):
        def __deepcopy__(self, memo):
            return self

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            try:
                project.defaultDesign.toplevels = [UnsafeList(["top"])]
            except ProjectError as exc:
                events.append(str(exc))
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            events.append("flow")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() == 1
    assert len(events) == 1 and "safely isolate" in events[0]
    assert "simplhdl.plugin_error" in capsys.readouterr().err


def test_legacy_identity_compared_names_are_not_silently_merged(tmp_path, monkeypatch, capsys):
    events = []

    class DistinctName(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            return self is other

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            try:
                project.defines[DistinctName("same")] = "first"
                project.defines[DistinctName("same")] = "second"
            except ProjectError as exc:
                events.append(str(exc))
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            events.append("flow")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() == 1
    assert len(events) == 1 and "safely isolate" in events[0]
    assert "simplhdl.plugin_error" in capsys.readouterr().err


def test_caught_legacy_hook_edit_failure_stops_before_further_preparation(tmp_path, monkeypatch):
    state = {}

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            state["context"] = context

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            try:
                with state["project"].edit():
                    fileset = state["project"].add_fileset("partial")
                    fileset.depends_on(fileset)
                    raise ValueError("abandon run")
            except ValueError:
                pass

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() == 1
    assert [item.identifier for item in state["context"].diagnostics.diagnostics] == ["simplhdl.plugin_error"]


def test_legacy_add_design_is_rejected_after_a_fatal_edit(tmp_path, monkeypatch):
    state = {}
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            try:
                with state["project"].edit():
                    raise ValueError("abandon run")
            except ValueError:
                with pytest.raises(ProjectError):
                    self.project.add_design(Design("late"))
                events.append("rejected")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() == 1
    assert events == ["rejected"]


def test_legacy_fileset_write_during_edit_is_fatal(tmp_path, monkeypatch):
    attempted = Event()
    state = {}
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.txt")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            fileset = self.project.defaultDesign.filesets()[0]
            late = UnknownFile(tmp_path / "late.txt")

            def worker():
                try:
                    fileset.add_file(late)
                except ProjectError:
                    pass
                finally:
                    attempted.set()

            with state["project"].edit():
                state["project"].defines["working"] = True
                result = state["pool"].submit(worker)
                assert attempted.wait(5)
                observed.append([ref.path.name for ref in state["project"].files()])
            result.result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a conflicting legacy write must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() == 1
    assert observed == [["source.txt"]]


def test_legacy_sort_key_cannot_retain_an_unprotected_nested_value(tmp_path, monkeypatch):
    state = {}
    attempted = Event()

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defines["items"] = [[2], [1]]

            def sort_key(value):
                state.setdefault("retained", value)
                return value[0]

            project.defines["items"].sort(key=sort_key)
            return Fileset("legacy-settings")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            def worker():
                try:
                    state["retained"].append("intrusion")
                except ProjectError:
                    pass
                finally:
                    attempted.set()

            with project.edit():
                project.defines["working"] = True
                state["worker"] = state["pool"].submit(worker)
                assert attempted.wait(5)
                state["items"] = project.defines["items"]
            state["worker"].result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a conflicting legacy write must stop the run")

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "generator": TestGenerator, "test": TestFlow})
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() == 1
        state["worker"].result(timeout=5)
    assert state["items"] == [[1], [2]]


@pytest.mark.parametrize("category", ["defines", "parameters", "generics", "plusargs"])
@pytest.mark.parametrize("nested", [False, True])
def test_escaped_legacy_setting_write_during_edit_is_fatal(tmp_path, monkeypatch, category, nested):
    edit_open, attempted = Event(), Event()
    state = {}
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["context"] = context
            state["project"] = project
            with project.edit():
                getattr(project, category)["shared"] = {"items": ["original"]}

    class LegacyGenerator(GeneratorBase):
        priority = 100

        def run(self, flow):
            mapping = getattr(self.project, category)
            retained = mapping["shared"]["items"] if nested else mapping

            def worker():
                assert edit_open.wait(5)
                try:
                    if nested:
                        retained.append("intrusion")
                    else:
                        retained["shared"] = {"items": ["intrusion"]}
                except ProjectError as exc:
                    state["error"] = str(exc)
                finally:
                    attempted.set()

            state["worker"] = state["pool"].submit(worker)
            project = state["project"]
            settings = getattr(project, category)
            with project.edit():
                settings["working"] = True
                edit_open.set()
                assert attempted.wait(5)
                state["inside"] = settings["shared"]
            state["worker"].result(timeout=5)
            events.append("edit returned")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow},
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        try:
            assert main() == 1
        finally:
            edit_open.set()
        state["worker"].result(timeout=5)
    assert state["inside"] == {"items": ["original"]}
    assert "conflict" in state["error"].lower()
    assert any(item.identifier == "simplhdl.plugin_error" for item in state["context"].diagnostics.diagnostics)
    assert events == ["edit returned"]


@pytest.mark.parametrize("category", ["defines", "parameters", "generics", "plusargs"])
@pytest.mark.parametrize("nested", [False, True])
def test_escaped_legacy_setting_alias_cannot_mutate_model_after_failure(tmp_path, monkeypatch, category, nested):
    failure_published = Event()
    state = {}
    outcomes = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                getattr(project, category)["shared"] = {"items": ["initial"]}

    class LegacyGenerator(GeneratorBase):
        priority = 100

        def run(self, flow):
            mapping = getattr(self.project, category)
            mapping["shared"] = {"items": ["initial", "synchronous"]}
            retained = mapping["shared"]["items"] if nested else mapping

            def worker():
                assert failure_published.wait(5)
                try:
                    if nested:
                        retained.append("after-failure")
                    else:
                        retained["late"] = {"items": ["after-failure"]}
                except Exception as exc:
                    return str(exc)
                return None

            state["worker"] = state["pool"].submit(worker)
            project = state["project"]
            assert getattr(project, category)["shared"] == {"items": ["initial", "synchronous"]}
            try:
                with project.edit():
                    raise ValueError("abandon run")
            except ValueError:
                failure_published.set()
                error = state["worker"].result(timeout=5)
                outcomes.append((error, dict(getattr(project, category))))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow},
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        try:
            assert main() == 1
        finally:
            failure_published.set()
    assert len(outcomes) == 1
    error, settings = outcomes[0]
    if error is not None:
        assert error
    assert settings == {"shared": {"items": ["initial", "synchronous"]}}


@pytest.mark.parametrize("operation", ["update", "setdefault", "pop", "clear", "extend", "set_update", "bytearray"])
def test_common_legacy_mutations_cannot_change_model_after_failure(tmp_path, monkeypatch, operation):
    failure_published = Event()
    state = {}
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                project.defines["shared"] = {"items": [1], "flags": {"a"}, "blob": bytearray(b"a")}

    class LegacyGenerator(GeneratorBase):
        priority = 100

        def run(self, flow):
            mapping = self.project.defines
            items = mapping["shared"]["items"]
            flags = mapping["shared"]["flags"]
            blob = mapping["shared"]["blob"]
            operations = {
                "update": lambda: mapping.update({"late": True}),
                "setdefault": lambda: mapping.setdefault("late", []),
                "pop": lambda: mapping.pop("shared"),
                "clear": mapping.clear,
                "extend": lambda: items.extend([2]),
                "set_update": lambda: flags.update({"b"}),
                "bytearray": lambda: blob.append(98),
            }

            def worker():
                assert failure_published.wait(5)
                try:
                    operations[operation]()
                except ProjectError:
                    return "rejected"
                return "accepted"

            state["worker"] = state["pool"].submit(worker)
            project = state["project"]
            try:
                with project.edit():
                    raise ValueError("abandon run")
            except ValueError:
                failure_published.set()
                observed.append((state["worker"].result(timeout=5), dict(project.defines)))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow},
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        try:
            assert main() == 1
        finally:
            failure_published.set()
    assert observed == [("rejected", {"shared": {"items": [1], "flags": {"a"}, "blob": bytearray(b"a")}})]


@pytest.mark.parametrize("field", ["name", "part", "top_levels"])
def test_escaped_legacy_metadata_alias_cannot_change_model_after_failure(tmp_path, monkeypatch, field):
    failure_published = Event()
    state = {}
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                project.part = "original"
                project.top_levels = ["original"]

    class LegacyGenerator(GeneratorBase):
        priority = 100

        def run(self, flow):
            legacy_project = self.project
            top_levels = legacy_project.defaultDesign.toplevels

            def worker():
                assert failure_published.wait(5)
                try:
                    if field == "name":
                        legacy_project.name = "intrusion"
                    elif field == "part":
                        legacy_project.part = "intrusion"
                    else:
                        top_levels.append("intrusion")
                except ProjectError as exc:
                    state["rejection"] = str(exc)

            state["worker"] = state["pool"].submit(worker)
            project = state["project"]
            try:
                with project.edit():
                    raise ValueError("abandon run")
            except ValueError:
                failure_published.set()
                state["worker"].result(timeout=5)
                observed.append((project.name, project.part, project.top_levels))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow},
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        try:
            assert main() == 1
        finally:
            failure_published.set()
    assert observed == [("default", "original", ["original"])]


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("targets", marks=pytest.mark.xfail(strict=True, reason="Legacy targets are not yet coordinated")),
        "fileset",
        "design",
        "library",
        "default_library",
        pytest.param(
            "file", marks=pytest.mark.xfail(strict=True, reason="Legacy File attributes are not yet coordinated")
        ),
    ],
)
def test_other_legacy_public_mutations_cannot_change_model_after_failure(tmp_path, monkeypatch, path):
    state = {}
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.txt")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            fileset = self.project.defaultDesign.filesets()[0]
            file = self.project.defaultDesign.files()[0]
            late_fileset = Fileset("late")
            late_library = Library("late")
            try:
                with state["project"].edit():
                    raise ValueError("abandon run")
            except ValueError:
                try:
                    if path == "targets":
                        self.project.targets["late"] = LegacyTarget("late")
                    elif path == "fileset":
                        fileset.add_file(UnknownFile(tmp_path / "late.txt"))
                    elif path == "design":
                        self.project.defaultDesign.add_fileset(late_fileset)
                    elif path == "library":
                        self.project.defaultDesign.add_library(late_library)
                    elif path == "default_library":
                        self.project.defaultDesign.defaultLibrary = late_library
                    else:
                        file.usedin.append("intrusion")
                except ProjectError:
                    pass
                observed.append(
                    (
                        "late" in self.project.targets,
                        [ref.path.name for ref in state["project"].files()],
                        state["project"].files()[0].usage,
                        [item.name for item in self.project.defaultDesign.filesets()],
                        [item.name for item in self.project.defaultDesign.libraries],
                        self.project.defaultDesign.defaultLibrary.name,
                    )
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() == 1
    assert observed == [
        (False, ["source.txt"], frozenset({"simulation", "implementation"}), ["inputs"], ["work"], "work")
    ]
