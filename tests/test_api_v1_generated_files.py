from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject


def test_generator_cannot_replace_an_active_input(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    events = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "template.sv.j2")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files()
            with project.edit():
                project.add_generated_file(
                    generator_dir / "output.sv", fileset=source.fileset, file_type="systemverilogfile", replaces=source
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() == 1
    assert "replaces" in capsys.readouterr().err
    assert events == []


def test_generated_output_has_explicit_type_and_known_inputs(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "one.rdl")
                fileset.add_file(tmp_path / "two.rdl")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            inputs = project.files()
            with project.edit():
                project.add_generated_file(
                    generator_dir / "output.unusual",
                    fileset=inputs[0].fileset,
                    file_type="systemverilogfile",
                    inputs=inputs,
                    inputs_complete=True,
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            inputs = project.files(generated=False)
            (output,) = project.files(generated=True)
            assert output.file_type == "systemverilogfile"
            assert output.generated and output.inputs_complete
            assert [ref.path for ref in output.inputs] == [ref.path for ref in inputs]
            assert not output.path.exists()
            seen.append(True)

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]


def test_relocation_keeps_source_view_and_live_snapshot_members(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs", library="work")
                fileset.add_file(tmp_path / "first.sv", file_type="systemverilogfile", usage="simulation")
                fileset.add_file(tmp_path / "second.sv", file_type="systemverilogfile")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            selected = project.files(usage="simulation")
            previous = selected[0].path
            with project.edit():
                project.relocate_file(selected[0], path=generator_dir / "staged.sv")
                project.update_file(selected[0], usage="implementation")
            assert previous == tmp_path / "first.sv"
            assert [ref.path for ref in selected] == [generator_dir / "staged.sv", tmp_path / "second.sv"]
            assert [ref.path for ref in project.files(usage="simulation")] == [tmp_path / "second.sv"]
            assert selected[0].library == "work"
            assert selected[0].is_active

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert [ref.path for ref in project.files(view="source")] == [tmp_path / "first.sv", tmp_path / "second.sv"]
            assert [ref.path.name for ref in project.files()] == ["staged.sv", "second.sv"]
            seen.append(True)

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]


def test_generated_output_retains_active_inputs_and_partial_provenance(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "source.rdl"
    source.write_text("original")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source)
                fileset.add_file(tmp_path / "other.rdl")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            original, other = project.files()
            with project.edit():
                project.add_generated_file(
                    generator_dir / "replacement.sv",
                    fileset=original.fileset,
                    file_type=None,
                    inputs=[original, other],
                    insert_after=original,
                )
                project.add_generated_file(
                    generator_dir / "unknown.sv",
                    fileset=original.fileset,
                    file_type=None,
                )
            assert original.is_active
            assert original.path == source
            assert other.is_active

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            replacement, unknown = project.files(generated=True)
            assert replacement.file_type is None and unknown.file_type is None
            assert [ref.path for ref in replacement.inputs] == [source, tmp_path / "other.rdl"]
            assert not replacement.inputs_complete and unknown.inputs is None
            assert [ref.path for ref in project.files(view="source")] == [source, tmp_path / "other.rdl"]
            assert source.read_text() == "original"
            seen.append(True)

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]


def test_final_plan_checks_explicit_order_not_provenance(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    checked = []
    executed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.rdl")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files()
            with project.edit():
                package = project.add_generated_file(
                    generator_dir / "package.sv",
                    fileset=source.fileset,
                    file_type="systemverilogfile",
                    inputs=[source],
                    inputs_complete=True,
                )
                project.add_generated_file(
                    generator_dir / "module.sv",
                    fileset=source.fileset,
                    file_type="systemverilogfile",
                    inputs=[source],
                    after=[package],
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            package, module = project.files(generated=True)
            assert project.validate_compile_plan([package, module]).can_continue
            assert [ref.path.name for ref in project.files(file_type="systemverilogfile")] == [
                "package.sv",
                "module.sv",
            ]
            result = project.validate_compile_plan([module])
            assert not result.can_continue
            assert any("package.sv" in diagnostic.message for diagnostic in result.diagnostics)
            checked.append(True)
            if result.can_continue:
                executed.append(True)

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() == 1
    assert checked == [True]
    assert not executed


def test_output_properties_and_explicit_empty_provenance(tmp_path, monkeypatch):
    from simplhdl.api.v1 import FileProperty, FileType

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.directory", properties={"role": FileProperty("search")}))
            with project.edit():
                project.add_fileset("inputs", library="work").add_file(tmp_path / "source")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files()
            with project.edit():
                project.add_generated_file(
                    generator_dir / "future-dir",
                    fileset=source.fileset,
                    file_type="plugin.directory",
                    library="special",
                    usage="implementation",
                    properties={"role": "generated-search"},
                    inputs=[],
                    inputs_complete=True,
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            (output,) = project.files(generated=True, library="special", usage=["simulation", "implementation"])
            assert output.file_type == "plugin.directory"
            assert output.properties == {"role": "generated-search"}
            assert output.usage == {"implementation"}
            assert output.inputs == () and output.inputs_complete
            assert not output.path.exists()
            observed.append(True)

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert observed == [True]


def test_source_view_follows_fileset_compile_order_after_generation(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                dependent = project.add_fileset("dependent")
                dependency = project.add_fileset("dependency")
                dependent.add_file(tmp_path / "dependent")
                dependency.add_file(tmp_path / "dependency")
                dependent.depends_on(dependency)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            dependency, _ = project.files()
            with project.edit():
                project.add_generated_file(
                    generator_dir / "generated",
                    fileset=dependency.fileset,
                    file_type=None,
                    insert_after=dependency,
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.path.name for ref in project.files(view="source"))

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert observed == ["dependency", "dependent"]


def test_query_order_can_select_compile_or_hierarchy(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "first")
                fileset.add_file(tmp_path / "second")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(
                [
                    [ref.path.name for ref in project.files(order="compile")],
                    [ref.path.name for ref in project.files(order="hierarchy")],
                    [ref.path.name for ref in project.files(view="source", order="hierarchy")],
                ]
            )

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert observed == [["first", "second"], ["second", "first"], ["second", "first"]]


def test_unregistered_output_type_prevents_flow(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    ran = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files()
            with project.edit():
                project.add_generated_file(generator_dir / "output.sv", fileset=source.fileset, file_type="typo")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            ran.append(True)

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() == 1
    assert not ran


def test_generated_output_can_target_another_fileset(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                original = project.add_fileset("original")
                original.add_file(tmp_path / "source")
                project.add_fileset("output", library="new-library")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files()
            with project.edit():
                destination, _ = project.get_or_create_fileset(source_id="generated", name="generated")
                output = project.add_generated_file(
                    generator_dir / "result",
                    fileset=destination,
                    file_type=None,
                    inputs=[source],
                )
            assert output.fileset == destination
            assert source.is_active

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.fileset.name, ref.path.name) for ref in project.files())
            assert [ref.path.name for ref in project.files(view="source")] == ["source"]

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert set(observed) == {("original", "source"), ("generated", "result")}


def test_cross_fileset_generated_output_preserves_declared_order(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                original = project.add_fileset("original")
                original.add_file(tmp_path / "before")
                original.add_file(tmp_path / "source")
                original.add_file(tmp_path / "after")
                destination, _ = project.get_or_create_fileset(source_id="output", name="output")
                destination.add_file(tmp_path / "unrelated")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            source = next(ref for ref in project.files() if ref.path.name == "source")
            with project.edit():
                destination, _ = project.get_or_create_fileset(source_id="output", name="output")
                project.add_generated_file(
                    generator_dir / "result", fileset=destination, file_type=None, inputs=[source]
                )

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.path.name for ref in project.files())
            assert [ref.path.name for ref in project.files(view="source") if ref.path.name != "unrelated"] == [
                "before",
                "source",
                "after",
            ]

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert set(observed) == {"before", "source", "result", "after", "unrelated"}
    assert observed.index("before") < observed.index("source") < observed.index("after")


def test_caught_inactive_reference_edit_still_stops_flow(tmp_path, monkeypatch, capsys):
    from simplhdl.plugin.generator import GeneratorBase
    from simplhdl.project.files import UnknownFile
    from simplhdl.project.project import ProjectError

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    ran = []
    references = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                references.append(project.add_fileset("inputs").add_file(tmp_path / "source"))

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            (source,) = self.get_files(flow)
            source.parent.replace_file(source, UnknownFile(tmp_path / "generated"))

    class TestGenerator(Generator):
        priority = 0

        def run(self, context, config, project, flow, generator_dir):
            (source,) = references
            with project.edit():
                with pytest.raises(ProjectError, match="inactive"):
                    source.fileset.add_file(tmp_path / "later", before=[source])

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            ran.append(True)

    classes = {"parser": TestParser, "legacy_generator": LegacyGenerator, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() == 1
    assert "inactive" in capsys.readouterr().err
    assert not ran


def test_typed_generated_library_is_visible_to_legacy_flow(tmp_path, monkeypatch):
    from simplhdl.plugin.flow import FlowBase
    from simplhdl.project.files import SystemVerilogFile

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs", library="work").add_file(tmp_path / "source")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (source,) = project.files()
            with project.edit():
                output = project.add_generated_file(
                    generator_dir / "result.sv",
                    fileset=source.fileset,
                    file_type="systemverilogfile",
                    inputs=[source],
                    library="custom",
                    properties={"encrypt": False},
                )
            assert output.library == "custom"

    class LegacyFlow(FlowBase):
        supported_file_types = (SystemVerilogFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            (file,) = self.get_files()
            observed.append((file.library.name, file.encrypt))

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy"])

    assert main() is None
    assert observed == [("custom", False)]


def test_source_view_survives_legacy_generator_replacement(tmp_path, monkeypatch):
    from simplhdl.plugin.generator import GeneratorBase
    from simplhdl.project.files import UnknownFile

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source")

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            (source,) = self.get_files(flow)
            source.parent.replace_file(source, UnknownFile(tmp_path / "generated"))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.path.name for ref in project.files(view="source"))
            assert [ref.path.name for ref in project.files()] == ["generated"]

    classes = {"parser": TestParser, "generator": LegacyGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert observed == ["source"]
