from __future__ import annotations

import sys
import json
import logging
import os
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import UNSET, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowBase, FlowCategory, FlowFactory, FlowTools
from simplhdl.plugin.generator import GeneratorBase, GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.attributes import Library
from simplhdl.project.files import SystemVerilogFile, UnknownFile
from simplhdl.project.fileset import Fileset


@pytest.mark.parametrize("named_target", [False, True])
@pytest.mark.parametrize("generate", [False, True])
def test_info_inspects_v1_flow_with_normal_context_without_running_it(
    tmp_path, monkeypatch, capsys, named_target, generate
):
    spec = tmp_path / "project.spec"
    source = tmp_path / "source.txt"
    spec.write_text("")
    source.write_text("source")
    work = tmp_path / "work"
    work.mkdir()
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)
                if named_target:
                    arguments = ["--flow", "test", "--files"] + (["-g"] if generate else [])
                    project.add_target("inspect", flow="info", args=arguments, cwd=work)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            seen.append(("generate", context.cli.args.flow, context.cli.args.count, flow.categories, Path.cwd()))

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--count", type=int, default=7)

        def describe(self, context, config, project, build_dir):
            seen.append(
                ("describe", context.cli.args.flow, context.cli.args.count, context.cli.explicit("count"), Path.cwd())
            )
            assert context.cli.explicit("outputdir") == tmp_path / "build"
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def preflight(self, context, config, project, info):
            raise AssertionError("inspection must not run execution preflight")

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": TestParser, "generator": TestGenerator, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    invocation = ["run", "-t", "inspect"] if named_target else ["info", "--flow", "test", "--files"]
    if generate and not named_target:
        invocation.append("-g")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), *invocation])

    assert main() is None
    cwd = work if named_target else Path.cwd()
    expected = [("describe", "test", 7, UNSET, cwd)]
    if generate:
        expected.append(("generate", "test", 7, frozenset({"simulation"}), cwd))
    assert seen == expected
    assert str(source) in capsys.readouterr().out


@pytest.mark.parametrize("view", ["--files", "--filesets"])
@pytest.mark.parametrize("legacy_flow", [False, True])
def test_generated_inspection_distinguishes_source_and_active_references(
    tmp_path, monkeypatch, capsys, view, legacy_flow
):
    monkeypatch.setenv("COLUMNS", "40")
    spec = tmp_path / "project.spec"
    spec.write_text("")
    original = tmp_path / "original[bold].rdl"
    relocated = tmp_path / "original[bold].ip"
    original.write_text("")
    relocated.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(original)
                fileset.add_file(relocated)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            first, second = project.files()
            with project.edit():
                project.add_generated_file(
                    generator_dir / "generated.sv",
                    fileset=first.fileset,
                    file_type=None,
                    inputs=[first],
                    insert_after=first,
                )
                project.relocate_file(second, path=generator_dir / "staged.ip")

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    flow_args = ["--flow", "legacy"] if legacy_flow else []
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", view, "-g", *flow_args],
    )

    assert main() is None
    output = capsys.readouterr().out
    source, active = output.split("ACTIVE FILES:")
    assert "SOURCE FILES:" in source
    assert str(original) in source and str(relocated) in source
    assert "generated.sv" in active and "staged.ip" in active
    assert str(original) in active and str(relocated) not in active


def test_info_shows_v1_project_metadata(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "project.spec"
    spec.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.part = "example-part"
                project.top_levels = ["example_top"]

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info"])

    assert main() is None
    output = capsys.readouterr().out
    assert "example-part" in output
    assert "example_top" in output


@pytest.mark.parametrize("view", ["--files", "--filesets"])
@pytest.mark.parametrize("legacy_flow", [False, True])
def test_info_preserves_declared_symlink_path(tmp_path, monkeypatch, capsys, view, legacy_flow):
    monkeypatch.setenv("COLUMNS", "240")
    spec = tmp_path / "project.spec"
    spec.write_text("")
    source = tmp_path / "actual.sv"
    source.write_text("module top; endmodule")
    declared = tmp_path / "declared.sv"
    declared.symlink_to(source)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(declared)

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": TestParser, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    flow_args = ["--flow", "legacy"] if legacy_flow else []
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", view, *flow_args]
    )

    assert main() is None
    output = capsys.readouterr().out.replace("\n", "")
    assert str(declared) in output
    assert str(source) not in output


def test_info_filesets_prints_literal_names_and_unbroken_paths_at_narrow_width(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "40")
    spec = tmp_path / "project.spec"
    spec.write_text("")
    declared = tmp_path / ("long_filename_" * 8 + "rtl[bold].sv")
    declared.write_text("module top; endmodule")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs[bold]", library="lib[bold]").add_file(declared)

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--filesets"]
    )

    assert main() is None
    output = capsys.readouterr().out
    assert "inputs[bold]" in output
    assert "lib[bold]" in output
    assert str(declared) in output


def test_info_filesets_visits_shared_diamond_once_and_keeps_model_usable(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "240")
    spec = tmp_path / "project.spec"
    spec.write_text("")
    shared_path = tmp_path / "shared.sv"
    shared_path.write_text("")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                root = project.add_fileset("root")
                left = project.add_fileset("left")
                right = project.add_fileset("right")
                shared = project.add_fileset("shared")
                root.depends_on(left)
                root.depends_on(right)
                left.depends_on(shared)
                right.depends_on(shared)
                shared.add_file(shared_path)
            observed.append((project, {fs.name: {dep.name for dep in fs.dependencies} for fs in project.filesets()}))

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    output_dir = tmp_path / "build"
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output_dir), "info", "--filesets"])

    assert main() is None
    output = capsys.readouterr().out.replace("\n", "")
    assert output.count(str(shared_path)) == 1
    assert all(name in output for name in ("root", "left", "right", "shared"))
    assert (output_dir / "info" / "files.png").is_file()
    assert (output_dir / "info" / "filesets.png").is_file()
    project, before = observed[0]
    assert {fs.name: {dep.name for dep in fs.dependencies} for fs in project.filesets()} == before
    assert [ref.path for ref in project.files()] == [shared_path]
    with project.edit():
        project.update_file(project.files()[0], usage="simulation")
    assert project.files()[0].usage == {"simulation"}


def test_utility_flow_can_inspect_shared_filesets_without_core_graphs(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "240")
    spec = tmp_path / "project.spec"
    spec.write_text("")
    source = tmp_path / "declared.sv"
    source.symlink_to(tmp_path / "actual.sv")
    (tmp_path / "actual.sv").write_text("")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                root = project.add_fileset("root")
                left = project.add_fileset("left")
                right = project.add_fileset("right")
                shared = project.add_fileset("shared")
                root.depends_on(left)
                root.depends_on(right)
                left.depends_on(shared)
                right.depends_on(shared)
                shared.add_file(source)
                shared.add_file(tmp_path / "second.sv")

    class UtilityFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            from simplhdl.api.v1.inspection import Inspector

            filesets = project.filesets()
            refs = project.files()
            seen.append(
                (
                    {fs.name: {dep.name for dep in fs.dependencies} for fs in filesets},
                    [f.path for f in refs],
                    [f.path for f in refs[1].dependencies],
                )
            )
            inspector = Inspector(project)
            inspector.print_filesets()
            inspector.graph_files(info.build_dir)
            inspector.graph_filesets(info.build_dir)

    classes = {"parser": TestParser, "utility": UtilityFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "utility"])

    assert main() is None
    assert seen == [
        (
            {"root": {"left", "right"}, "left": {"shared"}, "right": {"shared"}, "shared": set()},
            [source, tmp_path / "second.sv"],
            [source],
        )
    ]
    output = capsys.readouterr().out
    assert output.count(str(source)) == 1
    assert all(name in output for name in ("root", "left", "right", "shared"))
    assert (tmp_path / "build" / "utility" / "files.png").is_file()
    assert (tmp_path / "build" / "utility" / "filesets.png").is_file()


def test_v1_flow_info_option_uses_general_project_inspector(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "240")
    spec = tmp_path / "project.spec"
    source = tmp_path / "source.sv"
    declared = tmp_path / "declared.sv"
    unrelated = tmp_path / "timing.xdc"
    spec.write_text("")
    source.write_text("module top; endmodule\n")
    unrelated.write_text("")
    declared.symlink_to(source)
    output = tmp_path / "build"
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.name = "demo"
                project.part = "part-123"
                project.top_levels = ["top"]
                project.defines["FEATURE"] = "on"
                fileset = project.add_fileset("inputs", library="work")
                fileset.add_file(declared)
                fileset.add_file(unrelated, usage="implementation")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert context.cli.args.info and context.cli.explicit("info") is True
            assert flow.categories == {"simulation"}
            original = project.files()[0]
            generated = generator_dir / "generated.sv"
            generated.write_text("module top; endmodule\n")
            with project.edit():
                project.add_generated_file(
                    generated,
                    fileset=original.fileset,
                    file_type="systemverilogfile",
                    inputs=[original],
                    insert_after=original,
                )

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--info", action="store_true")

        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"example"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            from simplhdl.api.v1.inspection import Inspector

            assert context.cli.args.info and context.cli.explicit("info") is True
            Inspector(project, files=project.files(usage="simulation")).print_info(info.build_dir)
            seen.append(True)

    classes = {"parser": TestParser, "generator": TestGenerator, "simulate": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "simulate", "--info"])

    assert main() is None
    printed = capsys.readouterr().out
    assert all(text in printed for text in ("demo", "part-123", "top", "FEATURE", "work", "inputs"))
    source_view, active_view = printed.split("ACTIVE FILES:")
    assert "SOURCE FILES:" in source_view and str(declared) in source_view and str(unrelated) in source_view
    assert str(output / "simulate/generator/generated.sv") in active_view
    assert str(unrelated) not in active_view
    assert (output / "simulate/files.png").is_file()
    assert (output / "simulate/filesets.png").is_file()
    assert seen == [True]


@pytest.mark.parametrize("tool, included", [("quartus", True), ("vivado", False)])
def test_v1_quartus_static_inspection_hint_handles_specialized_ip(tmp_path, monkeypatch, capsys, tool, included):
    from simplhdl.api.v1 import FileType
    from simplhdl_quartus.spd import QuartusGenerator

    spec = tmp_path / "project.spec"
    source = tmp_path / "custom.source"
    other = tmp_path / "timing.xdc"
    spec.write_text("")
    source.write_text("")
    other.write_text("")

    class TestParser(Parser):
        @classmethod
        def register_file_types(cls, registry):
            registry.register(FileType("custom.ip", parents=["quartusipfile"]))

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source, file_type="custom.ip", usage="implementation")
                fileset.add_file(other)

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, tools={tool}, build_dir=build_dir)

        @staticmethod
        def inspection_files(context, config, project, info):
            return ()

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    def no_construction(self):
        raise AssertionError("inspection without generation must not construct Generators")

    monkeypatch.setattr(QuartusGenerator, "__init__", no_construction, raising=False)
    classes = {"parser": TestParser, "quartus_generator": QuartusGenerator, "probe": ProbeFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "probe", "--files"],
    )

    assert main() is None
    output = capsys.readouterr().out.replace("\n", "")
    assert (str(source) in output) is included
    assert str(other) not in output


@pytest.mark.parametrize("view,graph_name", [("--files", "files.png"), ("--filesets", "filesets.png")])
@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_info_graph_refuses_to_overwrite_declared_source(tmp_path, monkeypatch, capsys, view, graph_name, alias):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    output = tmp_path / "build"
    graph = output / "info" / graph_name
    graph.parent.mkdir(parents=True)
    source = graph if alias == "direct" else tmp_path / "declared.png"
    source.write_text("protected source")
    if alias == "symlink":
        graph.symlink_to(source)
    elif alias == "hardlink":
        os.link(source, graph)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "info", view])

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert source.read_text() == "protected source"
    assert graph.read_text() == "protected source"
    if graph_name == "filesets.png":
        assert not (output / "info" / "files.png").exists()


@pytest.mark.parametrize("kind", ["source-with-output", "relocated-active"])
def test_info_graph_protects_source_and_active_views(tmp_path, monkeypatch, capsys, kind):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    output = tmp_path / "build"
    graph = output / "info/files.png"
    graph.parent.mkdir(parents=True)
    graph.write_text("protected graph path")
    source = graph if kind == "source-with-output" else tmp_path / "original.txt"
    if source != graph:
        source.write_text("original source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            original = project.files()[0]
            with project.edit():
                if kind == "source-with-output":
                    project.add_generated_file(
                        generator_dir / "generated.sv", fileset=original.fileset, file_type=None, inputs=[original]
                    )
                else:
                    project.relocate_file(original, path=graph)

    classes = {"parser": TestParser, "generator": TestGenerator}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "info", "--files", "--generate"]
    )

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert graph.read_text() == "protected graph path"
    if source != graph:
        assert source.read_text() == "original source"


@pytest.mark.parametrize("case", ["symlink-root", "search-directory", "unrelated-file"])
def test_info_graph_allows_safe_output_locations(tmp_path, monkeypatch, case):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    source = tmp_path / "source.sv"
    source.write_text("module top; endmodule\n")
    search = tmp_path / "search"
    search.mkdir()
    if case == "symlink-root":
        actual = tmp_path / "actual-build"
        actual.mkdir()
        output = tmp_path / "build-link"
        output.symlink_to(actual, target_is_directory=True)
    elif case == "search-directory":
        output = search / "build"
    else:
        output = tmp_path / "build"
        existing = output / "info/files.png"
        existing.parent.mkdir(parents=True)
        existing.write_text("unrelated previous output")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source)
                if case == "search-directory":
                    fileset.add_file(search, file_type="hdlsearchpath")

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "info", "--files"])

    assert main() is None
    assert (output / "info/files.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert source.read_text() == "module top; endmodule\n"


def test_v1_flow_info_graph_preflights_all_outputs(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    output = tmp_path / "build"
    source = output / "simulate/filesets.png"
    source.parent.mkdir(parents=True)
    source.write_text("protected source")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--info", action="store_true")

        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            from simplhdl.api.v1.inspection import Inspector

            assert context.cli.args.info
            Inspector(project).print_info(info.build_dir)

    classes = {"parser": TestParser, "simulate": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "simulate", "--info"])

    assert main() == 1
    assert "overwrite" in capsys.readouterr().err.lower()
    assert source.read_text() == "protected source"
    assert not (output / "simulate/files.png").exists()


@pytest.mark.parametrize("alias", ["symlink", "hardlink", "dangling-symlink", "reverse-dangling-symlink", "distinct"])
def test_v1_flow_single_filesets_graph_preserves_other_graph(tmp_path, monkeypatch, capsys, alias):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    output = tmp_path / "build"
    build = output / "simulate"
    build.mkdir(parents=True)
    files_graph, filesets_graph = build / "files.png", build / "filesets.png"
    if alias in ("symlink", "hardlink", "distinct"):
        files_graph.write_bytes(b"existing files graph\n")
    if alias == "hardlink":
        os.link(files_graph, filesets_graph)
    elif alias == "reverse-dangling-symlink":
        files_graph.symlink_to(filesets_graph.name)
    elif alias != "distinct":
        filesets_graph.symlink_to(files_graph.name)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            from simplhdl.api.v1.inspection import Inspector

            Inspector(project, protected_outputs=[info.build_dir / "simplhdl.log"]).graph_filesets(info.build_dir)

    classes = {"parser": TestParser, "simulate": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "simulate"])

    assert main() == (None if alias == "distinct" else 1)
    error = capsys.readouterr().err
    if alias == "distinct":
        assert files_graph.read_bytes() == b"existing files graph\n"
        assert filesets_graph.read_bytes().startswith(b"\x89PNG")
    else:
        assert "files.png" in error and "filesets.png" in error
        if alias in ("symlink", "hardlink"):
            assert files_graph.read_bytes() == filesets_graph.read_bytes() == b"existing files graph\n"
        else:
            assert not files_graph.exists() and not filesets_graph.exists()


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_v1_info_flow_log_refuses_to_overwrite_declared_source(tmp_path, monkeypatch, caplog, alias):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    output = tmp_path / "build"
    log_path = output / "info/simplhdl.log"
    log_path.parent.mkdir(parents=True)
    source = log_path if alias == "direct" else tmp_path / "declared.txt"
    source.write_text("protected source")
    if alias == "symlink":
        log_path.symlink_to(source)
    elif alias == "hardlink":
        os.link(source, log_path)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "info", "--libraries"])

    assert main() == 1
    assert "overwrite" in caplog.text.lower()
    assert source.read_text() == log_path.read_text() == "protected source"


def test_inspection_distinguishes_same_name_filesets_and_compilation_contexts(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "240")
    spec = tmp_path / "project.spec"
    spec.write_text("")
    real = tmp_path / "real.vhd"
    real.write_text("")
    aliases = [tmp_path / f"alias{index}.vhd" for index in range(3)]
    for alias in aliases:
        alias.symlink_to(real)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                one = project.add_fileset("same", library="lib_a")
                two = project.add_fileset("same", library="lib_b")
                three = project.add_fileset("same", library="lib_a")
                one.add_file(aliases[0])
                two.add_file(aliases[1])
                three.add_file(aliases[2])

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--filesets", "-g"]
    )

    assert main() is None
    output = capsys.readouterr().out
    source, active = output.split("ACTIVE FILES:")
    assert all(str(alias) in source for alias in aliases)
    assert str(aliases[1]) in active
    assert sum(str(alias) in active for alias in (aliases[0], aliases[2])) == 1
    assert "lib_a" in active and "lib_b" in active
    assert "same (shared)" not in active


def test_utility_flow_reads_project_hooks_and_libraries(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    resource = tmp_path / "compiled-lib"
    resource.mkdir()
    seen = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            project.add_hook("pre-build", "run-check")
            project.defaultDesign.add_library(Library("vendor", path=resource, external=True))
            return Fileset("inputs")

    class UtilityFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            from simplhdl.api.v1.inspection import Inspector

            assert project.default_library == "work"
            seen.append((dict(project.hooks), [(lib.name, lib.external, lib.path) for lib in project.libraries]))
            vendor = next(library for library in project.libraries if library.name == "vendor")
            assert vendor.external and Path(vendor.path).is_dir()
            with pytest.raises(TypeError):
                project.hooks["unexpected"] = ("command",)
            Inspector(project).print_info()

    classes = {"parser": LegacyParser, "utility": UtilityFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "utility"])

    assert main() is None
    assert seen == [({"pre-build": ("run-check",)}, [("work", False, Path("work")), ("vendor", True, resource)])]
    output = capsys.readouterr().out
    assert "pre-build" in output and "run-check" in output
    assert "vendor" in output and str(resource) in output


def test_target_listing_is_json_and_does_not_run_generators(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "project.spec"
    spec.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_target("inspect", flow="info", args=["--hooks"], cwd=tmp_path)

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("listing Targets must not run Generators")

    classes = {"parser": TestParser, "generator": TestGenerator}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "run", "--list", "json"]
    )

    assert main() is None
    assert json.loads(capsys.readouterr().out) == ["inspect"]


def test_inspection_shows_parser_output_without_generation(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    source = tmp_path / "declared.rdl"
    source.write_text("")
    replacement = tmp_path / "prepared.sv"

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                original = fileset.add_file(source)
                project.add_generated_file(replacement, fileset=fileset, file_type=None, inputs=[original])

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without --generate must not run Generators")

    classes = {"parser": TestParser, "generator": TestGenerator}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--files"]
    )

    assert main() is None
    declarations, active = capsys.readouterr().out.split("ACTIVE FILES:")
    assert str(source) in declarations and str(source) in active and str(replacement) in active


def test_utility_inspection_keeps_ordering_of_equivalent_declarations(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    real = tmp_path / "real.sv"
    real.write_text("")
    first, alias = tmp_path / "first.sv", tmp_path / "alias.sv"
    first.symlink_to(real)
    alias.symlink_to(real)
    later = tmp_path / "later.sv"
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("one").add_file(first)
                other = project.add_fileset("two")
                other.add_file(alias)
                other.add_file(later)

    class UtilityFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            from simplhdl.api.v1.inspection import Inspector

            inspector = Inspector(project)
            observed.extend((dependent.path, predecessor.path) for dependent, predecessor in inspector.ordering())
            inspector.graph_files(info.build_dir)

    classes = {"parser": TestParser, "utility": UtilityFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "utility"])

    assert main() is None
    assert observed == [(later, first)]


@pytest.mark.parametrize("option", ["--hooks", "--libraries", None])
def test_info_preserves_legacy_hooks_and_library_metadata(tmp_path, monkeypatch, capsys, option):
    spec = tmp_path / "project.spec"
    spec.write_text("")
    resource = tmp_path / "compiled-lib"

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            project.add_hook("pre-build", "run-check")
            project.defaultDesign.add_library(Library("vendor", path=resource, external=True))
            return Fileset("inputs")

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: LegacyParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    argv = ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info"]
    if option:
        argv.append(option)
    monkeypatch.setattr(sys, "argv", argv)

    assert main() is None
    output = capsys.readouterr().out
    if option != "--libraries":
        assert "pre-build" in output and "run-check" in output
    if option != "--hooks":
        assert "vendor" in output
    if option is None:
        assert str(resource) in output


def test_inspection_accepts_cyclic_type_properties(tmp_path, monkeypatch, capsys):
    from simplhdl.api.v1 import FileProperty, FileType

    spec = tmp_path / "project.spec"
    spec.write_text("")
    source = tmp_path / "source.custom"
    cycle = []
    cycle.append(cycle)

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("custom", properties={"metadata": FileProperty(cycle)}))
            with project.edit():
                project.add_fileset("inputs").add_file(source, file_type="custom")

    entries = [EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--files"]
    )

    assert main() is None
    assert str(source) in capsys.readouterr().out


@pytest.mark.parametrize("invocation", ["libraries", "legacy", "v1", "target"])
def test_inspection_without_generation_does_not_construct_generators(tmp_path, monkeypatch, capsys, invocation):
    spec = tmp_path / "project.spec"
    source = tmp_path / "source.txt"
    marker = tmp_path / "generator-constructed"
    spec.write_text("")
    source.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)
                project.add_target("inspect", flow="info", args=["--flow", "legacy", "--files"], cwd=tmp_path)

    class TestGenerator(Generator):
        def __init__(self):
            marker.write_text("constructed")

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without --generate must not run Generators")

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    commands = {
        "libraries": ["info", "--libraries"],
        "legacy": ["info", "--flow", "legacy", "--files"],
        "v1": ["info", "--flow", "test", "--files"],
        "target": ["run", "--target", "inspect"],
    }
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), *commands[invocation]]
    )

    assert main() is None
    assert not marker.exists()
    output = capsys.readouterr().out
    if invocation == "libraries":
        assert "LIBRARIES:" in output
    else:
        assert str(source) in output


@pytest.mark.parametrize("flow", ["legacy", "unknown"])
def test_inspection_closes_flow_log_handlers_after_legacy_flow_selection(tmp_path, monkeypatch, flow):
    spec = tmp_path / "project.spec"
    spec.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": TestParser, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", flow, "--libraries"],
    )
    before = tuple(logging.getLogger().handlers)

    assert main() == (None if flow == "legacy" else 1)
    assert tuple(logging.getLogger().handlers) == before
    log_path = tmp_path / "build" / "info" / "simplhdl.log"
    assert log_path.is_file()
    if flow == "legacy":
        assert log_path.read_text().count("has not declared file selection") == 1


@pytest.mark.parametrize("hinted", ["missing", "type", "instance"])
def test_static_generator_hints_preserve_legacy_inspection_without_construction(
    tmp_path, monkeypatch, capsys, caplog, hinted
):
    spec = tmp_path / "project.spec"
    source = tmp_path / "source.txt"
    marker = tmp_path / "constructed"
    spec.write_text("")
    source.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestGenerator(Generator):
        supported_file_types = (UnknownFile,) if hinted != "missing" else None

        def __init__(self):
            marker.write_text("constructed")

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without --generate must not run Generators")

    if hinted == "instance":

        def instance_hint(self, file, flow):
            raise AssertionError("inspection must not invoke an instance-only hint")

        TestGenerator.accepts_inspection_input = instance_hint
    elif hinted == "type":
        TestGenerator.inspection_applies = staticmethod(lambda flow: True)

    class LegacyFlow(FlowBase):
        supported_file_types = (SystemVerilogFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "legacy", "--files"],
    )

    assert main() is None
    assert not marker.exists()
    assert str(source) in capsys.readouterr().out
    assert ("conservative view" in caplog.text) == (hinted != "type")
    if hinted != "type":
        warning = (tmp_path / "build/info/simplhdl.log").read_text().lower()
        assert "may be incomplete" in warning
        assert "possible inputs" in warning
        assert "may not be selected by the flow" in warning


@pytest.mark.parametrize("legacy_generator", [False, True])
@pytest.mark.parametrize("flow_name", ["legacy", "v1"])
def test_generator_inspection_hint_does_not_skip_execution(tmp_path, monkeypatch, legacy_generator, flow_name):
    spec = tmp_path / "project.spec"
    source = tmp_path / "source.txt"
    marker = tmp_path / "generator-ran"
    spec.write_text("")
    source.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestGenerator(Generator):
        supported_file_types = (SystemVerilogFile,)

        @staticmethod
        def inspection_applies(flow):
            raise AssertionError("Generator execution must not consult inspection hints")

        def run(self, context, config, project, flow, generator_dir):
            marker.write_text("ran despite unmatched inspection hint")

    class LegacyFlow(FlowBase):
        supported_file_types = (SystemVerilogFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    class LegacyGenerator(GeneratorBase):
        supported_file_types = (UnknownFile,)

        @staticmethod
        def inspection_applies(flow):
            raise AssertionError("Generator execution must not consult inspection hints")

        def run(self, flow):
            marker.write_text("ran despite unmatched inspection hint")

    class V1Flow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {
        "parser": TestParser,
        "generator": LegacyGenerator if legacy_generator else TestGenerator,
        "legacy": LegacyFlow,
        "v1": V1Flow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "info",
            "--flow",
            flow_name,
            "--libraries",
            "--generate",
        ],
    )

    assert main() is None
    assert marker.read_text() == "ran despite unmatched inspection hint"


def test_generated_flow_inspection_keeps_all_sources_and_filters_active_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "240")
    spec = tmp_path / "project.spec"
    hdl = tmp_path / "included.sv"
    other = tmp_path / "other.txt"
    spec.write_text("")
    hdl.write_text("")
    other.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(hdl)
                fileset.add_file(other)

    class LegacyFlow(FlowBase):
        supported_file_types = (SystemVerilogFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": TestParser, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "info",
            "--flow",
            "legacy",
            "--files",
            "--generate",
        ],
    )

    assert main() is None
    source, active = capsys.readouterr().out.split("ACTIVE FILES:")
    assert "SOURCE FILES:" in source and str(hdl) in source and str(other) in source
    assert str(hdl) in active and str(other) not in active


@pytest.mark.parametrize("legacy_generator", [False, True])
def test_unevaluated_instance_hint_includes_possible_inputs(tmp_path, monkeypatch, capsys, caplog, legacy_generator):
    spec = tmp_path / "project.spec"
    source = tmp_path / "needed.txt"
    marker = tmp_path / "constructed"
    spec.write_text("")
    source.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestGenerator(Generator):
        supported_file_types = (SystemVerilogFile,)

        def __init__(self):
            marker.write_text("constructed")

        def accepts_inspection_input(self, file, flow):
            return isinstance(file, UnknownFile)

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without generation must not run Generators")

    class LegacyFlow(FlowBase):
        supported_file_types = (SystemVerilogFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    class LegacyGenerator(GeneratorBase):
        supported_file_types = (SystemVerilogFile,)

        def __init__(self, name, args, project, builddir):
            marker.write_text("constructed")

        def accepts_file(self, file, flow=None):
            return isinstance(file, UnknownFile)

        def run(self, flow):
            raise AssertionError("inspection without generation must not run Generators")

    classes = {
        "parser": TestParser,
        "generator": LegacyGenerator if legacy_generator else TestGenerator,
        "legacy": LegacyFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "legacy", "--files"],
    )

    assert main() is None
    assert str(source) in capsys.readouterr().out
    assert not marker.exists()
    assert "incomplete" in caplog.text.lower()


@pytest.mark.parametrize("applies", [False, True])
def test_static_inspection_hint_receives_public_flow_description(tmp_path, monkeypatch, capsys, applies):
    spec = tmp_path / "project.spec"
    source = tmp_path / "possible.txt"
    marker = tmp_path / "constructed"
    spec.write_text("")
    source.write_text("")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class TestGenerator(Generator):
        supported_file_types = (UnknownFile,)

        def __init__(self):
            marker.write_text("constructed")

        @staticmethod
        def inspection_applies(flow):
            assert isinstance(flow, FlowInfo)
            seen.append((flow.categories, flow.tools, flow.build_dir))
            return applies

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without generation must not run Generators")

    class LegacyFlow(FlowBase):
        supported_file_types = (SystemVerilogFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def __init__(self, name, args, project, builddir):
            super().__init__(name, args, project, builddir)
            self.category = FlowCategory.IMPLEMENTATION
            self.tools.add(FlowTools.VIVADO)

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "legacy", "--files"],
    )

    assert main() is None
    assert (str(source) in capsys.readouterr().out) is applies
    assert not marker.exists()
    assert seen == [(frozenset({"implementation"}), frozenset({"vivado"}), tmp_path / "build/info/legacy")]


def test_v1_type_hint_does_not_assume_flow_usage_restricts_generator(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "240")
    spec = tmp_path / "project.spec"
    source = tmp_path / "simulation-only.txt"
    spec.write_text("")
    source.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, usage="simulation")

    class TestGenerator(Generator):
        supported_file_types = (UnknownFile,)

        def __init__(self):
            raise AssertionError("inspection without generation must not construct Generators")

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without generation must not run Generators")

    class LegacyFlow(FlowBase):
        supported_file_types = (SystemVerilogFile,)

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def __init__(self, name, args, project, builddir):
            super().__init__(name, args, project, builddir)
            self.category = FlowCategory.IMPLEMENTATION

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "legacy", "--files"],
    )

    assert main() is None
    assert str(source) in capsys.readouterr().out


@pytest.mark.parametrize("named_target", [False, True])
def test_v1_flow_cli_inspection_passes_description_to_static_generator_hint(
    tmp_path, monkeypatch, capsys, named_target
):
    spec = tmp_path / "project.spec"
    source = tmp_path / "source.sv"
    marker = tmp_path / "generator-constructed"
    spec.write_text("")
    source.write_text("")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)
                if named_target:
                    project.add_target("inspect", flow="info", args=["--flow", "probe", "--files"], cwd=tmp_path)

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"example-tool"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    class HintedGenerator(Generator):
        supported_file_types = (SystemVerilogFile,)

        def __init__(self):
            marker.write_text("constructed")

        @staticmethod
        def inspection_applies(flow):
            seen.append((flow.categories, flow.tools, flow.build_dir, Path.cwd()))
            return False

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection must not run Generators")

    classes = {"parser": TestParser, "generator": HintedGenerator, "probe": ProbeFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    invocation = ["run", "--target", "inspect"] if named_target else ["info", "--flow", "probe", "--files"]
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), *invocation])

    assert main() is None
    assert str(source) in capsys.readouterr().out
    cwd = tmp_path if named_target else Path.cwd()
    assert seen == [(frozenset({"simulation"}), frozenset({"example-tool"}), tmp_path / "build/info/probe", cwd)]
    assert not marker.exists()


@pytest.mark.parametrize("named_target", [False, True])
def test_v1_flow_cli_inspection_uses_public_flow_selector(tmp_path, monkeypatch, capsys, named_target):
    monkeypatch.setenv("COLUMNS", "240")
    spec = tmp_path / "project.spec"
    source = tmp_path / "top.sv"
    other = tmp_path / "timing.xdc"
    spec.write_text("")
    source.write_text("")
    other.write_text("")
    seen = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source)
                fileset.add_file(other)
                if named_target:
                    project.add_target("inspect", flow="info", args=["--flow", "probe", "--files"], cwd=tmp_path)

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"example-tool"}, build_dir=build_dir)

        @staticmethod
        def inspection_files(context, config, project, info):
            seen.append((context.cli.args.flow, info.tools, Path.cwd()))
            return project.files(file_type="systemverilogfile")

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    classes = {"parser": TestParser, "probe": ProbeFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    invocation = ["run", "--target", "inspect"] if named_target else ["info", "--flow", "probe", "--files"]
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), *invocation])

    assert main() is None
    output = capsys.readouterr().out
    assert str(source) in output and str(other) not in output
    assert seen == [("probe", frozenset({"example-tool"}), tmp_path if named_target else Path.cwd())]


@pytest.mark.parametrize("flow_name", ["legacy", "v1"])
def test_inspection_without_generation_does_not_evaluate_generator_priority(tmp_path, monkeypatch, capsys, flow_name):
    spec = tmp_path / "project.spec"
    source = tmp_path / "source.sv"
    marker = tmp_path / "priority-evaluated"
    spec.write_text("")
    source.write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class UnsafePriority:
        def __get__(self, instance, owner):
            marker.write_text("evaluated")
            return 50

    class TestGenerator(Generator):
        priority = UnsafePriority()

        def __init__(self):
            raise AssertionError("inspection must not construct Generators")

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection must not run Generators")

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            raise AssertionError("inspection must not run the Flow")

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

    classes = {"parser": TestParser, "generator": TestGenerator, "legacy": LegacyFlow, "v1": ProbeFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", flow_name, "--files"],
    )

    assert main() is None
    assert str(source) in capsys.readouterr().out
    assert not marker.exists()
