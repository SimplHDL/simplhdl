from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileProperty, FileType, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject


def run_plugins(tmp_path, monkeypatch, classes):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])
    return main()


@pytest.mark.parametrize("reverse", [False, True])
def test_longest_default_suffix_is_used_in_public_lifecycle(tmp_path, monkeypatch, reverse):
    observed = []

    class MappingParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            definitions = [("plugin.generic", ".format"), ("plugin.special", ".special.format")]
            for name, extension in reversed(definitions) if reverse else definitions:
                context.file_types.register(FileType(name), extensions=[extension])
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "A.SPECIAL.FORMAT")
                fileset.add_file(tmp_path / "b.format")
                fileset.add_file(tmp_path / "c.bd.tcl")
                fileset.add_file(tmp_path / "d.tcl")

    class MappingFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.file_type, ref.declared_file_type) for ref in project.files())

    assert run_plugins(tmp_path, monkeypatch, {"parser": MappingParser, "test": MappingFlow}) is None
    assert observed == [
        ("plugin.special", None),
        ("plugin.generic", None),
        ("vivadobdtclfile", None),
        ("tclfile", None),
    ]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("resolved", [False, True])
def test_user_mapping_resolves_conflicting_defaults_before_use(tmp_path, monkeypatch, capsys, reverse, resolved):
    observed = []
    if resolved:
        config = tmp_path / "config.toml"
        config.write_text('[file_types.extensions]\n".custom" = "plugin.second"\n')
        monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))

    class MappingParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            names = ["plugin.first", "plugin.second"]
            for name in reversed(names) if reverse else names:
                context.file_types.register(FileType(name), extensions=[".custom"])
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "input.custom")

    class MappingFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.file_type for ref in project.files())

    result = run_plugins(tmp_path, monkeypatch, {"parser": MappingParser, "test": MappingFlow})
    if resolved:
        assert result is None
        assert observed == ["plugin.second"]
    else:
        assert result == 1
        assert not observed
        error = capsys.readouterr().err
        assert "conflict" in error.lower()
        assert ".custom" in error and "plugin.first" in error and "plugin.second" in error


def test_explicit_input_types_override_detection_and_unavailable_names_are_retained(tmp_path, monkeypatch, capsys):
    observed = []

    class MappingParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.detected"), extensions=[".custom"])
            context.file_types.register(FileType("plugin.explicit"))
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "detected.custom")
                fileset.add_file(tmp_path / "explicit.custom", file_type="plugin.explicit")
                fileset.add_file(tmp_path / "missing.custom", file_type="missing-type")

    class MappingFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.file_type, ref.declared_file_type) for ref in project.files())

    assert run_plugins(tmp_path, monkeypatch, {"parser": MappingParser, "test": MappingFlow}) is None
    assert observed == [("plugin.detected", None), ("plugin.explicit", "plugin.explicit"), (None, "missing-type")]
    warning = capsys.readouterr().err
    assert "warning" in warning and "missing-type" in warning


def test_plugins_choose_output_detection_or_explicit_output_types(tmp_path, monkeypatch):
    observed = []
    config = tmp_path / "config.toml"
    config.write_text('[file_types.extensions]\n".custom" = "plugin.output"\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))

    class MappingParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.default"), extensions=[".custom"])
            context.file_types.register(
                FileType("plugin.output", default_usage=["simulation"], properties={"flavor": FileProperty("chosen")})
            )
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "template.custom.j2")
                project.add_generated_file(tmp_path / "parser.custom", fileset=fileset, file_type=None)

    class TemplateGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            fileset = project.files()[0].fileset
            detected = generator_dir / "detected.custom"
            detected.write_text("rendered")
            with project.edit():
                project.add_generated_file(detected, fileset=fileset, file_type=context.file_types.detect(detected))
                project.add_generated_file(
                    generator_dir / "explicit.custom", fileset=fileset, file_type="plugin.default"
                )
                project.add_generated_file(generator_dir / "unknown.custom", fileset=fileset, file_type=None)

    class MappingFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            for ref in project.files(generated=True):
                observed.append((ref.path.name, ref.file_type, set(ref.usage), dict(ref.properties)))
                if ref.path.name == "detected.custom":
                    assert ref.path.read_text() == "rendered"

    assert (
        run_plugins(
            tmp_path, monkeypatch, {"parser": MappingParser, "generator": TemplateGenerator, "test": MappingFlow}
        )
        is None
    )
    assert observed == [
        ("parser.custom", None, {"simulation", "implementation"}, {}),
        ("detected.custom", "plugin.output", {"simulation"}, {"flavor": "chosen"}),
        ("explicit.custom", "plugin.default", {"simulation", "implementation"}, {}),
        ("unknown.custom", None, {"simulation", "implementation"}, {}),
    ]


def test_unregistered_output_type_is_a_plugin_error_even_if_caught(tmp_path, monkeypatch, capsys):
    observed = []

    class MappingParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "input.sv")

    class BadGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            from simplhdl.project.project import ProjectError

            with project.edit():
                try:
                    project.add_generated_file(
                        generator_dir / "output.sv", fileset=project.files()[0].fileset, file_type="typo"
                    )
                except ProjectError:
                    pass

    class MappingFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append(True)

    assert (
        run_plugins(tmp_path, monkeypatch, {"parser": MappingParser, "generator": BadGenerator, "test": MappingFlow})
        == 1
    )
    assert not observed
    error = capsys.readouterr().err
    assert "simplhdl.plugin_error" in error and "typo" in error


def test_unused_conflicting_defaults_fail_after_flow_registration(tmp_path, monkeypatch, capsys):
    class MappingParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            pass

    class MappingFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            context.file_types.register(FileType("plugin.a"), extensions=[".unused"])
            context.file_types.register(FileType("plugin.b"), extensions=[".unused"])

    assert run_plugins(tmp_path, monkeypatch, {"parser": MappingParser, "test": MappingFlow}) == 1
    error = capsys.readouterr().err
    assert "simplhdl.file_type_mapping_conflict" in error and ".unused" in error


def test_any_plugin_can_add_an_unknown_non_generated_reference(tmp_path, monkeypatch):
    observed = []

    class MappingParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "unknown.sv", detect_type=False)
                fileset.add_file(tmp_path / "detected.sv")

    class MappingFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.file_type, ref.generated) for ref in project.files())

    assert run_plugins(tmp_path, monkeypatch, {"parser": MappingParser, "test": MappingFlow}) is None
    assert observed == [(None, False), ("systemverilogfile", False)]


def test_plugins_register_default_claims_before_parser_uses_user_resolution(tmp_path, monkeypatch):
    observed = []
    config = tmp_path / "config.toml"
    config.write_text('[file_types.extensions]\n".custom" = "plugin.generator"\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))

    class MappingParser(Parser):
        @classmethod
        def register_file_types(cls, registry):
            registry.register(FileType("plugin.parser"), extensions=[".custom"])

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(tmp_path / "source.custom")

    class MappingGenerator(Generator):
        @classmethod
        def register_file_types(cls, registry):
            registry.register(FileType("plugin.generator"), extensions=[".custom"])

        def run(self, context, config, project, flow, generator_dir):
            pass

    class MappingFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.file_type for ref in project.files())

    assert (
        run_plugins(
            tmp_path, monkeypatch, {"generator": MappingGenerator, "parser": MappingParser, "test": MappingFlow}
        )
        is None
    )
    assert observed == ["plugin.generator"]


def test_unavailable_mapping_does_not_fall_back_to_shorter_or_default_suffix(tmp_path, monkeypatch, capsys):
    observed = []
    config = tmp_path / "config.toml"
    config.write_text('[file_types.extensions]\n".bd.tcl" = "missing-type"\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))

    class MappingParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "input.bd.tcl")
                fileset.add_file(tmp_path / "quartus.ini")

    class MappingFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.file_type for ref in project.files())

    assert run_plugins(tmp_path, monkeypatch, {"parser": MappingParser, "test": MappingFlow}) is None
    assert observed == [None, "quartusinifile"]
    assert "missing-type" in capsys.readouterr().err
