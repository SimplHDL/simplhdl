from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileType, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowBase, FlowCategory, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl.project.files import SystemVerilogFile, UsedIn
from simplhdl_chisel.chisel import ChiselGenerator
from simplhdl_jinja2.jinja2 import Jinja2Generator
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_peakrdl.systemrdl import PeakRdlGenerator


def test_jinja_template_remains_active_for_later_generators(tmp_path, monkeypatch):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [top.sv.j2]\n")
    observed = []

    class Observe(Generator):
        def run(self, context, config, project, flow, generator_dir):
            templates = project.files(file_type="jinja2file")
            outputs = project.files(file_type="systemverilogfile")
            observed.append(([file.path for file in templates], [file.path for file in outputs]))
            assert outputs[0].inputs[0].path == template

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            sources = project.files(file_type="systemverilogfile", usage="simulation")
            assert [file.path.name for file in sources] == ["top.sv"]

    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "observe": Observe, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert observed == [([template], [tmp_path / "build/inspect/jinja2/top.sv"])]


@pytest.mark.parametrize("output_args, root", [([], "_build"), (["-o", "relative-build"], "relative-build")])
def test_info_generate_with_relative_output_root(tmp_path, monkeypatch, capsys, output_args, root):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [top.sv.j2]\n")
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), *output_args, "info", "--generate", "--files"]
    )

    assert main() is None
    output = tmp_path / root / "info/jinja2/top.sv"
    assert output.read_text() == "module top; endmodule"
    assert str(output) in capsys.readouterr().out.replace("\n", "")
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


@pytest.mark.parametrize("conflict", [False, True])
def test_info_generate_with_symlink_output_root_preserves_sources(tmp_path, monkeypatch, conflict):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    actual = tmp_path / "actual-build"
    actual.mkdir()
    (tmp_path / "build-link").symlink_to(actual, target_is_directory=True)
    output = actual / "info/jinja2/top.sv"
    if conflict:
        output.parent.mkdir(parents=True)
        output.write_text("module protected; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\nfiles: [top.sv.j2" + (", actual-build/info/jinja2/top.sv" if conflict else "") + "]\n"
    )
    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", "build-link", "info", "--generate", "--files"]
    )

    assert main() == (1 if conflict else None)
    assert output.read_text() == ("module protected; endmodule\n" if conflict else "module top; endmodule")
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


def test_v1_flow_receives_absolute_paths_without_resolving_source_symlink(tmp_path, monkeypatch):
    actual = tmp_path / "actual.sv.j2"
    actual.write_text("module {{ 'top' }}; endmodule\n")
    source = tmp_path / "selected.sv.j2"
    source.symlink_to(actual)
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [selected.sv.j2]\n")
    seen = []

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            assert build_dir == tmp_path / "relative-build/inspect"
            assert project.files(view="source")[0].path == source
            seen.append(project)
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            (output,) = project.files(file_type="systemverilogfile")
            assert [file.path for file in project.files(file_type="jinja2file")] == [source]
            assert project is seen[0]
            assert output.path == tmp_path / "relative-build/inspect/jinja2/selected.sv"
            assert output.file_type == "systemverilogfile"
            assert output.inputs[0].path == source
            assert output.path.read_text() == "module top; endmodule"
            seen.append(project)

    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", "relative-build", "inspect"])

    assert main() is None
    assert len(seen) == 2
    assert source.is_symlink()
    assert actual.read_text() == "module {{ 'top' }}; endmodule\n"


def test_bundled_parser_and_generator_render_with_user_mapping_and_source_provenance(tmp_path, monkeypatch):
    template = tmp_path / "design.custom.j2"
    template.write_text("module {{ 'example' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles:\n  - design.custom.j2\n")
    config = tmp_path / "config.toml"
    config.write_text('[file_types.extensions]\n".custom" = "systemverilogfile"\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    seen = []

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            (output,) = project.files(file_type="systemverilogfile")
            (source,) = project.files(view="source")
            assert source.path == template
            assert [file.path for file in project.files(file_type="jinja2file")] == [template]
            assert output.path.name == "design.custom"
            assert output.path.read_text() == "module example; endmodule"
            assert output.file_type == "systemverilogfile"
            assert output.generated
            assert [ref.path for ref in output.inputs] == [template]
            assert not output.inputs_complete
            seen.append(True)

    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert seen == [True]
    assert template.read_text() == "module {{ 'example' }}; endmodule\n"


def test_bundled_parser_uses_selected_spec_context_and_runs_named_v1_target(tmp_path, monkeypatch):
    selected = tmp_path / "selected"
    actual = tmp_path / "actual"
    selected.mkdir()
    actual.mkdir()
    (actual / "project.yml").write_text(
        "#%SimplAPI=1.0\ndependencies: [child.yml]\nfiles: [top.custom]\n"
        'defines: {ROOT: yes}\ntargets: {smoke: "inspect --message hello"}\n'
    )
    (selected / "project.yml").symlink_to(actual / "project.yml")
    (selected / "child.yml").write_text("#%SimplAPI=1.0\nlibrary: childlib\nfiles: [child.v]\nparameters: {WIDTH: 8}\n")
    (selected / "child.v").write_text("module child; endmodule")
    (selected / "top.custom").write_text("module top; endmodule")
    config = tmp_path / "config.toml"
    config.write_text('[file_types.extensions]\n".custom" = "systemverilogfile"\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    seen = []

    class Inspect(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--message")

        def describe(self, context, config, project, build_dir):
            assert context.cli.args.message == "hello"
            assert Path.cwd() == selected
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            child, top = project.files()
            assert (child.path, child.library) == (selected / "child.v", "childlib")
            assert (top.path, top.file_type) == (selected / "top.custom", "systemverilogfile")
            assert project.parameters["WIDTH"] == 8
            assert project.defines["ROOT"] is True
            seen.append(True)

    classes = {"simplhdl_parser": SimplHdlParser, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(selected / "project.yml"), "-o", str(tmp_path / "build"), "run", "-t", "smoke"],
    )

    assert main() is None
    assert seen == [True]


def test_root_project_identity_and_hdl_settings_reach_v1_flow(tmp_path, monkeypatch):
    spec = tmp_path / "project.yml"
    spec.write_text(
        '#%SimplAPI=1.0\nproject: demo\npart: xc7z007sclg225-2\ntop: "top glbl"\n'
        "defines: {FEATURE: 1}\nparameters: {WIDTH: 32}\ngenerics: {SIZE: 16}\nplusargs: {TEST: smoke}\n"
    )
    seen = []

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert project.name == "demo"
            assert project.part == "xc7z007sclg225-2"
            assert list(project.top_levels) == ["top", "glbl"]
            assert dict(project.defines) == {"FEATURE": 1}
            assert dict(project.parameters) == {"WIDTH": 32}
            assert dict(project.generics) == {"SIZE": 16}
            assert dict(project.plusargs) == {"TEST": "smoke"}
            seen.append(True)

    classes = {"simplhdl_parser": SimplHdlParser, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert seen == [True]


def test_root_project_identity_is_shared_with_legacy_flow(tmp_path, monkeypatch):
    spec = tmp_path / "project.yml"
    spec.write_text('#%SimplAPI=1.0\nproject: demo\npart: device\ntop: "top glbl"\n')
    seen = []

    class Inspect(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("inspect")

        def run(self):
            seen.append((self.project.name, self.project.part, self.project.defaultDesign.toplevels))

    classes = {"simplhdl_parser": SimplHdlParser, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert seen == [("demo", "device", ["top", "glbl"])]


def test_named_target_runs_legacy_flow_with_rendered_template(tmp_path, monkeypatch):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv.j2]\n"
        'targets: {smoke: "inspect --label ready"}\n'
    )
    seen = []

    class ExecutionOnlyJinja(Jinja2Generator):
        def accepts_inspection_input(self, file, flow):
            raise AssertionError("inspection hints must not control execution")

    class Inspect(FlowBase):
        supported_file_types = (SystemVerilogFile,)

        @classmethod
        def parse_args(cls, subparsers):
            parser = subparsers.add_parser("inspect")
            parser.add_argument("--label")

        def run(self):
            (output,) = self.get_files()
            seen.append(
                (self.args.label, Path.cwd(), self.project.part, self.project.defaultDesign.toplevels, output.path)
            )
            assert output.path.read_text() == "module top; endmodule"

    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": ExecutionOnlyJinja, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "run", "-t", "smoke"]
    )

    assert main() is None
    assert seen == [("ready", tmp_path, "device", ["top"], tmp_path / "build/inspect/jinja2/top.sv")]
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


def test_generator_renders_only_templates_for_selected_flow_and_keeps_unknown_output(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_HDL_MODULE", "my_module")
    sim = tmp_path / "sim.unusual.j2"
    impl = tmp_path / "impl.sv.j2"
    sim.write_text("module {{ os.environ['TEST_HDL_MODULE'] }}; endmodule\n")
    impl.write_text("module impl; endmodule\n")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(sim, usage="simulation")
                fileset.add_file(impl, usage="implementation")

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            (output,) = project.files(generated=True)
            templates = project.files(file_type="jinja2file")
            assert output.path.name == "sim.unusual"
            assert output.path.read_text() == "module my_module; endmodule"
            assert output.file_type is None
            assert output.usage == {"simulation"}
            assert [file.path for file in templates] == [sim, impl]
            seen.append(True)

    classes = {"parser": Inputs, "jinja2": Jinja2Generator, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert seen == [True]


def test_shared_spec_is_a_dependency_of_each_parent(tmp_path, monkeypatch):
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\ndependencies: [left.yml, right.yml]\n")
    for parent in ("left", "right"):
        (tmp_path / f"{parent}.yml").write_text(f"#%SimplAPI=1.0\ndependencies: [shared.yml]\nfiles: [{parent}.v]\n")
        (tmp_path / f"{parent}.v").write_text(f"module {parent}; endmodule")
    (tmp_path / "shared.yml").write_text("#%SimplAPI=1.0\nfiles: [shared.v]\n")
    (tmp_path / "shared.v").write_text("module shared; endmodule")
    seen = []

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            names = [ref.path.name for ref in project.files()]
            assert sorted(names) == ["left.v", "right.v", "shared.v"]
            assert names.index("shared.v") < names.index("left.v")
            assert names.index("shared.v") < names.index("right.v")
            seen.append(True)

    classes = {"simplhdl_parser": SimplHdlParser, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(tmp_path / "project.yml"), "-o", str(tmp_path / "build"), "inspect"],
    )

    assert main() is None
    assert seen == [True]


def test_template_output_name_collision_fails_before_rendering(tmp_path, monkeypatch):
    for dirname in ("one", "two"):
        (tmp_path / dirname).mkdir()
        (tmp_path / dirname / "top.sv.j2").write_text(f"module {dirname}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [one/top.sv.j2, two/top.sv.j2]\n")
    seen = []

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            seen.append(True)

    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() == 1
    assert not seen
    assert not (tmp_path / "build/inspect/jinja2/top.sv").exists()
    assert (tmp_path / "one/top.sv.j2").read_text() == "module one; endmodule\n"
    assert (tmp_path / "two/top.sv.j2").read_text() == "module two; endmodule\n"


@pytest.mark.parametrize("alias, message", [("hardlink", "same existing file"), ("symlink", "same output path")])
def test_info_generate_rejects_linked_output_destinations_before_rendering(
    tmp_path, monkeypatch, capsys, alias, message
):
    first_template = tmp_path / "a.sv.j2"
    second_template = tmp_path / "b.sv.j2"
    first_template.write_text("module a; endmodule\n")
    second_template.write_text("module b; endmodule\n")
    output_dir = tmp_path / "build/info/jinja2"
    output_dir.mkdir(parents=True)
    first_output = output_dir / "a.sv"
    second_output = output_dir / "b.sv"
    first_output.write_text("existing output\n")
    if alias == "hardlink":
        os.link(first_output, second_output)
    else:
        second_output.symlink_to(first_output)
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [a.sv.j2, b.sv.j2]\n")

    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--generate", "--files"],
    )

    assert main() == 1
    assert message in capsys.readouterr().err.lower()
    assert first_output.read_text() == second_output.read_text() == "existing output\n"
    assert os.path.samefile(first_output, second_output)
    assert first_template.read_text() == "module a; endmodule\n"
    assert second_template.read_text() == "module b; endmodule\n"


def test_template_output_cannot_overwrite_a_project_input(tmp_path, monkeypatch):
    template = tmp_path / "top.sv.j2"
    template.write_text("module generated; endmodule\n")
    original = tmp_path / "build/inspect/jinja2/top.sv"
    original.parent.mkdir(parents=True)
    original.write_text("module original; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [top.sv.j2, build/inspect/jinja2/top.sv]\n")

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("the flow must not run after an unsafe output")

    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() == 1
    assert original.read_text() == "module original; endmodule\n"


@pytest.mark.parametrize("alias", ["hardlink", "symlink"])
def test_info_generate_rejects_output_linked_to_declared_source(tmp_path, monkeypatch, capsys, alias):
    template = tmp_path / "top.sv.j2"
    template.write_text("module generated; endmodule\n")
    original = tmp_path / "original.sv"
    original.write_text("module original; endmodule\n")
    output = tmp_path / "build/info/jinja2/top.sv"
    output.parent.mkdir(parents=True)
    if alias == "hardlink":
        os.link(original, output)
    else:
        output.symlink_to(original)
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [top.sv.j2, original.sv]\n")

    classes = {"simplhdl_parser": SimplHdlParser, "jinja2": Jinja2Generator}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--generate", "--files"],
    )

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert original.read_text() == "module original; endmodule\n"
    assert output.read_text() == "module original; endmodule\n"
    assert template.read_text() == "module generated; endmodule\n"


@pytest.mark.parametrize(
    "generator,base_type",
    [
        (Jinja2Generator, "jinja2file"),
        (ChiselGenerator, "chiselbuildfile"),
        (PeakRdlGenerator, "systemrdlfile"),
    ],
)
@pytest.mark.parametrize("multiple_parents", [False, True])
def test_flow_inspection_selects_specialized_generator_inputs_by_usage(
    tmp_path, monkeypatch, capsys, generator, base_type, multiple_parents
):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    for name in ("sim.custom", "impl.custom", "timing.xdc"):
        (tmp_path / name).write_text("source")

    class Inputs(Parser):
        @classmethod
        def register_file_types(cls, registry):
            parents = ["file", base_type] if multiple_parents else [base_type]
            registry.register(FileType("custom.template", parents=parents), extensions=[".custom"])

        def recognize(self, context, config, requested):
            return requested.absolute()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "sim.custom", usage="simulation")
                fileset.add_file(tmp_path / "impl.custom", usage="implementation")
                fileset.add_file(tmp_path / "timing.xdc")

    class SimFlow(FlowBase):
        usedin = UsedIn.SIMULATION
        supported_file_types = (SystemVerilogFile,)

        def __init__(self, *args):
            super().__init__(*args)
            self.category = FlowCategory.SIMULATION

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("sim")

        def run(self):
            raise AssertionError("inspection does not execute the inspected Flow")

    classes = {"parser": Inputs, "generator": generator, "sim": SimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "sim", "--files"],
    )

    assert main() is None
    output = capsys.readouterr().out.replace("\n", "")
    assert "sim.custom" in output
    assert "impl.custom" not in output and "timing.xdc" not in output


@pytest.mark.parametrize("hint", ["missing", "type_only", "noncallable", "invalid", "raises", "attribute_raises"])
def test_unusable_generator_inspection_hint_keeps_conservative_view(tmp_path, monkeypatch, capsys, caplog, hint):
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [source.sv, timing.xdc]\n")
    for name in ("source.sv", "timing.xdc"):
        (tmp_path / name).write_text("source")

    class OtherGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without --generate must not execute generators")

    if hint == "type_only":
        OtherGenerator.supported_file_types = (SystemVerilogFile,)
    elif hint == "noncallable":
        OtherGenerator.accepts_inspection_input = "not callable"
    elif hint == "invalid":
        OtherGenerator.accepts_inspection_input = lambda self, file, flow: None
    elif hint == "raises":

        def broken(self, file, flow):
            raise ValueError("bad hint")

        OtherGenerator.accepts_inspection_input = broken
    elif hint == "attribute_raises":

        def broken_attribute(self):
            raise ValueError("bad hint attribute")

        OtherGenerator.accepts_inspection_input = property(broken_attribute)

    class SimFlow(FlowBase):
        supported_file_types = (SystemVerilogFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("sim")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"simplhdl_parser": SimplHdlParser, "other": OtherGenerator, "sim": SimFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "sim", "--files"],
    )

    assert main() is None
    output = capsys.readouterr().out.replace("\n", "")
    assert "source.sv" in output and "timing.xdc" in output
    assert "incomplete" in caplog.text.lower()
