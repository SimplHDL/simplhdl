from __future__ import annotations

import sys
import os
import json
import subprocess
from importlib.metadata import EntryPoint
from zipfile import ZipFile

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileType, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_quartus.quartusdse.quartusdseflow import QuartusDseFlow
from simplhdl_quartus.quartusexport.quartusexportflow import QuartusExportFlow
from simplhdl_parser.simplhdlparser import SimplHdlParser


def test_dse_uses_generator_edits_and_specialized_type_in_shared_model(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "top.custom"
    source.write_text("module top; endmodule\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus", "quartus_dse"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s %s\\n" "{name}" "$*" >> "{calls}"\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class ModelParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("test.hdl", parents=["systemverilogfile"]))
            with project.edit():
                project.name = "demo"
                project.part = "part"
                project.top_levels = ["top"]
                project.add_fileset("inputs", library="custom").add_file(source, file_type="test.hdl")

    class Settings(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                project.defines["GENERATED"] = "1"

    classes = {"parser": ModelParser, "settings": Settings, "quartus-dse": QuartusDseFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-dse", "--num-seeds", "3"],
    )

    assert main() is None
    tcl = (tmp_path / "build/quartus-dse/project.tcl").read_text()
    assert f'SYSTEMVERILOG_FILE "{source}"' in tcl
    assert "-library custom" in tcl
    assert 'VERILOG_MACRO "GENERATED=1"' in tcl
    assert "quartus_dse --num-seeds 3 demo" in calls.read_text()


def test_dse_refuses_incomplete_compile_plan_before_vendor_tools(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    predecessor = tmp_path / "simulation.sv"
    predecessor.write_text("package p; endpackage\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus", "quartus_dse"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked" > "{calls}"\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class ModelParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.name = "demo"
                project.part = "part"
                project.top_levels = ["top"]
                project.add_fileset("inputs").add_file(predecessor, usage="simulation")

    class Output(Generator):
        def run(self, context, config, project, flow, generator_dir):
            source = project.files()[0]
            output = generator_dir / "top.sv"
            output.write_text("module top; endmodule\n")
            with project.edit():
                project.add_generated_file(
                    output,
                    file_type="systemverilogfile",
                    fileset=source.fileset,
                    usage="implementation",
                    after=[source],
                )

    classes = {"parser": ModelParser, "output": Output, "quartus-dse": QuartusDseFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-dse"]
    )

    assert main() == 1
    assert not calls.exists()


def test_export_refuses_unowned_copy_without_touching_source(tmp_path, monkeypatch):
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    (tmp_path / "constraints.sdc").write_text("# constraints\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, constraints.sdc]\n")
    destination = tmp_path / "build/quartus-export/src/top.sv"
    destination.parent.mkdir(parents=True)
    destination.write_text("user data")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked" > "{calls}"\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    classes = {"parser": SimplHdlParser, "quartus-export": QuartusExportFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-export"]
    )

    assert main() == 1
    assert destination.read_text() == "user data"
    assert source.read_text() == "module top; endmodule\n"
    assert not calls.exists()


@pytest.mark.parametrize("structure, exported", [("flat", "top.sv"), ("hierarchy", "hdl/top.sv")])
def test_export_cli_archives_model_inputs_and_refreshes_on_repeat(tmp_path, structure, exported):
    (tmp_path / "hdl").mkdir()
    source = tmp_path / "hdl/top.sv"
    source.write_text("module top; endmodule\n")
    (tmp_path / "timing.sdc").write_text("# timing\n")
    ip = tmp_path / "core.ip"
    ip.write_text("original IP")
    (tmp_path / "core").mkdir()
    (tmp_path / "core/input.hex").write_text("related input")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        "defines: {TEST: 7}\nfiles: [hdl/top.sv, timing.sdc, core.ip]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "quartus-export",
        "--structure",
        structure,
    ]
    for content in ("module top; endmodule\n", "module top; wire x; endmodule\n"):
        source.write_text(content)
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        with ZipFile(tmp_path / "build/quartus-export/demo.zip") as archive:
            assert archive.read(f"demo/src/{exported}").decode() == content
            tcl = archive.read("demo/project.tcl").decode()
            assert f'SYSTEMVERILOG_FILE "src/{exported}"' in tcl
            assert 'VERILOG_MACRO "TEST=7"' in tcl
            assert 'IP_FILE "quartus_generator/ips/core.ip"' in tcl
            assert archive.read("demo/quartus_generator/ips/core/input.hex") == b"related input"
        assert ip.read_text() == "original IP"
        assert (tmp_path / "core/input.hex").read_text() == "related input"


@pytest.mark.parametrize("name", ["project.tcl", "run.tcl", "quartus.log", "demo.zip"])
def test_export_cli_refuses_unowned_flow_outputs(tmp_path, name):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    build = tmp_path / "build/quartus-export"
    build.mkdir(parents=True)
    unowned = build / name
    unowned.write_text("user data")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for toolname in ("quartus_sh", "quartus"):
        tool = bindir / toolname
        tool.write_text(f'#!/bin/sh\nprintf "invoked" > "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-export"],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert unowned.read_text() == "user data"
    assert not calls.exists()


@pytest.mark.parametrize("flow", ["quartus-dse", "quartus-export"])
def test_named_target_runs_auxiliary_flow_in_spec_working_context(tmp_path, flow):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "top.sv").write_text("module top; endmodule\n")
    options = (
        '--num-seeds 4 --dse-file local.dse --dse-args="--effort high"'
        if flow == "quartus-dse"
        else "-o result.zip -s flat"
    )
    spec = project_dir / "project.yml"
    spec.write_text(
        f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n"
        f"targets: {{smoke: '{flow} {options}'}}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus", "quartus_dse"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "%s %s\\n" "{name}" "$*" >> "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "run",
            "-t",
            "smoke",
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    if flow == "quartus-dse":
        assert "quartus_dse --effort high --num-seeds 4 --use-dse-file local.dse demo" in calls.read_text()
    else:
        with ZipFile(project_dir / "result.zip") as archive:
            assert archive.read("result/src/top.sv") == b"module top; endmodule\n"


@pytest.mark.parametrize("flow", ["quartus-dse", "quartus-export"])
def test_auxiliary_flow_info_still_lists_inputs(tmp_path, flow):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    env = os.environ.copy()
    env.pop("SIMPLHDL_CONFIG", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "info",
            "--flow",
            flow,
            "--files",
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "top.sv" in result.stdout.replace("\n", "")


@pytest.mark.parametrize("declared", [False, True])
def test_dse_does_not_overwrite_unowned_or_declared_project_script(tmp_path, declared):
    build = tmp_path / "build/quartus-dse"
    build.mkdir(parents=True)
    script = build / "project.tcl"
    script.write_text("user data")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    files = f"[top.sv, {script}]" if declared else "[top.sv]"
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: {files}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus", "quartus_dse"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked" > "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-dse"],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert script.read_text() == "user data"
    assert not calls.exists()


def test_export_rejects_flat_name_collisions(tmp_path):
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "top.sv").write_text(folder)
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [a/top.sv, b/top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked" > "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "quartus-export",
            "--structure",
            "flat",
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert not calls.exists()
    assert (tmp_path / "a/top.sv").read_text() == "a"
    assert (tmp_path / "b/top.sv").read_text() == "b"


def test_export_rejects_archive_over_declared_source(tmp_path):
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked" > "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "quartus-export",
            "--output",
            str(source),
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert source.read_text() == "module top; endmodule\n"
    assert not calls.exists()


@pytest.mark.parametrize("flow", ["quartus-dse", "quartus-export"])
def test_auxiliary_flow_refuses_unowned_log(tmp_path, flow):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    log = tmp_path / "build" / flow / "simplhdl.log"
    log.parent.mkdir(parents=True)
    log.write_text("user data")
    env = os.environ.copy()
    env["PATH"] = str(tmp_path / "no-vendor-tools")
    env.pop("SIMPLHDL_CONFIG", None)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert log.read_text() == "user data"


@pytest.mark.parametrize("collision", ["vendor-project", "staged-input"])
@pytest.mark.parametrize("linked_root", [False, True])
def test_export_archive_does_not_replace_quartus_outputs(tmp_path, collision, linked_root):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "core.ip").write_text("original IP")
    (tmp_path / "core").mkdir()
    (tmp_path / "core/input.hex").write_text("related input")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, core.ip]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "quartus").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "quartus_sh").write_text('#!/bin/sh\nprintf "quartus project" > demo.qsf\n')
    for tool in bindir.iterdir():
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    if linked_root:
        (tmp_path / "actual-build").mkdir()
        (tmp_path / "build").symlink_to(tmp_path / "actual-build", target_is_directory=True)
    build = tmp_path / "build/quartus-export"
    target = build / ("demo.qsf" if collision == "vendor-project" else "quartus_generator/ips/core/input.hex")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "quartus-export",
            "--output",
            str(target),
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert target.read_text() == ("quartus project" if collision == "vendor-project" else "related input")
    assert (tmp_path / "core/input.hex").read_text() == "related input"


def test_export_archive_does_not_replace_generator_side_output(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    output = tmp_path / "build/quartus-export/side_generator/report.txt"

    class SideGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (generator_dir / "report.txt").write_text("generated report")

    classes = {"parser": SimplHdlParser, "side_generator": SideGenerator, "quartus-export": QuartusExportFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-export", "--output", str(output)],
    )
    assert main() == 1
    assert output.read_text() == "generated report"


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_export_rerun_does_not_replace_previous_vendor_side_output(tmp_path, alias):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "quartus").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "quartus_sh").write_text(
        '#!/bin/sh\nif [ "$2" = project.tcl ]; then printf "vendor report" > report.rpt; fi\n'
    )
    for tool in bindir.iterdir():
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "quartus-export",
    ]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    report = tmp_path / "build/quartus-export/report.rpt"
    assert report.read_text() == "vendor report"
    output = report if alias == "direct" else tmp_path / "report-alias"
    if alias == "symlink":
        output.symlink_to(report)
    elif alias == "hardlink":
        os.link(report, output)
    second = subprocess.run([*command, "--output", str(output)], cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert report.read_text() == output.read_text() == "vendor report"


def test_export_archive_does_not_replace_generator_shared_flow_output(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    output = tmp_path / "build/quartus-export/shared-report.txt"

    class SideGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            (flow.build_dir / "shared-report.txt").write_text("generated report")

    classes = {"parser": SimplHdlParser, "side_generator": SideGenerator, "quartus-export": QuartusExportFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-export", "--output", str(output)],
    )
    assert main() == 1
    assert output.read_text() == "generated report"


def test_export_archive_does_not_replace_external_generator_output(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    output = tmp_path / "external-report.txt"

    class SideGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            output.write_text("generated report")

    classes = {"parser": SimplHdlParser, "side_generator": SideGenerator, "quartus-export": QuartusExportFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-export", "--output", str(output)],
    )
    assert main() == 1
    assert output.read_text() == "generated report"


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_export_archive_does_not_replace_related_source_alias(tmp_path, alias):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "core.ip").write_text("IP")
    (tmp_path / "core").mkdir()
    related = tmp_path / "core/input.hex"
    related.write_text("related input")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, core.ip]\n")
    output = related if alias == "direct" else tmp_path / "archive-alias"
    if alias == "symlink":
        output.symlink_to(related)
    elif alias == "hardlink":
        os.link(related, output)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "--projectspec",
            str(spec),
            "-o",
            str(tmp_path / "build"),
            "quartus-export",
            "--output",
            str(output),
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert related.read_text() == "related input"
    assert output.read_text() == "related input"


@pytest.mark.parametrize("inside_build", [False, True])
def test_export_explicit_nonconflicting_archive_can_replace_existing_file(tmp_path, inside_build):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    actual = tmp_path / "actual-build"
    (actual / "quartus-export").mkdir(parents=True)
    output_root = tmp_path / "build"
    output_root.symlink_to(actual, target_is_directory=True)
    output = (output_root / "quartus-export/custom.zip") if inside_build else tmp_path / "custom.zip"
    output.write_text("previous file")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(output_root),
        "quartus-export",
        "--output",
        str(output),
    ]
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        with ZipFile(output) as archive:
            assert archive.read("custom/src/top.sv") == b"module top; endmodule\n"
    assert output_root.is_symlink()


def test_export_archive_does_not_replace_external_vendor_output(tmp_path):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    output = tmp_path / "vendor-report.txt"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "quartus").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "quartus_sh").write_text(
        f'#!/bin/sh\nif [ "$2" = project.tcl ]; then printf "vendor report" > "{output}"; fi\n'
    )
    for tool in bindir.iterdir():
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "quartus-export",
        "--output",
        str(output),
    ]
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert result.returncode != 0
        assert output.read_text() == "vendor report"


def test_export_uses_generator_updated_project_name_for_default_archive(tmp_path, monkeypatch):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: before\npart: device\ntop: top\nfiles: [top.sv]\n")
    build = tmp_path / "build/quartus-export"
    build.mkdir(parents=True)
    (build / "before.zip").write_text("unrelated existing file")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class RenameGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            with project.edit():
                project.name = "after"

    classes = {"parser": SimplHdlParser, "rename": RenameGenerator, "quartus-export": QuartusExportFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-export"]
    )
    assert main() is None
    assert (build / "before.zip").read_text() == "unrelated existing file"
    with ZipFile(build / "after.zip") as archive:
        assert archive.read("after/src/top.sv") == b"module top; endmodule\n"


@pytest.mark.parametrize("preexisting", [True, False])
@pytest.mark.parametrize("linked_root", [False, True])
@pytest.mark.parametrize("with_ip", [False, True])
def test_export_explicit_archive_in_generator_directory_is_repeatable(tmp_path, preexisting, linked_root, with_ip):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    if with_ip:
        (tmp_path / "core.ip").write_text("original IP")
        (tmp_path / "core").mkdir()
        (tmp_path / "core/input.hex").write_text("related input")
    files = "[top.sv, core.ip]" if with_ip else "[top.sv]"
    spec.write_text(f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: {files}\n")
    output_root = tmp_path / "build"
    if linked_root:
        (tmp_path / "actual-build").mkdir()
        output_root.symlink_to(tmp_path / "actual-build", target_is_directory=True)
    generator_dir = output_root / "quartus-export/quartus_generator"
    generator_dir.mkdir(parents=True)
    archive_path = generator_dir / "previous.zip"
    sibling = generator_dir / "unrelated.txt"
    sibling.write_text("keep this")
    if preexisting:
        archive_path.write_text("previous unrelated data")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        if with_ip and name == "quartus_sh":
            generated = generator_dir / "ips/core/vendor.generated"
            tool.write_text(f'#!/bin/sh\nprintf "vendor output" > "{generated}"\n')
        else:
            tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(output_root),
        "quartus-export",
        "--output",
        str(archive_path),
    ]
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        with ZipFile(archive_path) as archive:
            assert archive.read("previous/src/top.sv") == b"module top; endmodule\n"
        assert sibling.read_text() == "keep this"
        if with_ip:
            assert (tmp_path / "core.ip").read_text() == "original IP"
            assert (tmp_path / "core/input.hex").read_text() == "related input"
            assert (generator_dir / "ips/core/vendor.generated").read_text() == "vendor output"
    if linked_root:
        assert output_root.is_symlink()


@pytest.mark.parametrize("collision", ["vendor-project", "staged-input"])
@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
@pytest.mark.parametrize("linked_root", [False, True])
def test_export_preserves_recorded_quartus_outputs_and_aliases(tmp_path, collision, alias, linked_root):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "core.ip").write_text("original IP")
    (tmp_path / "core").mkdir()
    (tmp_path / "core/input.hex").write_text("related input")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, core.ip]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "quartus").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "quartus_sh").write_text(
        '#!/bin/sh\nif [ "$2" = project.tcl ]; then printf "quartus project" > demo.qsf; fi\n'
    )
    for tool in bindir.iterdir():
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    output_root = tmp_path / "build"
    if linked_root:
        (tmp_path / "actual-build").mkdir()
        output_root.symlink_to(tmp_path / "actual-build", target_is_directory=True)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(output_root), "quartus-export"]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    build = output_root / "quartus-export"
    original = build / ("demo.qsf" if collision == "vendor-project" else "quartus_generator/ips/core/input.hex")
    expected = "quartus project" if collision == "vendor-project" else "related input"
    assert original.read_text() == expected
    target = original if alias == "direct" else tmp_path / "archive-alias"
    if alias == "symlink":
        target.symlink_to(original)
    elif alias == "hardlink":
        os.link(original, target)
    second = subprocess.run([*command, "--output", str(target)], cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert target.read_text() == original.read_text() == expected
    assert (tmp_path / "core/input.hex").read_text() == "related input"
    if linked_root:
        assert output_root.is_symlink()


@pytest.mark.parametrize("external", [False, True])
def test_export_retry_keeps_generator_output_protected_after_rejection(tmp_path, monkeypatch, external):
    from simplhdl.project.files import File
    from simplhdl.project.fileset import Fileset

    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    output = tmp_path / ("external-report.txt" if external else "build/quartus-export/side_generator/report.txt")

    class SideGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            if not output.exists():
                output.write_text("generated report")

    classes = {"parser": SimplHdlParser, "side_generator": SideGenerator, "quartus-export": QuartusExportFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-export", "--output", str(output)],
    )
    for _ in range(2):
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        File._cache.clear()
        Fileset._cache.clear()
        assert main() == 1
        assert output.read_text() == "generated report"


@pytest.mark.parametrize("workers", [None, 1, 2])
@pytest.mark.parametrize("flow", ["quartus-export", "quartus-dse"])
def test_qsys_export_repeats_with_relative_project_output_root(tmp_path, workers, flow):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    qsys = tmp_path / "system.qsys"
    qsys.write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus", "quartus_dse"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    parallel = [] if workers is None else ["--parallel-generators", "--generator-workers", str(workers)]
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", *parallel, flow]
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        if flow == "quartus-export":
            with ZipFile(tmp_path / "build/quartus-export/demo.zip") as archive:
                assert archive.read("demo/src/top.sv") == b"module top; endmodule\n"
        else:
            assert (tmp_path / "build/quartus-dse/project.tcl").is_file()
        assert (tmp_path / "build" / flow / "quartus_generator/qsys/system/system.qsys").read_text() == "<system/>\n"
        assert qsys.read_text() == "<system/>\n"


@pytest.mark.parametrize("linked_root", [False, True])
@pytest.mark.parametrize("archive_mode", ["default", "project", "external"])
def test_qsys_export_keeps_related_inputs_and_omits_verified_previous_outputs(tmp_path, linked_root, archive_mode):
    project = tmp_path / "project"
    project.mkdir()
    (project / "top.sv").write_text("module top; endmodule\n")
    qsys = project / "system.qsys"
    qsys.write_text('<parameter name="logicalView">build/inputs/core.ip</parameter>\n')
    (project / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    output_root = project / "build"
    if linked_root:
        actual = tmp_path / "actual-build"
        actual.mkdir()
        output_root.symlink_to(actual, target_is_directory=True)
    (output_root / "inputs").mkdir(parents=True)
    (output_root / "inputs/core.ip").write_text("related IP")
    (output_root / "inputs/memory.hex").write_text("related memory")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    if archive_mode == "project":
        command.extend(["--output", "release.zip"])
        archive_path = project / "release.zip"
    elif archive_mode == "external":
        archive_path = tmp_path / "release.zip"
        archive_path.write_text("replace this unrelated file")
        command.extend(["--output", str(archive_path)])
    else:
        archive_path = output_root / "quartus-export/demo.zip"
    for _ in range(3):
        result = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        with ZipFile(archive_path) as archive:
            assert archive.read(f"{archive_path.stem}/src/top.sv") == b"module top; endmodule\n"
        stage = output_root / "quartus-export/quartus_generator/qsys/system"
        assert (stage / "build/inputs/core.ip").read_text() == "related IP"
        assert (stage / "build/inputs/memory.hex").read_text() == "related memory"
        assert not (stage / "build/quartus-export/.simplhdl-quartus-export.json").exists()
        assert not (stage / "build/quartus-export/demo.zip").exists()
        if archive_mode == "project":
            assert not (stage / "release.zip").exists()
        assert (output_root / "inputs/core.ip").read_text() == "related IP"
        assert (output_root / "inputs/memory.hex").read_text() == "related memory"
        assert qsys.read_text() == '<parameter name="logicalView">build/inputs/core.ip</parameter>\n'
    if linked_root:
        assert output_root.is_symlink()


def test_qsys_export_does_not_trust_unowned_lookalike_record(tmp_path):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "system.qsys").write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    flow_dir = tmp_path / "build/quartus-export"
    flow_dir.mkdir(parents=True)
    unrelated = flow_dir / "user.txt"
    unrelated.write_text("user data")
    stat = unrelated.stat()
    marker = flow_dir / ".simplhdl-quartus-export.json"
    original = json.dumps(
        {
            "plugin": "simplhdl.quartus-export",
            "files": {str(unrelated): [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]},
        }
    )
    marker.write_text(original)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked" > "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert result.returncode != 0
        assert marker.read_text() == original
        assert unrelated.read_text() == "user data"
        assert not calls.exists()


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
@pytest.mark.parametrize("protected_name", [".simplhdl-quartus-export.json", "src/top.sv"])
def test_qsys_export_does_not_exempt_declared_output_or_alias(tmp_path, alias, protected_name):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "system.qsys").write_text("<system/>\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    protected = tmp_path / "build/quartus-export" / protected_name
    original = protected.read_bytes()
    source = protected if alias == "direct" else tmp_path / f"declared{protected.suffix}"
    if alias == "symlink":
        source.symlink_to(protected)
    elif alias == "hardlink":
        os.link(protected, source)
    spec.write_text(f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys, {source}]\n")
    second = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert protected.read_bytes() == source.read_bytes() == original
    if alias == "symlink":
        assert source.is_symlink()


@pytest.mark.parametrize("linked_root", [False, True])
def test_qsys_related_ip_takes_precedence_over_previous_export_output(tmp_path, linked_root):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    qsys = tmp_path / "system.qsys"
    qsys.write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    output_root = tmp_path / "build"
    if linked_root:
        (tmp_path / "actual-build").mkdir()
        output_root.symlink_to(tmp_path / "actual-build", target_is_directory=True)
    (output_root / "inputs").mkdir(parents=True)
    output = output_root / "inputs/core.ip"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        "project.yml",
        "-o",
        "build",
        "quartus-export",
        "--output",
        str(output),
    ]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    original = output.read_bytes()
    qsys.write_text('<parameter name="logicalView">build/inputs/core.ip</parameter>\n')
    second = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert output.read_bytes() == original
    staged = output_root / "quartus-export/quartus_generator/qsys/system/build/inputs/core.ip"
    assert staged.read_bytes() == original
    if linked_root:
        assert output_root.is_symlink()


def test_qsys_export_can_retry_after_rejected_archive_collision(tmp_path):
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    (tmp_path / "system.qsys").write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    rejected = subprocess.run(
        [*command, "--output", str(source)], cwd=tmp_path, env=env, text=True, capture_output=True
    )
    assert rejected.returncode != 0
    assert source.read_text() == "module top; endmodule\n"
    retried = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert retried.returncode == 0, retried.stderr
    with ZipFile(tmp_path / "build/quartus-export/demo.zip") as archive:
        assert archive.read("demo/src/top.sv") == b"module top; endmodule\n"
    assert source.read_text() == "module top; endmodule\n"


@pytest.mark.parametrize("name", [".simplhdl-quartus-export.json", "src/top.sv"])
def test_qsys_export_preserves_modified_previous_output(tmp_path, name):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "system.qsys").write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for toolname in ("quartus_sh", "quartus"):
        tool = bindir / toolname
        tool.write_text(f'#!/bin/sh\nprintf "invoked\\n" >> "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    target = tmp_path / "build/quartus-export" / name
    updated = target.read_text() + "\nuser edit\n"
    target.write_text(updated)
    previous_calls = calls.read_text()
    for _ in range(2):
        retry = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert retry.returncode != 0
        assert target.read_text() == updated
        assert calls.read_text() == previous_calls


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
@pytest.mark.parametrize("variable_prefix", [False, True])
def test_qsys_generic_file_reference_takes_precedence_over_previous_export_output(tmp_path, alias, variable_prefix):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    qsys = tmp_path / "system.qsys"
    qsys.write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "build/quartus-export/src/top.sv"
    before = output.stat().st_mtime_ns
    reference = output if alias == "direct" else tmp_path / "qsys-related.sv"
    if alias == "symlink":
        reference.symlink_to(output)
    elif alias == "hardlink":
        os.link(output, reference)
    relative = reference.relative_to(tmp_path)
    value = f"$PROJECT_DIR/{'/'.join(relative.parts[-2:])}" if variable_prefix else str(relative)
    qsys.write_text(f'<parameter name="source" value="{value}"/>\n')
    second = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    staged = tmp_path / "build/quartus-export/quartus_generator/qsys/system" / relative
    assert staged.read_text() == output.read_text() == "module top; endmodule\n"
    assert output.stat().st_mtime_ns == before
    if alias == "symlink":
        assert reference.is_symlink()


def test_qsys_export_reuses_previous_log_ownership_format(tmp_path):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "system.qsys").write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    marker = tmp_path / "build/quartus-export/.simplhdl-quartus-export-log.json"
    previous_format = json.loads(marker.read_text())
    previous_format.pop("export_record")
    marker.write_text(json.dumps(previous_format))
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        with ZipFile(tmp_path / "build/quartus-export/demo.zip") as archive:
            assert archive.read("demo/src/top.sv") == b"module top; endmodule\n"


def test_qsys_export_does_not_adopt_record_replaced_after_previous_log(tmp_path):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "system.qsys").write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked\\n" >> "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    flow_dir = tmp_path / "build/quartus-export"
    log_marker = flow_dir / ".simplhdl-quartus-export-log.json"
    previous_format = json.loads(log_marker.read_text())
    previous_format.pop("export_record")
    log_marker.write_text(json.dumps(previous_format))
    unrelated = flow_dir / "user.txt"
    unrelated.write_text("user data")
    stat = unrelated.stat()
    marker = flow_dir / ".simplhdl-quartus-export.json"
    original = json.dumps(
        {
            "plugin": "simplhdl.quartus-export",
            "files": {str(unrelated): [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]},
        }
    )
    marker.write_text(original)
    previous_calls = calls.read_text()
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert result.returncode != 0
        assert marker.read_text() == original
        assert unrelated.read_text() == "user data"
        assert calls.read_text() == previous_calls


def test_qsys_export_does_not_adopt_added_file_in_legacy_record(tmp_path):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "system.qsys").write_text("<system/>\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked\\n" >> "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr

    flow_dir = tmp_path / "build/quartus-export"
    log_marker = flow_dir / ".simplhdl-quartus-export-log.json"
    legacy = json.loads(log_marker.read_text())
    legacy.pop("export_record")
    log_marker.write_text(json.dumps(legacy))
    unrelated = flow_dir / "src/other.sv"
    unrelated.write_text("unrelated user data")
    stat = unrelated.stat()
    marker = flow_dir / ".simplhdl-quartus-export.json"
    record = json.loads(marker.read_text())
    record["files"][str(unrelated)] = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
    marker.write_text(json.dumps(record))
    (tmp_path / "other.sv").write_text("module other; endmodule\n")
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, other.sv, system.qsys]\n")
    previous_calls = calls.read_text()
    result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert unrelated.read_text() == "unrelated user data"
    assert calls.read_text() == previous_calls


@pytest.mark.parametrize("replacement", ["symlink", "hardlink", "regular"])
def test_export_preserves_record_replaced_during_quartus_invocation(tmp_path, replacement):
    source = tmp_path / "top.sv"
    source.write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    marker = tmp_path / "build/quartus-export/.simplhdl-quartus-export.json"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "quartus"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    if replacement == "symlink":
        replace = f'/bin/ln -s "{source}" "{marker}"'
    elif replacement == "hardlink":
        replace = f'/bin/ln "{source}" "{marker}"'
    else:
        replace = f'printf "user record" > "{marker}"'
    tool = bindir / "quartus_sh"
    tool.write_text(f'#!/bin/sh\n/bin/rm "{marker}"\n{replace}\n')
    tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert source.read_text() == "module top; endmodule\n"
    if replacement == "symlink":
        assert marker.is_symlink()
    elif replacement == "hardlink":
        assert os.path.samefile(marker, source)
    else:
        assert marker.read_text() == "user record"


def test_qsys_export_retries_after_failed_tool_and_removed_related_file(tmp_path):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "system.qsys").write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    related = tmp_path / "memory/input.hex"
    related.parent.mkdir()
    related.write_text("01\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text(f"#!/bin/sh\nexit {1 if name == 'quartus_sh' else 0}\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode != 0
    related.unlink()
    (bindir / "quartus_sh").write_text("#!/bin/sh\nexit 0\n")
    for _ in range(2):
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        with ZipFile(tmp_path / "build/quartus-export/demo.zip") as archive:
            assert archive.read("demo/src/top.sv") == b"module top; endmodule\n"


@pytest.mark.parametrize("change", ["replace", "add-file"])
def test_qsys_retry_preserves_changed_staging_directory(tmp_path, change):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "system.qsys").write_text("<system/>\n")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
    related = tmp_path / "memory/input.hex"
    related.parent.mkdir()
    related.write_text("01\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text(f"#!/bin/sh\nexit {1 if name == 'quartus_sh' else 0}\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", "quartus-export"]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode != 0
    stage = tmp_path / "build/quartus-export/quartus_generator/qsys/system/memory"
    if change == "replace":
        stage.rename(tmp_path / "saved-stage")
        stage.mkdir()
    unowned = stage / "user.txt"
    unowned.write_text("user data")
    related.unlink()
    (bindir / "quartus_sh").write_text("#!/bin/sh\nexit 0\n")
    result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert "Unknown ownership" in result.stderr
    assert unowned.read_text() == "user data"
