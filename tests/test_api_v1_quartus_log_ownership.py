from __future__ import annotations

import logging
import os
import subprocess
import sys
from importlib.metadata import EntryPoint
from io import StringIO
from threading import Barrier, Event

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Generator
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.generator import GeneratorError
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.files import File
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_quartus.quartusdse.quartusdseflow import QuartusDseFlow
from simplhdl_quartus.quartusexport.quartusexportflow import QuartusExportFlow
from simplhdl_quartus.spd import QuartusGenerator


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


@pytest.mark.parametrize(
    ("reference", "alias"),
    [
        ("logicalView", "symlink"),
        ("logicalView", "hardlink"),
        ("source", "direct"),
        ("source", "symlink"),
        ("source", "hardlink"),
    ],
)
@pytest.mark.parametrize("flow", ["quartus-export", "quartus-dse"])
@pytest.mark.parametrize("linked_root", [False, True])
@pytest.mark.parametrize("parallel", [False, True])
def test_export_preserves_owned_log_newly_referenced_by_qsys(tmp_path, reference, alias, flow, linked_root, parallel):
    project = tmp_path / "project"
    project.mkdir()
    (project / "top.sv").write_text("module top; endmodule\n")
    qsys = project / "system.qsys"
    qsys.write_text("<system/>\n")
    (project / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, system.qsys]\n"
    )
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
    if linked_root:
        actual = tmp_path / "actual-build"
        actual.mkdir()
        (project / "build").symlink_to(actual, target_is_directory=True)
    options = ["--parallel-generators", "--generator-workers", "2"] if parallel else []
    command = [sys.executable, "-m", "simplhdl", "--projectspec", "project.yml", "-o", "build", *options, flow]
    first = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    log = project / "build" / flow / "simplhdl.log"
    original = log.read_bytes()
    assert original
    calls_before = calls.read_bytes()
    (project / "memory").mkdir()
    related = log if alias == "direct" else project / "memory/core.ip"
    if alias == "symlink":
        related.symlink_to(log)
    elif alias == "hardlink":
        os.link(log, related)
    qsys.write_text(
        '<parameter name="logicalView">memory/core.ip</parameter>\n'
        if reference == "logicalView"
        else f'<parameter name="source" value="{related.relative_to(project)}"/>\n'
    )

    second = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert log.read_bytes() == related.read_bytes() == original
    if alias == "symlink":
        assert related.is_symlink()
    else:
        assert os.path.samefile(related, log)
    assert calls.read_bytes() == calls_before


@pytest.mark.parametrize("reference", ["logicalView", "source"])
@pytest.mark.parametrize("stage", [False, True])
def test_export_preserves_log_needed_by_newly_generated_qsys(tmp_path, monkeypatch, caplog, reference, stage):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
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
    ]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    log = tmp_path / "build/quartus-export/simplhdl.log"
    original = log.read_bytes()
    assert original

    class QsysGenerator(Generator):
        priority = 75

        def run(self, context, config, project, flow, generator_dir):
            related = generator_dir / "core.ip"
            related.symlink_to(log)
            qsys = generator_dir / "generated.qsys"
            qsys.write_text(
                '<parameter name="logicalView">core.ip</parameter>\n'
                if reference == "logicalView"
                else '<parameter name="source" value="core.ip"/>\n'
            )
            source = project.files()[0]
            with project.edit():
                project.add_generated_file(qsys, fileset=source.fileset, file_type="quartusqsysfile", inputs=[source])

    monkeypatch.setenv("PATH", str(bindir))

    class EarlierGenerator(Generator):
        priority = 100

        def run(self, context, config, project, flow, generator_dir):
            assert log.read_bytes() == original

    classes = {
        "parser": SimplHdlParser,
        "early": EarlierGenerator,
        "late": QsysGenerator,
        "quartus-export": QuartusExportFlow,
    }
    if stage:
        classes["quartus_generator"] = QuartusGenerator
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus-export"]
    )
    result = main()
    assert log.read_bytes() == original
    assert result == 1
    if not stage:
        assert "Qsys input was not staged" in caplog.text


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize("parallel", [False, True])
@pytest.mark.parametrize("flow,flow_class", [("quartus-export", QuartusExportFlow), ("quartus-dse", QuartusDseFlow)])
def test_auxiliary_log_waits_for_all_generator_priorities(
    tmp_path, monkeypatch, fail, debug, parallel, flow, flow_class
):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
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
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow]
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    flow_dir = tmp_path / "build" / flow
    log = flow_dir / "simplhdl.log"
    marker = flow_dir / f".simplhdl-{flow}-log.json"
    original, marker_original = log.read_bytes(), marker.read_bytes()
    observed = []
    console = StringIO()
    handler = logging.StreamHandler(console)

    class FirstGenerator(Generator):
        priority = 100

        def run(self, context, config, project, flow, generator_dir):
            observed.append(log.read_bytes())
            logging.getLogger(__name__).warning("first priority message")

    class SecondGenerator(Generator):
        priority = 10

        def run(self, context, config, project, flow, generator_dir):
            observed.append(log.read_bytes())
            assert "first priority message" in console.getvalue()
            logging.getLogger(__name__).warning("second priority message")
            if fail:
                raise GeneratorError("intentional generation failure")

    classes = {"parser": SimplHdlParser, "first": FirstGenerator, "second": SecondGenerator, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    mode = ["--validate-after-each-generator"] if debug else []
    if parallel:
        mode += ["--parallel-generators", "--generator-workers", "2"]
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), *mode, flow])
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        result = main()
        assert observed == [original, original]
        if fail:
            assert result == 1
            assert log.read_bytes() == original
            assert marker.read_bytes() == marker_original
            assert "Flow file log was not written" in console.getvalue()
        else:
            assert result is None
            text = log.read_text()
            assert text.count("first priority message") == text.count("second priority message") == 1
            assert text.index("first priority message") < text.index("second priority message")
        before = log.read_bytes()
        logging.getLogger(__name__).warning("message after flow")
        assert log.read_bytes() == before
    finally:
        root.removeHandler(handler)
        handler.close()


@pytest.mark.parametrize("workers", [None, 1, 2])
def test_first_generation_failure_does_not_create_flow_log(tmp_path, monkeypatch, caplog, workers):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")

    class FailingGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            logging.getLogger(__name__).warning("first-run generator diagnostic")
            raise GeneratorError("first-run generation failed")

    classes = {"parser": SimplHdlParser, "fail": FailingGenerator, "quartus-export": QuartusExportFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    parallel = [] if workers is None else ["--parallel-generators", "--generator-workers", str(workers)]
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), *parallel, "quartus-export"]
    )
    assert main() == 1
    flow_dir = tmp_path / "build/quartus-export"
    assert not (flow_dir / "simplhdl.log").exists()
    assert not (flow_dir / ".simplhdl-quartus-export-log.json").exists()
    assert "first-run generator diagnostic" in caplog.text
    assert "Flow file log was not written" in caplog.text


@pytest.mark.parametrize("flow,flow_class", [("quartus-export", QuartusExportFlow), ("quartus-dse", QuartusDseFlow)])
def test_parallel_generator_failure_joins_peer_without_publishing_log(tmp_path, monkeypatch, caplog, flow, flow_class):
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
    first = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert first.returncode == 0, first.stderr
    flow_dir = tmp_path / "build" / flow
    log = flow_dir / "simplhdl.log"
    marker = flow_dir / f".simplhdl-{flow}-log.json"
    original, marker_original, calls_before = log.read_bytes(), marker.read_bytes(), calls.read_bytes()
    started = Barrier(2, timeout=5)
    failed = Event()
    events = []

    class Failing(Generator):
        priority = 100

        def run(self, context, config, project, info, generator_dir):
            started.wait()
            logging.getLogger(__name__).warning("parallel failure diagnostic")
            failed.set()
            raise GeneratorError("intentional parallel failure")

    class Peer(Generator):
        priority = 100

        def run(self, context, config, project, info, generator_dir):
            started.wait()
            assert failed.wait(5)
            assert log.read_bytes() == original
            logging.getLogger(__name__).warning("parallel peer joined")
            events.append("peer joined")

    class Later(Generator):
        priority = 10

        def run(self, context, config, project, info, generator_dir):
            events.append("later")

    classes = {"parser": SimplHdlParser, "a-fail": Failing, "b-peer": Peer, "later": Later, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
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
            "--parallel-generators",
            "--generator-workers",
            "2",
            flow,
        ],
    )
    assert main() == 1
    assert events == ["peer joined"]
    assert log.read_bytes() == original
    assert marker.read_bytes() == marker_original
    assert calls.read_bytes() == calls_before
    assert "parallel failure diagnostic" in caplog.text
    assert "parallel peer joined" in caplog.text
    assert "Flow file log was not written" in caplog.text
    logging.getLogger(__name__).warning("unrelated after parallel failure")
    assert log.read_bytes() == original


@pytest.mark.parametrize("flow,flow_class", [("quartus-export", QuartusExportFlow), ("quartus-dse", QuartusDseFlow)])
def test_parallel_peer_logs_are_published_in_order_after_priority_barrier(tmp_path, monkeypatch, flow, flow_class):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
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
    first = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert first.returncode == 0, first.stderr
    log = tmp_path / "build" / flow / "simplhdl.log"
    original = log.read_bytes()
    started = Barrier(2, timeout=5)
    first_logged, second_logged = Event(), Event()

    class First(Generator):
        priority = 100

        def run(self, context, config, project, info, generator_dir):
            started.wait()
            assert log.read_bytes() == original
            logging.getLogger(__name__).warning("parallel first message")
            first_logged.set()

    class Second(Generator):
        priority = 100

        def run(self, context, config, project, info, generator_dir):
            started.wait()
            assert first_logged.wait(5)
            assert log.read_bytes() == original
            logging.getLogger(__name__).warning("parallel second message")
            second_logged.set()

    class Later(Generator):
        priority = 10

        def run(self, context, config, project, info, generator_dir):
            assert second_logged.is_set()
            assert log.read_bytes() == original
            logging.getLogger(__name__).warning("later priority message")

    classes = {"parser": SimplHdlParser, "first": First, "second": Second, "later": Later, flow: flow_class}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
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
            "--parallel-generators",
            "--generator-workers",
            "2",
            flow,
        ],
    )
    assert main() is None
    text = log.read_text()
    messages = ["parallel first message", "parallel second message", "later priority message"]
    assert all(text.count(message) == 1 for message in messages)
    assert [text.index(message) for message in messages] == sorted(text.index(message) for message in messages)
