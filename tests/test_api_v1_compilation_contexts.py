from __future__ import annotations

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileProperty, FileType, Flow, FlowInfo, Generator, Parser, SourceLocation
from simplhdl.plugin.flow import FlowBase

from tests.test_api_v1_fileset_hierarchies import install_plugins
from tests.validation_observation import ValidationObservation


def test_model_validation_rejects_subset_order_conflict_before_generator_or_flow(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                declarations = (
                    ("simulation", "implementation"),
                    (["implementation", "formal"], ["simulation", "formal"]),
                )
                for index, usages in enumerate(declarations):
                    fileset = project.add_fileset(str(index))
                    for offset, usage in enumerate(usages):
                        fileset.add_file(
                            tmp_path / "source",
                            usage=usage,
                            source_location=SourceLocation(spec_path, line=2 * index + offset + 1),
                        )
                project.add_fileset("lint").add_file(tmp_path / "other", usage="lint")
            results.append(ValidationObservation(context))

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("the invalid model must not reach a generator")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("the invalid model must not reach a flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    assert not results[0].can_continue
    error = next(d for d in results[0].diagnostics if d.severity == "error")
    assert {loc.source_location.line for loc in error.locations if loc.source_location} == {1, 2, 3, 4}


def test_source_view_and_relocation_keep_coalesced_declarations(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for name in ("first", "second"):
                    project.add_fileset(name).add_file(tmp_path / "source")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            selected = project.files()[0]
            observed.append([ref.fileset.name for ref in project.files(view="source")])
            with project.edit():
                project.relocate_file(selected, path=tmp_path / "staged")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([(ref.fileset.name, ref.path) for ref in project.files(view="source")])
            observed.append({ref.path for ref in project.files()})

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() is None
    assert set(observed[0]) == {"first", "second"}
    assert set(observed[1]) == {("first", tmp_path / "source"), ("second", tmp_path / "source")}
    assert observed[2] == {tmp_path / "source", tmp_path / "staged"}


def test_final_plan_accepts_a_coalesced_required_predecessor(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("first").add_file(tmp_path / "package.sv")
                fileset = project.add_fileset("second")
                observed.append((fileset, fileset.add_file(tmp_path / "package.sv")))

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            fileset, predecessor = observed[0]
            with project.edit():
                project.add_generated_file(
                    tmp_path / "module.sv", file_type="systemverilogfile", fileset=fileset, after=[predecessor]
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            selected = project.files()
            observed.append(([ref.path.name for ref in selected], project.validate_compile_plan(selected)))

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() is None
    paths, result = observed[1]
    assert paths == ["package.sv", "module.sv"]
    assert result.can_continue


def test_final_plan_checks_dependencies_of_coalesced_declarations(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                observed.append((fileset, fileset.add_file(tmp_path / "predecessor.sv")))

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            fileset, predecessor = observed[0]
            with project.edit():
                project.add_generated_file(tmp_path / "output.sv", file_type="systemverilogfile", fileset=fileset)
                project.add_generated_file(
                    tmp_path / "output.sv", file_type="systemverilogfile", fileset=fileset, after=[predecessor]
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            selected = project.files(generated=True)
            observed.append(([ref.path.name for ref in selected], project.validate_compile_plan(selected)))

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "generator": TestGenerator, "test": TestFlow})
    assert main() == 1
    paths, result = observed[1]
    assert paths == ["output.sv"]
    assert not result.can_continue
    assert any("missing required predecessor" in diagnostic.message for diagnostic in result.diagnostics)


@pytest.mark.parametrize("reverse", [False, True])
def test_ordered_union_contains_the_individually_selected_live_references(tmp_path, monkeypatch, reverse):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(
                FileType(
                    "plugin.source",
                    properties={"flags": FileProperty([], affects_compilation=True), "description": FileProperty("")},
                )
            )
            declarations = (("both", ["simulation", "implementation"]), ("sim", ["simulation"]))
            if reverse:
                declarations = tuple(reversed(declarations))
            with project.edit():
                for name, usage in declarations:
                    project.add_fileset(name, library="work").add_file(
                        tmp_path / "source", file_type="plugin.source", usage=usage
                    )
                project.add_fileset("other", library="other").add_file(tmp_path / "source", file_type="plugin.source")
                different = project.add_fileset("different", library="work").add_file(
                    tmp_path / "source", file_type="plugin.source"
                )
                project.update_file(different, properties={"flags": ["different"]})

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            simulation = project.files(usage="simulation")
            implementation = project.files(usage="implementation")
            union = project.files(usage=["simulation", "implementation"])
            selected = next(ref for ref in simulation if ref.library == "work" and ref.properties["flags"] == [])
            before = [set(ref.fileset.name for ref in items) for items in (simulation, implementation, union)]
            membership = (set(simulation) | set(implementation) == set(union), len(union) == len(set(union)))
            with project.edit():
                project.update_file(selected, properties={"description": "changed live reference"})
            observed.append((before, membership, [ref.fileset.name for ref in union if ref.properties["description"]]))

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    selections, membership, changed = observed[0]
    simulation, implementation, union = selections
    expected_changed = [next(name for name in simulation if name in {"sim", "both"})]
    assert (union, changed) == (simulation | implementation, expected_changed)
    assert membership == (True, True)


def test_ordered_union_retains_distinct_selected_references_with_shared_declarations(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.source", properties={"description": FileProperty("")}))
            with project.edit():
                for name, usage in (
                    ("sim", ["simulation", "formal"]),
                    ("impl", ["implementation", "formal"]),
                ):
                    project.add_fileset(name).add_file(tmp_path / "source", file_type="plugin.source", usage=usage)
                repeated = project.add_fileset("repeated")
                repeated.add_file(
                    tmp_path / "source", file_type="plugin.source", usage=["simulation", "implementation"]
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            sim = project.files(usage="simulation")
            impl = project.files(usage="implementation")
            union = project.files(usage=["simulation", "implementation"])
            with project.edit():
                project.update_file(sim[0], properties={"description": "only simulation"})
            observed.append(
                (
                    [ref.fileset.name for ref in sim],
                    [ref.fileset.name for ref in impl],
                    [(ref.fileset.name, ref.properties["description"]) for ref in union],
                )
            )

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    sim, impl, union = observed[0]
    assert sim == ["sim"]
    assert impl == ["impl"]
    assert set(union) == {("sim", "only simulation"), ("impl", "")}


def test_union_order_preserves_constraints_for_each_selected_reference(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("sim").add_file(tmp_path / "source", usage=["simulation", "formal"])
                project.add_fileset("impl").add_file(tmp_path / "source", usage=["implementation", "formal"])
                ordered = project.add_fileset("ordered")
                ordered.add_file(tmp_path / "before", usage="simulation")
                ordered.add_file(tmp_path / "source", usage=["simulation", "implementation"])
                ordered.add_file(tmp_path / "after", usage="implementation")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(
                ref.fileset.name if ref.path.name == "source" else ref.path.name
                for ref in project.files(usage=["simulation", "implementation"])
            )

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert observed[0] == "before"
    assert set(observed[1:3]) == {"sim", "impl"}
    assert observed[3] == "after"


def test_repeated_multicontext_declarations_do_not_drop_opposing_constraints(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for index, usages in enumerate((["simulation", "formal"], ["implementation", "formal"])):
                    project.add_fileset(str(index)).add_file(
                        tmp_path / "source", usage=usages, source_location=SourceLocation(spec_path, line=index + 1)
                    )
                repeated = project.add_fileset("repeated")
                for line in (3, 4):
                    repeated.add_file(
                        tmp_path / "source",
                        usage=["simulation", "implementation"],
                        source_location=SourceLocation(spec_path, line=line),
                    )
            results.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("the contradictory model must not reach a flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    error = next(d for d in results[0].diagnostics if d.severity == "error")
    assert {loc.source_location.line for loc in error.locations if loc.source_location} == {1, 2, 3, 4}


def test_many_usage_names_are_supported_without_a_category_limit(tmp_path, monkeypatch):
    observed = []
    usages = [f"purpose-{index:03d}" for index in range(72)]

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                for usage in usages:
                    fileset.add_file(tmp_path / usage, usage=usage)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.path.name for ref in project.files(usage=usages))

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert observed == usages


@pytest.mark.parametrize("reverse", [False, True])
def test_ordered_union_selects_overlapping_equivalent_reference_once(tmp_path, monkeypatch, reverse):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            declarations = (["simulation", "implementation"], ["simulation"])
            if reverse:
                declarations = tuple(reversed(declarations))
            with project.edit():
                for index, usage in enumerate(declarations):
                    project.add_fileset(str(index)).add_file(
                        tmp_path / "source", usage=usage, source_location=SourceLocation(spec_path, line=index + 1)
                    )
            observed.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            count = len(context.diagnostics.diagnostics)
            selections = [project.files(usage=usage) for usage in ("simulation", "implementation")]
            selections.append(project.files(usage=["simulation", "implementation"]))
            selections.append(project.files(usage=["simulation", "implementation"]))
            observed.append([[ref.path for ref in selection] for selection in selections])
            assert len(context.diagnostics.diagnostics) == count

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    result, selections = observed
    assert selections == [[tmp_path / "source"]] * 4
    (warning,) = result.diagnostics
    assert warning.identifier == "simplhdl.duplicate_reference"
    assert {loc.source_location.line for loc in warning.locations} == {1, 2}


def test_ordered_union_preserves_contexts_symlink_paths_and_both_orders(tmp_path, monkeypatch):
    target = tmp_path / "source"
    target.write_text("source")
    alias = tmp_path / "alias"
    alias.symlink_to(target)
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(
                FileType("plugin.source", properties={"flags": FileProperty([], affects_compilation=True)})
            )
            with project.edit():
                both = project.add_fileset("both", library="work")
                both.add_file(tmp_path / "x")
                both.add_file(alias, file_type="plugin.source", source_location=SourceLocation(spec_path, line=1))
                both.add_file(tmp_path / "y")
                sim = project.add_fileset("sim", library="work")
                sim.add_file(tmp_path / "p", usage="simulation")
                sim.add_file(
                    target,
                    file_type="plugin.source",
                    usage="simulation",
                    source_location=SourceLocation(spec_path, line=2),
                )
                sim.add_file(tmp_path / "q", usage="simulation")
                project.add_fileset("other", library="other").add_file(target, file_type="plugin.source")
                different = project.add_fileset("different", library="work").add_file(target, file_type="plugin.source")
                project.update_file(different, properties={"flags": ["different"]})
            observed.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            count = len(context.diagnostics.diagnostics)
            refs = project.files(usage=["simulation", "implementation"])
            observed.append([(ref.path, ref.library, ref.properties.get("flags")) for ref in refs])
            project.files(usage=["implementation", "simulation"])
            assert len(context.diagnostics.diagnostics) == count

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    result, refs = observed
    sources = [(path, library, flags) for path, library, flags in refs if path in (target, alias)]
    assert len(sources) == 3
    assert {(library, tuple(flags)) for _, library, flags in sources} == {
        ("work", ()),
        ("work", ("different",)),
        ("other", ()),
    }
    main_ref = next(item for item in sources if item[1:] == ("work", []))
    assert main_ref[0] in (alias, target)
    index = refs.index(main_ref)
    names = [path.name for path, _, _ in refs]
    assert names.index("x") < index < names.index("y")
    assert names.index("p") < index < names.index("q")
    (warning,) = result.diagnostics
    assert warning.identifier == "simplhdl.duplicate_reference"
    assert {loc.source_location.line for loc in warning.locations} == {1, 2}
    assert {loc.model_object.path for loc in warning.locations} == {alias, target}


def test_ordered_union_diagnoses_conflict_created_only_by_partial_overlap(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                first = project.add_fileset("first")
                first.add_file(tmp_path / "a", source_location=SourceLocation(spec_path, line=1))
                first.add_file(
                    tmp_path / "b", usage="implementation", source_location=SourceLocation(spec_path, line=2)
                )
                second = project.add_fileset("second")
                second.add_file(tmp_path / "b", source_location=SourceLocation(spec_path, line=3))
                second.add_file(tmp_path / "a", usage="simulation", source_location=SourceLocation(spec_path, line=4))
            results.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("the ordered union contradiction must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    error = next(d for d in results[0].diagnostics if d.severity == "error")
    assert {loc.source_location.line for loc in error.locations if loc.source_location} == {1, 2, 3, 4}


def test_ordered_union_keeps_disjoint_uses_distinct_without_duplicate_warning(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for usage in ("simulation", "implementation"):
                    project.add_fileset(usage).add_file(tmp_path / "source", usage=usage)
            observed.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([ref.usage for ref in project.files(usage=["simulation", "implementation"])])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert not observed[0].diagnostics
    assert set(observed[1]) == {frozenset({"simulation"}), frozenset({"implementation"})}


def test_ordered_union_coalesces_transitive_overlap_regardless_of_declaration_order(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for index, usages in enumerate(("simulation", "implementation", ["simulation", "implementation"])):
                    project.add_fileset(str(index)).add_file(tmp_path / "source", usage=usages)
            observed.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([(ref.path, ref.usage) for ref in project.files(usage=["simulation", "implementation"])])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert observed[1] == [(tmp_path / "source", frozenset({"simulation", "implementation"}))]
    assert len(observed[0].diagnostics) == 2


def test_ordered_subset_cycle_reports_declaration_contexts_during_validation(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                declarations = (
                    ("simulation", "implementation"),
                    (["implementation", "lint"], ["simulation", "lint"]),
                )
                for index, usages in enumerate(declarations):
                    fileset = project.add_fileset(str(index))
                    for offset, usage in enumerate(usages):
                        fileset.add_file(
                            tmp_path / "source",
                            usage=usage,
                            source_location=SourceLocation(spec_path, line=2 * index + offset + 1),
                        )
            observed.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("the invalid model must not reach a flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    error = next(d for d in observed[0].diagnostics if d.severity == "error")
    assert {loc.source_location.line for loc in error.locations if loc.source_location} == {1, 2, 3, 4}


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


def test_unavailable_explicit_types_do_not_silently_collapse_distinct_declarations(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                for name in ("unavailable.one", "unavailable.two"):
                    project.add_fileset(name).add_file(tmp_path / "source", file_type=name)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.file_type, ref.declared_file_type) for ref in project.files())
            assert not any(d.identifier == "simplhdl.duplicate_reference" for d in context.diagnostics.diagnostics)

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert set(observed) == {(None, "unavailable.one"), (None, "unavailable.two")}


def test_equivalent_overlapping_declarations_warn_but_disjoint_usages_do_not(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.source", properties={"description": FileProperty("")}))
            with project.edit():
                for line, usage in enumerate(("simulation", "simulation", "implementation"), 1):
                    fileset = project.add_fileset(str(line))
                    ref = fileset.add_file(
                        tmp_path / "source",
                        file_type="plugin.source",
                        usage=usage,
                        source_location=SourceLocation(spec_path, line=line),
                    )
                    project.update_file(ref, properties={"description": str(line)})
            results.append(ValidationObservation(context))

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
            with project.edit():
                for index, paths in enumerate((("a", "b"), ("b", "a"))):
                    fileset = project.add_fileset(str(index))
                    for offset, path in enumerate(paths):
                        fileset.add_file(
                            tmp_path / path, source_location=SourceLocation(spec_path, line=2 * index + offset + 1)
                        )
            results.append(ValidationObservation(context))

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
            with project.edit():
                for flag in ("one", "two"):
                    ref = project.add_fileset(flag).add_file(tmp_path / "source", file_type="plugin.source")
                    project.update_file(ref, properties={"flags": [flag]})
            observed.append(ValidationObservation(context))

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
            with project.edit():
                for ref in references:
                    project.update_file(ref, properties={"flags": []})
            results.append(ValidationObservation(context))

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
            with project.edit():
                project.add_fileset("both").add_file(tmp_path / "source", usage=["simulation", "implementation"])
                project.add_fileset("sim").add_file(tmp_path / "source", usage="simulation")
            observed.append(ValidationObservation(context))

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
            with project.edit():
                for index, paths in enumerate((("a", "b"), ("b", "a"))):
                    fileset = project.add_fileset(str(index))
                    for offset, path in enumerate(paths):
                        fileset.add_file(
                            tmp_path / path,
                            usage="simulation" if path == "a" else "implementation",
                            source_location=SourceLocation(spec_path, line=2 * index + offset + 1),
                        )
            results.append(ValidationObservation(context))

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

            with project.edit():
                dependency = project.add_fileset("dependency", source_location=location(1))
                dependency.add_file(tmp_path / "a", source_location=location(2))
                middle = project.add_fileset("empty", source_location=location(3))
                middle.depends_on(dependency, source_location=location(4))
                parent = project.add_fileset("parent", source_location=location(5))
                parent.add_file(tmp_path / "b", source_location=location(6))
                parent.add_file(tmp_path / "a", source_location=location(7))
                parent.depends_on(middle, source_location=location(8))
            results.append(ValidationObservation(context))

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
            with project.edit():
                project.add_fileset("first").add_file(tmp_path / "a", order=90)
                other = project.add_fileset("other")
                other.add_file(tmp_path / "a", order=10)
                other.add_file(tmp_path / "b", order=50)
            observed.append(ValidationObservation(context))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append([ref.path.name for ref in project.files()])

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    assert observed[1] == ["b", "a"]
    assert any(diagnostic.identifier == "simplhdl.order_override" for diagnostic in observed[0].diagnostics)
