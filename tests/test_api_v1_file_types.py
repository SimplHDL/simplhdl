from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileType, Flow, FlowInfo, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject


def test_plugin_type_descendants_are_selected_in_public_lifecycle(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "source.custom"
    directory = tmp_path / "includes"
    directory.mkdir()
    observed = []

    class TypeParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            types = context.file_types
            types.register(FileType("plugin.source"))
            types.register(FileType("plugin.dialect", parents=("plugin.source",)))
            types.register(FileType("plugin.special", parents=("plugin.dialect",)))
            types.register(FileType("plugin.directory"))
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(source, file_type="plugin.special")
                fileset.add_file(directory, file_type="plugin.directory")

    class TypeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.path, ref.file_type) for ref in project.files(file_type="plugin.source"))
            assert [ref.path for ref in project.files(file_type="plugin.directory")] == [directory]
            assert context.file_types.is_kind_of("plugin.special", "plugin.source")

    classes = {"parser": TypeParser, "type-test": TypeFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "type-test"])

    assert main() is None
    assert observed == [(source, "plugin.special")]


def test_inherited_properties_and_usage_are_editable_without_aliases(tmp_path, monkeypatch):
    from simplhdl.api.v1 import FileProperty
    from simplhdl.project.project import ProjectError

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    retained = {"options": ["original"]}
    seen = []

    class MutableName(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            return not getattr(self, "changed", False) and super().__eq__(other)

    property_name = MutableName("flags")
    type_name = MutableName("plugin.leaf")
    definition = FileProperty(retained, affects_compilation=True)

    class TypeParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            registry = context.file_types
            registry.register(
                FileType(
                    "plugin.base",
                    default_usage=["simulation"],
                    properties={
                        property_name: definition,
                        "description": FileProperty("base"),
                    },
                )
            )
            registry.register(
                FileType("plugin.child", parents=["plugin.base"], properties={"description": FileProperty("child")})
            )
            registry.register(FileType("plugin.leaf", parents=["plugin.child"]))
            with project.edit():
                fileset = project.add_fileset("inputs", library="work")
                fileset.add_file(tmp_path / "a", file_type=type_name, library="override")
                fileset.add_file(tmp_path / "b", file_type="plugin.base")
            retained["options"].append("late default alias")
            property_name.changed = True
            type_name.changed = True
            definition.affects_compilation = False

    class TypeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            ref, other = project.files()
            assert ref.file_type == "plugin.leaf"
            assert type(ref.file_type) is str
            assert ref.library == "override"
            assert set(ref.usage) == {"simulation"}
            assert ref.properties == {"flags": {"options": ["original"]}, "description": "child"}
            assert context.file_types.get("plugin.leaf").properties["flags"].affects_compilation
            context.file_types.get("plugin.leaf").properties["flags"].default["options"].append("default read alias")
            assert context.file_types.get("plugin.leaf").properties["flags"].default == {"options": ["original"]}
            assert not context.file_types.get("plugin.leaf").properties["description"].affects_compilation
            with pytest.raises(TypeError):
                ref.properties["description"] = "bad"
            ref.properties["flags"]["options"].append("read alias")
            replacement = {"options": ["new"]}
            with pytest.raises(ProjectError, match="edit"):
                project.update_file(ref, usage=["implementation"])
            with project.edit():
                project.update_file(ref, usage=["implementation"], library=None, properties={"flags": replacement})
            replacement["options"].append("assignment alias")
            assert ref.library == "work"
            assert set(ref.usage) == {"implementation"}
            assert ref.properties == {"flags": {"options": ["new"]}, "description": "child"}
            assert other.properties["flags"] == {"options": ["original"]}
            seen.extend(project.files(usage="simulation"))

    classes = {"parser": TypeParser, "type-test": TypeFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "type-test"])

    assert main() is None
    assert [ref.path for ref in seen] == [tmp_path / "b"]


def test_usage_defaults_overrides_and_empty_values(tmp_path, monkeypatch):
    from simplhdl.project.project import ProjectError

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TypeParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            registry = context.file_types
            registry.register(FileType("plugin.parent", default_usage=["implementation"]))
            registry.register(FileType("plugin.inherited", parents=["plugin.parent"]))
            registry.register(FileType("plugin.override", parents=["plugin.parent"], default_usage=["simulation"]))
            with pytest.raises(ValueError, match="empty"):
                FileType("plugin.empty", default_usage=[])
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "unknown", usage=None)
                fileset.add_file(tmp_path / "inherited", file_type="plugin.inherited")
                fileset.add_file(tmp_path / "override", file_type="plugin.override")
                fileset.add_file(tmp_path / "explicit", file_type="plugin.inherited", usage=["simulation"])
                fileset.add_file(tmp_path / "core", file_type="systemverilogfile")
                with pytest.raises(ProjectError, match="empty"):
                    fileset.add_file(tmp_path / "invalid", usage=[])
                with pytest.raises(ProjectError, match="empty"):
                    project.update_file(project.files()[0], usage=[])

    class TypeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.path.name, set(ref.usage)) for ref in project.files())
            assert [ref.path.name for ref in project.files(file_type="hdlfile")] == ["core"]
            assert [ref.path.name for ref in project.files(usage=["simulation", "implementation"])] == [
                "unknown",
                "inherited",
                "override",
                "explicit",
                "core",
            ]

    classes = {"parser": TypeParser, "type-test": TypeFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "type-test"])

    assert main() is None
    assert observed == [
        ("unknown", {"simulation", "implementation"}),
        ("inherited", {"implementation"}),
        ("override", {"simulation"}),
        ("explicit", {"simulation"}),
        ("core", {"simulation", "implementation"}),
    ]


def test_single_string_usage_through_type_defaults_add_and_update(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TypeParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.parent", default_usage="simulation"))
            context.file_types.register(FileType("plugin.child", parents=["plugin.parent"]))
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(tmp_path / "inherited", file_type="plugin.child")
                fileset.add_file(tmp_path / "explicit", file_type="plugin.child", usage="simulation")
                updated = fileset.add_file(tmp_path / "updated", usage="implementation")
                project.update_file(updated, usage="simulation")

    class TypeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.path.name, set(ref.usage)) for ref in project.files(usage="simulation"))

    classes = {"parser": TypeParser, "type-test": TypeFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "type-test"])

    assert main() is None
    assert observed == [
        ("inherited", {"simulation"}),
        ("explicit", {"simulation"}),
        ("updated", {"simulation"}),
    ]


def test_core_type_properties_and_plugin_specialization_share_legacy_file(tmp_path, monkeypatch):
    from simplhdl.plugin.flow import FlowBase
    from simplhdl.project.files import HdlFile

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TypeParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.hdl", parents=["hdlfile"]))
            with project.edit():
                ref = project.add_fileset("inputs", library="work").add_file(
                    tmp_path / "source", file_type="plugin.hdl", library="custom"
                )
                assert ref.properties["encrypt"] is True
                project.update_file(ref, properties={"encrypt": False}, library="next")

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy-types")

        def run(self):
            ref = list(self.get_files())[0]
            observed.append((isinstance(ref, HdlFile), ref.encrypt, ref.library.name))

    classes = {"parser": TypeParser, "legacy-types": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy-types"]
    )

    assert main() is None
    assert observed == [(True, False, "next")]


def test_updated_libraries_are_visible_to_legacy_flows_without_duplicates(tmp_path, monkeypatch):
    from simplhdl.plugin.flow import FlowBase

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TypeParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs", library="work")
                changed = fileset.add_file(tmp_path / "changed.sv", file_type="systemverilogfile", library="first")
                fallback = fileset.add_file(tmp_path / "fallback.sv", file_type="systemverilogfile")
                generic = fileset.add_file(tmp_path / "generic")
                project.update_file(changed, library="next")
                project.update_file(changed, library="next")
                project.update_file(generic, library="generic-library")
                project.update_file(generic, library="generic-library")
                project.update_file(fallback, library="temporary")
                project.update_file(fallback, library=None)
                assert fallback.library == "work"

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy-types")

        def run(self):
            files = list(self.get_files())
            observed.append(
                (
                    [file.library.name for file in files[:2]],
                    [library.name for library in self.project.defaultDesign.libraries],
                )
            )

    classes = {"parser": TypeParser, "legacy-types": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy-types"]
    )

    assert main() is None
    file_libraries, registered_libraries = observed[0]
    assert file_libraries == ["next", "work"]
    assert registered_libraries.count("next") == 1
    assert registered_libraries.count("generic-library") == 1
    assert registered_libraries.count("temporary") == 1
    assert registered_libraries.count("work") == 1


def test_update_reuses_existing_library_metadata_from_legacy_parser(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Generator
    from simplhdl.plugin.flow import FlowBase
    from simplhdl.plugin.parser import ParserBase
    from simplhdl.project.attributes import Library
    from simplhdl.project.files import SystemVerilogFile
    from simplhdl.project.fileset import Fileset

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    library_path = tmp_path / "precompiled"
    library_path.mkdir()
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            project.defaultDesign.add_library(Library("precompiled", path=library_path, external=True))
            fileset = Fileset("legacy-inputs")
            fileset.add_file(SystemVerilogFile(tmp_path / "source.sv"))
            return fileset

    class TypeGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                project.update_file(project.files()[0], library="precompiled")

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy-types")

        def run(self):
            library = next(iter(self.get_files())).library
            names = [item.name for item in self.project.defaultDesign.libraries]
            observed.append((library.name, library.path, library.external, names.count("precompiled")))

    classes = {"parser": LegacyParser, "generator": TypeGenerator, "legacy-types": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy-types"]
    )

    assert main() is None
    assert observed == [("precompiled", library_path, True, 1)]


def test_created_filesets_and_file_overrides_reuse_existing_library_metadata(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Generator
    from simplhdl.plugin.flow import FlowBase
    from simplhdl.plugin.parser import ParserBase
    from simplhdl.project.attributes import Library
    from simplhdl.project.fileset import Fileset

    spec = tmp_path / "project.spec"
    spec.write_text("project")
    library_path = tmp_path / "precompiled"
    library_path.mkdir()
    observed = []

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            project.defaultDesign.add_library(Library("precompiled", path=library_path, external=True))
            return Fileset("legacy-inputs")

    class TypeGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                fileset = project.add_fileset("inputs", library="precompiled")
                inherited = fileset.add_file(tmp_path / "inherited.sv", file_type="systemverilogfile")
                direct = fileset.add_file(tmp_path / "direct.sv", file_type="systemverilogfile", library="precompiled")
                fallback = fileset.add_file(tmp_path / "fallback.sv", file_type="systemverilogfile", library="other")
                generic = fileset.add_file(tmp_path / "generic", library="new-library")
                project.update_file(fallback, library=None)
                assert inherited.library == direct.library == fallback.library == "precompiled"
                assert generic.library == "new-library"

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy-types")

        def run(self):
            libraries = [
                (file.library.name, file.library.path, file.library.external)
                for file in self.get_files()
                if hasattr(file, "library")
            ]
            registered = [
                (library.name, library.path, library.external) for library in self.project.defaultDesign.libraries
            ]
            observed.append((libraries, registered))

    classes = {"parser": LegacyParser, "generator": TypeGenerator, "legacy-types": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "legacy-types"]
    )

    assert main() is None
    libraries, registered = observed[0]
    assert libraries == [("precompiled", library_path, True)] * 3
    assert [library for library in registered if library[0] == "precompiled"] == [("precompiled", library_path, True)]
    assert [library for library in registered if library[0] == "new-library"] == [("new-library", "new-library", False)]


def test_type_definition_snapshots_and_provisional_multiple_parent_resolution():
    from simplhdl.api.v1 import FileProperty, FileTypeRegistry
    from simplhdl.project.project import ProjectError

    registry = FileTypeRegistry()
    registry.register(
        FileType(
            "first",
            default_usage=["simulation"],
            properties={"shared": FileProperty(["first"], affects_compilation=True)},
        )
    )
    registry.register(
        FileType("second", default_usage=["implementation"], properties={"shared": FileProperty(["second"])})
    )
    declaration = FileType("child", parents=["first", "second"])
    registry.register(declaration)
    declaration.name = "altered"
    result = registry.get("child")
    result.properties["shared"].default.append("outside")
    result.properties["shared"].affects_compilation = False
    assert registry.get("child").default_usage == {"simulation"}
    assert registry.get("child").properties["shared"].default == ["first"]
    assert registry.get("child").properties["shared"].affects_compilation
    assert registry.is_kind_of("child", "second")

    class Opaque:
        def __deepcopy__(self, memo):
            return self

    with pytest.raises(ProjectError, match="safely detach"):
        FileProperty({"unsafe": Opaque()})

    class DistinctName(str):
        __hash__ = object.__hash__

        def __eq__(self, other):
            return self is other

    with pytest.raises(ProjectError, match="duplicate.*property"):
        FileType("ambiguous", properties={DistinctName("same"): FileProperty(1), DistinctName("same"): FileProperty(2)})
