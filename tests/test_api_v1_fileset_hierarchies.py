from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser, SourceLocation
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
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
            with project.edit() as edit:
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
            results.append(edit.result)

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
            with project.edit() as edit:
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "first.txt", order=90, source_location=SourceLocation(spec_path, line=1))
                fileset.add_file(tmp_path / "second.txt", order=10, source_location=SourceLocation(spec_path, line=2))
            observed.append(edit.result)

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
            with project.edit() as edit:
                fileset = project.add_fileset("inputs")
                first = fileset.add_file(tmp_path / "first.txt", source_location=SourceLocation(spec_path, line=5))
                fileset.add_file(
                    tmp_path / "second.txt", before=[first], source_location=SourceLocation(spec_path, line=6)
                )
            results.append(edit.result)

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
