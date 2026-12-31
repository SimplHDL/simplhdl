from __future__ import annotations

import sys

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowBase
from simplhdl.plugin.generator import GeneratorBase

from tests.test_api_v1_diagnostics import install_plugins


class EmptyParser(Parser):
    def recognize(self, context, config, requested):
        return requested.resolve()

    def parse(self, context, config, project, spec_path):
        pass


class TestFlow(Flow):
    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"simulation"}, build_dir=build_dir)

    def run(self, context, config, project, info):
        pass


class LegacyFlow(FlowBase):
    @classmethod
    def parse_args(cls, subparsers):
        subparsers.add_parser("legacy")

    def run(self):
        pass


@pytest.mark.parametrize("collision", ["source", "peer"])
def test_generator_directory_alias_is_rejected_before_any_hook(tmp_path, monkeypatch, collision):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source = source_dir / "input.sv"
    source.write_text("original")
    flow_dir = tmp_path / "build/test"
    flow_dir.mkdir(parents=True)
    target = source_dir if collision == "source" else tmp_path / "shared"
    target.mkdir(exist_ok=True)
    (flow_dir / "alpha").symlink_to(target, target_is_directory=True)
    if collision == "peer":
        (flow_dir / "beta").symlink_to(target, target_is_directory=True)
    calls = []

    class InputParser(EmptyParser):
        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class Writer(Generator):
        def __init__(self):
            calls.append("constructed")

        def run(self, context, config, project, flow, generator_dir):
            calls.append(generator_dir.name)
            (generator_dir / "input.sv").write_text("overwritten")

    install_plugins(monkeypatch, tmp_path, {"parser": InputParser, "alpha": Writer, "beta": Writer, "test": TestFlow})
    assert main() == 1
    assert calls == []
    assert source.read_text() == "original"


def test_new_directory_alias_is_rechecked_before_lower_priority(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source = source_dir / "input.sv"
    source.write_text("original")
    events = []

    class InputParser(EmptyParser):
        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source)

    class High(Generator):
        priority = 100

        def run(self, context, config, project, flow, generator_dir):
            (flow.build_dir / "low").symlink_to(source_dir, target_is_directory=True)
            events.append("high")

    class Low(Generator):
        priority = 1

        def run(self, context, config, project, flow, generator_dir):
            events.append("low")
            (generator_dir / "input.sv").write_text("overwritten")

    install_plugins(monkeypatch, tmp_path, {"parser": InputParser, "high": High, "low": Low, "test": TestFlow})
    assert main() == 1
    assert events == ["high"]
    assert source.read_text() == "original"


def test_nested_generator_directory_alias_is_rejected(tmp_path, monkeypatch):
    flow_dir = tmp_path / "build/test"
    (flow_dir / "alpha/nested").mkdir(parents=True)
    (flow_dir / "beta").symlink_to(flow_dir / "alpha/nested", target_is_directory=True)
    calls = []

    class Writer(Generator):
        def run(self, context, config, project, flow, generator_dir):
            calls.append(generator_dir.name)

    install_plugins(monkeypatch, tmp_path, {"parser": EmptyParser, "alpha": Writer, "beta": Writer, "test": TestFlow})
    assert main() == 1
    assert calls == []


def test_non_directory_generator_path_fails_preflight_before_any_hook(tmp_path, monkeypatch):
    flow_dir = tmp_path / "build/test"
    flow_dir.mkdir(parents=True)
    (flow_dir / "beta").write_text("unrelated")
    calls = []

    class Writer(Generator):
        def run(self, context, config, project, flow, generator_dir):
            calls.append(generator_dir.name)

    install_plugins(monkeypatch, tmp_path, {"parser": EmptyParser, "alpha": Writer, "beta": Writer, "test": TestFlow})
    assert main() == 1
    assert calls == []
    assert (flow_dir / "beta").read_text() == "unrelated"


def test_source_symlink_into_generator_directory_is_rejected(tmp_path, monkeypatch):
    generator_dir = tmp_path / "build/test/alpha"
    generator_dir.mkdir(parents=True)
    actual = generator_dir / "input.sv"
    actual.write_text("original")
    declared = tmp_path / "declared.sv"
    declared.symlink_to(actual)
    calls = []

    class InputParser(EmptyParser):
        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(declared)

    class Writer(Generator):
        def run(self, context, config, project, flow, generator_dir):
            calls.append("run")
            (generator_dir / "input.sv").write_text("overwritten")

    install_plugins(monkeypatch, tmp_path, {"parser": InputParser, "alpha": Writer, "test": TestFlow})
    assert main() == 1
    assert calls == []
    assert actual.read_text() == "original"


def test_symlinked_output_root_inside_search_directory_is_allowed(tmp_path, monkeypatch):
    actual = tmp_path / "actual"
    actual.mkdir()
    output = tmp_path / "output"
    output.symlink_to(actual, target_is_directory=True)
    calls = []

    class InputParser(EmptyParser):
        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("search").add_file(tmp_path)

    class Writer(Generator):
        def run(self, context, config, project, flow, generator_dir):
            calls.append(generator_dir)
            (generator_dir / "generated.sv").write_text("generated")

    install_plugins(monkeypatch, tmp_path, {"parser": InputParser, "alpha": Writer, "test": TestFlow})
    monkeypatch.setattr(sys, "argv", [str(output) if arg == str(tmp_path / "build") else arg for arg in sys.argv])
    assert main() is None
    assert calls == [output / "test/alpha"]
    assert (actual / "test/alpha/generated.sv").read_text() == "generated"


def test_inspection_without_generation_does_not_construct_generators(tmp_path, monkeypatch):
    class Unconstructed(Generator):
        def __init__(self):
            pytest.fail("inspection must not construct Generators")

    install_plugins(monkeypatch, tmp_path, {"parser": EmptyParser, "legacy": LegacyFlow, "generator": Unconstructed})
    monkeypatch.setattr(sys, "argv", sys.argv[:-1] + ["info", "--flow", "legacy", "--files"])
    assert main() is None


@pytest.mark.parametrize("fail_high", [False, True])
def test_legacy_inspection_constructs_only_after_higher_priority_finishes(tmp_path, monkeypatch, fail_high):
    events = []

    class High(Generator):
        priority = 100

        @staticmethod
        def inspection_applies(flow):
            return False

        def run(self, context, config, project, flow, generator_dir):
            events.append(("high", project.part))
            if fail_high:
                raise ValueError("stop")

    class Low(GeneratorBase):
        priority = 1

        def __init__(self, name, args, project, builddir):
            super().__init__(name, args, project, builddir)
            events.append("constructed low")
            project.part = "low constructor"

        def run(self, flow):
            events.append("low")

    install_plugins(monkeypatch, tmp_path, {"parser": EmptyParser, "legacy": LegacyFlow, "high": High, "low": Low})
    monkeypatch.setattr(sys, "argv", sys.argv[:-1] + ["info", "--flow", "legacy", "--files", "-g"])
    result = main()
    assert result == (1 if fail_high else None)
    assert events == ([("high", None)] if fail_high else [("high", None), "constructed low", "low"])


def test_filtered_legacy_generator_validates_before_later_generator(tmp_path, monkeypatch):
    original, other = tmp_path / "original.sv", tmp_path / "other.sv"
    original.write_text("a")
    other.write_text("b")
    first, second = tmp_path / "first.sv", tmp_path / "second.sv"
    first.symlink_to(original)
    second.symlink_to(other)
    events = []

    class InputParser(EmptyParser):
        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(first)
                fileset.add_file(second)

    class Filtered(GeneratorBase):
        priority = 100
        supported_file_types = ()

        def get_files(self, flow):
            second.unlink()
            second.symlink_to(original)
            return []

        def run(self, flow):
            events.append("filtered hook")

    class Later(Generator):
        def run(self, context, config, project, flow, generator_dir):
            events.append("later")

    install_plugins(monkeypatch, tmp_path, {"parser": InputParser, "legacy": LegacyFlow, "a": Filtered, "b": Later})
    monkeypatch.setattr(
        sys,
        "argv",
        sys.argv[:1]
        + ["--validate-after-each-generator", "--diagnostic-severity", "simplhdl.duplicate_reference=error"]
        + sys.argv[1:-1]
        + ["legacy"],
    )
    assert main() == 1
    assert events == []
