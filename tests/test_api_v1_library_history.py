from __future__ import annotations

import sys
from importlib.metadata import EntryPoint

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorBase, GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.attributes import Library
from simplhdl.project.files import SystemVerilogFile, UnknownFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject


def test_replaced_generated_provenance_retains_public_properties_after_library_update(tmp_path, monkeypatch):
    spec = tmp_path / "project.legacy"
    spec.write_text("project")
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    initial, historical, updated = tmp_path / "initial", tmp_path / "historical", tmp_path / "updated"
    observed = {}

    class Inputs(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defaultDesign.add_library(Library("extlib", initial, external=True))
            fileset = Fileset("inputs", library=Library("extlib", initial, external=True))
            fileset.add_file(SystemVerilogFile(source, library=Library("extlib", historical, external=False)))
            return fileset

    class GenerateFirst(Generator):
        priority = 70

        def run(self, context, config, project, flow, generator_dir):
            (declared,) = project.files()
            before = next(lib for lib in project.libraries if lib.name == "extlib")
            first_path = generator_dir / "first.sv"
            first_path.write_text("module first; endmodule\n")
            with project.edit():
                first = project.add_generated_file(
                    first_path,
                    fileset=declared.fileset,
                    file_type="systemverilogfile",
                    library="extlib",
                    usage="simulation",
                    properties={"encrypt": False},
                    inputs=[declared],
                    insert_after=declared,
                )
            observed.update(before=before, first=first, first_path=first_path, properties=dict(first.properties))

    class LegacyReplace(GeneratorBase):
        priority = 60

        def run(self, flow):
            files = self.get_files(flow)
            for name in ("top.sv", "first.sv"):
                original = next(file for file in files if file.path.name == name)
                original.parent.replace_file(original, UnknownFile(self.builddir / f"{name}.legacy"))

    class GenerateSecond(Generator):
        def run(self, context, config, project, flow, generator_dir):
            first = observed["first"]
            second_path = generator_dir / "second.sv"
            second_path.write_text("module second; endmodule\n")
            with project.edit():
                project.add_generated_file(
                    second_path,
                    fileset=first.fileset,
                    file_type="systemverilogfile",
                    library="extlib",
                    usage="simulation",
                    inputs=[first],
                    inputs_complete=True,
                )
                project.set_library("extlib", path=updated, external=False)
            observed["second_path"] = second_path

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            active = next(file for file in project.files() if file.path == observed["second_path"])
            assert active.path == observed["second_path"]
            assert active.inputs_complete
            (history,) = active.inputs
            assert history == observed["first"]
            assert not history.is_active and history.generated
            assert history.path == observed["first_path"]
            assert history.library == "extlib"
            assert history.file_type == "systemverilogfile"
            assert history.usage == {"simulation"}
            assert dict(history.properties) == observed["properties"]
            assert history.properties["encrypt"] is False
            before = observed["before"]
            current = next(lib for lib in project.libraries if lib.name == "extlib")
            assert (before.name, before.path, before.external) == ("extlib", initial, True)
            assert (current.name, current.path, current.external) == ("extlib", updated, False)
            observed["inspected"] = True

    classes = {
        "parser": Inputs,
        "first": GenerateFirst,
        "legacy": LegacyReplace,
        "second": GenerateSecond,
        "inspect": Inspect,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert observed["inspected"]
