from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowBase, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl.project.project import ProjectError


def test_hooks_can_be_set_and_read_across_the_plugin_lifecycle(tmp_path, monkeypatch):
    spec = tmp_path / "hooks.spec"
    spec.write_text("hooks")
    observed = []

    class HooksParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            post = ["finish"]
            with project.edit():
                project.add_hook("pre", "prepare first")
                project.add_hook("pre", "prepare second")
                project.set_hook("post", post)
            post.append("not stored")

    class HooksGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            before = project.hooks
            with project.edit():
                project.set_hook("post", ["check", "finish"])
            observed.append((dict(before), dict(project.hooks)))
            with pytest.raises(ProjectError, match="edit"):
                project.add_hook("pre", "outside edit")

    class HooksFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append(dict(project.hooks))

    classes = {"parser": HooksParser, "generator": HooksGenerator, "hooks": HooksFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "hooks"])

    assert main() is None
    before = {"pre": ("prepare first", "prepare second"), "post": ("finish",)}
    after = {"pre": ("prepare first", "prepare second"), "post": ("check", "finish")}
    assert observed == [(before, after), after]


def test_settings_are_shared_across_plugin_lifecycle(tmp_path, monkeypatch):
    spec = tmp_path / "settings.spec"
    spec.write_text("settings")
    observed = []

    class SettingsParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.defines["DEBUG"] = "1"
                project.parameters["WIDTH"] = 0
                project.generics["DEPTH"] = 32
                project.plusargs["trace"] = False
                assert project.parameters["WIDTH"] == 0

    class SettingsGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            observed.append(
                (dict(project.defines), dict(project.parameters), dict(project.generics), dict(project.plusargs))
            )
            with project.edit():
                project.parameters["WIDTH"] = 8

    class SettingsFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append(
                (dict(project.defines), dict(project.parameters), dict(project.generics), dict(project.plusargs))
            )
            with project.edit():
                project.plusargs["trace"] = True
            assert project.plusargs["trace"] is True

    classes = {"parser": SettingsParser, "generator": SettingsGenerator, "settings": SettingsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "settings"])

    assert main() is None
    assert observed == [
        ({"DEBUG": "1"}, {"WIDTH": 0}, {"DEPTH": 32}, {"trace": False}),
        ({"DEBUG": "1"}, {"WIDTH": 8}, {"DEPTH": 32}, {"trace": False}),
    ]


@pytest.mark.parametrize("category", ["defines", "parameters", "generics", "plusargs"])
def test_settings_mapping_updates_require_an_edit(tmp_path, monkeypatch, category):
    spec = tmp_path / "settings.spec"
    spec.write_text("settings")
    observed = []

    class SettingsParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            settings = getattr(project, category)
            with project.edit():
                settings.update({"keep": "old", "remove": "value"})
                assert settings["keep"] == "old"

            for change in (
                lambda: settings.__setitem__("keep", "bad"),
                lambda: settings.__delitem__("remove"),
                lambda: settings.update({"new": "bad"}),
                lambda: settings.pop("keep"),
                lambda: settings.clear(),
            ):
                with pytest.raises(ProjectError, match="edit"):
                    change()
            assert dict(settings) == {"keep": "old", "remove": "value"}

            with project.edit():
                settings["keep"] = "new"
                del settings["remove"]
                settings.setdefault("added", None)
            observed.append(dict(settings))

    class SettingsFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert dict(getattr(project, category)) == {"keep": "new", "added": None}
            settings = getattr(project, category)
            cycle = []
            cycle.append(cycle)
            with project.edit():
                detached = settings.setdefault("cycle", cycle)
                detached.append("not stored")
                stored = settings.get("cycle")
                assert stored[0] is stored
                assert len(stored) == 1
                stored.append("reassigned")
                settings["cycle"] = stored
            assert settings["cycle"][1] == "reassigned"
            with project.edit():
                settings.clear()
            assert not settings

    classes = {"parser": SettingsParser, "settings": SettingsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "settings"])

    assert main() is None
    assert observed == [{"keep": "new", "added": None}]


def test_v1_settings_share_values_with_legacy_plugins(tmp_path, monkeypatch):
    spec = tmp_path / "legacy.spec"
    spec.write_text("settings")
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            project.add_define("DEBUG", "1")
            project.add_parameter("WIDTH", "8")
            project.add_generic("DEPTH", "32")
            project.add_plusarg("trace", "yes")
            return Fileset("legacy-settings")

    class SettingsGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert dict(project.defines) == {"DEBUG": "1"}
            assert dict(project.parameters) == {"WIDTH": "8"}
            assert dict(project.generics) == {"DEPTH": "32"}
            assert dict(project.plusargs) == {"trace": "yes"}
            with project.edit():
                project.defines["DEBUG"] = "0"
                project.parameters["WIDTH"] = "16"
                project.generics["DEPTH"] = "64"
                project.plusargs["trace"] = "no"

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy-settings")

        def run(self):
            observed.append(
                (self.project.defines, self.project.parameters, self.project.generics, self.project.plusargs)
            )

    classes = {"parser": LegacyParser, "generator": SettingsGenerator, "legacy-settings": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy-settings"]
    )

    assert main() is None
    assert observed == [({"DEBUG": "0"}, {"WIDTH": "16"}, {"DEPTH": "64"}, {"trace": "no"})]


@pytest.mark.parametrize("category", ["defines", "parameters", "generics", "plusargs"])
def test_nested_settings_are_detached_from_assignment_and_read_aliases(tmp_path, monkeypatch, category):
    spec = tmp_path / "settings.spec"
    spec.write_text("settings")
    observed = []

    class SettingsParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            settings = getattr(project, category)
            value = {"nested": [{"value": "original"}]}
            with project.edit():
                settings["setting"] = value
            value["nested"].append("assignment alias")
            settings["setting"]["nested"][0]["value"] = "read alias"

    class SettingsGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            settings = getattr(project, category)
            observed.append(settings["setting"])
            changed = settings["setting"]
            changed["nested"].append("reassigned")
            with project.edit():
                settings["setting"] = changed
            changed["nested"].append("late alias")

    class SettingsFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append(getattr(project, category)["setting"])

    classes = {"parser": SettingsParser, "generator": SettingsGenerator, "settings": SettingsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "settings"])

    assert main() is None
    assert observed == [
        {"nested": [{"value": "original"}]},
        {"nested": [{"value": "original"}, "reassigned"]},
    ]


def test_nested_settings_interoperate_with_legacy_plugins(tmp_path, monkeypatch):
    spec = tmp_path / "legacy.spec"
    spec.write_text("settings")
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            project.defines["nested"] = {"values": ["legacy"]}
            return Fileset("legacy-settings")

    class SettingsGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            detached = project.defines["nested"]
            detached["values"].append("not yet stored")
            assert project.defines["nested"] == {"values": ["legacy"]}
            with project.edit():
                project.defines["nested"] = detached
            detached["values"].append("not stored")

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy-settings")

        def run(self):
            observed.append(self.project.defines["nested"])

    classes = {"parser": LegacyParser, "generator": SettingsGenerator, "legacy-settings": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy-settings"]
    )

    assert main() is None
    assert observed == [{"values": ["legacy", "not yet stored"]}]


def test_v1_opaque_values_that_cannot_be_safely_detached_are_rejected(tmp_path, monkeypatch):
    spec = tmp_path / "legacy.spec"
    spec.write_text("settings")
    observed = []

    class SharedValue:
        def __deepcopy__(self, memo):
            return self

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            project.defines["safe"] = "original"
            return Fileset("legacy-settings")

    class SettingsGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                with pytest.raises(ProjectError, match="safely detach"):
                    project.defines["safe"] = {"nested": SharedValue()}
            observed.append(project.defines["safe"])

    class SettingsFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": LegacyParser, "generator": SettingsGenerator, "settings": SettingsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "settings"])

    assert main() is None
    assert observed == ["original"]


@pytest.mark.parametrize("category", ["defines", "parameters", "generics", "plusargs"])
def test_setting_names_are_detached_from_assignment_and_iteration_aliases(tmp_path, monkeypatch, category):
    spec = tmp_path / "settings.spec"
    spec.write_text("settings")
    observed = []

    class MutableName(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            return not getattr(self, "changed", False) and super().__eq__(other)

        def __str__(self):
            return "different text"

    class UnhashableName(str):
        __hash__ = None

    class SettingsParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            settings = getattr(project, category)
            retained = MutableName("retained")
            with project.edit():
                settings[retained] = "first"
                settings[MutableName("iterated")] = "second"
            iterated = next(name for name in settings if str.__str__(name) == "iterated")
            if isinstance(iterated, MutableName):
                iterated.changed = True
            retained.changed = True

    class SettingsGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            settings = getattr(project, category)
            query = MutableName("retained")
            query.changed = True
            observed.append((settings.get("retained"), settings.get("iterated"), settings.get(query), list(settings)))
            with project.edit():
                settings[UnhashableName("retained")] = "replaced"
                del settings[MutableName("iterated")]
            assert dict(settings) == {"retained": "replaced"}

    class SettingsFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": SettingsParser, "generator": SettingsGenerator, "settings": SettingsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "settings"])

    assert main() is None
    assert observed == [("first", "second", "first", ["retained", "iterated"])]
    assert all(type(name) is str for name in observed[0][3])


def test_v1_handles_legacy_string_subclass_names(tmp_path, monkeypatch):
    spec = tmp_path / "legacy.spec"
    spec.write_text("settings")
    observed = []

    class MutableName(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            return not getattr(self, "changed", False) and super().__eq__(other)

        def __str__(self):
            return "different text"

    legacy_name = MutableName("legacy")

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            project.defines[legacy_name] = "original"
            return Fileset("legacy-settings")

    class SettingsGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            settings = project.defines
            names = list(settings)
            legacy_name.changed = True
            observed.append((names, settings.get("legacy")))
            with project.edit():
                settings[MutableName("legacy")] = "updated"
            observed.append((list(settings), settings.get("legacy")))

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy-settings")

        def run(self):
            observed.append((list(self.project.defines), self.project.defines.get("legacy")))

    classes = {"parser": LegacyParser, "generator": SettingsGenerator, "legacy-settings": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy-settings"]
    )

    assert main() is None
    assert observed == [(["legacy"], "original"), (["legacy"], "updated"), (["legacy"], "updated")]
    assert all(type(name) is str for names, _ in observed for name in names)


def test_legacy_names_with_identical_text_are_not_silently_merged(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "legacy.spec"
    spec.write_text("settings")
    observed = []

    class DistinctName(str):
        __hash__ = object.__hash__

        def __eq__(self, other):
            return self is other

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            project.defines[DistinctName("same")] = "first"
            project.defines[DistinctName("same")] = "second"
            return Fileset("legacy-settings")

    class SettingsGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            pytest.fail("unsafe legacy names must stop the run")

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy-settings")

        def run(self):
            observed.extend(self.project.defines.values())

    classes = {"parser": LegacyParser, "generator": SettingsGenerator, "legacy-settings": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy-settings"]
    )

    assert main() == 1
    assert not observed
    assert "Cannot safely isolate legacy model text" in capsys.readouterr().err
