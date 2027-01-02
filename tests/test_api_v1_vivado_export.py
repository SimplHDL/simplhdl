from __future__ import annotations

import os
import subprocess
import sys
from importlib.metadata import EntryPoint
from zipfile import ZipFile

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileProperty, FileType, Generator
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_jinja2.jinja2 import Jinja2Generator
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_vivado.ipxact import VivadoGenerator
from simplhdl_vivado.vivadoexport.vivadoexportflow import VivadoExportFlow


def test_vivado_export_parsed_generated_and_ip_inputs(tmp_path, monkeypatch):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    ip = tmp_path / "core.xci"
    ip.write_text("<component><value>data/init.coe</value></component>")
    related = tmp_path / "data/init.coe"
    related.parent.mkdir()
    related.write_text("original")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv.j2, core.xci]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'assert (ip.parent / "data/init.coe").read_text() == "original"\n'
        'pathlib.Path("demo.xpr").write_text("project")\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {
        "simplhdl_parser": SimplHdlParser,
        "jinja2": Jinja2Generator,
        "vivado_generator": VivadoGenerator,
        "vivado-export": VivadoExportFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vivado-export"]
    )

    assert main() is None
    output = tmp_path / "build/vivado-export/demo.zip"
    with ZipFile(output) as archive:
        names = archive.namelist()
        assert any(name.endswith("/top.sv") and archive.read(name) == b"module top; endmodule" for name in names)
        assert any(name.endswith("/core.xci") for name in names)
        assert any(name.endswith("/data/init.coe") and archive.read(name) == b"original" for name in names)
        assert any(name.endswith("/demo.xpr") for name in names)
    assert ip.read_text() == "<component><value>data/init.coe</value></component>"
    assert related.read_text() == "original"
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


@pytest.fixture
def export_project(tmp_path):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "core.xci").write_text("<component><value>data/init.coe</value></component>")
    (tmp_path / "data").mkdir()
    (tmp_path / "data/init.coe").write_text("coefficients")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        'targets: {release: "vivado-export --structure flat -o release.zip"}\n'
        "files: [top.sv, core.xci]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport os, pathlib, re, sys\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'assert (ip.parent / "data/init.coe").read_text() == "coefficients"\n'
        'pathlib.Path("demo.xpr").write_text("project")\n'
        'if os.environ.get("TOOL_CALLED"): pathlib.Path(os.environ["TOOL_CALLED"]).write_text("called")\n'
        'print("fake vendor invocation")\n'
        'sys.exit(int(os.environ.get("FAIL_TOOL", "0")))\n'
    )
    tool.chmod(0o755)
    return dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")


@pytest.mark.parametrize("source_kind", ["template", "simulation", "explicit-spec", "discovered-spec"])
@pytest.mark.parametrize("alias_kind", ["direct", "symlink", "hardlink"])
def test_export_rejects_known_input_alias_before_generators(tmp_path, export_project, source_kind, alias_kind):
    template = tmp_path / "top.sv.j2"
    template_text = "module {{ 'top' }}; endmodule\n"
    template.write_text(template_text)
    simulation = tmp_path / "test_top.py"
    simulation_text = "# simulation input\n"
    simulation.write_text(simulation_text)
    spec = tmp_path / "project.yml"
    spec_text = "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv.j2, core.xci, test_top.py]\n"
    spec.write_text(spec_text)
    source = template if source_kind == "template" else simulation if source_kind == "simulation" else spec
    output = source
    if alias_kind != "direct":
        output = tmp_path / "selected-output.zip"
        if alias_kind == "symlink":
            output.symlink_to(source)
        else:
            os.link(source, output)
    called = tmp_path / "vendor-called"
    command = [sys.executable, "-m", "simplhdl"]
    if source_kind != "discovered-spec":
        command.extend(["--projectspec", str(spec)])
    command.extend(["-o", "build", "vivado-export", "-o", str(output)])
    result = subprocess.run(
        command, cwd=tmp_path, env={**export_project, "TOOL_CALLED": str(called)}, text=True, capture_output=True
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert not (tmp_path / "build/vivado-export/jinja2").exists()
    assert not (tmp_path / "build/vivado-export/vivado_generator").exists()
    assert not called.exists()
    assert template.read_text() == template_text
    assert simulation.read_text() == simulation_text
    assert spec.read_text() == spec_text
    assert output.read_text() == (
        template_text if source_kind == "template" else simulation_text if source_kind == "simulation" else spec_text
    )


@pytest.mark.parametrize("destination", ["demo.zip", ".simplhdl-vivado-export.json"])
@pytest.mark.parametrize("alias_kind", ["direct", "symlink", "hardlink"])
def test_export_rejects_default_destination_source_before_generators(tmp_path, export_project, destination, alias_kind):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    output = tmp_path / "build/vivado-export" / destination
    output.parent.mkdir(parents=True)
    source = output if alias_kind == "direct" else tmp_path / "important.dat"
    source.write_text("declared data")
    if alias_kind == "symlink":
        output.symlink_to(source)
    elif alias_kind == "hardlink":
        os.link(source, output)
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        f"files: [top.sv.j2, core.xci, {source.relative_to(tmp_path)}]\n"
    )
    called = tmp_path / "vendor-called"
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "-o", "build", "vivado-export"],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert not (tmp_path / "build/vivado-export/jinja2").exists()
    assert not (tmp_path / "build/vivado-export/vivado_generator").exists()
    assert not called.exists()
    assert source.read_text() == output.read_text() == "declared data"


@pytest.mark.parametrize("alias_kind", ["direct", "symlink", "hardlink"])
def test_export_target_rejects_selected_spec_alias_before_generators(tmp_path, export_project, alias_kind):
    design = tmp_path / "design"
    design.mkdir()
    template = design / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = design / "project.yml"
    output = spec if alias_kind == "direct" else design / "selected-output.zip"
    spec_text = (
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        f'targets: {{release: "vivado-export -o {output.name}"}}\nfiles: [top.sv.j2]\n'
    )
    spec.write_text(spec_text)
    if alias_kind == "symlink":
        output.symlink_to(spec)
    elif alias_kind == "hardlink":
        os.link(spec, output)
    called = tmp_path / "vendor-called"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "--projectspec",
            "design/project.yml",
            "-o",
            "build",
            "run",
            "-t",
            "release",
        ],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert not (design / "build/vivado-export/jinja2").exists()
    assert not called.exists()
    assert spec.read_text() == output.read_text() == spec_text


@pytest.mark.parametrize("options", [[], ["--parallel-generators"], ["--validate-after-each-generator"]])
@pytest.mark.parametrize("source_kind", ["template", "spec"])
@pytest.mark.parametrize("alias_kind", ["direct", "symlink", "hardlink"])
def test_export_preflight_does_not_construct_generators(tmp_path, monkeypatch, options, source_kind, alias_kind):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv.j2]\n")
    source = template if source_kind == "template" else spec
    output = source
    if alias_kind != "direct":
        output = tmp_path / "selected-output.zip"
        if alias_kind == "symlink":
            output.symlink_to(source)
        else:
            os.link(source, output)
    events = []

    class Probe(Generator):
        def __init__(self):
            events.append("constructed")

        def run(self, context, config, project, flow, generator_dir):
            events.append("run")

    classes = {"parser": SimplHdlParser, "jinja2": Jinja2Generator, "probe": Probe, "vivado-export": VivadoExportFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "simpl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            *options,
            "vivado-export",
            "-o",
            str(output),
        ],
    )
    assert main() == 1
    assert "probe" in GeneratorFactory.registry
    assert events == []
    assert not (tmp_path / "build/vivado-export/jinja2").exists()


@pytest.mark.parametrize("named_target", [False, True])
@pytest.mark.parametrize("generate", [False, True])
def test_inspection_does_not_preflight_export_archive(tmp_path, monkeypatch, capsys, named_target, generate):
    source = tmp_path / "_build/info/vivado-export/demo.zip"
    source.parent.mkdir(parents=True)
    source.write_text("declared source")
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    spec = tmp_path / "project.yml"
    options = "info --flow vivado-export --files" + (" --generate" if generate else "")
    spec.write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        f'targets: {{inspect: "{options}"}}\nfiles: [_build/info/vivado-export/demo.zip, top.sv.j2]\n'
    )
    events = []

    class Probe(Generator):
        def __init__(self):
            events.append("constructed")

        def run(self, context, config, project, flow, generator_dir):
            events.append((context.cli.args.flow, flow.categories, flow.tools))

    classes = {
        "parser": SimplHdlParser,
        "jinja2": Jinja2Generator,
        "probe": Probe,
        "vivado-export": VivadoExportFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("COLUMNS", "240")
    monkeypatch.chdir(tmp_path)
    args = ["run", "-t", "inspect"] if named_target else options.split()
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), *args])

    assert main() is None
    assert str(source) in capsys.readouterr().out.replace("\n", "")
    assert source.read_text() == "declared source"
    if generate:
        assert events == ["constructed", ("vivado-export", frozenset({"implementation"}), frozenset({"vivado"}))]
        assert (tmp_path / "_build/info/vivado-export/jinja2/top.sv").read_text() == "module top; endmodule"
    else:
        assert events == []
        assert not (tmp_path / "_build/info/vivado-export/jinja2").exists()


@pytest.mark.parametrize("named_target", [False, True])
def test_cli_export_inspection_reports_an_archive_named_source(tmp_path, export_project, named_target):
    source = tmp_path / "_build/info/vivado-export/demo.zip"
    source.parent.mkdir(parents=True)
    source.write_text("declared source")
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        'targets: {inspect: "info --flow vivado-export --files"}\n'
        "files: [_build/info/vivado-export/demo.zip, top.sv.j2]\n"
    )
    called = tmp_path / "vendor-called"
    args = ["run", "-t", "inspect"] if named_target else ["info", "--flow", "vivado-export", "--files"]
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", *args],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called), "COLUMNS": "240"},
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert str(source) in result.stdout.replace("\n", "")
    assert source.read_text() == "declared source"
    assert not (tmp_path / "_build/info/vivado-export/jinja2").exists()
    assert not called.exists()


@pytest.mark.parametrize("named_target", [False, True])
@pytest.mark.parametrize("generate", [False, True])
def test_export_inspection_keeps_graph_output_protection(tmp_path, export_project, named_target, generate):
    archive_source = tmp_path / "_build/info/vivado-export/demo.zip"
    archive_source.parent.mkdir(parents=True)
    archive_source.write_text("archive source")
    graph_source = tmp_path / "_build/info/files.png"
    graph_source.write_text("graph source")
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    options = "info --flow vivado-export --files" + (" --generate" if generate else "")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        f'targets: {{inspect: "{options}"}}\n'
        "files: [_build/info/vivado-export/demo.zip, _build/info/files.png, top.sv.j2]\n"
    )
    called = tmp_path / "vendor-called"
    args = ["run", "-t", "inspect"] if named_target else options.split()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", *args],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "graph output" in result.stderr.lower()
    assert archive_source.read_text() == "archive source"
    assert graph_source.read_text() == "graph source"
    assert not called.exists()
    generated = tmp_path / "_build/info/vivado-export/jinja2/top.sv"
    assert generated.exists() is generate


def test_export_preflight_allows_nonconflicting_generator_directory_destination(tmp_path, export_project):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv.j2, core.xci]\n"
    )
    output = tmp_path / "_build/vivado-export/jinja2/unrelated.zip"
    output.parent.mkdir(parents=True)
    output.write_text("explicitly selected")
    command = [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)]
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        with ZipFile(output) as archive:
            assert archive.testzip() is None
        assert (output.parent / "top.sv").read_text() == "module top; endmodule"
    assert template.read_text() == "module {{ 'top' }}; endmodule\n"


def test_export_preflights_owned_default_marker_when_archive_is_explicit(tmp_path, export_project):
    command = [sys.executable, "-m", "simplhdl", "vivado-export"]
    first = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    build = tmp_path / "_build/vivado-export"
    marker = build / ".simplhdl-vivado-export.json"
    marker_text = marker.read_text()
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        "files: [top.sv.j2, core.xci, _build/vivado-export/.simplhdl-vivado-export.json]\n"
    )
    generated = build / "jinja2/top.sv"
    assert not generated.exists()
    called = tmp_path / "vendor-called"
    result = subprocess.run(
        [*command, "-o", str(build / "demo.zip")],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert not generated.exists()
    assert not called.exists()
    assert marker.read_text() == marker_text


def test_export_reruns_and_failure_preserves_previous_archive(tmp_path, export_project):
    command = [sys.executable, "-m", "simplhdl", "vivado-export"]
    first = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado-export/demo.zip"
    original = output.read_bytes()
    failed = subprocess.run(
        command, cwd=tmp_path, env={**export_project, "FAIL_TOOL": "1"}, text=True, capture_output=True
    )
    assert failed.returncode != 0
    assert output.read_bytes() == original
    retry = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert retry.returncode == 0, retry.stderr
    assert (tmp_path / "core.xci").read_text() == "<component><value>data/init.coe</value></component>"
    assert (tmp_path / "data/init.coe").read_text() == "coefficients"
    logs = list((tmp_path / "_build/vivado-export").glob(".simplhdl-vivado-log-*/simplhdl.log"))
    assert len(logs) == 3
    assert any("fake vendor invocation" in path.read_text() or "CalledShError" in path.read_text() for path in logs)


def test_export_can_select_its_owned_default_archive_explicitly(tmp_path, export_project):
    command = [sys.executable, "-m", "simplhdl", "vivado-export"]
    first = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado-export/demo.zip"
    second = subprocess.run(
        [*command, "-o", str(output)], cwd=tmp_path, env=export_project, text=True, capture_output=True
    )
    assert second.returncode == 0, second.stderr
    third = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert third.returncode == 0, third.stderr


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_export_rejects_aliases_of_its_owned_default_archive(tmp_path, export_project, kind):
    command = [sys.executable, "-m", "simplhdl", "vivado-export"]
    first = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado-export/demo.zip"
    original = output.read_bytes()
    alias = tmp_path / "archive-alias.zip"
    if kind == "symlink":
        alias.symlink_to(output)
    else:
        os.link(output, alias)
    second = subprocess.run(
        [*command, "-o", str(alias)], cwd=tmp_path, env=export_project, text=True, capture_output=True
    )
    assert second.returncode != 0
    assert output.read_bytes() == alias.read_bytes() == original


@pytest.mark.parametrize("kind", ["source", "related", "symlink", "hardlink", "staged"])
def test_export_rejects_archive_destinations_that_alias_inputs(tmp_path, export_project, kind):
    source = tmp_path / "data/init.coe"
    if kind == "source":
        destination = tmp_path / "top.sv"
    elif kind == "related":
        destination = source
    elif kind == "staged":
        destination = tmp_path / "_build/vivado-export/vivado_generator/ips/core/data/init.coe"
    else:
        destination = tmp_path / "alias.zip"
        if kind == "symlink":
            destination.symlink_to(source)
        else:
            os.link(source, destination)
    called = tmp_path / "called"
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(destination)],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert not called.exists()
    assert source.read_text() == "coefficients"
    assert (tmp_path / "top.sv").read_text() == "module top; endmodule\n"


def test_export_cannot_replace_the_explicit_project_specification(tmp_path, export_project):
    spec = tmp_path / "project.yml"
    original = spec.read_text()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "vivado-export", "-o", str(spec)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert spec.read_text() == original


def test_export_cannot_replace_the_discovered_project_specification(tmp_path, export_project):
    spec = tmp_path / "project.yml"
    original = spec.read_text()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(spec)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert spec.read_text() == original


def test_export_target_cannot_replace_a_relative_selected_specification(tmp_path, export_project):
    design = tmp_path / "design"
    design.mkdir()
    (design / "top.sv").write_text("module top; endmodule\n")
    spec = design / "project.yml"
    original = (
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        'targets: {release: "vivado-export -o project.yml"}\nfiles: [top.sv]\n'
    )
    spec.write_text(original)
    (tmp_path / "bin/vivado").write_text("#!/bin/sh\necho project > demo.xpr\n")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", "design/project.yml", "run", "-t", "release"],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert spec.read_text() == original


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO files are unavailable")
def test_export_does_not_replace_a_special_file(tmp_path, export_project):
    fifo = tmp_path / "pipe.zip"
    os.mkfifo(fifo)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(fifo)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert fifo.is_fifo()


def test_export_target_replaces_explicit_archive_with_symlinked_build_root(tmp_path, export_project):
    actual = tmp_path / "actual/nested"
    actual.mkdir(parents=True)
    (tmp_path / "build-link").symlink_to(actual, target_is_directory=True)
    output = tmp_path / "release.zip"
    output.write_text("replace this selected file")
    command = [sys.executable, "-m", "simplhdl", "-o", "build-link", "run", "-t", "release"]
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        with ZipFile(output) as archive:
            assert "release/src/top.sv" in archive.namelist()
            assert any(name.endswith("/data/init.coe") for name in archive.namelist())
    assert (actual / "vivado-export/vivado_generator/ips/core/data/init.coe").read_text() == "coefficients"
    assert (tmp_path / "data/init.coe").read_text() == "coefficients"


def test_export_target_resolves_output_in_specification_context(tmp_path, export_project):
    design = tmp_path / "design"
    design.mkdir()
    (design / "top.sv").write_text("module top; endmodule\n")
    (design / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        'targets: {release: "vivado-export -o release.zip"}\nfiles: [top.sv]\n'
    )
    tool = tmp_path / "bin/vivado"
    tool.write_text("#!/bin/sh\necho project > demo.xpr\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "--projectspec",
            "design/project.yml",
            "-o",
            "build",
            "run",
            "-t",
            "release",
        ],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert (design / "release.zip").is_file()
    assert not (tmp_path / "release.zip").exists()


def test_export_respects_parent_traversal_through_symlinked_build_root(tmp_path, export_project):
    (tmp_path / "actual/inside").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "actual/inside", target_is_directory=True)
    command = [sys.executable, "-m", "simplhdl", "-o", "link/../output", "vivado-export"]
    result = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "actual/output/vivado-export/demo.zip").is_file()
    assert (tmp_path / "data/init.coe").read_text() == "coefficients"


def test_vivado_respects_parent_traversal_through_symlinked_build_root(tmp_path, export_project):
    (tmp_path / "actual/inside").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "actual/inside", target_is_directory=True)
    command = [sys.executable, "-m", "simplhdl", "-o", "link/../output", "vivado", "--step", "project"]
    result = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "actual/output/vivado/demo.xpr").is_file()
    assert (tmp_path / "data/init.coe").read_text() == "coefficients"


@pytest.mark.parametrize("options", [["--parallel-generators"], ["--validate-after-each-generator"]])
def test_export_runs_with_generator_scheduling_modes(tmp_path, export_project, options):
    (tmp_path / "top.sv.j2").write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv.j2, core.xci]\n"
    )
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", *options, "vivado-export"],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    with ZipFile(tmp_path / "_build/vivado-export/demo.zip") as archive:
        assert any(name.endswith("/top.sv") for name in archive.namelist())
        assert any(name.endswith("/data/init.coe") for name in archive.namelist())


def test_export_does_not_replace_unowned_default_archive(tmp_path, export_project):
    output = tmp_path / "_build/vivado-export/demo.zip"
    output.parent.mkdir(parents=True)
    output.write_text("unrelated")
    called = tmp_path / "called"
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export"],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert output.read_text() == "unrelated"
    assert not called.exists()


def test_export_does_not_replace_declared_source_at_ownership_record(tmp_path, export_project):
    marker = tmp_path / "_build/vivado-export/.simplhdl-vivado-export.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("declared data")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        "files: [top.sv, _build/vivado-export/.simplhdl-vivado-export.json]\n"
    )
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export"],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert marker.read_text() == "declared data"


def test_explicit_export_cannot_replace_its_default_archive_ownership_record(tmp_path, export_project):
    command = [sys.executable, "-m", "simplhdl", "vivado-export"]
    first = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    marker = tmp_path / "_build/vivado-export/.simplhdl-vivado-export.json"
    original = marker.read_bytes()
    second = subprocess.run(
        [*command, "-o", str(marker)], cwd=tmp_path, env=export_project, text=True, capture_output=True
    )
    assert second.returncode != 0
    assert marker.read_bytes() == original


def test_export_preserves_active_staging_and_generated_provenance(tmp_path, export_project, monkeypatch):
    template = tmp_path / "top.sv.j2"
    template.write_text("module {{ 'top' }}; endmodule\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv.j2, core.xci]\n"
    )
    observed = []

    class Observe(Generator):
        priority = 0

        def run(self, context, config, project, flow, generator_dir):
            observed.append((project.files(view="source"), project.files(usage="implementation")))

    classes = {
        "simplhdl_parser": SimplHdlParser,
        "jinja2": Jinja2Generator,
        "vivado_generator": VivadoGenerator,
        "observe": Observe,
        "vivado-export": VivadoExportFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", export_project["PATH"])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["simpl", "vivado-export"])
    assert main() is None
    source, active = observed[0]
    assert [ref.path for ref in source] == [template, tmp_path / "core.xci"]
    assert [ref.path.name for ref in active] == ["top.sv.j2", "top.sv", "core.xci"]
    assert active[1].generated and [ref.path for ref in active[1].inputs] == [template]
    assert active[2].path == tmp_path / "_build/vivado-export/vivado_generator/ips/core/core.xci"
    assert active[2].usage == {"simulation", "implementation"}
    assert active[2].path.read_text() == (tmp_path / "core.xci").read_text()


def test_export_retains_specialized_ip_properties_and_compile_order(tmp_path, export_project, monkeypatch):
    ip = tmp_path / "core.custom"
    ip.write_text("<component/>")
    (tmp_path / "before.sv").write_text("module before; endmodule")
    (tmp_path / "after.sv").write_text("module after; endmodule")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nlibrary: custom\n"
        "files: [before.sv, core.custom, after.sv]\n"
    )
    (tmp_path / "bin/vivado").write_text(
        '#!/usr/bin/env python3\nfrom pathlib import Path\nPath("demo.xpr").write_text(Path("project.tcl").read_text())\n'
    )
    observed = []

    class Observe(Generator):
        priority = 0

        @classmethod
        def register_file_types(cls, registry):
            registry.register(
                FileType("vendor.export-ip", parents=["vivadoxcifile"], properties={"flavor": FileProperty("gold")}),
                extensions=[".custom"],
            )

        def run(self, context, config, project, flow, generator_dir):
            observed.extend(project.files(usage="implementation"))

    classes = {
        "simplhdl_parser": SimplHdlParser,
        "vivado_generator": VivadoGenerator,
        "observe": Observe,
        "vivado-export": VivadoExportFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", export_project["PATH"])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["simpl", "vivado-export"])
    assert main() is None
    assert [ref.path.name for ref in observed] == ["before.sv", "core.custom", "after.sv"]
    assert observed[1].path != ip
    assert observed[1].file_type == "vendor.export-ip"
    assert observed[1].library == "custom"
    assert observed[1].properties["flavor"] == "gold"
    with ZipFile(tmp_path / "_build/vivado-export/demo.zip") as archive:
        script = archive.read("demo/demo.xpr").decode()
        assert script.index("before.sv") < script.index("core.custom") < script.index("after.sv")
    assert ip.read_text() == "<component/>"


def test_export_rechecks_staging_after_other_generators(tmp_path, export_project, monkeypatch):
    called = tmp_path / "called"

    class ReplaceStagedInput(Generator):
        priority = 0

        def run(self, context, config, project, flow, generator_dir):
            ip = next(ref.path for ref in project.files() if ref.path.suffix == ".xci")
            ip.unlink()
            ip.symlink_to(tmp_path / "core.xci")

    classes = {
        "simplhdl_parser": SimplHdlParser,
        "vivado_generator": VivadoGenerator,
        "replace": ReplaceStagedInput,
        "vivado-export": VivadoExportFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", export_project["PATH"])
    monkeypatch.setenv("TOOL_CALLED", str(called))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["simpl", "vivado-export"])
    assert main() == 1
    assert not called.exists()
    assert (tmp_path / "core.xci").read_text() == "<component><value>data/init.coe</value></component>"


def test_export_rejects_vendor_modification_of_staging_ownership(tmp_path, export_project):
    tool = tmp_path / "bin/vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        '(ip.parent / ".simplhdl-owner.json").write_text("modified")\n'
    )
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export"],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "ownership marker changed" in result.stderr.lower()
    assert not (tmp_path / "_build/vivado-export/demo.zip").exists()
    assert (tmp_path / "data/init.coe").read_text() == "coefficients"


def test_export_preserves_parent_relative_ip_inputs(tmp_path, export_project):
    (tmp_path / "ip").mkdir()
    (tmp_path / "shared").mkdir()
    ip = tmp_path / "ip/core.xci"
    ip.write_text("<component><value>../shared/init.coe</value></component>")
    related = tmp_path / "shared/init.coe"
    related.write_text("shared data")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [ip/core.xci]\n"
    )
    tool = tmp_path / "bin/vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'assert (ip.parent / "../shared/init.coe").read_text() == "shared data"\n'
        '(ip.parent / "../shared/init.coe").write_text("vendor change")\n'
        'pathlib.Path("demo.xpr").write_text(script)\n'
    )
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export"],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    with ZipFile(tmp_path / "_build/vivado-export/demo.zip") as archive:
        project = archive.read("demo/demo.xpr").decode()
        assert 'import_ip "src/ips/core/ip/core.xci"' in project
        assert str(tmp_path) not in project
        assert archive.read("demo/src/ips/core/shared/init.coe") == b"vendor change"
    assert related.read_text() == "shared data"


@pytest.mark.parametrize("kind", ["bd", "xcix"])
def test_export_supports_block_designs_and_ip_containers(tmp_path, export_project, kind):
    ip = tmp_path / f"core.{kind}"
    if kind == "bd":
        ip.write_text('{"files": ["data/init.coe"]}')
    else:
        with ZipFile(ip, "w") as archive:
            archive.writestr("core/core.xml", "<component/>")
    (tmp_path / "project.yml").write_text(
        f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [core.{kind}]\n"
    )
    tool = tmp_path / "bin/vivado"
    expression = r'import_bd_file "([^"]+)"' if kind == "bd" else r'add_files -norecurse "([^"]+)"'
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        f"ip = pathlib.Path(re.search({expression!r}, script).group(1))\n"
        "assert ip.is_file()\n"
        + ('assert (ip.parent / "data/init.coe").read_text() == "coefficients"\n' if kind == "bd" else "")
        + 'pathlib.Path("demo.xpr").write_text(script)\n'
    )
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export"],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    with ZipFile(tmp_path / "_build/vivado-export/demo.zip") as archive:
        assert any(name.endswith(f"/core.{kind}") for name in archive.namelist())
        if kind == "bd":
            assert any(name.endswith("/data/init.coe") for name in archive.namelist())


def test_export_inspection_selects_ip_and_generated_inputs_without_running_tool(tmp_path, export_project):
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "info", "--flow", "vivado-export", "--generate", "--files"],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(tmp_path / "called")},
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "core.xci" in result.stdout.replace("\n", "")
    assert "top.sv" in result.stdout.replace("\n", "")
    assert not (tmp_path / "called").exists()


def test_export_flat_structure_rejects_colliding_filenames(tmp_path, export_project):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a/core.sv").write_text("first")
    (tmp_path / "b/core.sv").write_text("second")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [a/core.sv, b/core.sv]\n"
    )
    called = tmp_path / "called"
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "--structure", "flat"],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collision" in result.stderr.lower()
    assert not called.exists()
    assert (tmp_path / "a/core.sv").read_text() == "first"
    assert (tmp_path / "b/core.sv").read_text() == "second"


def test_export_encrypt_reports_unsupported_before_tool_execution(tmp_path, export_project):
    called = tmp_path / "called"
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "--encrypt"],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "not implemented" in result.stderr.lower()
    assert not called.exists()
    assert (tmp_path / "top.sv").read_text() == "module top; endmodule\n"


def test_export_cannot_replace_an_earlier_flow_log(tmp_path, export_project):
    command = [sys.executable, "-m", "simplhdl", "vivado-export"]
    first = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    (log,) = (tmp_path / "_build/vivado-export").glob(".simplhdl-vivado-log-*/simplhdl.log")
    contents = log.read_bytes()
    second = subprocess.run(
        [*command, "-o", str(log)], cwd=tmp_path, env=export_project, text=True, capture_output=True
    )
    assert second.returncode != 0
    assert log.read_bytes() == contents


@pytest.mark.parametrize("kind", ["workspace", "public", "symlink", "hardlink"])
def test_export_rejects_owned_sibling_vivado_project_aliases(tmp_path, export_project, kind):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    build = tmp_path / "_build/vivado"
    project = build / ".simplhdl-vivado-work/demo.xpr"
    public = build / "demo.xpr"
    original = project.read_bytes()
    assert public.is_symlink()
    if kind == "workspace":
        output = project
    elif kind == "public":
        output = public
    else:
        output = tmp_path / "project-alias.zip"
        if kind == "symlink":
            output.symlink_to(project)
        else:
            os.link(project, output)
    called = tmp_path / "export-vendor-called"
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env={**export_project, "TOOL_CALLED": str(called)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert not called.exists()
    assert project.read_bytes() == original
    assert public.is_symlink() and public.read_bytes() == original
    assert (tmp_path / "core.xci").read_text() == "<component><value>data/init.coe</value></component>"
    assert (tmp_path / "data/init.coe").read_text() == "coefficients"
    if kind != "hardlink":
        retry = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
        assert retry.returncode == 0, retry.stderr


def test_export_replaces_selected_unrelated_file_inside_sibling_vivado_directory(tmp_path, export_project):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado/unrelated.zip"
    output.write_text("explicitly selected")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    with ZipFile(output) as archive:
        assert archive.testzip() is None
    retry = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert retry.returncode == 0, retry.stderr


@pytest.mark.parametrize(
    "relative",
    [
        "project.tcl",
        "run.tcl",
        ".simplhdl-vivado-scripts.json",
        ".simplhdl-vivado-public.json",
        ".simplhdl-vivado-work/project.tcl",
        ".simplhdl-vivado-work/run.tcl",
        ".simplhdl-vivado-work/.simplhdl-vivado-project.json",
        ".simplhdl-vivado-work/.simplhdl-workspace.json",
    ],
)
def test_export_rejects_other_owned_sibling_vivado_outputs(tmp_path, export_project, relative):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado" / relative
    original = output.read_bytes()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert output.read_bytes() == original
    retry = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert retry.returncode == 0, retry.stderr


@pytest.mark.parametrize(
    "relative",
    [
        ".simplhdl-vivado-work/demo.runs/synth/report.txt",
        "demo.runs/synth/report.txt",
        ".simplhdl-vivado-output-runs.json",
    ],
)
def test_export_rejects_owned_sibling_generated_run_outputs(tmp_path, export_project, relative):
    tool = tmp_path / "bin/vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nfrom pathlib import Path\n"
        'Path("demo.xpr").write_text("project")\n'
        'Path("demo.runs/synth").mkdir(parents=True, exist_ok=True)\n'
        'Path("demo.runs/synth/report.txt").write_text("report")\n'
    )
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado" / relative
    original = output.read_bytes()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert output.read_bytes() == original
    retry = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert retry.returncode == 0, retry.stderr


@pytest.mark.parametrize("relative", [".simplhdl-vivado-work/demo.zip", "demo.zip", ".simplhdl-vivado-archive.json"])
def test_export_rejects_owned_sibling_vivado_archive_outputs(tmp_path, export_project, relative):
    tool = tmp_path / "bin/vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport sys\nfrom pathlib import Path\n"
        'if "archive" in sys.argv: Path("demo.zip").write_text("vendor archive")\n'
        'else: Path("demo.xpr").write_text("project")\n'
    )
    command = [sys.executable, "-m", "simplhdl", "vivado"]
    first = subprocess.run(
        [*command, "--step", "project"], cwd=tmp_path, env=export_project, text=True, capture_output=True
    )
    assert first.returncode == 0, first.stderr
    archive = subprocess.run(
        [*command, "--archive", "project"], cwd=tmp_path, env=export_project, text=True, capture_output=True
    )
    assert archive.returncode == 0, archive.stderr
    output = tmp_path / "_build/vivado" / relative
    original = output.read_bytes()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert output.read_bytes() == original


@pytest.mark.parametrize("name", ["simplhdl.log", ".simplhdl-log-owner.json"])
def test_export_rejects_owned_sibling_vivado_log_files(tmp_path, export_project, name):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    (logdir,) = (tmp_path / "_build/vivado").glob(".simplhdl-vivado-log-*")
    output = logdir / name
    original = output.read_bytes()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert output.read_bytes() == original


@pytest.mark.parametrize("name", ["core.xci", "data/init.coe", ".simplhdl-owner.json"])
def test_export_rejects_sibling_vivado_staged_inputs(tmp_path, export_project, name):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado/vivado_generator/ips/core" / name
    original = output.read_bytes()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert output.read_bytes() == original
    retry = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert retry.returncode == 0, retry.stderr


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_export_rejects_aliases_of_sibling_vivado_staged_input(tmp_path, export_project, kind):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    source = tmp_path / "_build/vivado/vivado_generator/ips/core/data/init.coe"
    alias = tmp_path / "staged-alias.zip"
    if kind == "symlink":
        alias.symlink_to(source)
    else:
        os.link(source, alias)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(alias)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert source.read_text() == alias.read_text() == "coefficients"


def test_export_protects_sibling_staging_under_symlinked_generator_directory(tmp_path, export_project):
    build = tmp_path / "_build/vivado"
    build.mkdir(parents=True)
    actual = tmp_path / "actual-generator"
    actual.mkdir()
    (build / "vivado_generator").symlink_to(actual, target_is_directory=True)
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = actual / "ips/core/data/init.coe"
    original = output.read_bytes()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert output.read_bytes() == original


def test_export_protects_owned_sibling_ip_tool_output(tmp_path, export_project):
    tool = tmp_path / "bin/vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        '(ip.parent / "generated.txt").write_text("vendor output")\n'
        'pathlib.Path("demo.xpr").write_text("project")\n'
    )
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado/vivado_generator/ips/core/generated.txt"
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert output.read_text() == "vendor output"
    retry = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert retry.returncode == 0, retry.stderr


def test_export_preflights_sibling_staging_before_generators_when_flow_directories_alias(tmp_path, export_project):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    staged = tmp_path / "_build/vivado/vivado_generator/ips/core/data/init.coe"
    assert staged.read_text() == "coefficients"
    (tmp_path / "data/init.coe").write_text("changed source")
    (tmp_path / "_build/vivado-export").symlink_to("vivado", target_is_directory=True)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(staged)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert staged.read_text() == "coefficients"
    assert (tmp_path / "data/init.coe").read_text() == "changed source"


def test_export_preflights_default_ownership_record_before_generators(tmp_path, export_project):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    build = tmp_path / "_build/vivado"
    staged = build / "vivado_generator/ips/core/data/init.coe"
    project = build / ".simplhdl-vivado-work/demo.xpr"
    marker = build / ".simplhdl-vivado-export.json"
    os.link(project, marker)
    (tmp_path / "data/init.coe").write_text("changed source")
    (tmp_path / "_build/vivado-export").symlink_to("vivado", target_is_directory=True)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export"],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert staged.read_text() == "coefficients"
    assert project.read_text() == marker.read_text() == "project"


def test_export_rechecks_sibling_output_alias_after_generators(tmp_path, export_project, monkeypatch):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    project = tmp_path / "_build/vivado/.simplhdl-vivado-work/demo.xpr"
    output = tmp_path / "later-alias.zip"
    called = tmp_path / "export-vendor-called"

    class LaterGenerator(Generator):
        priority = 0

        def run(self, context, config, project, flow, generator_dir):
            output.symlink_to(tmp_path / "_build/vivado/.simplhdl-vivado-work/demo.xpr")

    classes = {
        "simplhdl_parser": SimplHdlParser,
        "vivado_generator": VivadoGenerator,
        "later": LaterGenerator,
        "vivado-export": VivadoExportFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", export_project["PATH"])
    monkeypatch.setenv("TOOL_CALLED", str(called))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["simpl", "vivado-export", "-o", str(output)])
    assert main() == 1
    assert not called.exists()
    assert output.is_symlink() and output.read_text() == "project"
    assert project.read_text() == "project"


def test_export_rechecks_sibling_outputs_before_archive_publication(tmp_path, export_project):
    sibling = tmp_path / "_build/vivado"
    sibling.mkdir(parents=True)
    output = sibling / "demo.xpr"
    tool = tmp_path / "bin/vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport os, subprocess\nfrom pathlib import Path\n"
        'if os.environ.get("NESTED_VIVADO"):\n'
        '    Path("demo.xpr").write_text("nested project")\n'
        "else:\n"
        '    env = dict(os.environ, NESTED_VIVADO="1")\n'
        '    subprocess.run([os.environ["TEST_PYTHON"], "-m", "simplhdl", "vivado", "--step", "project"], '
        'cwd=os.environ["PROJECT_ROOT"], env=env, check=True)\n'
        '    Path("demo.xpr").write_text("export project")\n'
    )
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env={**export_project, "TEST_PYTHON": sys.executable, "PROJECT_ROOT": str(tmp_path)},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "collid" in result.stderr.lower()
    assert output.is_symlink() and output.read_text() == "nested project"
    assert (tmp_path / "data/init.coe").read_text() == "coefficients"


@pytest.mark.parametrize("kind", ["workspace", "public", "unrelated"])
def test_export_checks_sibling_vivado_outputs_through_symlinked_nested_root(tmp_path, export_project, kind):
    (tmp_path / "actual/inside").mkdir(parents=True)
    (tmp_path / "build-link").symlink_to(tmp_path / "actual/inside", target_is_directory=True)
    root = "build-link/../output"
    vivado = [sys.executable, "-m", "simplhdl", "-o", root, "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    sibling = tmp_path / root / "vivado"
    project = sibling / ".simplhdl-vivado-work/demo.xpr"
    public = sibling / "demo.xpr"
    output = project if kind == "workspace" else public if kind == "public" else sibling / "unrelated.zip"
    if kind == "unrelated":
        output.write_text("explicitly selected")
    original = output.read_bytes()
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "-o", root, "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    if kind == "unrelated":
        assert result.returncode == 0, result.stderr
        with ZipFile(output) as archive:
            assert archive.testzip() is None
    else:
        assert result.returncode != 0
        assert "collid" in result.stderr.lower()
        assert output.read_bytes() == original
    assert public.is_symlink() and public.read_text() == "project"
    retry = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert retry.returncode == 0, retry.stderr


def test_export_does_not_claim_replaced_sibling_vivado_output(tmp_path, export_project):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado/.simplhdl-vivado-work/demo.xpr"
    saved = output.with_name("saved-project.xpr")
    output.rename(saved)
    output.write_text("explicitly selected unrelated replacement")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    with ZipFile(output) as archive:
        assert archive.testzip() is None
    assert saved.read_text() == "project"


def test_export_does_not_trust_unverifiable_sibling_ownership_records(tmp_path, export_project):
    sibling = tmp_path / "_build/vivado"
    sibling.mkdir(parents=True)
    marker = sibling / ".simplhdl-vivado-scripts.json"
    marker.write_text("[]")
    output = sibling / "unrelated.zip"
    output.write_text("explicitly selected")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert marker.read_text() == "[]"
    with ZipFile(output) as archive:
        assert archive.testzip() is None


def test_export_leaves_replaced_sibling_workspace_record_untouched(tmp_path, export_project):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    sibling = tmp_path / "_build/vivado"
    marker = sibling / ".simplhdl-vivado-work/.simplhdl-workspace.json"
    original = marker.read_bytes()
    replacement = sibling / "replacement.json"
    replacement.write_bytes(original)
    os.replace(replacement, marker)
    output = sibling / "unrelated.zip"
    output.write_text("explicitly selected")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert marker.read_bytes() == original
    assert (sibling / ".simplhdl-vivado-work/demo.xpr").read_text() == "project"
    with ZipFile(output) as archive:
        assert archive.testzip() is None


def test_export_ignores_unverifiable_sibling_public_link_for_unrelated_destination(tmp_path, export_project):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    sibling = tmp_path / "_build/vivado"
    public = sibling / "demo.xpr"
    public.unlink()
    public.symlink_to(public.name)
    output = sibling / "unrelated.zip"
    output.write_text("explicitly selected")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert public.is_symlink() and os.readlink(public) == public.name
    with ZipFile(output) as archive:
        assert archive.testzip() is None


def test_export_replaces_selected_unrelated_file_inside_sibling_generator_directory(tmp_path, export_project):
    vivado = [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"]
    first = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "_build/vivado/vivado_generator/unrelated.zip"
    output.write_text("explicitly selected")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    with ZipFile(output) as archive:
        assert archive.testzip() is None
    retry = subprocess.run(vivado, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert retry.returncode == 0, retry.stderr


def test_export_allows_selected_unrelated_file_in_a_similarly_named_directory(tmp_path, export_project):
    directory = tmp_path / "_build/vivado-export/.simplhdl-vivado-export-user"
    directory.mkdir(parents=True)
    output = directory / "selected.zip"
    output.write_text("replace the selected unrelated file")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    with ZipFile(output) as archive:
        assert archive.testzip() is None


def test_export_allows_explicit_unowned_file_named_like_default_ownership_record(tmp_path, export_project):
    output = tmp_path / "_build/vivado-export/.simplhdl-vivado-export.json"
    output.parent.mkdir(parents=True)
    output.write_text("unrelated selected file")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado-export", "-o", str(output)],
        cwd=tmp_path,
        env=export_project,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    with ZipFile(output) as archive:
        assert archive.testzip() is None


def test_export_cannot_replace_an_earlier_owned_workspace_output(tmp_path, export_project):
    command = [sys.executable, "-m", "simplhdl", "vivado-export"]
    first = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    (workspace,) = (tmp_path / "_build/vivado-export").glob(".simplhdl-vivado-export-*")
    project = workspace / "demo.xpr"
    original = project.read_bytes()
    second = subprocess.run(
        [*command, "-o", str(project)], cwd=tmp_path, env=export_project, text=True, capture_output=True
    )
    assert second.returncode != 0
    assert project.read_bytes() == original


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_export_rejects_aliases_of_an_earlier_workspace_output(tmp_path, export_project, kind):
    command = [sys.executable, "-m", "simplhdl", "vivado-export"]
    first = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    (workspace,) = (tmp_path / "_build/vivado-export").glob(".simplhdl-vivado-export-*")
    project = workspace / "demo.xpr"
    alias = tmp_path / "project-alias.zip"
    if kind == "symlink":
        alias.symlink_to(project)
    else:
        os.link(project, alias)
    second = subprocess.run(
        [*command, "-o", str(alias)], cwd=tmp_path, env=export_project, text=True, capture_output=True
    )
    assert second.returncode != 0
    assert project.read_text() == alias.read_text() == "project"


@pytest.mark.parametrize("replacement", ["missing", "unrelated"])
def test_export_allows_selected_path_no_longer_owned_by_an_earlier_workspace(tmp_path, export_project, replacement):
    command = [sys.executable, "-m", "simplhdl", "vivado-export"]
    first = subprocess.run(command, cwd=tmp_path, env=export_project, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    (workspace,) = (tmp_path / "_build/vivado-export").glob(".simplhdl-vivado-export-*")
    project = workspace / "demo.xpr"
    project.rename(workspace / "saved-project.xpr")
    if replacement == "unrelated":
        project.write_text("explicitly selected replacement")
    second = subprocess.run(
        [*command, "-o", str(project)], cwd=tmp_path, env=export_project, text=True, capture_output=True
    )
    assert second.returncode == 0, second.stderr
    with ZipFile(project) as archive:
        assert archive.testzip() is None
    assert (workspace / "saved-project.xpr").read_text() == "project"


@pytest.mark.parametrize("linked", [False, True, "parent"])
def test_export_mcp_log_requires_its_run_path_and_server_session(tmp_path, export_project, monkeypatch, linked):
    import asyncio

    pytest.importorskip("mcp.server.mcpserver")
    from mcp.server.mcpserver.exceptions import ToolError

    from simplhdl_mcp.server import create_server

    monkeypatch.setenv("PATH", export_project["PATH"])
    outputdir = "_build"
    if linked == "parent":
        (tmp_path / "actual/inside").mkdir(parents=True)
        (tmp_path / "build-link").symlink_to(tmp_path / "actual/inside", target_is_directory=True)
        outputdir = "build-link/../output"
    elif linked:
        (tmp_path / "actual").mkdir()
        (tmp_path / "build-link").symlink_to(tmp_path / "actual", target_is_directory=True)
        outputdir = "build-link"
    first, second = create_server(), create_server()

    async def exercise():
        run = await first.call_tool(
            "run_flow", {"flow": "vivado-export", "project_dir": str(tmp_path), "outputdir": outputdir, "verbose": 1}
        )
        assert not run.is_error
        result = run.structured_content
        assert result["returncode"] == 0, result
        options = {
            "flow": "vivado-export",
            "project_dir": str(tmp_path),
            "outputdir": outputdir,
            "log_file": result["log_file"],
        }
        report = await first.call_tool("read_flow_log", options)
        assert "project.tcl" in report.structured_content["logs"]["simplhdl.log"]
        assert "vivado.log" in report.structured_content["unavailable_logs"]
        with pytest.raises(ToolError, match="log_file"):
            await first.call_tool("read_flow_log", {"flow": "vivado-export", "project_dir": str(tmp_path)})
        with pytest.raises(ToolError, match="no longer verifiable"):
            await second.call_tool("read_flow_log", options)

    asyncio.run(exercise())


def test_vivado_mcp_log_survives_parent_traversal_through_symlink(tmp_path, export_project, monkeypatch):
    import asyncio

    pytest.importorskip("mcp.server.mcpserver")
    from simplhdl_mcp.server import create_server

    monkeypatch.setenv("PATH", export_project["PATH"])
    (tmp_path / "actual/inside").mkdir(parents=True)
    (tmp_path / "build-link").symlink_to(tmp_path / "actual/inside", target_is_directory=True)
    server = create_server()

    async def exercise():
        run = await server.call_tool(
            "run_flow",
            {
                "flow": "vivado",
                "project_dir": str(tmp_path),
                "outputdir": "build-link/../output",
                "step": "project",
                "verbose": 1,
            },
        )
        result = run.structured_content
        assert result["returncode"] == 0, result
        report = await server.call_tool(
            "read_flow_log",
            {
                "flow": "vivado",
                "project_dir": str(tmp_path),
                "outputdir": "build-link/../output",
                "log_file": result["log_file"],
            },
        )
        assert "project.tcl" in report.structured_content["logs"]["simplhdl.log"]
        assert "vivado.log" in report.structured_content["unavailable_logs"]

    asyncio.run(exercise())
