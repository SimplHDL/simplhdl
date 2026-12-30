from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from importlib.metadata import EntryPoint

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import DiagnosticFailure, Flow, FlowInfo, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl_mcp.server import create_server, main as server_main


def test_v1_extension_registers_on_public_server_with_startup_configuration(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    observed = []

    class Extension(Flow):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.startup", default_severity="warning")

        @staticmethod
        def register_mcp(server, config, diagnostics):
            observed.append((config, diagnostics.emit("example.startup", message="ready")))

            @server.tool()
            def extension_tool() -> str:
                return config["message"]

    entry = EntryPoint(name="extension", value="tests:extension", group="simplhdl.plugins")
    monkeypatch.setattr(EntryPoint, "load", lambda self: Extension)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: [entry])
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    config = tmp_path / "simplhdl.toml"
    config.write_text('[plugins.flow.extension]\nmessage = "configured"\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config))

    server = create_server()
    tools = asyncio.run(server.list_tools())
    assert {"get_project_info", "list_files", "extension_tool"} <= {tool.name for tool in tools}
    assert observed[0][0] == {"message": "configured"}
    assert (observed[0][1].identifier, observed[0][1].severity) == ("example.startup", "warning")


def test_server_and_run_use_independent_diagnostic_configuration(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    events = []

    class Plugin(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.notice", default_severity="warning")

        @staticmethod
        def register_mcp(server, config, diagnostics):
            events.append(diagnostics.emit("example.notice", message="server"))

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            events.append(context.diagnostics.emit("example.notice", message="run"))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            events.append("ran")

    classes = {"parser": Plugin, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    create_server(severity_overrides={"example.notice": "info"})
    # A CLI invocation normally runs in another process with fresh plugin registries.
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "test"])

    assert main() is None
    assert [(item.identifier, item.severity) for item in events[:2]] == [
        ("example.notice", "info"),
        ("example.notice", "warning"),
    ]
    assert events[2] == "ran"


def test_public_server_inspects_project_from_v1_parser(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    spec = tmp_path / "example.spec"
    spec.write_text("example")
    source = tmp_path / "design.sv"
    source.write_text("module design; endmodule\n")

    class TestParser(Parser):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.parsed", default_severity="warning")

        def recognize(self, context, config, requested):
            return requested.resolve() if requested else None

        def parse(self, context, config, project, spec_path):
            context.diagnostics.emit("example.parsed", message="parsed")
            with project.edit():
                project.add_fileset("sources").add_file(source)
                project.add_target("smoke", flow="test", args=["--check"], cwd=tmp_path)

    class TestFlow(Flow):
        pass

    classes = {"parser": TestParser, "test": TestFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)

    server = create_server()
    result = asyncio.run(server.call_tool("list_files", {"project_dir": str(tmp_path), "projectspec": str(spec)}))
    assert not result.is_error
    assert str(source) in str(result.structured_content or result.content)
    targets = asyncio.run(server.call_tool("list_targets", {"project_dir": str(tmp_path), "projectspec": str(spec)}))
    assert not targets.is_error
    assert targets.structured_content["default_target"] is None
    assert targets.structured_content["targets"]["smoke"]["flow"] == "test"
    assert targets.structured_content["targets"]["smoke"]["args"] == ["--check"]


@pytest.mark.parametrize("unexpected", [False, True])
def test_startup_failures_are_reported_and_stop_the_server(monkeypatch, capsys, unexpected):
    pytest.importorskip("mcp.server.mcpserver")

    class Broken(Flow):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.invalid", default_severity="error")

        @staticmethod
        def register_mcp(server, config, diagnostics):
            if unexpected:
                raise RuntimeError("hook crashed")
            diagnostics.emit("example.invalid", message="invalid startup")

    entry = EntryPoint(name="broken", value="tests:broken", group="simplhdl.plugins")
    monkeypatch.setattr(EntryPoint, "load", lambda entry: Broken)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: [entry])
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    diagnostics = []
    with pytest.raises(DiagnosticFailure) as error:
        create_server(diagnostic_sink=diagnostics.append)
    assert diagnostics[-1].identifier == ("simplhdl.plugin_error" if unexpected else "example.invalid")
    if unexpected:
        assert isinstance(error.value.__cause__, RuntimeError)
        assert diagnostics[-1].cause is error.value.__cause__

    assert server_main([]) == 1
    output = capsys.readouterr().err
    assert ("hook crashed" if unexpected else "invalid startup") in output


def test_server_cli_can_promote_startup_warning(monkeypatch, capsys):
    pytest.importorskip("mcp.server.mcpserver")

    class Plugin(Flow):
        @staticmethod
        def register_diagnostics(registry):
            registry.register("example.notice", default_severity="warning")

        @staticmethod
        def register_mcp(server, config, diagnostics):
            diagnostics.emit("example.notice", message="startup warning")

    entry = EntryPoint(name="plugin", value="tests:plugin", group="simplhdl.plugins")
    monkeypatch.setattr(EntryPoint, "load", lambda entry: Plugin)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: [entry])
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    assert server_main(["--diagnostic-severity", "example.notice=error"]) == 1
    assert "error: example.notice: startup warning" in capsys.readouterr().err


def test_core_cli_runs_with_mcp_imports_blocked(tmp_path):
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: no_mcp\nfiles:\n  - top.sv\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    script = """
import importlib.abc
import sys
class BlockMCP(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'mcp' or fullname.startswith('mcp.'):
            raise ModuleNotFoundError('MCP deliberately unavailable', name=fullname)
sys.meta_path.insert(0, BlockMCP())
from simplhdl_mcp.server import create_server
try:
    create_server()
except ImportError as exc:
    assert 'simplhdl[mcp]' in str(exc)
else:
    raise AssertionError('server unexpectedly started without MCP')
from simplhdl.__main__ import main
sys.argv = ['simpl', 'info', '--files']
raise SystemExit(main())
"""
    env = os.environ.copy()
    env.pop("SIMPLHDL_CONFIG", None)
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "top.sv" in result.stdout


def test_public_server_inspects_v1_generated_files_in_isolated_worker(tmp_path):
    pytest.importorskip("mcp.server.mcpserver")
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    (plugin_dir / "sample_plugin.py").write_text(
        """
from simplhdl.api.v1 import Parser, Generator
class SampleParser(Parser):
    def recognize(self, context, config, requested):
        return requested if requested and requested.suffix == '.sample' else None
    def parse(self, context, config, project, spec_path):
        with project.edit():
            project.add_fileset('inputs').add_file(spec_path.parent / 'input.sv')
class SampleGenerator(Generator):
    @staticmethod
    def register_diagnostics(registry):
        registry.register('sample.generated', default_severity='warning')
    def run(self, context, config, project, flow, generator_dir):
        context.diagnostics.emit('sample.generated', message='generated')
        source = project.files()[0]
        output = generator_dir / 'output.sv'
        output.write_text('module output; endmodule')
        with project.edit():
            project.add_generated_file(output, fileset=source.fileset, file_type='systemverilogfile', inputs=[source])
"""
    )
    dist = plugin_dir / "sample_plugin-1.0.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text("Name: sample-plugin\nVersion: 1.0\n")
    (dist / "entry_points.txt").write_text(
        "[simplhdl.plugins]\nsample_parser = sample_plugin:SampleParser\nsample_generator = sample_plugin:SampleGenerator\n"
    )
    (tmp_path / "project.sample").write_text("sample")
    (tmp_path / "input.sv").write_text("module input; endmodule")
    script = """
import asyncio, json
from simplhdl_mcp.server import create_server
server = create_server()
result = asyncio.run(server.call_tool('list_files', {'projectspec': 'project.sample', 'flow': 'info', 'generate': True}))
print(json.dumps(result.model_dump()))
"""
    env = os.environ.copy()
    env.pop("SIMPLHDL_CONFIG", None)
    env["PYTHONPATH"] = os.pathsep.join([str(plugin_dir), os.environ.get("PYTHONPATH", "")])
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "output.sv" in result.stdout
    assert '"generated": true' in result.stdout
