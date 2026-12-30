from __future__ import annotations

import logging
import os
import subprocess
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Generator
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.files import File
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_quartus.quartusdse.quartusdseflow import QuartusDseFlow
from simplhdl_quartus.quartusexport.quartusexportflow import QuartusExportFlow


@pytest.mark.parametrize("flow,flow_class", [("quartus-dse", QuartusDseFlow), ("quartus-export", QuartusExportFlow)])
@pytest.mark.parametrize("target", [False, True])
def test_owned_auxiliary_log_survives_repeat_without_duplicate_or_leaked_handlers(
    tmp_path, monkeypatch, flow, flow_class, target
):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\ntargets: {{smoke: '{flow}'}}\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus", "quartus_dse"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class LogGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            logging.getLogger(__name__).warning("unique auxiliary log record")

    classes = {"parser": SimplHdlParser, "log_generator": LogGenerator, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    command = ["run", "-t", "smoke"] if target else [flow]
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), *command])
    log = tmp_path / "build" / flow / "simplhdl.log"
    for _ in range(2):
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        File._cache.clear()
        Fileset._cache.clear()
        assert main() is None
        text = log.read_text()
        assert text.count("unique auxiliary log record") == 1
        logging.getLogger(__name__).warning("unrelated after flow")
        assert log.read_text() == text


@pytest.mark.parametrize("flow", ["quartus-dse", "quartus-export"])
@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_auxiliary_log_does_not_overwrite_declared_source_or_alias(tmp_path, flow, alias):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    log = tmp_path / "build" / flow / "simplhdl.log"
    log.parent.mkdir(parents=True)
    log.write_text("protected source")
    source = log if alias == "direct" else tmp_path / "protected.sv"
    if alias == "symlink":
        source.symlink_to(log)
    elif alias == "hardlink":
        os.link(log, source)
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, {source}]\n")
    env = os.environ.copy()
    env["PATH"] = str(tmp_path / "no-vendor-tools")
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert source.read_text() == log.read_text() == "protected source"


@pytest.mark.parametrize("flow", ["quartus-dse", "quartus-export"])
def test_changed_previously_owned_auxiliary_log_is_not_reused(tmp_path, flow):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus_sh", "quartus", "quartus_dse"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked\\n" >> "{calls}"\n')
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    previous_calls = calls.read_text()
    log = tmp_path / "build" / flow / "simplhdl.log"
    log.write_text("replacement user data")
    second = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert log.read_text() == "replacement user data"
    assert calls.read_text() == previous_calls


@pytest.mark.parametrize("flow", ["quartus-dse", "quartus-export"])
def test_log_without_ownership_evidence_is_preserved_even_if_it_looks_like_a_flow_log(tmp_path, flow):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    log = tmp_path / "build" / flow / "simplhdl.log"
    log.parent.mkdir(parents=True)
    original = "2026-01-01 00:00:00 - INFO:flow.py:1 - previous flow log\n"
    log.write_text(original)
    env = os.environ.copy()
    env["PATH"] = str(tmp_path / "no-vendor-tools")
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert log.read_text() == original


@pytest.mark.parametrize("flow,flow_class", [("quartus-dse", QuartusDseFlow), ("quartus-export", QuartusExportFlow)])
def test_failed_auxiliary_flow_closes_log_and_can_retry(tmp_path, monkeypatch, flow, flow_class):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus", "quartus_dse"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    tool = bindir / "quartus_sh"
    tool.write_text("#!/bin/sh\nexit 1\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    classes = {"parser": SimplHdlParser, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow])
    log = tmp_path / "build" / flow / "simplhdl.log"
    for expected in (1, None):
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        File._cache.clear()
        Fileset._cache.clear()
        assert main() == expected
        text = log.read_text()
        logging.getLogger(__name__).warning("unrelated after failed or recovered flow")
        assert log.read_text() == text
        tool.write_text("#!/bin/sh\nexit 0\n")


@pytest.mark.parametrize("alias", ["symlink", "hardlink", "regular"])
def test_export_log_record_does_not_follow_generator_created_source_alias(tmp_path, monkeypatch, alias):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    source = tmp_path / "user.json"
    source.write_text('{"user": "data"}\n')
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, user.json]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    marker = tmp_path / "build/quartus-export/.simplhdl-quartus-export-log.json"

    class AliasGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            if alias == "symlink":
                marker.symlink_to(source)
            elif alias == "hardlink":
                os.link(source, marker)
            else:
                marker.write_text('{"plugin": "simplhdl.quartus-export", "user": "data"}\n')

    classes = {"parser": SimplHdlParser, "alias": AliasGenerator, "quartus-export": QuartusExportFlow}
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
    if alias == "symlink":
        assert marker.is_symlink()
    elif alias == "hardlink":
        assert os.path.samefile(marker, source)
    else:
        assert marker.read_text() == '{"plugin": "simplhdl.quartus-export", "user": "data"}\n'
    assert source.read_text() == '{"user": "data"}\n'
