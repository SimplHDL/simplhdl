from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileType, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorBase, GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.files import FileFactory
from simplhdl.project.project import ProjectError


def run_plugins(tmp_path, monkeypatch, classes):
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])
    return main()


class ExampleParser(Parser):
    def recognize(self, context, config, requested):
        return requested.resolve()

    def parse(self, context, config, project, spec_path):
        with project.edit():
            project.add_fileset("inputs").add_file(spec_path.parent / "source.rdl")


class ExampleFlow(Flow):
    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"default"}, build_dir=build_dir)


def test_legacy_replacement_keeps_explicit_compile_predecessor(tmp_path, monkeypatch):
    checked = []

    class Generate(Generator):
        priority = 60

        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files()
            with project.edit():
                package = project.add_generated_file(
                    generator_dir / "package.sv", fileset=source.fileset, file_type=None
                )
                project.add_generated_file(
                    generator_dir / "module.sv", fileset=source.fileset, file_type=None, after=[package]
                )

    class Replace(GeneratorBase):
        def run(self, flow):
            module = next(file for file in self.get_files(flow) if file.path.name == "module.sv")
            module.parent.replace_file(module, FileFactory.create(tmp_path / "replacement.sv"))

    class Check(ExampleFlow):
        def run(self, context, config, project, info):
            replacement = next(ref for ref in project.files() if ref.path.name == "replacement.sv")
            result = project.validate_compile_plan([replacement])
            checked.append(result)

    outcome = run_plugins(
        tmp_path, monkeypatch, {"parser": ExampleParser, "generate": Generate, "replace": Replace, "test": Check}
    )
    assert len(checked) == 1
    assert not checked[0].can_continue
    assert any("package.sv" in diagnostic.message for diagnostic in checked[0].diagnostics)
    assert outcome == 1


def test_legacy_can_declare_original_path_after_relocation(tmp_path, monkeypatch):
    observed = []

    class Relocate(Generator):
        priority = 60

        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files()
            with project.edit():
                project.relocate_file(source, path=tmp_path / "staged.rdl")

    class Declare(GeneratorBase):
        def run(self, flow):
            (staged,) = self.get_files(flow)
            original = FileFactory.create(tmp_path / "source.rdl")
            observed.append((staged.path, original.path, original is staged))
            staged.parent.add_file(original)

    class Check(ExampleFlow):
        def run(self, context, config, project, info):
            observed.append([ref.path for ref in project.files()])
            observed.append([ref.path for ref in project.files(view="source")])

    outcome = run_plugins(
        tmp_path, monkeypatch, {"parser": ExampleParser, "relocate": Relocate, "declare": Declare, "test": Check}
    )
    assert outcome is None
    assert observed == [
        (tmp_path / "staged.rdl", tmp_path / "source.rdl", False),
        [tmp_path / "staged.rdl", tmp_path / "source.rdl"],
        [tmp_path / "source.rdl", tmp_path / "source.rdl"],
    ]


def test_source_view_survives_legacy_replacement_then_v1_generation(tmp_path, monkeypatch):
    observed = []

    class LegacyReplace(GeneratorBase):
        priority = 60

        def run(self, flow):
            (source,) = self.get_files(flow)
            source.parent.replace_file(source, FileFactory.create(tmp_path / "legacy.sv"))

    class V1Generate(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (legacy,) = project.files()
            with project.edit():
                project.add_generated_file(
                    tmp_path / "final.sv", fileset=legacy.fileset, file_type=None, inputs=[legacy], insert_after=legacy
                )

    class Check(ExampleFlow):
        def run(self, context, config, project, info):
            observed.append([ref.path for ref in project.files(view="source")])
            observed.append([ref.path for ref in project.files()])
            output = next(ref for ref in project.files() if ref.path.name == "final.sv")
            observed.append([ref.path for ref in output.inputs])

    outcome = run_plugins(
        tmp_path, monkeypatch, {"parser": ExampleParser, "legacy": LegacyReplace, "v1": V1Generate, "test": Check}
    )
    assert outcome is None
    assert observed == [
        [tmp_path / "source.rdl"],
        [tmp_path / "legacy.sv", tmp_path / "final.sv"],
        [tmp_path / "legacy.sv"],
    ]


def test_source_reference_mutation_and_provenance_keep_declared_path(tmp_path, monkeypatch):
    observed = []

    class Generate(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files(view="source")
            (active,) = project.files()
            observed.append(source.is_active)
            with project.edit():
                project.update_file(source, usage="simulation")
                project.relocate_file(source, path=tmp_path / "staged.rdl")
                output = project.add_generated_file(
                    tmp_path / "generated.sv", fileset=source.fileset, file_type=None, inputs=[source, active]
                )
            observed.append((source.path, active.path, active.usage))
            observed.append([ref.path for ref in output.inputs])

    class Check(ExampleFlow):
        def run(self, context, config, project, info):
            observed.append([ref.path for ref in project.files(view="source")])

    outcome = run_plugins(tmp_path, monkeypatch, {"parser": ExampleParser, "generate": Generate, "test": Check})
    assert outcome is None
    assert observed == [
        True,
        (tmp_path / "source.rdl", tmp_path / "staged.rdl", {"simulation"}),
        [tmp_path / "source.rdl", tmp_path / "staged.rdl"],
        [tmp_path / "source.rdl"],
    ]


def test_legacy_replacement_of_predecessor_updates_final_plan_requirement(tmp_path, monkeypatch):
    checked = []

    class Generate(Generator):
        priority = 60

        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files()
            with project.edit():
                package = project.add_generated_file(tmp_path / "package.sv", fileset=source.fileset, file_type=None)
                project.add_generated_file(
                    tmp_path / "module.sv", fileset=source.fileset, file_type=None, after=[package]
                )

    class Replace(GeneratorBase):
        def run(self, flow):
            package = next(file for file in self.get_files(flow) if file.path.name == "package.sv")
            package.parent.replace_file(package, FileFactory.create(tmp_path / "new-package.sv"))

    class Check(ExampleFlow):
        def run(self, context, config, project, info):
            module = next(ref for ref in project.files() if ref.path.name == "module.sv")
            checked.append(project.validate_compile_plan([module]))

    outcome = run_plugins(
        tmp_path, monkeypatch, {"parser": ExampleParser, "generate": Generate, "replace": Replace, "test": Check}
    )
    assert len(checked) == 1 and not checked[0].can_continue
    assert any("new-package.sv" in diagnostic.message for diagnostic in checked[0].diagnostics)
    assert outcome == 1


def test_source_and_relocated_reference_are_valid_provenance(tmp_path, monkeypatch):
    observed = []

    class Generate(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files(view="source")
            (active,) = project.files()
            with project.edit():
                project.relocate_file(source, path=tmp_path / "staged.rdl")
                output = project.add_generated_file(
                    tmp_path / "generated.sv",
                    fileset=source.fileset,
                    file_type=None,
                    inputs=[source],
                    insert_after=source,
                )
                derived = project.add_generated_file(
                    tmp_path / "derived.sv", fileset=source.fileset, file_type=None, inputs=[source, active, output]
                )
            observed.append((source.is_active, active.is_active))
            observed.append([ref.path for ref in derived.inputs])
            observed.append([ref.path for ref in project.files(view="source")])

    class Check(ExampleFlow):
        def run(self, context, config, project, info):
            observed.append([ref.path for ref in project.files()])

    outcome = run_plugins(tmp_path, monkeypatch, {"parser": ExampleParser, "generate": Generate, "test": Check})
    assert outcome is None
    assert observed == [
        (True, True),
        [tmp_path / "source.rdl", tmp_path / "staged.rdl", tmp_path / "generated.sv"],
        [tmp_path / "source.rdl"],
        [tmp_path / "staged.rdl", tmp_path / "generated.sv", tmp_path / "derived.sv"],
    ]


def test_active_source_reference_can_declare_and_check_order(tmp_path, monkeypatch):
    observed = []

    class Generate(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files(view="source")
            with project.edit():
                predecessor = project.add_fileset("predecessors").add_file(tmp_path / "predecessor.sv", before=[source])
                successor = project.add_generated_file(
                    tmp_path / "successor.sv", fileset=source.fileset, file_type=None, after=[source]
                )
            observed.append(project.validate_compile_plan([predecessor, source, successor]).can_continue)
            observed.append([ref.path.name for ref in project.files()])

    class Check(ExampleFlow):
        def run(self, context, config, project, info):
            observed.append("flow")

    outcome = run_plugins(tmp_path, monkeypatch, {"parser": ExampleParser, "generate": Generate, "test": Check})
    assert outcome is None
    assert observed == [True, ["predecessor.sv", "source.rdl", "successor.sv"], "flow"]


def test_inactive_source_reference_edit_stops_flow_even_when_caught(tmp_path, monkeypatch):
    observed = []
    references = []

    class Capture(Generator):
        priority = 70

        def run(self, context, config, project, flow, generator_dir):
            references.extend(project.files(view="source"))

    class LegacyReplace(GeneratorBase):
        priority = 60

        def run(self, flow):
            (source,) = self.get_files(flow)
            source.parent.replace_file(source, FileFactory.create(tmp_path / "replacement.sv"))

    class Generate(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = references
            with project.edit():
                observed.append(source.is_active)
                with pytest.raises(ProjectError, match="inactive"):
                    project.update_file(source, usage="simulation")

    class Check(ExampleFlow):
        def run(self, context, config, project, info):
            observed.append("flow")

    outcome = run_plugins(
        tmp_path,
        monkeypatch,
        {"parser": ExampleParser, "capture": Capture, "legacy": LegacyReplace, "generate": Generate, "test": Check},
    )
    assert outcome == 1
    assert observed == [False]


def test_mapping_declarations_survive_generated_output_and_provenance(tmp_path, monkeypatch):
    observed = []

    class MappingParser(ExampleParser):
        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.output"), extensions=[".custom"])
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "package.sv")
                fileset.add_file(tmp_path / "source.sv", file_type="missing-type")

    class Generate(Generator):
        def run(self, context, config, project, flow, generator_dir):
            package, source = project.files()
            with project.edit():
                project.add_generated_file(
                    tmp_path / "replacement.custom",
                    fileset=source.fileset,
                    file_type=context.file_types.detect(tmp_path / "replacement.custom"),
                    inputs=[source],
                    after=[package],
                    insert_after=source,
                )
                project.add_generated_file(tmp_path / "unknown.sv", fileset=source.fileset, file_type=None)

    class Check(ExampleFlow):
        def run(self, context, config, project, info):
            package, _, replacement, unknown = project.files()
            declared = project.files(view="source")
            observed.extend(
                [
                    (package.file_type, package.declared_file_type),
                    (declared[1].file_type, declared[1].declared_file_type),
                    (replacement.file_type, replacement.declared_file_type),
                    (replacement.inputs[0].file_type, replacement.inputs[0].declared_file_type),
                    (unknown.file_type, unknown.declared_file_type),
                    project.validate_compile_plan([package, replacement]).can_continue,
                ]
            )

    outcome = run_plugins(tmp_path, monkeypatch, {"parser": MappingParser, "generate": Generate, "test": Check})
    assert outcome is None
    assert observed == [
        ("systemverilogfile", None),
        (None, "missing-type"),
        ("plugin.output", "plugin.output"),
        (None, "missing-type"),
        (None, None),
        True,
    ]


def test_relocation_after_external_symlink_retarget_keeps_distinct_declarations(tmp_path, monkeypatch):
    original = tmp_path / "original.sv"
    other = tmp_path / "other.sv"
    alias = tmp_path / "alias.sv"
    staged = tmp_path / "staged.sv"
    original.write_text("original")
    other.write_text("other")
    alias.symlink_to(original)
    observed = []

    class SymlinkParser(ExampleParser):
        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(alias)
                fileset.add_file(other)

    class Relocate(Generator):
        priority = 60

        def run(self, context, config, project, flow, generator_dir):
            source = next(ref for ref in project.files() if ref.path == alias)
            with project.edit():
                project.relocate_file(source, path=staged)

    class Declare(GeneratorBase):
        def run(self, flow):
            staged_file, other_file = self.get_files(flow)
            original_file = FileFactory.create(original)
            observed.append((original_file.path, original_file is staged_file, FileFactory.create(other) is other_file))
            staged_file.parent.add_file(original_file)

    class Check(ExampleFlow):
        def describe(self, context, config, project, build_dir):
            # Simulate an external filesystem change after the Parser's declaration.
            alias.unlink()
            alias.symlink_to(other)
            return super().describe(context, config, project, build_dir)

        def run(self, context, config, project, info):
            observed.append([ref.path for ref in project.files()])
            observed.append([ref.path for ref in project.files(view="source")])

    outcome = run_plugins(
        tmp_path, monkeypatch, {"parser": SymlinkParser, "relocate": Relocate, "declare": Declare, "test": Check}
    )
    assert outcome is None
    assert observed == [
        (original, False, True),
        [staged, other, original],
        [alias, other, original],
    ]
    assert alias.resolve() == other
