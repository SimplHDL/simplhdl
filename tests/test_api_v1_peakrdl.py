from __future__ import annotations

import sys
import os
import subprocess
from types import SimpleNamespace

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Parser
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
