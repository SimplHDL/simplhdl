from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowBase, FlowFactory
from simplhdl.plugin.generator import GeneratorBase, GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl.project.project import ProjectError


def run_plugins(tmp_path, monkeypatch, parser, generator, flow):
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    classes = {"parser": parser, "generator": generator, "test": flow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])
    assert main() is None


def test_parser_part_and_top_levels_are_shared_with_generator_and_flow(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.part = "part-a"
                project.top_levels = ["top", "testbench"]
                assert project.part == "part-a"
                assert list(project.top_levels) == ["top", "testbench"]

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            observed.append((project.part, list(project.top_levels)))
            with project.edit():
                project.part = "part-b"
                project.top_levels = ["new-top"]

    class TestFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("test")

        def run(self):
            observed.append((self.project.part, list(self.project.defaultDesign.toplevels)))

    run_plugins(tmp_path, monkeypatch, TestParser, TestGenerator, TestFlow)
    assert observed == [("part-a", ["top", "testbench"]), ("part-b", ["new-top"])]


def test_part_and_top_levels_reject_writes_outside_edits_and_detach_collections(tmp_path, monkeypatch):
    observed = []

    class TopName(str):
        pass

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            tops = [TopName("original")]
            with project.edit():
                project.part = "part-a"
                project.top_levels = tops
            tops.append("input-alias")
            project.top_levels.append("read-alias")
            with pytest.raises(ProjectError, match="edit"):
                project.part = "outside"
            with pytest.raises(ProjectError, match="edit"):
                project.top_levels = ["outside"]

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert type(project.top_levels[0]) is str
            observed.append((project.part, list(project.top_levels)))
            with project.edit():
                tops = project.top_levels
                tops.append("reassigned")
                project.top_levels = tops
                tops.append("late-alias")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append((project.part, list(project.top_levels)))

    run_plugins(tmp_path, monkeypatch, TestParser, TestGenerator, TestFlow)
    assert observed == [("part-a", ["original"]), ("part-a", ["original", "reassigned"])]


def test_legacy_parser_values_are_visible_and_detached_in_v1(tmp_path, monkeypatch):
    observed = []

    class PartName(str):
        def __str__(self):
            return "different text"

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.name = "legacy-name"
            project.part = PartName("legacy-part")
            project.defaultDesign.toplevels = [["legacy-top"]]
            return Fileset("legacy")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            project.top_levels[0].append("read-alias")
            assert type(project.part) is str
            observed.append((project.name, project.part, project.top_levels))
            tops = [["new-top"]]
            with project.edit():
                project.part = None
                project.top_levels = tops
            tops[0].append("input-alias")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append((project.name, project.part, project.top_levels))

    run_plugins(tmp_path, monkeypatch, LegacyParser, TestGenerator, TestFlow)
    assert observed == [("legacy-name", "legacy-part", [["legacy-top"]]), ("legacy-name", None, [["new-top"]])]


def test_v1_parser_and_flow_share_existing_model_with_legacy_generator(tmp_path, monkeypatch):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            assert project.part is None
            assert list(project.top_levels) == []
            with project.edit():
                project.part = "v1-part"
                project.top_levels = ("v1-top",)

    class LegacyGenerator(GeneratorBase):
        def run(self, flow):
            observed.append((self.project.part, list(self.project.defaultDesign.toplevels)))
            self.project.part = "legacy-part"
            self.project.defaultDesign.toplevels = "legacy-top"

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append((project.part, list(project.top_levels)))

    run_plugins(tmp_path, monkeypatch, TestParser, LegacyGenerator, TestFlow)
    assert observed == [("v1-part", ["v1-top"]), ("legacy-part", ["legacy-top"])]


def test_legacy_collection_cannot_bypass_v1_edit_guard(tmp_path, monkeypatch):
    observed = []

    class LegacyTops(list):
        def __deepcopy__(self, memo):
            return self

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.toplevels = LegacyTops(["top"])
            return Fileset("legacy")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            project.top_levels.append("outside-edit")

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(project.top_levels)

    run_plugins(tmp_path, monkeypatch, LegacyParser, TestGenerator, TestFlow)
    assert observed == ["top"]


def test_legacy_nested_collection_with_unsafe_copy_is_not_exposed(tmp_path, monkeypatch):
    observed = []

    class UnsafeList(list):
        def __deepcopy__(self, memo):
            return self

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.toplevels = [UnsafeList(["top"])]
            return Fileset("legacy")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with pytest.raises(ProjectError, match="safely detach"):
                project.top_levels
            with project.edit():
                with pytest.raises(ProjectError, match="safely detach"):
                    project.top_levels = [UnsafeList(["new-top"])]
                project.top_levels = ["safe-top"]

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(project.top_levels)

    run_plugins(tmp_path, monkeypatch, LegacyParser, TestGenerator, TestFlow)
    assert observed == ["safe-top"]


def test_part_requires_text_or_none_without_mutable_aliases(tmp_path, monkeypatch):
    observed = []

    class PartName(str):
        def __str__(self):
            return "different text"

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            retained = ["not-a-part"]
            text = PartName("device")
            with project.edit():
                project.part = text
                with pytest.raises(ProjectError, match="part.*text"):
                    project.part = retained
            retained.append("outside")
            text.changed = True
            with pytest.raises(ProjectError, match="edit"):
                project.part = "outside"

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            observed.append(project.part)
            assert type(project.part) is str
            with project.edit():
                project.part = None

    class TestFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("test")

        def run(self):
            observed.append(self.project.part)

    run_plugins(tmp_path, monkeypatch, TestParser, TestGenerator, TestFlow)
    assert observed == ["device", None]


def test_v1_does_not_expose_legacy_mutable_part_alias(tmp_path, monkeypatch):
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.part = ["legacy-part"]
            return Fileset("legacy")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with pytest.raises(ProjectError, match="part.*text"):
                project.part
            with project.edit():
                project.part = "replacement"

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append(project.part)

    run_plugins(tmp_path, monkeypatch, LegacyParser, TestGenerator, TestFlow)
    assert observed == ["replacement"]


@pytest.mark.parametrize("binary", [b"top", bytearray(b"top"), memoryview(b"top")])
def test_binary_top_levels_are_rejected_without_changing_shared_model(tmp_path, monkeypatch, binary):
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.top_levels = "top"
                with pytest.raises(ProjectError, match="top.levels.*bytes"):
                    project.top_levels = binary
                assert project.top_levels == ["top"]

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            observed.append(project.top_levels)
            with project.edit():
                project.top_levels = ()

    class TestFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("test")

        def run(self):
            observed.append(list(self.project.defaultDesign.toplevels))

    run_plugins(tmp_path, monkeypatch, TestParser, TestGenerator, TestFlow)
    assert observed == [["top"], []]


@pytest.mark.parametrize("binary", [b"top", bytearray(b"top")])
def test_legacy_binary_top_levels_are_not_silently_exposed_as_integers(tmp_path, monkeypatch, binary):
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.toplevels = binary
            return Fileset("legacy")

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with pytest.raises(ProjectError, match="top.levels.*bytes"):
                project.top_levels
            with project.edit():
                project.top_levels = ["replacement"]

    class TestFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("test")

        def run(self):
            observed.extend(self.project.defaultDesign.toplevels)

    run_plugins(tmp_path, monkeypatch, LegacyParser, TestGenerator, TestFlow)
    assert observed == ["replacement"]
