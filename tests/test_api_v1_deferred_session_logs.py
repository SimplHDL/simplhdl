from __future__ import annotations

import json
import logging
import os
import sys
from contextlib import contextmanager
from importlib.metadata import EntryPoint
from types import SimpleNamespace

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorError, GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_parser.simplhdlparser import SimplHdlParser


@pytest.mark.parametrize("outcome", ["success", "failure", "replace"])
@pytest.mark.parametrize("parallel", [False, True])
def test_deferred_session_log_is_reported_only_after_descriptor_acquisition(
    tmp_path, monkeypatch, capsys, caplog, outcome, parallel
):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv]\n")
    directory = tmp_path / "build/hybrid/session"
    directory.mkdir(parents=True)
    log = directory / "simplhdl.log"
    descriptor = os.open(log, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    os.write(descriptor, b"session-owned bytes\n")
    events = []

    class TestGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert os.pread(descriptor, 1000, 0) == b"session-owned bytes\n"
            assert not events
            logging.getLogger(__name__).warning("deferred session generator")
            if outcome == "replace":
                log.rename(directory / "held.log")
                log.write_text("unowned replacement\n")
            if outcome == "failure":
                raise GeneratorError("intentional generation failure")

    class HybridFlow(Flow):
        @staticmethod
        def _flow_log_directory(project, builddir):
            return builddir / "session"

        @staticmethod
        @contextmanager
        def _flow_log_guard(project, builddir):
            def before_log_open():
                assert os.pread(descriptor, 1000, 0) == b"session-owned bytes\n"
                events.append("checked")

            def log_opened():
                events.append("opened")

            yield SimpleNamespace(before_log_open=before_log_open, log_opened=log_opened)

        @staticmethod
        def _flow_log_acquired(path):
            assert path == log
            assert "deferred session generator" in os.pread(descriptor, 10000, 0).decode()
            events.append("acquired")

        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("flow")
            logging.getLogger(__name__).warning("deferred session flow")

    classes = {"parser": SimplHdlParser, "test_generator": TestGenerator, "hybrid": HybridFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setenv("SIMPLHDL_SESSION_LOG_FD", str(descriptor))
    monkeypatch.setenv("SIMPLHDL_PRIVATE_LOG_REPORT", "test-session")
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    options = ["--parallel-generators", "--generator-workers", "2"] if parallel else []
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), *options, "hybrid"]
    )
    try:
        result = main()
        output = capsys.readouterr().err
        if outcome != "success":
            assert result == 1
            assert events == (["checked"] if outcome == "replace" else [])
            assert os.pread(descriptor, 1000, 0) == b"session-owned bytes\n"
            assert "SIMPLHDL_PRIVATE_LOG:test-session:" not in output
            assert "Flow file log was not written" in caplog.text
            if outcome == "replace":
                assert log.read_text() == "unowned replacement\n"
                assert "Session Flow log identity changed" in caplog.text
        else:
            assert result is None
            assert events == ["checked", "opened", "acquired", "flow"]
            assert f"SIMPLHDL_PRIVATE_LOG:test-session:{json.dumps(str(log))}" in output
            text = os.pread(descriptor, 10000, 0).decode()
            assert text.startswith("session-owned bytes\n")
            assert text.count("deferred session generator") == text.count("deferred session flow") == 1
            assert text.index("deferred session generator") < text.index("deferred session flow")
    finally:
        os.close(descriptor)
