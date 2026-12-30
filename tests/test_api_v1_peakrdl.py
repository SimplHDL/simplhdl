from __future__ import annotations

import sys
import os
import subprocess
from types import SimpleNamespace

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileType, Flow, FlowInfo, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_peakrdl.systemrdl import PeakRdlGenerator


def test_peakrdl_generates_ordered_hdl_with_provenance_in_public_lifecycle(tmp_path, monkeypatch):
    source = tmp_path / "registers.rdl"
    text = "addrmap registers { reg { field { sw = rw; } value[31:0]; } control; };\n"
    source.write_text(text)
    rtl = tmp_path / "consumer.sv"
    rtl.write_text("module consumer; endmodule\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("registers", library="custom")
                fileset.add_file(source)
                fileset.add_file(rtl)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outputs = project.files(generated=True)
            assert [ref.path.name for ref in outputs] == ["registers_pkg.sv", "registers.sv"]
            assert all(ref.file_type == "systemverilogfile" for ref in outputs)
            assert all(ref.fileset.name == "registers" and ref.library == "custom" for ref in outputs)
            assert all([item.path for item in ref.inputs] == [source] for ref in outputs)
            assert all(not ref.inputs_complete for ref in outputs)
            assert all(ref.path.is_file() for ref in outputs)
            assert [ref.path.name for ref in project.files(file_type="systemverilogfile")] == [
                "registers_pkg.sv",
                "registers.sv",
                "consumer.sv",
            ]
            assert project.validate_compile_plan(outputs).can_continue
            assert [ref.path for ref in project.files(view="source")] == [source, rtl]
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]
    assert source.read_text() == text


def test_peakrdl_generates_for_multiple_parent_specialization_without_consulting_hint(tmp_path, monkeypatch):
    source = tmp_path / "registers.custom"
    text = "addrmap registers { reg { field { sw = rw; } value[31:0]; } control; };\n"
    source.write_text(text)
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class Inputs(Parser):
        @classmethod
        def register_file_types(cls, registry):
            registry.register(FileType("custom.rdl", parents=["file", "systemrdlfile"]), extensions=[".custom"])

        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class ExecutionOnlyPeakRdl(PeakRdlGenerator):
        def accepts_inspection_input(self, file, flow):
            raise AssertionError("inspection hints must not control generator execution")

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outputs = project.files(generated=True)
            assert [ref.path.name for ref in outputs] == ["registers_pkg.sv", "registers.sv"]
            assert all(ref.path.is_file() for ref in outputs)
            assert [ref.path for ref in project.files(view="source")] == [source]
            seen.append(True)

    classes = {"parser": Inputs, "peakrdl_generator": ExecutionOnlyPeakRdl, "test": Inspect}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]
    assert source.read_text() == text


def test_peakrdl_uses_plugin_configuration_and_keeps_documentation_outside_model(tmp_path, monkeypatch):
    source = tmp_path / "registers.rdl"
    source.write_text("addrmap registers { reg { field { sw = rw; } value[31:0]; } control; };\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    config = tmp_path / "config.toml"
    config.write_text(
        '[peakrdl.regblock]\nmodule_name = "%_legacy"\npackage_name = "%_custom_pkg"\n'
        '[plugins.generator.peakrdl_generator.regblock]\nmodule_name = "%_configured"\n'
        "[plugins.generator.peakrdl_generator.html]\nenable = true\nskip_not_present = true\n"
    )
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outputs = project.files(generated=True)
            assert [ref.path.name for ref in outputs] == ["registers_custom_pkg.sv", "registers_configured.sv"]
            assert (info.build_dir / "peakrdl_generator/systemrdl/peakrdl-docs/index.html").is_file()
            assert all(ref.path.suffix != ".html" for ref in project.files())
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]


def test_peakrdl_regblock_does_not_depend_on_unrelated_template_output(tmp_path, monkeypatch):
    source = tmp_path / "registers.rdl"
    source.write_text("addrmap registers { reg { field { sw = rw; } value[31:0]; } control; };\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "helper.vhd.j2").write_text("-- {{ node.type_name }}\n")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            (helper,) = project.files(file_type="vhdlfile")
            assert helper.path.name == "registers_helper.vhd"
            assert [ref.path for ref in helper.inputs] == [source]
            plan = project.files(file_type="systemverilogfile")
            assert [ref.path.name for ref in plan] == ["registers_pkg.sv", "registers.sv"]
            assert project.validate_compile_plan(plan).can_continue
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", str(templates))
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]


def test_peakrdl_generates_pyuvm_for_simulation_with_cocotb_input(tmp_path, monkeypatch):
    source = tmp_path / "registers.rdl"
    source.write_text("addrmap registers { reg { field { sw = rw; } value[31:0]; } control; };\n")
    cocotb = tmp_path / "test_registers.py"
    cocotb.write_text("# cocotb test\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    config = tmp_path / "config.toml"
    config.write_text(
        "[plugins.generator.peakrdl_generator.regblock]\nenable = false\n"
        "[plugins.generator.peakrdl_generator.html]\nenable = false\n"
        "[plugins.generator.peakrdl_generator.pyuvm]\nexport_as_package = false\nuse_uvm_factory = true\n"
    )
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source)
                fileset.add_file(cocotb)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            (output,) = project.files(generated=True)
            assert output.path.name == "ralmodel.py"
            assert output.file_type == "cocotbpythonfile"
            assert [ref.path for ref in output.inputs] == [source]
            assert output.path.is_file()
            assert "factory" in output.path.read_text().lower()
            assert not (info.build_dir / "peakrdl_generator/systemrdl/peakrdl-docs").exists()
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]


def test_peakrdl_with_legacy_parser_and_inspection_flow(tmp_path, monkeypatch):
    source = tmp_path / "registers.rdl"
    text = "addrmap registers { reg { field { sw = rw; } value[31:0]; } control; };\n"
    source.write_text(text)
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: example\nfiles:\n  - registers.rdl\n")
    config = tmp_path / "config.toml"
    config.write_text('[peakrdl.regblock]\nmodule_name = "%_legacy"\n[peakrdl.html]\nenable = false\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "info", "--flow", "icarus", "--files", "--generate"],
        cwd=tmp_path,
        env=os.environ.copy(),
        text=True,
        capture_output=True,
        check=True,
    )
    assert "registers_pkg.sv" in result.stdout
    assert "registers_legacy.sv" in result.stdout
    assert result.stdout.count("(generated)") == 2
    assert source.read_text() == text


def test_peakrdl_multiple_roots_keep_distinct_pyuvm_outputs_and_filesets(tmp_path, monkeypatch):
    first = tmp_path / "first.rdl"
    second = tmp_path / "second.rdl"
    first.write_text("addrmap first { reg { field { sw = rw; } value[31:0]; } control; };\n")
    second.write_text("addrmap second { reg { field { sw = rw; } value[31:0]; } control; };\n")
    cocotb = tmp_path / "test_registers.py"
    cocotb.write_text("# cocotb test\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    config = tmp_path / "config.toml"
    config.write_text(
        "[plugins.generator.peakrdl_generator.regblock]\nenable = false\n"
        "[plugins.generator.peakrdl_generator.html]\nenable = false\n"
    )
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                dependency = project.add_fileset("first")
                dependency.add_file(first)
                dependent = project.add_fileset("second")
                dependent.depends_on(dependency)
                dependent.add_file(second)
                dependent.add_file(cocotb)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outputs = project.files(generated=True)
            assert [(ref.path.name, ref.fileset.name) for ref in outputs] == [
                ("ralmodel.py", "first"),
                ("second_ralmodel.py", "second"),
            ]
            assert "first" in outputs[0].path.read_text()
            assert "second" in outputs[1].path.read_text()
            assert all([item.path for item in ref.inputs] == [first, second] for ref in outputs)
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]


@pytest.mark.parametrize("separate_filesets", [False, True])
def test_peakrdl_include_uses_shared_fileset_without_registering_include(tmp_path, monkeypatch, separate_filesets):
    include = tmp_path / "def.inc"
    include_text = "addrmap included { reg { field { sw = rw; } value[31:0]; } control; };\n"
    include.write_text(include_text)
    first = tmp_path / "first.rdl"
    first_text = '`include "def.inc"\n'
    first.write_text(first_text)
    second = tmp_path / "second.rdl"
    second_text = "addrmap second { reg { field { sw = rw; } value[31:0]; } control; };\n"
    second.write_text(second_text)
    rtl = tmp_path / "consumer.sv"
    rtl.write_text("module consumer; endmodule\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs", library="common")
                fileset.add_file(first, library="special")
                destination = project.add_fileset("other", library="common") if separate_filesets else fileset
                if separate_filesets:
                    destination.depends_on(fileset)
                destination.add_file(second)
                destination.add_file(rtl)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outputs = project.files(generated=True)
            assert [ref.path.name for ref in outputs] == [
                "included_pkg.sv",
                "included.sv",
                "second_pkg.sv",
                "second.sv",
            ]
            assert [ref.fileset.name for ref in outputs] == [
                "inputs",
                "inputs",
                "other" if separate_filesets else "inputs",
                "other" if separate_filesets else "inputs",
            ]
            assert [ref.library for ref in outputs] == ["special", "special", "common", "common"]
            assert all([item.path for item in ref.inputs] == [first, second] for ref in outputs)
            assert all(not ref.inputs_complete for ref in outputs)
            assert [ref.path for ref in project.files(view="source")] == [first, second, rtl]
            assert project.validate_compile_plan(outputs).can_continue
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]
    assert first.read_text() == first_text and second.read_text() == second_text and include.read_text() == include_text


def test_peakrdl_outputs_preserve_source_library_override(tmp_path, monkeypatch):
    source = tmp_path / "registers.rdl"
    text = "addrmap registers { reg { field { sw = rw; } value[31:0]; } control; };\n"
    source.write_text(text)
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "helper.vhd.j2").write_text("-- {{ node.type_name }}\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs", library="common").add_file(source, library="special")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outputs = project.files(generated=True)
            assert [ref.path.name for ref in outputs] == ["registers_helper.vhd", "registers_pkg.sv", "registers.sv"]
            assert all(ref.fileset.name == "inputs" and ref.fileset.library == "common" for ref in outputs)
            assert all(ref.library == "special" for ref in outputs)
            assert all([item.path for item in ref.inputs] == [source] and not ref.inputs_complete for ref in outputs)
            assert project.validate_compile_plan(project.files(file_type="systemverilogfile")).can_continue
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.setenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", str(templates))
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]
    assert source.read_text() == text


def test_peakrdl_uses_definition_owner_when_later_include_excludes_it(tmp_path, monkeypatch):
    include = tmp_path / "def.inc"
    include.write_text(
        "`ifndef SKIP_INCLUDED\naddrmap included { reg { field { sw = rw; } value[31:0]; } control; };\n`endif\n"
    )
    first = tmp_path / "first.rdl"
    first.write_text('`include "def.inc"\n')
    second = tmp_path / "second.rdl"
    second.write_text(
        '`define SKIP_INCLUDED\n`include "def.inc"\n'
        "addrmap second { reg { field { sw = rw; } value[31:0]; } control; };\n"
    )
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs", library="common")
                fileset.add_file(first, library="special")
                fileset.add_file(second)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert [(ref.path.name, ref.library) for ref in project.files(generated=True)] == [
                ("included_pkg.sv", "special"),
                ("included.sv", "special"),
                ("second_pkg.sv", "common"),
                ("second.sv", "common"),
            ]
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]


@pytest.mark.parametrize("hierarchical", [False, True])
@pytest.mark.parametrize("simulation", [False, True])
def test_peakrdl_shared_include_tracks_each_definition_compilation(tmp_path, monkeypatch, hierarchical, simulation):
    include = tmp_path / "defs.inc"
    first_map = (
        "addrmap first_leaf { reg { field { sw = rw; } value[31:0]; } control; };\n"
        "addrmap first { first_leaf leaf; };\n"
        if hierarchical
        else "addrmap first { reg { field { sw = rw; } value[31:0]; } control; };\n"
    )
    second_map = (
        "addrmap second_leaf { reg { field { sw = rw; } value[31:0]; } control; };\n"
        "addrmap second { second_leaf leaf; };\n"
        if hierarchical
        else "addrmap second { reg { field { sw = rw; } value[31:0]; } control; };\n"
    )
    include_text = f"`ifdef SECOND\n{second_map}`else\n{first_map}`endif\n"
    include.write_text(include_text)
    first = tmp_path / "first.rdl"
    first_text = '`include "defs.inc"\n'
    first.write_text(first_text)
    second = tmp_path / "second.rdl"
    second_text = '`define SECOND\n`include "defs.inc"\n'
    second.write_text(second_text)
    cocotb = tmp_path / "test_registers.py"
    cocotb.write_text("# cocotb test\n")
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "helper.vhd.j2").write_text("-- {{ node.type_name }}\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                first_set = project.add_fileset("first_set", library="first_lib")
                first_set.add_file(first)
                second_set = project.add_fileset("second_set", library="second_lib")
                second_set.depends_on(first_set)
                second_set.add_file(second)
                if simulation:
                    second_set.add_file(cocotb)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation" if simulation else "implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            outputs = project.files(generated=True)
            first_leaf = "first_leaf" if hierarchical else "first"
            second_leaf = "second_leaf" if hierarchical else "second"
            expected = [
                ("first_helper.vhd", "first_set", "first_lib"),
                (f"{first_leaf}_pkg.sv", "first_set", "first_lib"),
                (f"{first_leaf}.sv", "first_set", "first_lib"),
            ]
            if simulation:
                expected.append(("ralmodel.py", "first_set", "first_lib"))
            expected.extend(
                [
                    ("second_helper.vhd", "second_set", "second_lib"),
                    (f"{second_leaf}_pkg.sv", "second_set", "second_lib"),
                    (f"{second_leaf}.sv", "second_set", "second_lib"),
                ]
            )
            if simulation:
                expected.append(("second_ralmodel.py", "second_set", "second_lib"))
            assert [(ref.path.name, ref.fileset.name, ref.library) for ref in outputs] == expected
            assert all([item.path for item in ref.inputs] == [first, second] for ref in outputs)
            assert all(not ref.inputs_complete for ref in outputs)
            assert project.validate_compile_plan(project.files(file_type="systemverilogfile")).can_continue
            assert [ref.path for ref in project.files(view="source")] == [
                first,
                second,
                *([cocotb] if simulation else []),
            ]
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.setenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", str(templates))
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert seen == [True]
    assert first.read_text() == first_text and second.read_text() == second_text and include.read_text() == include_text


def test_peakrdl_reports_ambiguous_source_compilation_contexts(tmp_path, monkeypatch, capsys):
    source = tmp_path / "registers.rdl"
    source.write_text("addrmap registers { reg { field { sw = rw; } value[31:0]; } control; };\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                first = project.add_fileset("first", library="first_lib")
                first.add_file(source, usage="simulation")
                second = project.add_fileset("second", library="second_lib")
                second.depends_on(first)
                second.add_file(source, usage="implementation")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation", "implementation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            seen.append(True)

    classes = {"parser": TestParser, "peakrdl_generator": PeakRdlGenerator, "test": TestFlow}
    entries = [SimpleNamespace(name=name, load=lambda cls=cls: cls) for name, cls in classes.items()]
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_SYSTEMRDL_TEMPLATES", raising=False)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() == 1
    assert not seen
    assert "Cannot determine" in capsys.readouterr().err
