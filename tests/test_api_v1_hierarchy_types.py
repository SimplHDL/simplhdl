from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileProperty, FileType, Flow, FlowInfo, Parser, SourceLocation
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl.project.project import ProjectError


def install_plugins(monkeypatch, tmp_path, classes):
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])


def test_typed_files_in_shared_hierarchy_keep_order_locations_and_supplied_paths(tmp_path, monkeypatch):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    alias_dir = tmp_path / "alias"
    alias_dir.symlink_to(real_dir, target_is_directory=True)
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(
                FileType("plugin.parent", default_usage="simulation", properties={"flags": FileProperty(["base"])})
            )
            context.file_types.register(FileType("plugin.child", parents=["plugin.parent"]))
            with project.edit() as edit:
                shared, created = project.get_or_create_fileset(source_id="shared", name="inputs", library="work")
                assert created
                same, created = project.get_or_create_fileset(source_id="shared", name="other", library="work")
                assert not created and same == shared
                first = shared.add_file(
                    alias_dir / "first",
                    file_type="plugin.child",
                    order=90,
                    source_location=SourceLocation(spec_path, line=1),
                )
                with pytest.raises(ProjectError, match="Cannot faithfully represent another file reference"):
                    shared.add_file(real_dir / "first", file_type="plugin.child")
                shared.add_file(
                    alias_dir / "second",
                    file_type="plugin.child",
                    order=10,
                    source_location=SourceLocation(spec_path, line=2),
                )
                project.update_file(first, properties={"flags": ["changed"]})
            observed.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.append(
                [
                    (ref.path, ref.properties["flags"])
                    for ref in project.files(file_type="plugin.parent", usage="simulation")
                ]
            )

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() is None
    result, files = observed
    assert files == [(alias_dir / "second", ["base"]), (alias_dir / "first", ["changed"])]
    assert result.can_continue
    (diagnostic,) = result.diagnostics
    assert diagnostic.severity == "warning"
    assert {loc.source_location.line for loc in diagnostic.locations if loc.source_location} == {1, 2}


def test_typed_file_order_conflict_reports_declared_locations(tmp_path, monkeypatch):
    results = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("plugin.source"))
            with project.edit() as edit:
                fileset = project.add_fileset("inputs")
                first = fileset.add_file(
                    tmp_path / "first", file_type="plugin.source", source_location=SourceLocation(spec_path, line=3)
                )
                fileset.add_file(
                    tmp_path / "second",
                    file_type="plugin.source",
                    before=[first],
                    source_location=SourceLocation(spec_path, line=4),
                )
            results.append(edit.result)

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            raise AssertionError("conflicting file order must stop the flow")

    install_plugins(monkeypatch, tmp_path, {"parser": TestParser, "test": TestFlow})
    assert main() == 1
    (result,) = results
    assert not result.can_continue
    (diagnostic,) = result.diagnostics
    assert {loc.source_location.line for loc in diagnostic.locations if loc.source_location} == {3, 4}
