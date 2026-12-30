from __future__ import annotations

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileProperty, FileType, Flow, FlowInfo, Generator, Parser, SourceLocation
from simplhdl.plugin.flow import FlowBase

from tests.test_api_v1_fileset_hierarchies import install_plugins


def test_same_source_in_different_libraries_remains_distinct(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for library in ("one", "two"):
                    project.add_fileset(library, library=library).add_file(tmp_path / "common.vhd")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.path, ref.library) for ref in project.files())

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert set(observed) == {(tmp_path / "common.vhd", "one"), (tmp_path / "common.vhd", "two")}


def test_equivalent_overlapping_declarations_warn_but_disjoint_usages_do_not(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.source", properties={"description": FileProperty("")}))
            with project.edit() as edit:
                for line, usage in enumerate(("simulation", "simulation", "implementation"), 1):
                    fileset = project.add_fileset(str(line))
                    ref = fileset.add_file(
                        tmp_path / "source",
                        file_type="plugin.source",
                        usage=usage,
                        source_location=SourceLocation(spec_path, line=line),
                    )
                    project.update_file(ref, properties={"description": str(line)})
            results.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    warnings = [diagnostic for diagnostic in results[0].diagnostics if diagnostic.severity == "warning"]
    assert len(warnings) == 1
    assert {loc.source_location.line for loc in warnings[0].locations if loc.source_location} == {1, 2}


def test_equivalent_declarations_with_contradictory_orders_stop_the_flow(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit() as edit:
                for index, paths in enumerate((("a", "b"), ("b", "a"))):
                    fileset = project.add_fileset(str(index))
                    for offset, path in enumerate(paths):
                        fileset.add_file(
                            tmp_path / path, source_location=SourceLocation(spec_path, line=2 * index + offset + 1)
                        )
            results.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("contradictory order must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    assert not results[0].can_continue
    errors = [d for d in results[0].diagnostics if d.severity == "error"]
    assert errors
    assert {loc.source_location.line for loc in errors[0].locations if loc.source_location} == {1, 2, 3, 4}


def test_equivalent_declarations_keep_both_order_constraints(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for index, paths in enumerate((("x", "a", "y"), ("p", "a", "q"))):
                    fileset = project.add_fileset(str(index))
                    for path in paths:
                        fileset.add_file(tmp_path / path)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.path.name for ref in project.files())

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert len(observed) == 5
    assert observed.index("x") < observed.index("a") < observed.index("y")
    assert observed.index("p") < observed.index("a") < observed.index("q")


def test_compilation_affecting_properties_keep_same_path_uses_distinct(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(
                FileType("plugin.source", properties={"flags": FileProperty([], affects_compilation=True)})
            )
            with project.edit() as edit:
                for flag in ("one", "two"):
                    ref = project.add_fileset(flag).add_file(tmp_path / "source", file_type="plugin.source")
                    project.update_file(ref, properties={"flags": [flag]})
            observed.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([ref.properties["flags"] for ref in project.files()])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert sorted(observed[1]) == [["one"], ["two"]]
    assert not observed[0].diagnostics


def test_legacy_flow_observes_coalesced_order_from_v1_declarations(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for index, paths in enumerate((("x", "a", "y"), ("p", "a", "q"))):
                    fileset = project.add_fileset(str(index))
                    for path in paths:
                        fileset.add_file(tmp_path / path)

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("test")

        def run(self):
            observed.extend(file.path.name for file in self.get_files())

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": LegacyFlow})
    assert main() is None
    assert len(observed) == 5
    assert observed.index("x") < observed.index("a") < observed.index("y")
    assert observed.index("p") < observed.index("a") < observed.index("q")


def test_later_edit_that_makes_contexts_equivalent_detects_conflicting_orders(tmp_path, monkeypatch):
    references = []
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(
                FileType("plugin.source", properties={"flags": FileProperty([], affects_compilation=True)})
            )
            with project.edit():
                for index, paths in enumerate((("a", "b"), ("b", "a"))):
                    fileset = project.add_fileset(str(index))
                    for offset, path in enumerate(paths):
                        ref = fileset.add_file(
                            tmp_path / path,
                            file_type="plugin.source",
                            source_location=SourceLocation(spec_path, line=2 * index + offset + 1),
                        )
                        if index:
                            project.update_file(ref, properties={"flags": ["different"]})
                            references.append(ref)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit() as edit:
                for ref in references:
                    project.update_file(ref, properties={"flags": []})
            results.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("conflicting compilation plan must not run")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    error = next(d for d in results[0].diagnostics if d.severity == "error")
    assert {loc.source_location.line for loc in error.locations if loc.source_location} == {1, 2, 3, 4}


def test_partial_usage_overlap_warns_without_erasing_disjoint_use(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit() as edit:
                project.add_fileset("both").add_file(tmp_path / "source", usage=["simulation", "implementation"])
                project.add_fileset("sim").add_file(tmp_path / "source", usage="simulation")
            observed.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([ref.path for ref in project.files(usage="implementation")])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert any(d.severity == "warning" for d in observed[0].diagnostics)
    assert observed[1] == [tmp_path / "source"]


def test_single_usage_plan_retains_constraints_from_partially_overlapping_declarations(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for index, paths in enumerate((("x", "a", "y"), ("p", "a", "q"))):
                    fileset = project.add_fileset(str(index))
                    for path in paths:
                        usages = ["simulation", "implementation"] if index == 0 else ["simulation"]
                        fileset.add_file(tmp_path / path, usage=usages)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.path.name for ref in project.files(usage="simulation"))

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert len(observed) == 5
    assert observed.index("x") < observed.index("a") < observed.index("y")
    assert observed.index("p") < observed.index("a") < observed.index("q")


def test_ordered_union_conflict_is_diagnosed_across_disjoint_usages(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit() as edit:
                for index, paths in enumerate((("a", "b"), ("b", "a"))):
                    fileset = project.add_fileset(str(index))
                    for offset, path in enumerate(paths):
                        fileset.add_file(
                            tmp_path / path,
                            usage="simulation" if path == "a" else "implementation",
                            source_location=SourceLocation(spec_path, line=2 * index + offset + 1),
                        )
            results.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("the ordered union has a contradiction")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    error = next(d for d in results[0].diagnostics if d.severity == "error")
    assert {loc.source_location.line for loc in error.locations if loc.source_location} == {1, 2, 3, 4}


def test_coalesced_cycle_reports_empty_hierarchy_path_declarations(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            def location(line):
                return SourceLocation(spec_path, line=line)

            with project.edit() as edit:
                dependency = project.add_fileset("dependency", source_location=location(1))
                dependency.add_file(tmp_path / "a", source_location=location(2))
                middle = project.add_fileset("empty", source_location=location(3))
                middle.depends_on(dependency, source_location=location(4))
                parent = project.add_fileset("parent", source_location=location(5))
                parent.add_file(tmp_path / "b", source_location=location(6))
                parent.add_file(tmp_path / "a", source_location=location(7))
                parent.depends_on(middle, source_location=location(8))
            results.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("the coalesced cycle must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    error = next(d for d in results[0].diagnostics if d.severity == "error")
    assert {loc.source_location.line for loc in error.locations if loc.source_location} == set(range(1, 9))


def test_order_override_created_by_coalescing_warns(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit() as edit:
                project.add_fileset("first").add_file(tmp_path / "a", order=90)
                other = project.add_fileset("other")
                other.add_file(tmp_path / "a", order=10)
                other.add_file(tmp_path / "b", order=50)
            observed.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([ref.path.name for ref in project.files()])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert observed[1] == ["b", "a"]
    assert any(diagnostic.identifier == "simplhdl.order_override" for diagnostic in observed[0].diagnostics)
