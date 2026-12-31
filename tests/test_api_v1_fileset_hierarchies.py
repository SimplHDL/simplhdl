from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser, SourceLocation
from simplhdl.plugin.flow import FlowBase, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from tests.validation_observation import ValidationObservation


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


def test_shared_diamond_and_equal_display_names_keep_declared_order(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                shared = project.add_fileset("shared")
                shared.add_file(tmp_path / "shared-a.txt")
                shared.add_file(tmp_path / "shared-b.txt")
                left = project.add_fileset("parent")
                right = project.add_fileset("parent")
                empty = project.add_fileset("empty")
                left.depends_on(shared)
                right.depends_on(empty)
                empty.depends_on(shared)
                left.add_file(tmp_path / "left.txt")
                right.add_file(tmp_path / "right.txt")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(file.path.name for file in project.files())
            assert not context.diagnostics.diagnostics

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert len(observed) == 4
    assert set(observed) == {"shared-a.txt", "shared-b.txt", "left.txt", "right.txt"}
    assert observed.index("shared-a.txt") < observed.index("shared-b.txt")
    assert observed.index("shared-b.txt") < observed.index("left.txt")
    assert observed.index("shared-b.txt") < observed.index("right.txt")


def test_source_id_reuse_links_both_parents_without_repopulation(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for name in ("left", "right"):
                    parent = project.add_fileset(name)
                    shared, created = project.get_or_create_fileset(source_id=(spec_path, "work"), name="shared")
                    if created:
                        shared.add_file(tmp_path / "common.txt")
                    parent.depends_on(shared)
                    parent.add_file(tmp_path / f"{name}.txt")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(file.path.name for file in project.files())
            assert not context.diagnostics.diagnostics

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert len(observed) == 3
    assert set(observed) == {"common.txt", "left.txt", "right.txt"}
    assert observed.index("common.txt") < observed.index("left.txt")
    assert observed.index("common.txt") < observed.index("right.txt")


def test_contextual_source_ids_reuse_and_incompatible_reuse_is_diagnosed(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                original, created = project.get_or_create_fileset(
                    source_id=(spec_path, "lib-a"),
                    name="common",
                    library="lib-a",
                    source_location=SourceLocation(spec_path, line=2),
                )
                assert created
                same, created = project.get_or_create_fileset(
                    source_id=(spec_path, "lib-a"), name="another display name", library="lib-a"
                )
                assert not created
                assert same == original
                assert same.library == original.library == "lib-a"
                _, created = project.get_or_create_fileset(
                    source_id=(spec_path, "lib-b"), name="common", library="lib-b"
                )
                assert created
                project.get_or_create_fileset(
                    source_id=(spec_path, "lib-a"),
                    name="common",
                    library="lib-b",
                    source_location=SourceLocation(spec_path, line=8),
                )
            results.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("incompatible source identity must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    (result,) = results
    assert not result.can_continue
    (diagnostic,) = result.diagnostics
    assert diagnostic.severity == "error"
    assert "incompatible" in diagnostic.message.lower()
    assert {location.source_location.line for location in diagnostic.locations} == {2, 8}


def test_fileset_cycle_reports_declaration_and_dependency_locations(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit() as edit:
                first = project.add_fileset("first", source_location=SourceLocation(spec_path, line=1))
                second = project.add_fileset("second", source_location=SourceLocation(spec_path, line=2))
                first.depends_on(second, source_location=SourceLocation(spec_path, line=3))
                second.depends_on(first, source_location=SourceLocation(spec_path, line=4))
            results.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("cycle must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    (result,) = results
    assert not result.can_continue
    (diagnostic,) = result.diagnostics
    assert "cycle" in diagnostic.message.lower() or "cyclic" in diagnostic.message.lower()
    assert {loc.source_location.line for loc in diagnostic.locations if loc.source_location} == {1, 2, 3, 4}


def test_explicit_file_order_override_warns_and_changes_compile_order(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "first.txt", order=90, source_location=SourceLocation(spec_path, line=1))
                fileset.add_file(tmp_path / "second.txt", order=10, source_location=SourceLocation(spec_path, line=2))
            observed.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([file.path.name for file in project.files()])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    result, paths = observed
    assert paths == ["second.txt", "first.txt"]
    assert result.can_continue
    (diagnostic,) = result.diagnostics
    assert diagnostic.severity == "warning"
    assert "overrid" in diagnostic.message.lower()
    assert {loc.source_location.line for loc in diagnostic.locations if loc.source_location} == {1, 2}


def test_contradictory_declared_file_order_reports_both_locations(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                first = fileset.add_file(tmp_path / "first.txt", source_location=SourceLocation(spec_path, line=5))
                fileset.add_file(
                    tmp_path / "second.txt", before=[first], source_location=SourceLocation(spec_path, line=6)
                )
            results.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("contradictory order must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    (result,) = results
    assert not result.can_continue
    (diagnostic,) = result.diagnostics
    assert "cyclic" in diagnostic.message.lower()
    assert {loc.source_location.line for loc in diagnostic.locations if loc.source_location} == {5, 6}


def test_dependency_order_survives_files_added_in_later_edit(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                dependency = project.add_fileset("dependency")
                dependency.add_file(tmp_path / "dep.txt")
                parent = project.add_fileset("parent")
                parent.depends_on(dependency)
                parent.add_file(tmp_path / "first.txt")
            observed.append(parent)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                observed[0].add_file(tmp_path / "second.txt")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([file.path.name for file in project.files()])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() is None
    assert observed[1] == ["dep.txt", "first.txt", "second.txt"]


def test_mixed_file_and_fileset_cycle_reports_all_declaration_locations(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                dependency = project.add_fileset("dependency", source_location=SourceLocation(spec_path, line=1))
                source = dependency.add_file(tmp_path / "dep.txt", source_location=SourceLocation(spec_path, line=2))
                empty = project.add_fileset("empty", source_location=SourceLocation(spec_path, line=3))
                parent = project.add_fileset("parent", source_location=SourceLocation(spec_path, line=4))
                parent.add_file(
                    tmp_path / "parent.txt", before=[source], source_location=SourceLocation(spec_path, line=5)
                )
                parent.depends_on(empty, source_location=SourceLocation(spec_path, line=6))
                empty.depends_on(dependency, source_location=SourceLocation(spec_path, line=7))
            results.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("a mixed cycle must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    (result,) = results
    assert not result.can_continue
    (diagnostic,) = result.diagnostics
    assert "cyclic" in diagnostic.message.lower()
    assert {loc.source_location.line for loc in diagnostic.locations if loc.source_location} == set(range(1, 8))


def test_order_override_warning_includes_fileset_dependency_locations(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                dependency = project.add_fileset("dependency", source_location=SourceLocation(spec_path, line=1))
                dependency.add_file(tmp_path / "dep.txt", order=90, source_location=SourceLocation(spec_path, line=2))
                parent = project.add_fileset("parent", source_location=SourceLocation(spec_path, line=3))
                parent.add_file(tmp_path / "parent.txt", order=10, source_location=SourceLocation(spec_path, line=4))
                parent.depends_on(dependency, source_location=SourceLocation(spec_path, line=5))
            results.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert [file.path.name for file in project.files()] == ["parent.txt", "dep.txt"]

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    (result,) = results
    (diagnostic,) = result.diagnostics
    assert diagnostic.severity == "warning"
    assert {loc.source_location.line for loc in diagnostic.locations if loc.source_location} == set(range(1, 6))


def test_mixed_cycle_reports_each_shared_dependency_path_but_not_unrelated_declarations(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            def location(line):
                return SourceLocation(spec_path, line=line)

            with project.edit():
                dependency = project.add_fileset("dependency", source_location=location(1))
                source = dependency.add_file(tmp_path / "dep.txt", source_location=location(2))
                left = project.add_fileset("left", source_location=location(3))
                left.depends_on(dependency, source_location=location(4))
                right = project.add_fileset("right", source_location=location(5))
                right.depends_on(dependency, source_location=location(6))
                parent = project.add_fileset("parent", source_location=location(7))
                parent.add_file(tmp_path / "parent.txt", before=[source], source_location=location(8))
                parent.depends_on(left, source_location=location(9))
                parent.depends_on(right, source_location=location(10))
                project.add_fileset("unrelated", source_location=location(11))
            results.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("a mixed cycle must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    (result,) = results
    (diagnostic,) = result.diagnostics
    assert {loc.source_location.line for loc in diagnostic.locations if loc.source_location} == set(range(1, 11))


def test_mixed_cycle_reports_new_dependency_paths_added_in_later_edit(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            def location(line):
                return SourceLocation(spec_path, line=line)

            with project.edit():
                dependency = project.add_fileset("dependency", source_location=location(1))
                source = dependency.add_file(tmp_path / "dep.txt", source_location=location(2))
                parent = project.add_fileset("parent", source_location=location(3))
                parent.add_file(tmp_path / "parent.txt", source_location=location(4))
                parent.depends_on(dependency, source_location=location(5))
            with project.edit():
                middle = project.add_fileset("middle", source_location=location(6))
                middle.depends_on(dependency, source_location=location(7))
                parent.depends_on(middle, source_location=location(8))
                parent.add_file(tmp_path / "conflict.txt", before=[source], source_location=location(9))
            results.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("a mixed cycle must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    (result,) = results
    (diagnostic,) = result.diagnostics
    assert not result.can_continue
    assert {loc.source_location.line for loc in diagnostic.locations if loc.source_location} == set(range(1, 10))


def test_v1_references_preserve_supplied_symlink_paths_through_lifecycle(tmp_path, monkeypatch):
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    (target_dir / "input.txt").write_text("source")
    link_dir = tmp_path / "alias"
    link_dir.symlink_to(target_dir, target_is_directory=True)
    source = link_dir / "input.txt"
    output = link_dir / "generated.txt"
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                reference = project.add_fileset("inputs").add_file(source)
                observed.append(reference.path)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            reference = project.files()[0]
            observed.append(reference.path)
            with project.edit():
                generated = project.add_generated_file(output, fileset=reference.fileset, file_type=None)
                observed.append(generated.path)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([reference.path for reference in project.files()])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() is None
    assert observed == [source, source, output, [source, output]]


def test_v1_symlink_references_keep_legacy_flow_path_behavior(tmp_path, monkeypatch):
    target = tmp_path / "target.txt"
    target.write_text("source")
    source = tmp_path / "alias.txt"
    source.symlink_to(target)
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                reference = project.add_fileset("inputs").add_file(source)
                assert reference.path == source

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("test")

        def run(self):
            observed.extend(file.path for file in self.get_files())

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": LegacyFlow})
    assert main() is None
    assert observed == [target]


@pytest.mark.parametrize("first_is_alias", [True, False])
def test_duplicate_symlink_alias_warns_and_preserves_declaration_paths(tmp_path, monkeypatch, first_is_alias):
    target = tmp_path / "target.txt"
    target.write_text("source")
    alias = tmp_path / "alias.txt"
    alias.symlink_to(target)
    first, second = (alias, target) if first_is_alias else (target, alias)
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(first, source_location=SourceLocation(spec_path, line=1))
                fileset.add_file(second, source_location=SourceLocation(spec_path, line=2))
            observed.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([file.path for file in project.files()])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    result, paths = observed
    assert len(paths) == 1 and paths[0] in (first, second)
    (warning,) = result.diagnostics
    assert warning.severity == "warning"
    assert {location.source_location.line for location in warning.locations} == {1, 2}
    assert {location.model_object.path for location in warning.locations} == {first, second}
