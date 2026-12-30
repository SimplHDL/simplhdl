from __future__ import annotations

import sys
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Parser
from simplhdl.plugin.flow import FlowBase, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_fusesocparser.fusesocparser import FuseSocParser
from simplhdl_parser.simplhdlparser import SimplHdlParser


def run_plugins(tmp_path, monkeypatch, parsers, requested=None, on_flow=None, flow_class=None):
    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            if on_flow is None:
                raise AssertionError("unexpected flow")
            on_flow(project)

    classes = {**parsers, "test": flow_class or TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    args = ["simpl", "-o", str(tmp_path / "build")]
    if requested is not None:
        args += ["--projectspec", str(requested)]
    monkeypatch.setattr(sys, "argv", [*args, "test"])
    return main()


@pytest.mark.parametrize("reverse", [False, True])
def test_equal_priority_matching_parsers_are_ambiguous(tmp_path, monkeypatch, caplog, reverse):
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    probes = []

    class First(Parser):
        def recognize(self, context, config, requested):
            probes.append("first")
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            raise AssertionError("ambiguous selection must not parse")

    class Second(First):
        def recognize(self, context, config, requested):
            probes.append("second")
            return requested.resolve()

    parsers = {"second": Second, "first": First} if reverse else {"first": First, "second": Second}
    assert run_plugins(tmp_path, monkeypatch, parsers, spec) == 1
    assert probes == list(parsers)
    assert "ambig" in caplog.text.lower()
    assert "first" in caplog.text and "second" in caplog.text


def test_third_party_default_priority_is_assigned_by_core(tmp_path, monkeypatch, caplog):
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    probes = []

    class ParserWithPriority(Parser):
        priority = -100

        def recognize(self, context, config, requested):
            probes.append("first")
            return requested.resolve()

    class OtherParser(Parser):
        def recognize(self, context, config, requested):
            probes.append("second")
            return requested.resolve()

    assert run_plugins(tmp_path, monkeypatch, {"first": ParserWithPriority, "second": OtherParser}, spec) == 1
    assert probes == ["first", "second"]
    assert "ambig" in caplog.text.lower()


def test_bundled_parser_reports_ambiguous_discovery(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "first.yml").write_text("#%SimplAPI=1.0\nproject: first\n")
    (tmp_path / "second.yml").write_text("#%SimplAPI=1.0\nproject: second\n")

    assert run_plugins(tmp_path, monkeypatch, {"simplhdl_parser": SimplHdlParser}) == 1
    assert "ambig" in capsys.readouterr().err.lower()


def test_unfinished_bundled_parser_is_unavailable_even_when_preferred(tmp_path, monkeypatch, caplog):
    spec = tmp_path / "example.core"
    spec.write_text("CAPI=2:\n")
    monkeypatch.setenv("SIMPLHDL_PARSER", "fusersoc_parser")

    assert run_plugins(tmp_path, monkeypatch, {"fusersoc_parser": FuseSocParser}, spec) == 1
    assert "fusersoc_parser" in caplog.text
    assert "unavailable" in caplog.text.lower()


@pytest.mark.parametrize("explicit", [True, False])
def test_preferred_mismatch_falls_back_and_passes_identified_path_once(tmp_path, monkeypatch, caplog, explicit):
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    source = tmp_path / "source.v"
    source.write_text("module source; endmodule")
    events = []
    monkeypatch.setenv("SIMPLHDL_PARSER", "missing,preferred")

    class Preferred(Parser):
        def recognize(self, context, config, requested):
            events.append(("preferred", requested))
            return None

    class Matching(Parser):
        def recognize(self, context, config, requested):
            events.append(("recognize", requested))
            return requested.resolve() if requested else spec

        def parse(self, context, config, project, spec_path):
            events.append(("parse", spec_path))
            with project.edit():
                project.add_fileset("input").add_file(source)

    def observe(project):
        events.append(("flow", [file.path for file in project.files()]))

    requested = spec if explicit else None
    assert (
        run_plugins(tmp_path, monkeypatch, {"fallback": Matching, "preferred": Preferred}, requested, observe) is None
    )
    assert events == [("preferred", requested), ("recognize", requested), ("parse", spec), ("flow", [source])]
    assert "missing" in caplog.text and "unavailable" in caplog.text.lower()


@pytest.mark.parametrize("preferred", [False, True])
def test_registered_name_preference_overrides_bundled_fallback(tmp_path, monkeypatch, preferred):
    spec = tmp_path / "example.yml"
    source = tmp_path / "source.v"
    source.write_text("module source; endmodule")
    spec.write_text("#%SimplAPI=1.0\nfiles:\n  - source.v\n")
    config = tmp_path / "config.toml"
    if preferred:
        config.write_text('[parser]\npriority = ["simplhdl_parser"]\n')
        monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    observed = []

    class ThirdParty(Parser):
        priority = -999

        def recognize(self, context, config, requested):
            observed.append("third-party recognize")
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            observed.append("third-party parse")

    def observe(project):
        observed.append([file.path for file in project.files()])

    assert (
        run_plugins(tmp_path, monkeypatch, {"simplhdl_parser": SimplHdlParser, "third": ThirdParty}, spec, observe)
        is None
    )
    assert observed == ([[source]] if preferred else ["third-party recognize", "third-party parse", []])


def test_unexpected_recognition_failure_does_not_fall_back(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    monkeypatch.setenv("SIMPLHDL_PARSER", "broken")
    events = []

    class Broken(Parser):
        def recognize(self, context, config, requested):
            raise RuntimeError("recognition exploded")

    class Fallback(Parser):
        def recognize(self, context, config, requested):
            events.append("fallback")
            return requested.resolve()

    assert run_plugins(tmp_path, monkeypatch, {"fallback": Fallback, "broken": Broken}, spec) == 1
    assert "recognition exploded" in capsys.readouterr().err
    assert events == []


def test_bundled_fallback_after_all_third_party_mismatches(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "source.v"
    source.write_text("module source; endmodule")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles:\n  - source.v\n")
    (tmp_path / "unrelated.yml").write_text("not a specification")
    events = []

    class Mismatch(Parser):
        def recognize(self, context, config, requested):
            events.append(requested)
            return None

    def observe(project):
        events.append([file.path for file in project.files()])

    assert (
        run_plugins(tmp_path, monkeypatch, {"bundled": SimplHdlParser, "external": Mismatch}, on_flow=observe) is None
    )
    assert events == [None, [source]]


def test_explicit_bundled_spec_disambiguates_discovery(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "source.v"
    source.write_text("module source; endmodule")
    (tmp_path / "first.yml").write_text("#%SimplAPI=1.0\nproject: first\n")
    spec = tmp_path / "second.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles:\n  - source.v\n")
    observed = []

    assert (
        run_plugins(
            tmp_path, monkeypatch, {"bundled": SimplHdlParser}, spec, lambda project: observed.extend(project.files())
        )
        is None
    )
    assert [file.path for file in observed] == [source]


@pytest.mark.parametrize("explicit", [True, False])
def test_bundled_symlink_spec_keeps_selected_directory_context(tmp_path, monkeypatch, explicit):
    selected_dir = tmp_path / "selected"
    actual_dir = tmp_path / "actual"
    selected_dir.mkdir()
    actual_dir.mkdir()
    (selected_dir / "hdl").mkdir()
    (actual_dir / "project.yml").write_text(
        "#%SimplAPI=1.0\ndependencies:\n  - hdl/child.yml\nfiles:\n  - top.v\ntargets:\n  inspect: test\n"
    )
    (selected_dir / "project.yml").symlink_to(actual_dir / "project.yml")
    (selected_dir / "hdl/child.yml").write_text("#%SimplAPI=1.0\nfiles:\n  - child.v\n")
    (selected_dir / "hdl/child.v").write_text("module child; endmodule")
    (selected_dir / "top.v").write_text("module top; endmodule")
    monkeypatch.chdir(selected_dir)
    observed = []

    class Inspect(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("test")

        def run(self):
            observed.append(([file.path for file in self.get_files()], self.project.get_target("inspect").cwd))

    requested = Path("project.yml") if explicit else None
    assert run_plugins(tmp_path, monkeypatch, {"bundled": SimplHdlParser}, requested, flow_class=Inspect) is None
    assert observed == [([selected_dir / "hdl/child.v", selected_dir / "top.v"], selected_dir)]


@pytest.mark.parametrize("explicit", [True, False])
def test_v1_recognized_symlink_path_is_passed_unchanged(tmp_path, monkeypatch, explicit):
    actual = tmp_path / "actual.spec"
    actual.write_text("example")
    selected = tmp_path / "selected.spec"
    selected.symlink_to(actual)
    events = []

    class SymlinkParser(Parser):
        def recognize(self, context, config, requested):
            events.append(("recognize", requested))
            return selected

        def parse(self, context, config, project, spec_path):
            events.append(("parse", spec_path))

    requested = selected if explicit else None
    assert (
        run_plugins(
            tmp_path, monkeypatch, {"parser": SymlinkParser}, requested, lambda project: events.append(("flow",))
        )
        is None
    )
    assert events == [("recognize", requested), ("parse", selected), ("flow",)]


def test_invalid_recognition_path_fails_without_parsing(tmp_path, monkeypatch, caplog):
    class Invalid(Parser):
        def recognize(self, context, config, requested):
            return Path("relative.spec")

    assert run_plugins(tmp_path, monkeypatch, {"invalid": Invalid}) == 1
    assert "absolute" in caplog.text.lower()


def test_one_match_within_group_probes_peers_but_not_lower_priorities(tmp_path, monkeypatch):
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    config = tmp_path / "config.toml"
    config.write_text("[parser.priority]\nfirst = 100\nsecond = 100\n")
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))
    events = []

    class First(Parser):
        def recognize(self, context, config, requested):
            events.append("first")
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            events.append("parse")

    class Second(Parser):
        def recognize(self, context, config, requested):
            events.append("second")
            return None

    class Lower(Parser):
        def recognize(self, context, config, requested):
            events.append("lower")
            return requested.resolve()

    assert (
        run_plugins(
            tmp_path, monkeypatch, {"first": First, "second": Second, "lower": Lower}, spec, lambda project: None
        )
        is None
    )
    assert events == ["first", "second", "parse"]
