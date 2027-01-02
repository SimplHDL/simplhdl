from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from weakref import WeakValueDictionary

import pytest

from simplhdl.api.v1 import Generator as V1Generator
from simplhdl.plugin import FlowBase, GeneratorBase, ParserBase
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.files import File, FileFactory, SystemVerilogFile
from simplhdl.project.fileset import Fileset
from simplhdl.project.attributes import Target
from simplhdl_mcp.context import (
    build_flow_cli_args,
    build_server_instructions,
    ensure_plugins_loaded,
    load_project,
    reset_project_state,
    serialize_files,
)
from simplhdl_mcp.server import (
    create_server,
    get_fileset_tree,
    get_project_info,
    get_skill,
    list_files,
    list_flows,
    list_plugins,
    list_targets,
    main,
    parse_mcp_args,
    project_spec_skill_resource,
    read_flow_log,
    run_flow,
)

pytestmark = pytest.mark.skipif(sys.version_info < (3, 10), reason="MCP server requires Python 3.10+")

REPO_ROOT = Path(__file__).resolve().parent.parent
ALU_SYN_DIR = REPO_ROOT / "examples" / "hdl" / "alu" / "syn"
ALU_UVM_DIR = REPO_ROOT / "examples" / "hdl" / "alu" / "sim" / "uvm" / "testcases" / "test_add"


@pytest.mark.parametrize("stale", [False, True])
def test_vivado_mcp_returns_current_invocation_logs(tmp_path, monkeypatch, stale):
    (tmp_path / "core.xci").write_text("<component/>")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n"
    )
    tool = tmp_path / "bin/vivado"
    tool.parent.mkdir()
    tool.write_text('#!/bin/sh\necho "CURRENT-VIVADO-MESSAGE" > vivado.log\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")
    old = tmp_path / "_build/vivado/simplhdl.log"
    if stale:
        old.parent.mkdir(parents=True)
        old.write_text("STALE-USER-DATA")

    result = asyncio.run(run_flow(flow="vivado", project_dir=str(tmp_path), step="project", verbose=1))

    assert result["returncode"] == 0, result
    assert result["log_file"] is not None
    assert "project.tcl" in Path(result["log_file"]).read_text()
    with pytest.raises(ValueError, match="log_file"):
        read_flow_log(flow="vivado", project_dir=str(tmp_path))
    report = read_flow_log(flow="vivado", project_dir=str(tmp_path), log_file=result["log_file"])
    logs = report["logs"]
    assert "project.tcl" in logs["simplhdl.log"]
    assert "vivado.log" not in logs
    assert "vivado.log" in report["unavailable_logs"]
    if stale:
        assert old.read_text() == "STALE-USER-DATA"


def test_vivado_mcp_reports_only_the_log_acquired_by_each_run(tmp_path, monkeypatch):
    (tmp_path / "core.xci").write_text("<component/>")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: demo\npart: device\nfiles: [core.xci]\n")
    tool = tmp_path / "bin/vivado"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho failure > vivado.log\nexit 1\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")

    failed = asyncio.run(run_flow("vivado", project_dir=str(tmp_path), step="project", verbose=1))
    assert failed["returncode"] != 0
    assert failed["log_file"] is not None
    assert "simplhdl.log" in read_flow_log("vivado", project_dir=str(tmp_path), log_file=failed["log_file"])["logs"]
    early = asyncio.run(run_flow("vivado", project_dir=str(tmp_path), projectspec="missing.yml", step="project"))
    assert early["returncode"] != 0
    assert early["log_file"] is None
    tool.write_text("#!/bin/sh\necho success > vivado.log\n")
    retry = asyncio.run(run_flow("vivado", project_dir=str(tmp_path), step="project", verbose=1))
    assert retry["returncode"] == 0, retry
    assert retry["log_file"] != failed["log_file"]


@pytest.mark.parametrize(
    "replacement", ["log", "marker", "symlink", "hardlink", "outside", "root-symlink", "dir-symlink", "modified"]
)
def test_vivado_mcp_rejects_unverified_log_paths(tmp_path, monkeypatch, replacement):
    (tmp_path / "core.xci").write_text("<component/>")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: demo\npart: device\nfiles: [core.xci]\n")
    tool = tmp_path / "bin/vivado"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")
    result = asyncio.run(run_flow("vivado", project_dir=str(tmp_path), step="project"))
    assert result["returncode"] == 0
    log = Path(result["log_file"])
    if replacement == "outside":
        log = tmp_path / "unrelated.log"
        log.write_text("private user data")
    elif replacement == "marker":
        marker = log.parent / ".simplhdl-log-owner.json"
        other = tmp_path / "other.json"
        other.write_bytes(marker.read_bytes())
        os.replace(other, marker)
    elif replacement == "log":
        other = tmp_path / "replacement.log"
        other.write_bytes(log.read_bytes())
        os.replace(other, log)
    elif replacement == "symlink":
        other = tmp_path / "unrelated.log"
        other.write_text("private user data")
        log.unlink()
        log.symlink_to(other)
    elif replacement == "root-symlink":
        build = log.parent.parent
        moved = tmp_path / "moved-build"
        os.rename(build, moved)
        build.symlink_to(moved, target_is_directory=True)
    elif replacement == "dir-symlink":
        directory = log.parent
        moved = tmp_path / "moved-log"
        os.rename(directory, moved)
        directory.symlink_to(moved, target_is_directory=True)
    elif replacement == "modified":
        log.write_text("unowned replacement contents")
    else:
        os.link(log, tmp_path / "unrelated.log")

    with pytest.raises(ValueError, match="log_file"):
        read_flow_log("vivado", project_dir=str(tmp_path), log_file=str(log))


def test_vivado_mcp_rejects_fabricated_log_ownership(tmp_path):
    build = tmp_path / "_build/vivado"
    forged = build / ".simplhdl-vivado-log-fabricated"
    forged.mkdir(parents=True)
    log = forged / "simplhdl.log"
    log.write_text("unowned data")
    marker = forged / ".simplhdl-log-owner.json"

    def identity(path):
        info = path.stat()
        return [info.st_dev, info.st_ino]

    with marker.open("w") as stream:
        info = os.fstat(stream.fileno())
        json.dump(
            {
                "root": identity(build),
                "directory": identity(forged),
                "log": identity(log),
                "marker": [info.st_dev, info.st_ino],
            },
            stream,
        )

    with pytest.raises(ValueError, match="log_file"):
        read_flow_log("vivado", project_dir=str(tmp_path), log_file=str(log))


def test_vivado_mcp_isolated_overlapping_runs_keep_their_own_log_paths(tmp_path, monkeypatch):
    (tmp_path / "core.xci").write_text("<component/>")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: demo\npart: device\nfiles: [core.xci]\n")
    tool = tmp_path / "bin/vivado"
    tool.parent.mkdir()
    barrier = tmp_path / "barrier"
    barrier.mkdir()
    tool.write_text(
        '#!/bin/sh\nname=$(basename "$(dirname "$(dirname "$PWD")")")\n'
        'touch "$BARRIER/$name"\n'
        'i=0\nwhile ! test -f "$BARRIER/build-a" || ! test -f "$BARRIER/build-b"; do\n'
        '  i=$((i + 1)); if test "$i" -gt 500; then exit 2; fi; sleep 0.02\ndone\n'
        'echo "$name" > vivado.log\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("BARRIER", str(barrier))

    async def both():
        return await asyncio.gather(
            run_flow("vivado", project_dir=str(tmp_path), outputdir="build-a", step="project", verbose=1),
            run_flow("vivado", project_dir=str(tmp_path), outputdir="build-b", step="project", verbose=1),
        )

    a, b = asyncio.run(both())
    assert a["returncode"] == b["returncode"] == 0, (a, b)
    assert a["log_file"] != b["log_file"]
    for output, result in [("build-a", a), ("build-b", b)]:
        report = read_flow_log("vivado", project_dir=str(tmp_path), outputdir=output, log_file=result["log_file"])
        assert "project.tcl" in report["logs"]["simplhdl.log"]
        with pytest.raises(ValueError, match="log_file"):
            read_flow_log(
                "vivado",
                project_dir=str(tmp_path),
                outputdir=output,
                log_file=(b if output == "build-a" else a)["log_file"],
            )


def test_vivado_mcp_log_path_expires_on_restart_with_symlinked_output(tmp_path, monkeypatch):
    (tmp_path / "core.xci").write_text("<component/>")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: demo\npart: device\nfiles: [core.xci]\n")
    tool = tmp_path / "bin/vivado"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho vendor > vivado.log\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")
    (tmp_path / "actual").mkdir()
    (tmp_path / "build").symlink_to(tmp_path / "actual", target_is_directory=True)
    result = asyncio.run(run_flow("vivado", project_dir=str(tmp_path), outputdir="build", step="project", verbose=1))
    assert result["returncode"] == 0, result
    report = read_flow_log("vivado", project_dir=str(tmp_path), outputdir="build", log_file=result["log_file"])
    assert "project.tcl" in report["logs"]["simplhdl.log"]
    code = (
        "import json, sys\nfrom simplhdl_mcp.server import read_flow_log\n"
        "print(json.dumps(read_flow_log('vivado', project_dir=sys.argv[1], outputdir='build', log_file=sys.argv[2])))\n"
    )
    restarted = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path), result["log_file"]], capture_output=True, text=True
    )
    assert restarted.returncode != 0
    assert "no longer verifiable" in restarted.stderr


def test_vivado_log_records_are_scoped_to_the_mcp_server(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    from mcp.server.mcpserver.exceptions import ToolError

    (tmp_path / "core.xci").write_text("<component/>")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: demo\npart: device\nfiles: [core.xci]\n")
    tool = tmp_path / "bin/vivado"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho vendor > vivado.log\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")
    first, second = create_server(), create_server()

    async def exercise():
        run = await first.call_tool(
            "run_flow", {"flow": "vivado", "project_dir": str(tmp_path), "step": "project", "verbose": 1}
        )
        assert not run.is_error
        result = run.structured_content
        assert result["returncode"] == 0
        options = {"flow": "vivado", "project_dir": str(tmp_path), "log_file": result["log_file"]}
        own = await first.call_tool("read_flow_log", options)
        assert not own.is_error
        assert "project.tcl" in own.structured_content["logs"]["simplhdl.log"]
        with pytest.raises(ToolError, match="no longer verifiable"):
            await second.call_tool("read_flow_log", options)

    asyncio.run(exercise())


def test_vivado_old_run_log_expires_from_the_bounded_session(tmp_path, monkeypatch):
    (tmp_path / "core.xci").write_text("<component/>")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: demo\npart: device\nfiles: [core.xci]\n")
    tool = tmp_path / "bin/vivado"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho vendor > vivado.log\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")

    async def runs():
        return [await run_flow("vivado", project_dir=str(tmp_path), step="project") for _ in range(33)]

    results = asyncio.run(runs())
    assert all(result["returncode"] == 0 for result in results)
    with pytest.raises(ValueError, match="no longer verifiable"):
        read_flow_log("vivado", project_dir=str(tmp_path), log_file=results[0]["log_file"])
    assert (
        "simplhdl.log" in read_flow_log("vivado", project_dir=str(tmp_path), log_file=results[-1]["log_file"])["logs"]
    )


def test_vivado_mcp_does_not_open_a_session_log_that_aliases_a_declared_source(tmp_path, monkeypatch):
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / "source_guard.py").write_text(
        "import os\nfrom pathlib import Path\nfrom simplhdl.api.v1 import Parser\n"
        "class GuardParser(Parser):\n"
        " def recognize(self, context, config, requested):\n"
        "  return requested.resolve() if requested and requested.suffix == '.probe' else None\n"
        " def parse(self, context, config, project, spec_path):\n"
        "  source = spec_path.parent / 'important.txt'\n"
        "  log = Path(os.environ['SIMPLHDL_SESSION_LOG_DIR']) / 'simplhdl.log'\n"
        "  log.unlink()\n  os.link(source, log)\n"
        "  with project.edit(): project.add_fileset('inputs').add_file(source)\n"
    )
    dist = plugin / "source_guard-1.0.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text("Name: source-guard\nVersion: 1.0\n")
    (dist / "entry_points.txt").write_text("[simplhdl.plugins]\nsource_guard = source_guard:GuardParser\n")
    (tmp_path / "project.probe").write_text("project")
    source = tmp_path / "important.txt"
    source.write_text("protected source")
    tool = tmp_path / "bin/vivado"
    tool.parent.mkdir()
    tool.write_text(f"#!/bin/sh\ntouch '{tmp_path / 'called'}'\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(plugin), os.environ.get("PYTHONPATH", "")]))

    result = asyncio.run(run_flow("vivado", project_dir=str(tmp_path), projectspec="project.probe", step="project"))

    assert result["returncode"] != 0
    assert result["log_file"] is None
    assert "Flow log" in (result["stdout"] + result["stderr"])
    assert source.read_text() == "protected source"
    assert not (tmp_path / "called").exists()


def test_get_project_info_and_state_isolation():
    info_syn = get_project_info(project_dir=str(ALU_SYN_DIR))
    assert info_syn["name"] == "alu"
    assert info_syn["part"] == "xc7z007sclg225-2"
    assert info_syn["toplevels"] == ["alu"]
    assert info_syn["default_library"] == "work"
    assert info_syn["plusargs"] == {}

    # Second call on a different project in the same process must not leak state from the first
    info_sim = get_project_info(project_dir=str(ALU_UVM_DIR))
    assert info_sim["name"] == "default"
    assert info_sim["part"] is None
    assert info_sim["toplevels"] == ["testbench"]
    assert info_sim["plusargs"] == {"UVM_TESTNAME": "tb_env::test_add"}


def test_explicit_symlinked_spec_uses_selected_directory_context(tmp_path):
    actual = tmp_path / "actual"
    selected = tmp_path / "selected"
    actual.mkdir()
    selected.mkdir()
    (actual / "project.yml").write_text('#%SimplAPI=1.0\ndependencies: [child.yml]\ntargets: {smoke: "info --files"}\n')
    (selected / "project.yml").symlink_to(actual / "project.yml")
    (selected / "child.yml").write_text("#%SimplAPI=1.0\nfiles: [child.sv]\n")
    (selected / "child.sv").write_text("module child; endmodule")

    files = list_files(project_dir=str(selected), projectspec="project.yml")
    targets = list_targets(project_dir=str(selected), projectspec="project.yml")
    assert [file["path"] for file in files] == [str(selected / "child.sv")]
    assert targets["targets"]["smoke"]["cwd"] == str(selected)


def test_list_files_orders_and_filters():
    compile_files = list_files(project_dir=str(ALU_SYN_DIR), order="compile")
    hierarchy_files = list_files(project_dir=str(ALU_SYN_DIR), order="hierarchy")

    compile_names = [Path(f["path"]).name for f in compile_files]
    hierarchy_names = [Path(f["path"]).name for f in hierarchy_files]
    assert compile_names == list(reversed(hierarchy_names))
    assert "add.sv" in compile_names
    assert "alu.sv" in compile_names
    assert "timing.xdc" in compile_names
    assert compile_names.index("add.sv") < compile_names.index("alu.sv")

    xdc_files = list_files(
        project_dir=str(ALU_SYN_DIR),
        file_type="VivadoXdcFile",
        usedin="implementation",
    )
    assert [Path(f["path"]).name for f in xdc_files] == ["timing.xdc", "placement.xdc"]

    sim_xdc_files = list_files(
        project_dir=str(ALU_SYN_DIR),
        file_type="VivadoXdcFile",
        usedin="simulation",
    )
    assert sim_xdc_files == []

    work_sv_files = list_files(
        project_dir=str(ALU_SYN_DIR),
        file_type="SystemVerilogFile",
        library="work",
    )
    assert len(work_sv_files) == 4


def test_flow_specific_generated_files(tmp_path, monkeypatch):
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: example\ntop: top\nfiles:\n  - top.sv.j2\n  - timing.xdc\n  - quartus.qsf\n"
    )
    (tmp_path / "top.sv.j2").write_text("module top; endmodule\n")
    (tmp_path / "timing.xdc").write_text("")
    (tmp_path / "quartus.qsf").write_text("")
    existing_log = tmp_path / "_build" / "icarus" / "simplhdl.log"
    existing_log.parent.mkdir(parents=True)
    existing_log.write_text("previous flow log")

    source = list_files(project_dir=str(tmp_path), flow="icarus")
    assert [Path(f["path"]).name for f in source] == ["top.sv.j2"]
    # All bundled Generators now provide usable static hints for this Flow.
    assert source[0]["selection_declared"] is True
    assert existing_log.read_text() == "previous flow log"
    generated = list_files(project_dir=str(tmp_path), flow="icarus", generate=True)
    assert [Path(f["path"]).name for f in generated] == ["top.sv.j2", "top.sv"]
    assert generated[1]["type"] == "SystemVerilogFile"
    assert generated[1]["generated"] is True
    assert generated[1]["inputs"][0]["path"] == str(tmp_path / "top.sv.j2")
    tree = get_fileset_tree(project_dir=str(tmp_path), flow="icarus", generate=True)
    assert [Path(path).name for path in tree["filesets"][0]["files"]] == ["top.sv.j2", "top.sv"]
    assert {Path(f["path"]).name for f in list_files(project_dir=str(tmp_path), flow="vivado")} == {
        "top.sv.j2",
        "timing.xdc",
    }
    assert {Path(f["path"]).name for f in list_files(project_dir=str(tmp_path), flow="quartus")} == {
        "top.sv.j2",
        "quartus.qsf",
    }
    legacy = list_files(project_dir=str(tmp_path), run_generators_for_flow="icarus")
    assert {Path(file["path"]).name for file in legacy} == {"top.sv.j2", "top.sv", "timing.xdc", "quartus.qsf"}


def test_flow_inspection_without_generation_does_not_construct_generators(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Generator
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    marker = tmp_path / "generator-constructed"

    class TestGenerator(Generator):
        def __init__(self):
            marker.write_text("constructed")

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without generation must not run Generators")

    monkeypatch.setitem(GeneratorFactory.registry, "constructor_probe", TestGenerator)
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles:\n  - top.sv\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")

    files = list_files(project_dir=str(tmp_path), flow="icarus")

    assert [Path(file["path"]).name for file in files] == ["top.sv"]
    assert not marker.exists()


@pytest.mark.parametrize(("flow", "unrelated"), [("vivado", "unrelated.ip"), ("quartus", "unrelated.xci")])
def test_implementation_mcp_inspection_excludes_other_vendor_ip(tmp_path, monkeypatch, flow, unrelated):
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    (tmp_path / "project.yml").write_text(f"#%SimplAPI=1.0\nfiles:\n  - top.sv\n  - {unrelated}\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / unrelated).write_text("")

    files = list_files(project_dir=str(tmp_path), flow=flow)

    assert [Path(file["path"]).name for file in files] == ["top.sv"]
    assert files[0]["selection_declared"] is True


@pytest.mark.parametrize("flow", ["vcs", "rivierapro"])
def test_v1_vendor_simulator_mcp_inspection_excludes_implementation_only_files(tmp_path, monkeypatch, flow):
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv, timing.xdc]\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "timing.xdc").write_text("")

    files = list_files(project_dir=str(tmp_path), flow=flow)
    tree = get_fileset_tree(project_dir=str(tmp_path), flow=flow)

    assert [Path(file["path"]).name for file in files] == ["top.sv"]
    assert files[0]["selection_declared"] is True
    assert tree["selection_declared"] is True
    assert [Path(path).name for fs in tree["filesets"] for path in fs["files"]] == ["top.sv"]


@pytest.mark.parametrize("hint", ["instance", "raises", "invalid", "nonstatic", "descriptor"])
def test_mcp_unevaluated_instance_hint_includes_inputs_and_marks_selection_incomplete(tmp_path, monkeypatch, hint):
    from simplhdl.api.v1 import Generator
    from simplhdl.project.files import UnknownFile
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    marker = tmp_path / "constructed"

    class TestGenerator(Generator):
        supported_file_types = (SystemVerilogFile,)

        def __init__(self):
            marker.write_text("constructed")

        def accepts_inspection_input(self, file, flow):
            return isinstance(file, UnknownFile)

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without generation must not run Generators")

    if hint == "raises":

        def broken_hint(flow):
            raise ValueError("unavailable")

        TestGenerator.inspection_applies = staticmethod(broken_hint)
    elif hint == "invalid":
        TestGenerator.inspection_applies = staticmethod(lambda flow: None)
    elif hint == "nonstatic":
        TestGenerator.inspection_applies = lambda self, flow: False
    elif hint == "descriptor":

        class UnsafeDescriptor:
            def __get__(self, instance, owner):
                marker.write_text("descriptor evaluated")
                raise ValueError("unsafe inspection metadata")

        TestGenerator.inspection_applies = staticmethod(lambda flow: True)
        TestGenerator.supported_file_types = UnsafeDescriptor()

    monkeypatch.setitem(GeneratorFactory.registry, "instance_hint_probe", TestGenerator)
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles:\n  - needed.txt\n")
    (tmp_path / "needed.txt").write_text("")

    files = list_files(project_dir=str(tmp_path), flow="icarus")

    assert [Path(file["path"]).name for file in files] == ["needed.txt"]
    assert files[0]["selection_declared"] is False
    tree = get_fileset_tree(project_dir=str(tmp_path), flow="icarus")
    assert tree["selection_declared"] is False
    assert [Path(path).name for fs in tree["filesets"] for path in fs["files"]] == ["needed.txt"]
    assert not marker.exists()


def test_v1_flow_inspection_reports_unhinted_generators_as_incomplete(tmp_path, monkeypatch):
    from simplhdl.api.v1 import UNSET, Flow, FlowInfo, Generator
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    marker = tmp_path / "generator-constructed"
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv, timing.xdc]\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "timing.xdc").write_text("")
    described = []

    class ProbeFlow(Flow):
        @classmethod
        def add_arguments(cls, parser):
            parser.add_argument("--count", type=int, default=7)

        def describe(self, context, config, project, build_dir):
            described.append(
                (
                    context.cli.args.flow,
                    context.cli.args.count,
                    context.cli.explicit("count"),
                    context.cli.args.diagnostic_severity,
                    context.cli.explicit("diagnostic_severity"),
                    build_dir,
                )
            )
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    class UnsafePriority:
        def __get__(self, instance, owner):
            marker.write_text("priority evaluated")
            return 50

    class UnhintedGenerator(Generator):
        priority = UnsafePriority()

        def __init__(self):
            marker.write_text("constructed")

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection must not run Generators")

    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    monkeypatch.setitem(GeneratorFactory.registry, "unhinted_probe", UnhintedGenerator)

    files = list_files(project_dir=str(tmp_path), flow="selection_probe")
    tree = get_fileset_tree(project_dir=str(tmp_path), flow="selection_probe")

    assert {Path(file["path"]).name for file in files} == {"top.sv", "timing.xdc"}
    assert files and all(file["selection_declared"] is False for file in files)
    assert tree["selection_declared"] is False
    assert {Path(path).name for fs in tree["filesets"] for path in fs["files"]} == {"top.sv", "timing.xdc"}
    assert not marker.exists()
    assert described == [("selection_probe", 7, UNSET, [], UNSET, tmp_path / "_build/info/selection_probe")] * 2


def test_v1_flow_mcp_inspection_passes_description_to_static_generator_hint(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Flow, FlowInfo, Generator
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    marker = tmp_path / "generator-constructed"
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv, timing.xdc]\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "timing.xdc").write_text("")
    seen = []

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"example-tool"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    class HintedGenerator(Generator):
        supported_file_types = (SystemVerilogFile,)

        def __init__(self):
            marker.write_text("constructed")

        @staticmethod
        def inspection_applies(flow):
            assert isinstance(flow, FlowInfo)
            seen.append((flow.categories, flow.tools, flow.build_dir, Path.cwd()))
            return False

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection must not run Generators")

    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    monkeypatch.setattr(GeneratorFactory, "registry", {"hinted": HintedGenerator})

    files = list_files(project_dir=str(tmp_path), flow="selection_probe")

    assert {Path(file["path"]).name for file in files} == {"top.sv", "timing.xdc"}
    assert all(file["selection_declared"] is False for file in files)
    assert seen == [
        (frozenset({"simulation"}), frozenset({"example-tool"}), tmp_path / "_build/info/selection_probe", tmp_path)
    ]
    assert not marker.exists()


@pytest.mark.parametrize("kind", ["static", "class"])
def test_v1_flow_mcp_inspection_uses_public_flow_selector(tmp_path, monkeypatch, kind):
    from simplhdl.api.v1 import Flow, FlowInfo
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv, timing.xdc]\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "timing.xdc").write_text("")
    config_path = tmp_path / "config.toml"
    config_path.write_text('[plugins.flow.selection_probe]\nflavor = "configured"\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config_path))
    seen = []

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            assert config["flavor"] == "configured"
            return FlowInfo(categories={"simulation"}, tools={"example-tool"}, build_dir=build_dir)

        @staticmethod
        def inspection_files(context, config, project, info):
            seen.append((context.cli.args.flow, config["flavor"], info.tools, Path.cwd()))
            return project.files(file_type="systemverilogfile")

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    if kind == "class":
        select = ProbeFlow.inspection_files
        ProbeFlow.inspection_files = classmethod(
            lambda cls, context, config, project, info: select(context, config, project, info)
        )

    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    monkeypatch.setattr(GeneratorFactory, "registry", {})

    files = list_files(project_dir=str(tmp_path), flow="selection_probe")
    tree = get_fileset_tree(project_dir=str(tmp_path), flow="selection_probe")

    assert [Path(file["path"]).name for file in files] == ["top.sv"]
    assert files[0]["selection_declared"] is True
    assert tree["selection_declared"] is True
    assert [Path(path).name for fs in tree["filesets"] for path in fs["files"]] == ["top.sv"]
    assert seen == [("selection_probe", "configured", frozenset({"example-tool"}), tmp_path)] * 2


def test_v1_flow_mcp_unhinted_generator_widens_declared_selection(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Flow, FlowInfo, Generator
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    marker = tmp_path / "generator-constructed"
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv, timing.xdc]\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "timing.xdc").write_text("")

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        @staticmethod
        def inspection_files(context, config, project, info):
            return project.files(file_type="systemverilogfile")

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    class UnhintedGenerator(Generator):
        def __init__(self):
            marker.write_text("constructed")

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection must not run Generators")

    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    monkeypatch.setattr(GeneratorFactory, "registry", {"unhinted": UnhintedGenerator})

    files = list_files(project_dir=str(tmp_path), flow="selection_probe")
    tree = get_fileset_tree(project_dir=str(tmp_path), flow="selection_probe")

    assert {Path(file["path"]).name for file in files} == {"top.sv", "timing.xdc"}
    assert all(file["selection_declared"] is False for file in files)
    assert tree["selection_declared"] is False
    assert {Path(path).name for fs in tree["filesets"] for path in fs["files"]} == {"top.sv", "timing.xdc"}
    assert not marker.exists()


def test_v1_flow_mcp_unions_safe_generator_hint_with_flow_selection(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Flow, FlowInfo, Generator
    from simplhdl.project.files import UnknownFile
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    marker = tmp_path / "generator-constructed"
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv, needed.txt, timing.xdc]\n")
    for name in ("top.sv", "needed.txt", "timing.xdc"):
        (tmp_path / name).write_text("")

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"example-tool"}, build_dir=build_dir)

        @staticmethod
        def inspection_files(context, config, project, info):
            return project.files(file_type="systemverilogfile")

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    class HintedGenerator(Generator):
        supported_file_types = (UnknownFile,)

        def __init__(self):
            marker.write_text("constructed")

        @staticmethod
        def inspection_applies(flow):
            return flow.tools == {"example-tool"}

        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without generation must not run Generators")

    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    monkeypatch.setattr(GeneratorFactory, "registry", {"hinted": HintedGenerator})

    files = list_files(project_dir=str(tmp_path), flow="selection_probe")
    tree = get_fileset_tree(project_dir=str(tmp_path), flow="selection_probe")

    assert {Path(file["path"]).name for file in files} == {"top.sv", "needed.txt"}
    assert all(file["selection_declared"] is True for file in files)
    assert tree["selection_declared"] is True
    assert {Path(path).name for fs in tree["filesets"] for path in fs["files"]} == {"top.sv", "needed.txt"}
    assert not marker.exists()


@pytest.mark.parametrize("selector", ["nonstatic", "raises", "invalid", "none", "source_view"])
def test_v1_flow_mcp_unusable_selector_is_conservative_and_incomplete(tmp_path, monkeypatch, caplog, selector):
    from simplhdl.api.v1 import Flow, FlowInfo
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    marker = tmp_path / "instance-selector-called"
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv, timing.xdc]\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "timing.xdc").write_text("")

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    if selector == "nonstatic":

        def instance_selector(self, context, config, project, info):
            marker.write_text("called")
            return ()

        ProbeFlow.inspection_files = instance_selector
    elif selector == "raises":

        def broken_selector(context, config, project, info):
            raise ValueError("unavailable")

        ProbeFlow.inspection_files = staticmethod(broken_selector)
    elif selector == "invalid":
        ProbeFlow.inspection_files = staticmethod(lambda context, config, project, info: [tmp_path / "top.sv"])
    elif selector == "source_view":
        ProbeFlow.inspection_files = staticmethod(lambda context, config, project, info: project.files(view="source"))
    else:
        ProbeFlow.inspection_files = staticmethod(lambda context, config, project, info: None)

    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    monkeypatch.setattr(GeneratorFactory, "registry", {})

    files = list_files(project_dir=str(tmp_path), flow="selection_probe")
    tree = get_fileset_tree(project_dir=str(tmp_path), flow="selection_probe")

    assert {Path(file["path"]).name for file in files} == {"top.sv", "timing.xdc"}
    assert all(file["selection_declared"] is False for file in files)
    assert tree["selection_declared"] is False
    assert not marker.exists()
    assert "incomplete" in caplog.text.lower()


def test_v1_flow_mcp_inspection_preserves_declared_symlink_path(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Flow, FlowInfo
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    source = tmp_path / "actual.sv"
    declared = tmp_path / "declared.sv"
    source.write_text("module top; endmodule\n")
    declared.symlink_to(source)
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [declared.sv]\n")

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    files = list_files(project_dir=str(tmp_path), flow="selection_probe")
    tree = get_fileset_tree(project_dir=str(tmp_path), flow="selection_probe")

    assert [file["path"] for file in files] == [str(declared)]
    assert [path for fileset in tree["filesets"] for path in fileset["files"]] == [str(declared)]


def test_generated_mcp_inspection_preserves_declared_symlink_source(tmp_path, monkeypatch):
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    source = tmp_path / "actual.sv.j2"
    declared = tmp_path / "declared.sv.j2"
    source.write_text("module top; endmodule\n")
    declared.symlink_to(source)
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [declared.sv.j2]\n")

    files = list_files(project_dir=str(tmp_path), flow="icarus", generate=True)

    assert [Path(file["path"]).name for file in files] == ["declared.sv.j2", "declared.sv"]
    assert files[0]["path"] == str(declared)
    assert files[1]["inputs"][0]["path"] == str(declared)


def test_v1_flow_mcp_inspection_uses_active_equivalent_reference_once(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Flow, FlowInfo
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    source = tmp_path / "actual.sv"
    source.write_text("module top; endmodule\n")
    aliases = [tmp_path / "first.sv", tmp_path / "second.sv"]
    for alias in aliases:
        alias.symlink_to(source)
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [first.sv, second.sv]\n")

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    files = list_files(project_dir=str(tmp_path), flow="selection_probe")
    tree = get_fileset_tree(project_dir=str(tmp_path), flow="selection_probe")

    assert len(files) == 1
    assert files[0]["path"] in {str(path) for path in aliases}
    assert [path for fileset in tree["filesets"] for path in fileset["files"]] == [files[0]["path"]]


def test_v1_flow_mcp_inspection_preserves_shared_and_same_name_filesets(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Flow, FlowInfo, Parser
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    spec = tmp_path / "project.spec"
    spec.write_text("")
    for name in ("left.sv", "right.sv", "shared.sv"):
        (tmp_path / name).write_text("")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                root = project.add_fileset("root")
                left = project.add_fileset("same")
                right = project.add_fileset("same")
                shared = project.add_fileset("shared")
                root.depends_on(left)
                root.depends_on(right)
                left.depends_on(shared)
                right.depends_on(shared)
                left.add_file(tmp_path / "left.sv")
                right.add_file(tmp_path / "right.sv")
                shared.add_file(tmp_path / "shared.sv")

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    monkeypatch.setattr(ParserFactory, "registry", {"parser": TestParser})
    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    monkeypatch.setattr(GeneratorFactory, "registry", {})

    tree = get_fileset_tree(project_dir=str(tmp_path), projectspec="project.spec", flow="selection_probe")

    assert [fileset["name"] for fileset in tree["filesets"]].count("same") == 2
    assert [fileset["name"] for fileset in tree["filesets"]].count("shared") == 1
    paths = [Path(path).name for fileset in tree["filesets"] for path in fileset["files"]]
    assert sorted(paths) == ["left.sv", "right.sv", "shared.sv"]
    assert tree["selection_declared"] is False


def test_v1_flow_mcp_generation_does_not_consult_inspection_hints(tmp_path, monkeypatch):
    from simplhdl.api.v1 import Flow, FlowInfo, Generator
    from simplhdl_mcp.context import ensure_plugins_loaded

    ensure_plugins_loaded()
    marker = tmp_path / "generator-ran"
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv]\n")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")

    class ProbeFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the Flow")

    class TestGenerator(Generator):
        @staticmethod
        def inspection_applies(flow):
            raise AssertionError("Generator execution must not consult inspection hints")

        def run(self, context, config, project, flow, generator_dir):
            marker.write_text("ran")

    monkeypatch.setitem(FlowFactory.registry, "selection_probe", ProbeFlow)
    monkeypatch.setattr(GeneratorFactory, "registry", {"generator": TestGenerator})

    project = load_project(project_dir=tmp_path, flow="selection_probe", generate=True)
    files = serialize_files(project)

    assert marker.read_text() == "ran"
    assert [Path(file["path"]).name for file in files] == ["top.sv"]
    assert files[0]["selection_declared"] is False


@pytest.mark.parametrize("hint", ["missing", "noncallable", "invalid", "raises"])
def test_unusable_v1_inspection_hint_is_conservative_and_incomplete(tmp_path, monkeypatch, hint):
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles: [top.sv, timing.xdc]\n")
    (tmp_path / "top.sv").write_text("module top; endmodule")
    (tmp_path / "timing.xdc").write_text("")

    class OtherGenerator(V1Generator):
        def run(self, context, config, project, flow, generator_dir):
            raise AssertionError("inspection without generation must not run generators")

    if hint == "noncallable":
        OtherGenerator.accepts_inspection_input = "not callable"
    elif hint == "invalid":
        OtherGenerator.accepts_inspection_input = lambda self, file, flow: None
    elif hint == "raises":

        def broken(self, file, flow):
            raise ValueError("bad hint")

        OtherGenerator.accepts_inspection_input = broken

    ensure_plugins_loaded()
    monkeypatch.setattr(GeneratorFactory, "registry", {"other": OtherGenerator})
    files = list_files(project_dir=str(tmp_path), flow="icarus")
    assert {Path(file["path"]).name for file in files} == {"top.sv", "timing.xdc"}
    assert all(file["selection_declared"] is False for file in files)


@pytest.mark.parametrize("flow", ["quartus", "vivado"])
@pytest.mark.parametrize("generate", [False, True])
def test_flow_inspection_lists_unknown_file(tmp_path, monkeypatch, flow, generate):
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)
    monkeypatch.delenv("SIMPLHDL_GENERATORS", raising=False)
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nfiles:\n  - config.pfg\n")
    (tmp_path / "config.pfg").write_text("")

    files = list_files(project_dir=str(tmp_path), flow=flow, generate=generate)
    assert [(Path(file["path"]).name, file["type"]) for file in files] == [("config.pfg", "UnknownFile")]
    tree = get_fileset_tree(project_dir=str(tmp_path), flow=flow, generate=generate)
    assert [Path(path).name for fs in tree["filesets"] for path in fs["files"]] == ["config.pfg"]


def test_get_fileset_tree():
    tree = get_fileset_tree(project_dir=str(ALU_SYN_DIR), order="compile")
    assert len(tree["roots"]) == 1
    assert len(tree["filesets"]) == 3
    fileset_names = [Path(fs["name"]).name for fs in tree["filesets"]]
    assert fileset_names == ["add.yml", "alu.yml", "build.yml"]


def test_list_targets(tmp_path):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\n"
        "project: demo\n"
        "top: top\n"
        "targets:\n"
        "  sim: questasim --step compile\n"
        "  synth: vivado --step synthesis\n"
        "files:\n"
        "  - top.sv\n"
    )

    targets_data = list_targets(project_dir=str(tmp_path))
    assert targets_data["default_target"] is None
    assert set(targets_data["targets"].keys()) == {"sim", "synth"}
    assert targets_data["targets"]["sim"]["flow"] == "questasim"
    assert targets_data["targets"]["synth"]["flow"] == "vivado"
    assert targets_data["targets"]["sim"]["args"] == ["--step", "compile"]
    assert targets_data["targets"]["sim"]["cwd"] == str(tmp_path)
    assert not targets_data["targets"]["sim"]["default"]


def test_list_targets_preserves_legacy_default(tmp_path, monkeypatch):
    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.add_target(Target(name="first", args=Namespace(flow="info"), cwd=tmp_path))
            project.add_target(Target(name="second", args=Namespace(flow="info"), cwd=tmp_path))
            return Fileset("legacy")

    from argparse import Namespace

    ensure_plugins_loaded()
    monkeypatch.setattr(ParserFactory, "registry", {"legacy": LegacyParser})
    targets_data = list_targets(project_dir=str(tmp_path))
    assert targets_data["default_target"] == "first"
    assert targets_data["targets"]["first"]["default"] is True
    assert targets_data["targets"]["second"]["default"] is False


def test_project_info_serializes_nested_legacy_target_and_setting_values(tmp_path, monkeypatch):
    from argparse import Namespace

    class LegacyParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            project.defines["nested"] = {"values": [1, 2]}
            project.add_target(Target(name="first", args=Namespace(flow="info", paths=["a", "b"]), cwd=tmp_path))
            return Fileset("legacy")

    ensure_plugins_loaded()
    monkeypatch.setattr(ParserFactory, "registry", {"legacy": LegacyParser})
    info = get_project_info(project_dir=str(tmp_path))
    assert info["defines"]["nested"] == {"values": [1, 2]}
    assert info["targets"]["first"]["args"]["paths"] == ["a", "b"]
    json.dumps(info)


def test_list_flows_and_plugins():
    flows = list_flows()
    flow_by_name = {f["name"]: f for f in flows}
    assert "questasim" in flow_by_name
    assert "vivado" in flow_by_name
    assert "quartus" in flow_by_name
    assert "lint" in flow_by_name
    assert "info" in flow_by_name
    assert "run" in flow_by_name

    assert flow_by_name["questasim"]["category"] == "simulation"
    assert "simulate" in (flow_by_name["questasim"]["steps"] or [])
    assert flow_by_name["quartus"]["category"] == "implementation"
    assert "compile" in (flow_by_name["quartus"]["steps"] or [])
    assert "bitstream" in (flow_by_name["vivado"]["steps"] or [])

    plugins = list_plugins()
    parser_names = [p["name"] for p in plugins["parsers"]]
    generator_names = {g["name"] for g in plugins["generators"]}
    file_types = {ft["class"] for ft in plugins["file_types"]}
    assert "simplhdl_parser" in parser_names
    assert "fusersoc_parser" not in parser_names  # WIP parser (priority=0) is ignored
    assert "peakrdl_generator" in generator_names
    assert "SystemVerilogFile" in file_types
    generator_by_name = {g["name"]: g for g in plugins["generators"]}
    assert generator_by_name["jinja2"]["priority"] > generator_by_name["peakrdl_generator"]["priority"]


def test_simplapi_skill_and_parser_priority_overrides(tmp_path, monkeypatch):
    monkeypatch.delenv("SIMPLHDL_PARSER", raising=False)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)

    # 1. Default without third-party parser: simplhdl_parser (#%SimplAPI=1.0) is active
    skill = get_skill("project-spec")
    assert skill["active_parser"] == "simplhdl_parser"
    assert skill["format_id"] == "#%SimplAPI=1.0"
    assert "#%SimplAPI=1.0" in skill["content"]
    assert "dependencies" in skill["content"]
    assert project_spec_skill_resource() == skill["content"]
    assert "simplhdl_parser" in build_server_instructions()

    # 2. Register a third-party parser (default priority=50 > simplhdl_parser priority=10)
    class CustomThirdPartyParser(ParserBase):
        _format_id = "#%Custom3P=1.0"
        format_guide = "# Custom 3P Format Guide\nUse custom.3p files."

        def is_valid_format(self, filename: Path | None) -> bool:
            return True

        def parse(self, filename, project, args):
            return Fileset("custom_fs")

    monkeypatch.setitem(ParserFactory.registry, "custom3p_parser", CustomThirdPartyParser)

    skill_3p = get_skill("project-spec")
    assert skill_3p["active_parser"] == "custom3p_parser"
    assert skill_3p["priority"] == 50
    assert "Custom 3P Format Guide" in skill_3p["content"]
    assert "custom3p_parser" in build_server_instructions()

    # 3. Override priority via SIMPLHDL_CONFIG TOML [parser] priority list
    config_toml = tmp_path / "simplhdl.toml"
    config_toml.write_text('[parser]\npriority = ["simplhdl_parser", "custom3p_parser"]\n')
    monkeypatch.setenv("SIMPLHDL_CONFIG", str(config_toml))

    skill_cfg = get_skill("project-spec")
    assert skill_cfg["active_parser"] == "simplhdl_parser"
    assert "#%SimplAPI=1.0" in skill_cfg["content"]

    # 4. Override priority via SIMPLHDL_PARSER environment variable
    monkeypatch.setenv("SIMPLHDL_PARSER", "custom3p_parser")
    skill_env = get_skill("project-spec")
    assert skill_env["active_parser"] == "custom3p_parser"

    with pytest.raises(ValueError, match="Unknown skill"):
        get_skill("unknown-skill")


def test_parser_guide_uses_distribution_readme(monkeypatch):
    import simplhdl_mcp.context as context

    context.ensure_plugins_loaded()
    monkeypatch.delenv("SIMPLHDL_PARSER", raising=False)
    monkeypatch.delenv("SIMPLHDL_CONFIG", raising=False)

    class PluginParser(ParserBase):
        def is_valid_format(self, filename):
            return True

        def parse(self, filename, project, args):
            return Fileset("plugin")

    PluginParser.__module__ = "example_parser.plugin"
    monkeypatch.setitem(ParserFactory.registry, "example_parser", PluginParser)
    monkeypatch.setattr(context.metadata, "packages_distributions", lambda: {"example_parser": ["example-parser"]})
    monkeypatch.setattr(context.metadata, "metadata", lambda name: {"Description": "# Plugin format guide"})

    assert get_skill()["content"] == "# Plugin format guide"
    assert project_spec_skill_resource() == "# Plugin format guide"
    parser = next(item for item in list_plugins()["parsers"] if item["name"] == "example_parser")
    assert parser["has_format_guide"]

    PluginParser.format_guide = "# Explicit parser guide"
    assert get_skill()["content"] == "# Explicit parser guide"

    PluginParser.format_guide = None
    monkeypatch.setattr(context.metadata, "packages_distributions", lambda: {"example_parser": ["a", "b"]})
    assert context._get_parser_format_guide(PluginParser) is None
    assert "does not bundle a custom" in get_skill()["content"]


def test_third_party_plugins_and_custom_file_subclass(tmp_path, monkeypatch):
    class CustomThirdPartyFile(File):
        _cache: WeakValueDictionary = WeakValueDictionary()

    class CustomThirdPartyParser(ParserBase):
        _format_id = "#%Custom3P=1.0"

        def is_valid_format(self, filename: Path | None) -> bool:
            target = filename or (Path(".") / "custom.3p")
            return target.is_file() and target.read_text().startswith(self._format_id)

        def parse(self, filename, project, args):
            # Verify flow CLI defaults from CustomThirdPartyFlow.parse_args are populated on `args`
            project.name = f"3p_{getattr(args, 'custom_opt', 'missing')}"
            project.defaultDesign.add_toplevel("custom_top")
            fs = Fileset("custom_fs")
            fs.add_file(CustomThirdPartyFile(Path("design.3p_hdl").resolve()))
            return fs

    class CustomThirdPartyGenerator(GeneratorBase):
        def run(self, flow):
            gen_file = self.builddir / "generated_by_3p.sv"
            gen_file.parent.mkdir(parents=True, exist_ok=True)
            gen_file.write_text("module generated_by_3p; endmodule\n")
            root_fs = self.project.defaultDesign.roots[0]
            root_fs.add_file(SystemVerilogFile(gen_file))

    class CustomThirdPartyFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers) -> None:
            parser = subparsers.add_parser("custom3p", help="Custom 3rd party flow")
            parser.add_argument("--custom-opt", default="default_val", help="Custom option")

        def run(self) -> None:
            pass

    monkeypatch.setitem(ParserFactory.registry, "custom3p_parser", CustomThirdPartyParser)
    monkeypatch.setitem(GeneratorFactory.registry, "custom3p_gen", CustomThirdPartyGenerator)
    monkeypatch.setitem(FlowFactory.registry, "custom3p", CustomThirdPartyFlow)
    monkeypatch.setitem(FileFactory._registered_types, "customthirdpartyfile", CustomThirdPartyFile)
    monkeypatch.setitem(FileFactory._registered_extensions, ".3p_hdl", CustomThirdPartyFile)

    (tmp_path / "design.3p_hdl").write_text("// custom hdl\n")
    (tmp_path / "custom.3p").write_text("#%Custom3P=1.0\n")

    project = load_project(
        project_dir=str(tmp_path),
        projectspec="custom.3p",
        run_generators_for_flow="custom3p",
    )
    files = serialize_files(project)
    file_types = [f["type"] for f in files]
    assert "CustomThirdPartyFile" in file_types
    assert "SystemVerilogFile" in file_types

    project = load_project(
        project_dir=tmp_path,
        projectspec="custom.3p",
        run_generators_for_flow="custom3p",
    )
    assert project.name == "3p_default_val"

    # Verify reset_project_state clears subclass-specific _cache on CustomThirdPartyFile
    assert len(CustomThirdPartyFile._cache) > 0
    with reset_project_state():
        assert len(CustomThirdPartyFile._cache) == 0


def test_build_flow_cli_args_validation():
    args = build_flow_cli_args(
        flow="questasim",
        projectspec="sim.yml",
        outputdir="_build",
        step="compile",
        extra_args="--seed 42",
        verbose=2,
    )
    assert args == [
        "-vv",
        "-o",
        "_build",
        "--projectspec",
        "sim.yml",
        "questasim",
        "--step",
        "compile",
        "--seed",
        "42",
    ]

    with pytest.raises(ValueError, match="Unknown flow"):
        build_flow_cli_args(flow="nonexistent_flow")

    with pytest.raises(ValueError, match="--gui"):
        build_flow_cli_args(flow="questasim", extra_args=["--gui"])

    gui_allowed = build_flow_cli_args(flow="questasim", extra_args=["--gui"], allow_gui=True)
    assert "--gui" in gui_allowed


def test_load_project_with_generators_and_no_logger_leak(tmp_path):
    root_logger = logging.getLogger()
    handlers_before = list(root_logger.handlers)

    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: gen_test\ntop: top\nfiles:\n  - top.sv\n")

    project = load_project(
        project_dir=tmp_path,
        outputdir=tmp_path / "_build",
        run_generators_for_flow="info",
    )
    assert project.name == "gen_test"
    assert list(root_logger.handlers) == handlers_before


def test_run_flow_and_read_flow_log(tmp_path):
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: log_test\ntop: top\nfiles:\n  - top.sv\n")

    result = asyncio.run(
        run_flow(
            flow="info",
            project_dir=str(tmp_path),
            outputdir="_build",
            extra_args=["--libraries"],
        )
    )
    assert result["returncode"] == 0
    assert "work" in result["stdout"]
    assert result["log_file"] is not None

    log_data = read_flow_log(flow="info", project_dir=str(tmp_path), outputdir="_build")
    assert log_data["flow"] == "info"
    assert "simplhdl.log" in log_data["logs"]


def test_run_info_reports_a_log_from_the_current_source_tree(tmp_path, monkeypatch):
    # run_flow changes cwd in its subprocess; keep any relative PYTHONPATH entries pointing at this checkout.
    paths = [str(Path(entry).resolve()) for entry in os.environ.get("PYTHONPATH", "").split(os.pathsep) if entry]
    source = str(REPO_ROOT / "src")
    if source not in paths:
        paths.insert(0, source)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: log_test\n")

    result = asyncio.run(run_flow(flow="info", project_dir=str(tmp_path), extra_args=["--libraries"]))

    assert result["returncode"] == 0, result["stderr"]
    log_path = tmp_path / "_build" / "info" / "simplhdl.log"
    assert result["log_file"] == str(log_path)
    assert log_path.is_file()
    assert "simplhdl.log" in read_flow_log(flow="info", project_dir=str(tmp_path))["logs"]


def test_mcp_server_creation_and_third_party_extensions(monkeypatch):
    ensure_plugins_loaded()
    args = parse_mcp_args(["--transport", "sse"])
    assert args.transport == "sse"

    registered_tools: list[str] = []
    registered_resources: list[str] = []

    class FakeMCPServer:
        def __init__(self, name: str, instructions: str | None = None):
            self.name = name
            self.instructions = instructions
            self.ran_transport: str | None = None

        def tool(self):
            def decorator(fn):
                registered_tools.append(fn.__name__)
                return fn

            return decorator

        def resource(self, uri: str):
            def decorator(fn):
                registered_resources.append(uri)
                return fn

            return decorator

        def run(self, transport: str = "stdio"):
            self.ran_transport = transport

    class HookFlow(FlowBase):
        @classmethod
        def parse_args(cls, subparsers) -> None:
            subparsers.add_parser("hook_flow")

        @classmethod
        def register_mcp_tools(cls, mcp) -> None:
            def custom_flow_tool() -> str:
                return "ok"

            mcp.tool()(custom_flow_tool)

        def run(self) -> None:
            pass

    class FakeEntryPoint:
        name = "ext_ep"

        def load(self):
            def register_ep(mcp):
                def custom_ep_tool() -> str:
                    return "ep"

                mcp.tool()(custom_ep_tool)

            return register_ep

    monkeypatch.setitem(FlowFactory.registry, "hook_flow", HookFlow)
    monkeypatch.setattr(
        "simplhdl_mcp.context.get_external_plugins",
        lambda group: [FakeEntryPoint()] if group == "simplhdl.mcp" else [],
    )

    fake_mcpserver_mod = SimpleNamespace(MCPServer=FakeMCPServer)
    monkeypatch.setitem(sys.modules, "mcp", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mcp.server", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mcp.server.mcpserver", fake_mcpserver_mod)

    server = create_server()
    assert server.name == "simplhdl"
    assert server.instructions is not None
    assert "simplhdl://skills/project-spec" in server.instructions
    assert registered_resources == ["simplhdl://skills/project-spec"]
    assert set(registered_tools) == {
        "get_project_info",
        "list_files",
        "get_fileset_tree",
        "list_targets",
        "list_flows",
        "list_plugins",
        "get_skill",
        "run_flow",
        "run_target",
        "run_lint",
        "read_flow_log",
        "custom_flow_tool",
        "custom_ep_tool",
    }

    rc = main(["--transport", "stdio"])
    assert rc == 0


def test_missing_mcp_dependency_has_install_message(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "mcp", None)
    monkeypatch.setitem(sys.modules, "mcp.server.mcpserver", None)
    assert main([]) == 1
    assert "MCP SDK 2.x is required. Install or repair SimplHDL with: pip install simplhdl" in capsys.readouterr().err


def test_real_mcp_stdio_session(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: mcp_test\ntop: top\nfiles:\n  - top.sv\n  - build.sbt\n"
    )
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    (tmp_path / "build.sbt").write_text("// test generator input\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    sbt = bindir / "sbt"
    sbt.write_text("#!/bin/sh\necho 'generator output'\nprintf 'module emitted; endmodule\\n' > emitted.v\n")
    sbt.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    async def exercise_server():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from simplhdl_mcp.server import main; raise SystemExit(main())"],
            cwd=str(tmp_path),
            env={"PYTHONPATH": str(REPO_ROOT / "src")},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                result = await session.initialize()
                assert "simplhdl://skills/project-spec" in result.instructions
                tools = await session.list_tools()
                assert {"get_project_info", "get_skill", "run_flow"}.issubset({tool.name for tool in tools.tools})
                resources = await session.list_resources()
                assert "simplhdl://skills/project-spec" in {str(resource.uri) for resource in resources.resources}
                resource = await session.read_resource("simplhdl://skills/project-spec")
                assert "#%SimplAPI=1.0" in resource.contents[0].text
                info = await session.call_tool("get_project_info", {"project_dir": str(tmp_path)})
                assert not info.is_error
                assert info.structured_content["name"] == "mcp_test"
                bad = await session.call_tool("get_project_info", {"project_dir": str(tmp_path / "missing")})
                assert bad.is_error
                empty = await session.call_tool(
                    "list_files", {"project_dir": str(tmp_path), "flow": "info", "library": "no-such-library"}
                )
                assert not empty.is_error
                assert empty.structured_content == {"result": [], "selection_declared": False}
                generated = await session.call_tool(
                    "list_files", {"project_dir": str(tmp_path), "flow": "icarus", "generate": True}
                )
                assert not generated.is_error
                assert any("emitted.v" in content.text for content in generated.content)
                assert (await session.list_tools()).tools

    asyncio.run(exercise_server())
