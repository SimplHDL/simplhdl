from __future__ import annotations

from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
from threading import Event

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.generator import GeneratorBase
from simplhdl.plugin.parser import ParserBase
from simplhdl.project.attributes import Library
from simplhdl.project.attributes import Target as LegacyTarget
from simplhdl.project.design import Design
from simplhdl.project.files import File, UnknownFile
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


@pytest.mark.parametrize("supplied_usage", [False, True])
def test_legacy_file_usage_alias_from_before_attachment_is_coordinated(tmp_path, monkeypatch, supplied_usage):
    core = CoreProject("preexisting")
    core.add_design(Design("preexisting"))
    fileset = Fileset("inputs")
    core.defaultDesign.add_fileset(fileset)
    supplied = ["simulation"]
    file = UnknownFile(tmp_path / "source.txt", **({"usedin": supplied} if supplied_usage else {}))
    retained = file.usedin
    supplied.append("outside")
    fileset.add_file(file)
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
                state["inside"] = project.files()[0].usage
            state["worker"].result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            pytest.fail("a conflicting legacy write must stop the run")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr(CoreProject, "_instance", core)
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() == 1
    expected = {"simulation"} if supplied_usage else {"simulation", "implementation"}
    assert state["inside"] == frozenset(expected)


def test_legacy_target_arguments_alias_from_before_run_is_coordinated(tmp_path, monkeypatch):
    core = CoreProject("preexisting")
    supplied = Namespace(flow="info", paths=["original"])
    target = LegacyTarget("smoke", args=supplied, cwd=tmp_path)
    retained = target.args.paths
    core.targets["smoke"] = target
    supplied.paths.append("outside")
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
                state["inside"] = list(target.args.paths)
            state["worker"].result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            pytest.fail("a conflicting legacy write must stop the run")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    monkeypatch.setattr(CoreProject, "_instance", core)
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() == 1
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


def test_legacy_build_directory_write_during_edit_is_fatal(tmp_path, monkeypatch):
    state = {}
    attempted = Event()
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            def worker():
                try:
                    self.project.buildDir = tmp_path / "intrusion"
                except ProjectError:
                    state["rejected"] = True
                finally:
                    attempted.set()

            with state["project"].edit():
                state["project"].defines["working"] = True
                result = state["pool"].submit(worker)
                assert attempted.wait(5)
                observed.append(self.project.buildDir)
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
    assert state["rejected"]
    assert observed == [tmp_path / "build/test"]


def test_legacy_file_path_base_is_rejected_after_failure(tmp_path, monkeypatch):
    state = {}
    events = []
    monkeypatch.setattr(File, "_path_relative_to", None)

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
                    File.set_path_relative_to(tmp_path)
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
        "targets",
        "fileset",
        "design",
        "library",
        "default_library",
        "builddir",
        "file",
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
                    elif path == "builddir":
                        self.project.buildDir = tmp_path / "intrusion"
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
                        self.project.buildDir,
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
        (
            False,
            ["source.txt"],
            frozenset({"simulation", "implementation"}),
            ["inputs"],
            ["work"],
            "work",
            tmp_path / "build/test",
        )
    ]


@pytest.mark.parametrize(
    "field", ["usedin", "usedin_append", "order", "encrypt", "generated", "parent_file", "parent", "scope"]
)
def test_legacy_file_public_mutations_are_rejected_after_failure(tmp_path, monkeypatch, field):
    state = {}
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.sdc")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            file = self.project.defaultDesign.files()[0]
            before = (
                list(file.usedin),
                file.order,
                file.encrypt,
                file.generated,
                file.parent_file,
                file.parent,
                file.scope,
            )
            try:
                with state["project"].edit():
                    raise ValueError("abandon run")
            except ValueError:
                with pytest.raises(ProjectError):
                    if field == "usedin":
                        file.usedin = ["intrusion"]
                    elif field == "usedin_append":
                        file.usedin.append("intrusion")
                    elif field == "order":
                        file.order = 1
                    elif field == "encrypt":
                        file.encrypt = not file.encrypt
                    elif field == "generated":
                        file.generated = not file.generated
                    elif field == "parent_file":
                        file.parent_file = file
                    elif field == "parent":
                        file.parent = None
                    else:
                        file.scope = "intrusion"
                after = (
                    list(file.usedin),
                    file.order,
                    file.encrypt,
                    file.generated,
                    file.parent_file,
                    file.parent,
                    file.scope,
                )
                observed.append((before, after))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() == 1
    assert len(observed) == 1 and observed[0][0] == observed[0][1]


@pytest.mark.parametrize("filename", ["source.sdc", "source.sv"])
def test_reconstructing_cached_legacy_file_does_not_change_failed_model(tmp_path, monkeypatch, filename):
    state = {}
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / filename)

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            file = self.project.defaultDesign.files()[0]
            before = file.scope if filename.endswith(".sdc") else file.library.name
            intrusion = Library("intrusion")
            try:
                with state["project"].edit():
                    raise ValueError("abandon run")
            except ValueError:
                try:
                    reconstructed = type(file)(tmp_path / filename, scope="intrusion", library=intrusion)
                    assert reconstructed is file
                except ProjectError:
                    pass
                after = file.scope if filename.endswith(".sdc") else file.library.name
                observed.append((before, after))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() == 1
    assert observed == ([(None, None)] if filename.endswith(".sdc") else [("work", "work")])


def test_legacy_file_usage_can_be_copied_between_references(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "constraint.sdc")
                fileset.add_file(tmp_path / "source.sv")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            files = {file.path.name: file for file in self.project.defaultDesign.files()}
            files["source.sv"].usedin = files["constraint.sdc"].usedin

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.usage for ref in project.files() if ref.path.name == "source.sv")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() is None
    assert observed == [frozenset({"implementation"})]


def test_legacy_file_copy_keeps_source_attributes_independent(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.txt")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            file = self.project.defaultDesign.files()[0]
            source = copy(file)
            file.generated = True
            file.usedin.append("legacy")
            observed.append((source.generated, frozenset(source.usedin)))
            file.parent_file = source

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([(ref.path.name, ref.generated) for ref in project.files(view="source")])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() is None
    assert observed == [(False, frozenset({"simulation", "implementation"})), [("source.txt", False)]]


def test_legacy_file_provenance_alias_cannot_change_during_edit(tmp_path, monkeypatch):
    state = {}
    attempted = Event()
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
            file = self.project.defaultDesign.files()[0]
            provenance = UnknownFile(tmp_path / "external.txt")
            file.parent_file = provenance

            def worker():
                try:
                    provenance.generated = True
                except ProjectError:
                    state["rejected"] = True
                finally:
                    attempted.set()

            with state["project"].edit():
                state["project"].defines["working"] = True
                result = state["pool"].submit(worker)
                assert attempted.wait(5)
                observed.append(provenance.generated)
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
    assert state["rejected"] and observed == [False]


@pytest.mark.parametrize("attachment", ["fileset", "provenance"])
def test_detached_file_cannot_attach_during_edit(tmp_path, monkeypatch, attachment):
    state = {}
    attempted = Event()

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.txt")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            source = self.project.defaultDesign.files()[0]
            parent = source.parent
            detached = UnknownFile(tmp_path / "detached.txt")

            def worker():
                try:
                    if attachment == "fileset":
                        detached.parent = parent
                    else:
                        detached.parent_file = source
                except ProjectError:
                    state["rejected"] = True
                finally:
                    attempted.set()

            with state["project"].edit():
                result = state["pool"].submit(worker)
                assert attempted.wait(5)
                state["parent"] = detached.parent if attachment == "fileset" else detached.parent_file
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
    assert state["rejected"] and state["parent"] is None


def test_legacy_custom_file_attributes_can_be_deleted(tmp_path):
    file = UnknownFile(tmp_path / "custom.txt")
    file.metadata = {"tags": ["original"]}
    del file.metadata
    assert not hasattr(file, "metadata")


def test_failed_cross_project_file_provenance_attachment_does_not_rebind_chain(tmp_path, monkeypatch):
    first = CoreProject("first")
    first_fileset = Fileset("first-provenance")
    foreign = UnknownFile(tmp_path / "foreign.txt")
    foreign.parent = first_fileset
    head = UnknownFile(tmp_path / "head.txt")
    middle = UnknownFile(tmp_path / "middle.txt")
    head.parent_file = middle
    middle.parent_file = foreign

    monkeypatch.setattr(CoreProject, "_instance", None)
    second = CoreProject("second")
    second_fileset = Fileset("second-provenance")
    with pytest.raises(ProjectError, match="another Project Model"):
        head.parent = second_fileset
    head.parent = first_fileset
    assert head.parent.project is first
    assert second is not first


def test_legacy_custom_file_values_cannot_change_during_edit(tmp_path, monkeypatch):
    state = {}
    attempted = Event()

    class ExtendedFile(UnknownFile):
        def __init__(self, path):
            super().__init__(path)
            self.metadata = {"tags": ["original"]}

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            fileset = Fileset("inputs")
            state["file"] = ExtendedFile(tmp_path / "source.txt")
            fileset.add_file(state["file"])
            state["retained"] = state["file"].metadata["tags"]
            return fileset

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            def worker():
                try:
                    state["retained"].append("intrusion")
                except ProjectError:
                    state["rejected"] = True
                finally:
                    attempted.set()

            with project.edit():
                project.defines["working"] = True
                result = state["pool"].submit(worker)
                assert attempted.wait(5)
                state["inside"] = list(state["file"].metadata["tags"])
            result.result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a conflicting legacy write must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "generator": TestGenerator, "test": TestFlow})
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() == 1
    assert state["rejected"] and state["inside"] == ["original"]


def test_v1_file_query_rejects_non_boolean_legacy_generated_value(tmp_path, monkeypatch, capsys):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.txt")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            self.project.defaultDesign.files()[0].generated = ["not-a-boolean"]

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() == 1
    assert not events
    assert "generated" in capsys.readouterr().err.lower()


def test_legacy_parser_model_is_validated_before_flow_description(tmp_path, monkeypatch, capsys):
    events = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            fileset = Fileset("legacy-validation")
            file = UnknownFile(tmp_path / "source.txt")
            fileset.add_file(file)
            file.generated = ["not-a-boolean"]
            return fileset

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            events.append("describe")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() == 1
    assert not events
    diagnostics = capsys.readouterr().err
    assert "simplhdl.model_validation" in diagnostics
    assert "generated" in diagnostics.lower()


def test_legacy_parser_fileset_cycle_reports_model_validation(tmp_path, monkeypatch, capsys):
    events = []
    contexts = []

    class ProbeParser(Parser):
        priority = 100

        def recognize(self, context, config, requested):
            contexts.append(context)
            return None

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            first = Fileset("first")
            second = Fileset("second")
            first.add_fileset(second)
            second.add_fileset(first)
            return first

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            events.append("describe")
            return FlowInfo(categories={"default"}, build_dir=build_dir)

    install_plugins(monkeypatch, tmp_path, {"probe": ProbeParser, "parser": LegacyParser, "test": TestFlow})
    assert main() == 1
    assert not events
    diagnostics = capsys.readouterr().err
    assert "simplhdl.model_validation" in diagnostics
    assert "cycle" in diagnostics.lower() or "cyclic" in diagnostics.lower()
    assert "first" in diagnostics and "second" in diagnostics
    assert "Unexpected run failure" not in diagnostics
    (diagnostic,) = contexts[0].diagnostics.diagnostics
    assert diagnostic.identifier == "simplhdl.model_validation" and diagnostic.severity == "error"
    assert {location.model_object.name for location in diagnostic.locations} == {"first", "second"}


def test_v1_file_validation_reports_unrepresentable_legacy_usage(tmp_path, monkeypatch, capsys):
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.txt")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            self.project.defaultDesign.files()[0].usedin = [{"not": "text"}]

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() == 1
    assert not events
    assert "file usage" in capsys.readouterr().err.lower()


@pytest.mark.parametrize(
    "field", ["usedin", "usedin_append", "order", "encrypt", "generated", "parent_file", "parent", "scope"]
)
def test_legacy_file_public_writes_during_edit_are_fatal(tmp_path, monkeypatch, field):
    state = {}
    attempted = Event()
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.sdc")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            file = self.project.defaultDesign.files()[0]
            usedin = file.usedin
            before = (list(usedin), file.order, file.encrypt, file.generated, file.parent_file, file.parent, file.scope)

            def worker():
                try:
                    if field == "usedin":
                        file.usedin = ["intrusion"]
                    elif field == "usedin_append":
                        usedin.append("intrusion")
                    elif field == "order":
                        file.order = 1
                    elif field == "encrypt":
                        file.encrypt = True
                    elif field == "generated":
                        file.generated = True
                    elif field == "parent_file":
                        file.parent_file = file
                    elif field == "parent":
                        file.parent = None
                    else:
                        file.scope = "intrusion"
                except ProjectError:
                    state["rejected"] = True
                finally:
                    attempted.set()

            with state["project"].edit():
                state["project"].defines["working"] = True
                result = state["pool"].submit(worker)
                assert attempted.wait(5)
                after = (
                    list(file.usedin),
                    file.order,
                    file.encrypt,
                    file.generated,
                    file.parent_file,
                    file.parent,
                    file.scope,
                )
                observed.append((before, after))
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
    assert state["rejected"]
    assert len(observed) == 1 and observed[0][0] == observed[0][1]


@pytest.mark.parametrize("field", ["name", "cwd", "args", "args_attr", "args_mapping", "args_list"])
def test_legacy_target_public_mutations_are_rejected_after_failure(tmp_path, monkeypatch, field):
    state = {}
    observed = []
    source_args = Namespace(flow="info", paths=["original"])
    target = LegacyTarget("smoke", args=source_args, cwd=tmp_path)
    retained_args = target.args
    retained_paths = retained_args.paths

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            self.project.add_target(target)
            before = (target.name, target.cwd, target.args.flow, list(target.args.paths))
            try:
                with state["project"].edit():
                    raise ValueError("abandon run")
            except ValueError:
                with pytest.raises(ProjectError):
                    if field == "name":
                        target.name = "intrusion"
                    elif field == "cwd":
                        target.cwd = tmp_path / "other"
                    elif field == "args":
                        target.args = Namespace(flow="intrusion")
                    elif field == "args_attr":
                        retained_args.flow = "intrusion"
                    elif field == "args_mapping":
                        vars(retained_args)["flow"] = "intrusion"
                    else:
                        retained_paths.append("intrusion")
                after = (target.name, target.cwd, target.args.flow, list(target.args.paths))
                observed.append((before, after))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "legacy": LegacyGenerator, "test": TestFlow})
    assert main() == 1
    assert len(observed) == 1 and observed[0][0] == observed[0][1]


def test_legacy_target_namespace_remains_usable_and_isolates_inputs(tmp_path, monkeypatch):
    state = {}
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            supplied = Namespace(flow="info", paths=["original"])
            target = LegacyTarget("smoke", args=supplied, cwd=tmp_path)
            retained = target.args
            project.add_target(target)
            supplied.paths.append("outside")
            retained.paths.append("legacy")
            shallow_targets = project.targets.copy()
            shallow_targets["detached"] = "outside"
            assert "detached" not in project.targets
            shallow_targets["smoke"].args.paths.append("copy")
            vars(retained)["nested"] = {"values": [1]}
            vars(retained)["nested"]["values"].append(2)
            retained.flow = "inspection"
            state["target"] = target
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            args = state["target"].args
            observed.append((args.flow, list(args.paths), dict(vars(args))["nested"]))

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() is None
    assert observed == [("inspection", ["original", "legacy", "copy"], {"values": [1, 2]})]


def test_legacy_target_mapping_isolates_and_guards_builtin_values(tmp_path, monkeypatch):
    state = {}
    attempted = Event()

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            supplied = {"steps": [1]}
            project.targets["metadata"] = supplied
            state["retained"] = project.targets["metadata"]["steps"]
            project.targets["metadata"] |= {"extra": True}
            state["retained"].append(2)
            state["model_before"] = project.targets["metadata"].copy()
            supplied["steps"].append(99)
            return Fileset("legacy-settings")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            def worker():
                try:
                    state["retained"].append(3)
                except ProjectError:
                    state["rejected"] = True
                finally:
                    attempted.set()

            with project.edit():
                project.defines["working"] = True
                result = state["pool"].submit(worker)
                assert attempted.wait(5)
                state["inside"] = list(state["retained"])
            result.result(timeout=5)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a conflicting legacy write must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "generator": TestGenerator, "test": TestFlow})
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        assert main() == 1
    assert state["model_before"] == {"steps": [1, 2], "extra": True}
    assert state["rejected"] and state["inside"] == [1, 2]


def test_legacy_target_namespace_copy_preserves_safe_alias_semantics(tmp_path, monkeypatch):
    state = {}
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            target = LegacyTarget("smoke", args=Namespace(flow="info", paths=["original"]), cwd=tmp_path)
            project.add_target(target)
            shallow = copy(target.args)
            deep = deepcopy(target.args)
            shallow.paths.append("shared")
            deep.paths.append("isolated")
            state["target"] = target
            state["deep"] = deep
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append((list(state["target"].args.paths), state["deep"].paths))

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() is None
    assert observed == [(["original", "shared"], ["original", "isolated"])]


@pytest.mark.parametrize("operation", ["assign", "mapping", "nested_value"])
def test_unsafe_legacy_target_arguments_are_reported_even_if_caught(tmp_path, monkeypatch, capsys, operation):
    events = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            target = LegacyTarget("smoke", args=Namespace(flow="info"), cwd=tmp_path)
            project.add_target(target)
            try:
                if operation == "assign":
                    target.args = Namespace(_guard_values="unsafe")
                elif operation == "mapping":
                    vars(target.args)["_guard_values"] = "unsafe"
                else:
                    vars(target.args)["unsafe"] = {"nested": object()}
            except ProjectError as exc:
                events.append(str(exc))
            return Fileset("legacy-settings")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            events.append("flow")
            return FlowInfo(categories={"test"}, build_dir=build_dir)

    install_plugins(monkeypatch, tmp_path, {"parser": LegacyParser, "test": TestFlow})
    assert main() == 1
    assert len(events) == 1 and "safely" in events[0]
    assert capsys.readouterr().err.count("simplhdl.plugin_error") == 1


@pytest.mark.parametrize(
    "field", ["mapping_set", "mapping_del", "name", "cwd", "args", "args_attr", "args_mapping", "args_list"]
)
def test_legacy_target_public_writes_during_edit_are_fatal(tmp_path, monkeypatch, field):
    state = {}
    attempted = Event()
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            state["project"] = project

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            target = LegacyTarget("smoke", args=Namespace(flow="info", paths=["original"]), cwd=tmp_path)
            other = LegacyTarget("other", args=Namespace(flow="info"), cwd=tmp_path)
            self.project.add_target(target)
            mapping = self.project.targets
            arguments = target.args
            paths = arguments.paths
            before = (list(mapping), target.name, target.cwd, arguments.flow, list(paths))

            def worker():
                try:
                    if field == "mapping_set":
                        mapping["other"] = other
                    elif field == "mapping_del":
                        del mapping["smoke"]
                    elif field == "name":
                        target.name = "intrusion"
                    elif field == "cwd":
                        target.cwd = tmp_path / "other"
                    elif field == "args":
                        target.args = Namespace(flow="intrusion")
                    elif field == "args_attr":
                        arguments.flow = "intrusion"
                    elif field == "args_mapping":
                        vars(arguments)["flow"] = "intrusion"
                    else:
                        paths.append("intrusion")
                except ProjectError:
                    state["rejected"] = True
                finally:
                    attempted.set()

            with state["project"].edit():
                state["project"].defines["working"] = True
                result = state["pool"].submit(worker)
                assert attempted.wait(5)
                observed.append((before, (list(mapping), target.name, target.cwd, arguments.flow, list(paths))))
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
    assert state["rejected"]
    assert len(observed) == 1 and observed[0][0] == observed[0][1]
