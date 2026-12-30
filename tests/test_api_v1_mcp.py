from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import DiagnosticFailure, FileType, Flow, FlowInfo, Parser
from simplhdl.plugin.flow import FlowBase, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserBase, ParserFactory
from simplhdl.project.files import File, FileFactory, SdcFile
from simplhdl.project.fileset import Fileset
from simplhdl_mcp.server import create_server, list_flows, main as server_main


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


@pytest.mark.parametrize("preloaded", [False, True])
@pytest.mark.parametrize("legacy_collision", [False, True])
def test_duplicate_v1_plugin_registration_fails_server_startup(monkeypatch, preloaded, legacy_collision):
    pytest.importorskip("mcp.server.mcpserver")

    class First(Flow):
        pass

    class Second(Flow):
        pass

    class Legacy(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("duplicate")

        def run(self):
            pass

    entries = [
        EntryPoint(name="duplicate", value="tests:first", group="simplhdl.plugins"),
        EntryPoint(name="duplicate", value="tests:second", group="simplhdl.plugins"),
    ]
    monkeypatch.setattr(
        EntryPoint,
        "load",
        lambda entry: First if entry.value.endswith("first") else Legacy if legacy_collision else Second,
    )
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    if preloaded:
        list_flows()
    diagnostics = []
    with pytest.raises(DiagnosticFailure):
        create_server(diagnostic_sink=diagnostics.append)
    assert diagnostics[-1].identifier == "simplhdl.plugin_registration"
    assert diagnostics[-1].severity == "fatal"
    assert "duplicate" in diagnostics[-1].message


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


def test_public_file_inspection_uses_v1_type_and_library(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    source = tmp_path / "custom.dat"
    source.write_text("source")
    spec = tmp_path / "project.spec"
    spec.write_text("project")

    class TestParser(Parser):
        @staticmethod
        def register_file_types(registry):
            registry.register(FileType("custom.hdl", parents=("hdlfile",)))
            registry.register(FileType("custom.data"))

        def recognize(self, context, config, requested):
            return requested

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("sources")
                fileset.add_file(source, file_type="custom.hdl", library="custom_lib")
                fileset.add_file(tmp_path / "other.dat", file_type="custom.data", library="data_lib")

    entry = EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: [entry])
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    server = create_server()

    async def inspect(**filters):
        result = await server.call_tool(
            "list_files", {"project_dir": str(tmp_path), "projectspec": str(spec), **filters}
        )
        assert not result.is_error
        return result.structured_content["result"]

    files = asyncio.run(inspect())
    assert [(item["type"], item["library"]) for item in files] == [
        ("custom.hdl", "custom_lib"),
        ("custom.data", "data_lib"),
    ]
    assert asyncio.run(inspect(file_type="hdlfile", library="custom_lib")) == files[:1]
    assert asyncio.run(inspect(file_type="custom.data", library="data_lib")) == files[1:]
    assert asyncio.run(inspect(file_type="custom.hdl", library="other")) == []


def test_public_file_inspection_preserves_source_and_provenance(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    spec = tmp_path / "project.spec"
    spec.write_text("project")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fs = project.add_fileset("sources")
                first = fs.add_file(tmp_path / "first.rdl")
                second = fs.add_file(tmp_path / "second.rdl")
                project.relocate_file(second, path=tmp_path / "staged.rdl")
                project.add_generated_file(
                    tmp_path / "complete.sv",
                    fileset=fs,
                    file_type=None,
                    inputs=[first, second],
                    inputs_complete=True,
                    replaces=first,
                )
                project.add_generated_file(tmp_path / "partial.sv", fileset=fs, file_type=None, inputs=[second])
                project.add_generated_file(tmp_path / "unknown.sv", fileset=fs, file_type=None)

    entry = EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: [entry])
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    server = create_server()

    async def inspect(view):
        result = await server.call_tool(
            "list_files", {"project_dir": str(tmp_path), "projectspec": str(spec), "view": view}
        )
        assert not result.is_error
        return {Path(item["path"]).name: item for item in result.structured_content["result"]}

    source = asyncio.run(inspect("source"))
    assert set(source) == {"first.rdl", "second.rdl"}
    active = asyncio.run(inspect("active"))
    assert set(active) == {"staged.rdl", "complete.sv", "partial.sv", "unknown.sv"}
    assert [Path(item["path"]).name for item in active["complete.sv"]["inputs"]] == ["first.rdl", "staged.rdl"]
    assert active["complete.sv"]["inputs_complete"] is True
    assert [Path(item["path"]).name for item in active["partial.sv"]["inputs"]] == ["staged.rdl"]
    assert active["partial.sv"]["inputs_complete"] is False
    assert active["unknown.sv"]["inputs"] is None
    assert active["unknown.sv"]["inputs_complete"] is False


def test_public_file_inspection_keeps_compilation_contexts_after_coalescing(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    path = tmp_path / "design.vhd"
    path.write_text("-- design")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fs = project.add_fileset("sources")
                fs.add_file(path, library="alpha")
                fs.add_file(path, library="alpha")
                fs.add_file(path, library="beta")

    entry = EntryPoint(name="parser", value="tests:parser", group="simplhdl.plugins")
    monkeypatch.setattr(EntryPoint, "load", lambda entry: TestParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: [entry])
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    server = create_server()

    async def inspect(view):
        result = await server.call_tool(
            "list_files", {"project_dir": str(tmp_path), "projectspec": str(spec), "view": view}
        )
        assert not result.is_error
        return result.structured_content["result"]

    assert [item["library"] for item in asyncio.run(inspect("active"))] == ["alpha", "beta"]
    assert [item["library"] for item in asyncio.run(inspect("source"))] == ["alpha", "alpha", "beta"]


def test_public_file_inspection_retains_legacy_custom_type_filter(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "custom.dat"
    source.write_text("source")

    class CustomFile(File):
        pass

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            fs = Fileset("sources")
            fs.add_file(CustomFile(source))
            return fs

    entry = EntryPoint(name="legacy", value="tests:legacy", group="simplhdl.plugins")
    monkeypatch.setattr(EntryPoint, "load", lambda entry: LegacyParser)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: [entry])
    monkeypatch.setitem(FileFactory._registered_types, "customfile", CustomFile)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    server = create_server()
    result = asyncio.run(
        server.call_tool(
            "list_files", {"project_dir": str(tmp_path), "projectspec": str(spec), "file_type": "CustomFile"}
        )
    )
    assert not result.is_error
    assert [item["path"] for item in result.structured_content["result"]] == [str(source)]


def test_public_file_inspection_preserves_legacy_constraint_scope(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "constraints.sdc"
    source.write_text("# constraints")

    class ScopedSdc(SdcFile):
        pass

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return filename == spec

        def parse(self, filename, project, args):
            fs = Fileset("constraints")
            fs.add_file(FileFactory.create(source, type="ScopedSdc", scope="tb.dut"))
            return fs

    class LegacyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("legacy")

        def run(self):
            pass

    classes = {"parser": LegacyParser, "legacy": LegacyFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setitem(FileFactory._registered_types, "scopedsdc", ScopedSdc)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    server = create_server()

    async def inspect(**options):
        result = await server.call_tool(
            "list_files", {"project_dir": str(tmp_path), "projectspec": str(spec), **options}
        )
        assert not result.is_error
        return result.structured_content["result"]

    assert asyncio.run(inspect(flow="legacy"))[0]["scope"] == "tb.dut"
    assert asyncio.run(inspect())[0]["scope"] == "tb.dut"
    assert asyncio.run(inspect(view="source"))[0]["scope"] == "tb.dut"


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


@pytest.mark.parametrize("preloaded", [False, True])
def test_server_cli_reports_traceback_for_diagnostic_registration_failure(monkeypatch, capsys, preloaded):
    pytest.importorskip("mcp.server.mcpserver")

    class Broken(Flow):
        @staticmethod
        def register_diagnostics(registry):
            raise RuntimeError("diagnostic hook crashed")

    entry = EntryPoint(name="broken", value="tests:broken", group="simplhdl.plugins")
    monkeypatch.setattr(EntryPoint, "load", lambda entry: Broken)
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: [entry])
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    if preloaded:
        list_flows()

    diagnostics = []
    with pytest.raises(DiagnosticFailure) as failure:
        create_server(diagnostic_sink=diagnostics.append)
    assert isinstance(failure.value.__cause__, RuntimeError)
    assert diagnostics[-1].cause is failure.value.__cause__
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    if preloaded:
        list_flows()
    assert server_main([]) == 1
    output = capsys.readouterr().err
    assert output.count("fatal: simplhdl.") == 1
    assert "Traceback (most recent call last)" in output
    assert "register_diagnostics" in output
    assert "RuntimeError: diagnostic hook crashed" in output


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
import simplhdl.cli.info as info
from rich.console import Console
info.Console = lambda: Console(width=20, force_terminal=False)
sys.argv = ['simpl', 'info', '--files']
raise SystemExit(main())
"""
    env = os.environ.copy()
    env.pop("SIMPLHDL_CONFIG", None)
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert str(tmp_path / "top.sv") in "".join(result.stdout.split())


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
