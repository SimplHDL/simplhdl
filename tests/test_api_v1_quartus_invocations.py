from __future__ import annotations

import os
import subprocess
import sys
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.files import File
from simplhdl.project.fileset import Fileset
from simplhdl.project.project import Project as CoreProject
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_quartus.quartusdse.quartusdseflow import QuartusDseFlow
from simplhdl_quartus.quartusexport.quartusexportflow import QuartusExportFlow
from simplhdl_quartus.spd import QuartusGenerator


@pytest.mark.parametrize("declared", [False, True])
@pytest.mark.parametrize("linked_root", [False, True])
def test_simulation_tool_does_not_overwrite_unowned_working_directory_file(
    tmp_path, monkeypatch, declared, linked_root
):
    source = tmp_path / "core.ip"
    source.write_text("first")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.ip]\n")
    output = tmp_path / "build"
    if linked_root:
        actual = tmp_path / "actual-build"
        actual.mkdir()
        output.symlink_to(actual, target_is_directory=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "working-directories"
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nbase="${2%.ip}"\n/bin/mkdir -p "$base"\n'
        f'pwd >> "{calls}"\n'
        'if [ -e unrelated.txt ]; then printf "overwritten" > unrelated.txt; fi\n'
        "printf '<sim></sim>' > \"$base/core.spd\"\n"
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "simulation"])

    def run():
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        File._cache.clear()
        Fileset._cache.clear()
        return main()

    assert run() is None
    unrelated = tmp_path / "build/simulation/quartus_generator/ips/unrelated.txt"
    unrelated.write_text("user data")
    source.write_text("changed")
    assert run() is None
    assert unrelated.read_text() == "user data"
    assert source.read_text() == "changed"
    working_directory = Path(calls.read_text().splitlines()[0])
    assert len(calls.read_text().splitlines()) == 2
    unowned_work_file = working_directory / "unrelated.txt"
    unowned_work_file.write_text("work user data")
    if declared:
        spec.write_text(f"#%SimplAPI=1.0\nfiles:\n  - core.ip\n  - {unowned_work_file}\n")
    source.write_text("changed again")
    assert run() == 1
    assert unowned_work_file.read_text() == "work user data"
    assert len(calls.read_text().splitlines()) == 2


def test_simulation_working_directory_preserves_relative_ip_inputs(tmp_path, monkeypatch):
    (tmp_path / "core.ip").write_text("source IP")
    (tmp_path / "core").mkdir()
    (tmp_path / "core/input.hex").write_text("related input")
    (tmp_path / "source.txt").write_text("other source")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.ip, source.txt]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nbase="${2%.ip}"\n'
        '[ "$(/bin/cat core/input.hex)" = "related input" ] || exit 1\n'
        '/bin/mkdir -p "$base"\n'
        "printf '<sim></sim>' > \"$base/core.spd\"\n"
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "simulation"])

    assert main() is None
    assert (tmp_path / "core/input.hex").read_text() == "related input"
    assert (tmp_path / "source.txt").read_text() == "other source"


def test_simulation_accepts_generated_spd_in_tool_working_directory(tmp_path, monkeypatch):
    (tmp_path / "core.ip").write_text("source IP")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.ip]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls"
    tool = bindir / "qsys-generate"
    tool.write_text(
        "#!/bin/sh\n/bin/mkdir -p core\n"
        f'printf "run\\n" >> "{log}"\n'
        'printf "generated" > core/hdl.sv\n'
        'printf \'<sim><file path="hdl.sv" type="SYSTEM_VERILOG" library="work"/></sim>\' > core/core.spd\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    observed = []

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.path.read_text() for ref in project.files(file_type="systemverilogfile"))

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "simulation"])

    def run():
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        File._cache.clear()
        Fileset._cache.clear()
        return main()

    assert run() is None
    assert observed == ["generated"]
    assert run() is None
    assert observed == ["generated", "generated"]
    assert log.read_text().splitlines() == ["run"]


def test_qsys_and_nested_ip_workdirs_preserve_relative_inputs(tmp_path, monkeypatch):
    (tmp_path / "system.qsys").write_text('<parameter name="logicalView">sub/core.ip</parameter>')
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub/core.ip").write_text("source IP")
    (tmp_path / "sub/input.hex").write_text("related input")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [system.qsys]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nfor arg in "$@"; do case "$arg" in *.ip|*.qsys) input="$arg";; esac; done\n'
        'case "$input" in *.qsys) [ -f sub/input.hex ] || exit 1;; *.ip) [ -f input.hex ] || exit 1;; esac\n'
        'base="${input%.*}"\nname="${base##*/}"\n/bin/mkdir -p "$base"\n'
        "printf '<sim></sim>' > \"$base/$name.spd\"\n"
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "simulation"])

    assert main() is None
    assert (tmp_path / "sub/input.hex").read_text() == "related input"


@pytest.mark.parametrize("flow, options", [("quartus-dse", []), ("quartus-dse", ["--gui"]), ("quartus-export", [])])
def test_legacy_quartus_flows_record_vendor_outputs_between_runs(tmp_path, flow, options):
    (tmp_path / "core.ip").write_text("source IP")
    (tmp_path / "core").mkdir()
    (tmp_path / "core/input.hex").write_text("source input")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, core.ip]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stage = tmp_path / "build" / flow / "quartus_generator/ips/core"
    for name in ("quartus", "quartus_dse", "quartus_dsew"):
        tool = bindir / name
        if name.startswith("quartus_dse"):
            tool.write_text(f'#!/bin/sh\nprintf "dse output" > "{stage}/dse.generated"\n')
        else:
            tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    tool = bindir / "quartus_sh"
    tool.write_text(f'#!/bin/sh\nprintf "vendor output" > "{stage}/vendor.generated"\n')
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
        flow,
        *options,
    ]

    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    assert (stage / "vendor.generated").read_text() == "vendor output"
    second = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode == 0, second.stderr
    assert (stage / "vendor.generated").read_text() == "vendor output"
    if flow == "quartus-dse":
        assert (stage / "dse.generated").read_text() == "dse output"
    assert (tmp_path / "core.ip").read_text() == "source IP"
    assert (tmp_path / "core/input.hex").read_text() == "source input"


@pytest.mark.parametrize("flow, flow_class", [("quartus-dse", QuartusDseFlow), ("quartus-export", QuartusExportFlow)])
def test_legacy_quartus_flows_refuse_unowned_data_before_tools(tmp_path, monkeypatch, flow, flow_class):
    (tmp_path / "core.ip").write_text("source IP")
    (tmp_path / "core").mkdir()
    (tmp_path / "core/input.hex").write_text("source input")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, core.ip]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("quartus", "quartus_sh", "quartus_dse"):
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\nprintf "invoked" > "{calls}"\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    unrelated = tmp_path / "build" / flow / "quartus_generator/ips/core/unrelated.txt"

    class OtherGenerator(Generator):
        priority = 1

        def run(self, context, config, project, flow, generator_dir):
            unrelated.write_text("user data")

    classes = {
        "parser": SimplHdlParser,
        "quartus_generator": QuartusGenerator,
        "other": OtherGenerator,
        flow: flow_class,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), flow])

    assert main() == 1
    assert unrelated.read_text() == "user data"
    assert not calls.exists()


@pytest.mark.parametrize("flow", ["quartus", "quartus-dse", "quartus-export"])
@pytest.mark.parametrize("relative_output", [False, True])
def test_quartus_accepts_symlinked_user_selected_output_root(tmp_path, flow, relative_output):
    source = tmp_path / "core.ip"
    source.write_text("source IP")
    (tmp_path / "core").mkdir()
    (tmp_path / "core/input.hex").write_text("related input")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, core.ip]\n")
    actual = tmp_path / "actual-build"
    actual.mkdir()
    output = tmp_path / "build"
    output.symlink_to(actual, target_is_directory=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    workspace = actual / flow / "quartus_generator/ips/core"
    for name in ("quartus_sh", "quartus", "quartus_dse"):
        tool = bindir / name
        if name == "quartus_sh":
            tool.write_text(f'#!/bin/sh\nprintf "vendor output" > "{workspace}/vendor.generated"\n')
        else:
            tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    selected_output = "build" if relative_output else str(output)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", selected_output, flow]

    result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    staged = actual / flow / "quartus_generator/ips/core.ip"
    assert staged.read_text() == source.read_text() == "source IP"
    assert (workspace / "vendor.generated").read_text() == "vendor output"
    source.write_text("updated IP")
    second = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode == 0, second.stderr
    assert staged.read_text() == source.read_text() == "updated IP"
    assert (workspace / "vendor.generated").read_text() == "vendor output"
    assert (tmp_path / "core/input.hex").read_text() == "related input"
    declared = output / flow / "quartus_generator/ips/core/vendor.generated"
    spec.write_text(
        f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - top.sv\n  - core.ip\n  - {declared}\n"
    )
    source.write_text("newer IP")
    blocked = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert blocked.returncode != 0
    assert declared.read_text() == "vendor output"
    assert staged.read_text() == "updated IP"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, core.ip]\n")
    staged.unlink()
    os.link(source, staged)
    hardlinked = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert hardlinked.returncode != 0
    assert source.read_text() == "newer IP"
    assert os.path.samefile(source, staged)
    assert output.is_symlink()


def test_symlink_inside_staging_remains_unsafe_with_symlinked_output_root(tmp_path):
    (tmp_path / "core.ip").write_text("source IP")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip]\n")
    actual = tmp_path / "actual-build"
    (actual / "quartus/quartus_generator").mkdir(parents=True)
    output = tmp_path / "build"
    output.symlink_to(actual, target_is_directory=True)
    victim = tmp_path / "victim"
    victim.mkdir()
    (actual / "quartus/quartus_generator/ips").symlink_to(victim, target_is_directory=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(output), "quartus"]

    result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert list(victim.iterdir()) == []


def test_generated_quartus_inspection_uses_symlinked_output_root(tmp_path):
    source = tmp_path / "core.ip"
    source.write_text("source IP")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.ip]\n")
    actual = tmp_path / "actual-build"
    actual.mkdir()
    output = tmp_path / "build"
    output.symlink_to(actual, target_is_directory=True)
    env = os.environ.copy()
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(output),
        "info",
        "--flow",
        "quartus",
        "--files",
        "--generate",
    ]

    result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    staged = actual / "info/quartus/quartus_generator/ips/core.ip"
    assert staged.read_text() == source.read_text() == "source IP"
    assert str(staged) in result.stdout.replace("\n", "")


def test_output_root_with_symlink_and_parent_keeps_filesystem_semantics(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "core.ip").write_text("source IP")
    spec = project_dir / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [core.ip]\n")
    outside = tmp_path / "outside"
    (outside / "nested").mkdir(parents=True)
    actual = outside / "actual-build"
    actual.mkdir()
    (project_dir / "redirect").symlink_to(outside / "nested", target_is_directory=True)
    output = project_dir / "redirect/../actual-build"
    unrelated = project_dir / "actual-build"
    unrelated.mkdir()
    (unrelated / "user.txt").write_text("user data")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(output), "quartus"]

    result = subprocess.run(command, cwd=project_dir, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert (actual / "quartus/quartus_generator/ips/core.ip").read_text() == "source IP"
    assert (unrelated / "user.txt").read_text() == "user data"
    assert not (unrelated / "quartus").exists()


def test_qsys_staging_excludes_active_flow_log_but_keeps_other_files(tmp_path, monkeypatch):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "system.qsys").write_text('<parameter name="logicalView">sub/core.ip</parameter>')
    (project_dir / "sub").mkdir()
    (project_dir / "sub/core.ip").write_text("source IP")
    spec = project_dir / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [system.qsys]\n")
    actual = tmp_path / "actual-build"
    actual.mkdir()
    (actual / "user-owned.txt").write_text("keep")
    output = project_dir / "build"
    output.symlink_to(actual, target_is_directory=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nfor arg in "$@"; do case "$arg" in *.ip|*.qsys) input="$arg";; esac; done\n'
        'base="${input%.*}"\nname="${base##*/}"\n/bin/mkdir -p "$base"\n'
        "printf '<sim></sim>' > \"$base/$name.spd\"\n"
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "simulation"])

    assert main() is None
    stage = actual / "simulation/quartus_generator/qsys/system"
    assert (actual / "user-owned.txt").read_text() == "keep"
    assert (stage / "build/user-owned.txt").read_text() == "keep"
    assert not (stage / "build/simulation/simplhdl.log").exists()


@pytest.mark.parametrize("root_kind", ["direct", "parent", "internal", "ancestor"])
def test_qsys_simulation_with_symlinked_output_root_outside_project(tmp_path, monkeypatch, root_kind):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "system.qsys").write_text('<parameter name="logicalView">sub/core.ip</parameter>')
    (project_dir / "sub").mkdir()
    (project_dir / "sub/core.ip").write_text("source IP")
    (project_dir / "sub/input.hex").write_text("related input")
    (project_dir / "alias").symlink_to("sub", target_is_directory=True)
    spec = project_dir / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [system.qsys]\n")
    actual = tmp_path / "actual-build"
    actual.mkdir()
    if root_kind == "direct":
        output = project_dir / "build"
        output.symlink_to(actual, target_is_directory=True)
        output_link = output
    elif root_kind == "parent":
        nested = tmp_path / "nested"
        nested.mkdir()
        output_link = project_dir / "redirect"
        output_link.symlink_to(nested, target_is_directory=True)
        output = project_dir / "redirect/../actual-build"
    elif root_kind == "internal":
        output_link = project_dir / "alias"
        output = output_link / "build"
        actual = project_dir / "sub/build"
        actual.mkdir()
    else:
        output_link = None
        output = tmp_path
        actual = tmp_path
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nfor arg in "$@"; do case "$arg" in *.ip|*.qsys) input="$arg";; esac; done\n'
        'base="${input%.*}"\nname="${base##*/}"\n/bin/mkdir -p "$base"\n'
        "printf '<sim></sim>' > \"$base/$name.spd\"\n"
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "simulation"])

    def run():
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        File._cache.clear()
        Fileset._cache.clear()
        return main()

    assert run() is None
    stage = actual / "simulation/quartus_generator/qsys/system"
    assert (stage / "sub/input.hex").read_text() == "related input"
    assert (stage / "alias/input.hex").read_text() == "related input"
    if root_kind == "internal":
        assert not (stage / "alias/build").exists()
    elif output_link is not None:
        assert not (stage / output_link.name).exists()
    assert run() is None
    assert (project_dir / "sub/input.hex").read_text() == "related input"
    if output_link is not None:
        assert output_link.is_symlink()
    outside = tmp_path / "outside.hex"
    outside.write_text("unrelated")
    (project_dir / "unsafe").symlink_to(outside)
    assert run() == 1
    assert outside.read_text() == "unrelated"


def test_qsys_preserves_related_input_inside_symlinked_output_root(tmp_path, monkeypatch):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "system.qsys").write_text('<parameter name="logicalView">build/core.ip</parameter>')
    spec = project_dir / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [system.qsys]\n")
    actual = tmp_path / "actual-build"
    actual.mkdir()
    source = actual / "core.ip"
    source.write_text("declared related source")
    (actual / "core").mkdir()
    (actual / "core/input.hex").write_text("related input")
    output = project_dir / "build"
    output.symlink_to(actual, target_is_directory=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nfor arg in "$@"; do case "$arg" in *.ip|*.qsys) input="$arg";; esac; done\n'
        f'printf "run\\n" >> "{calls}"\n'
        'base="${input%.*}"\nname="${base##*/}"\n/bin/mkdir -p "$base"\n'
        "printf '<sim></sim>' > \"$base/$name.spd\"\n"
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "simulation"])

    assert main() is None
    staged = actual / "simulation/quartus_generator/qsys/system/build"
    assert (staged / "core.ip").read_text() == "declared related source"
    assert (staged / "core/input.hex").read_text() == "related input"
    assert source.read_text() == "declared related source"
    assert (actual / "core/input.hex").read_text() == "related input"
    assert calls.read_text().splitlines() == ["run", "run"]
    outside = tmp_path / "outside.hex"
    outside.write_text("unrelated")
    (actual / "core/unsafe").symlink_to(outside)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    File._cache.clear()
    Fileset._cache.clear()
    assert main() == 1
    assert outside.read_text() == "unrelated"
    assert calls.read_text().splitlines() == ["run", "run"]


@pytest.mark.parametrize("linked", [False, True])
def test_qsys_keeps_related_input_in_selected_output_root(tmp_path, monkeypatch, linked):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "system.qsys").write_text('<parameter name="logicalView">build/core.ip</parameter>')
    spec = project_dir / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [system.qsys]\n")
    output = project_dir / "build"
    if linked:
        actual = project_dir / "actual-build"
        actual.mkdir()
        output.symlink_to(actual, target_is_directory=True)
    else:
        output.mkdir()
    source = output / "core.ip"
    source.write_text("related source")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nfor arg in "$@"; do case "$arg" in *.ip|*.qsys) input="$arg";; esac; done\n'
        'base="${input%.*}"\nname="${base##*/}"\n/bin/mkdir -p "$base"\n'
        "printf '<sim></sim>' > \"$base/$name.spd\"\n"
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(output), "simulation"])

    assert main() is None
    stage = output / "simulation/quartus_generator/qsys/system"
    assert (stage / "build/core.ip").read_text() == "related source"
    assert source.read_text() == "related source"


@pytest.mark.parametrize("relative_output", [False, True])
@pytest.mark.parametrize("root_kind", ["direct", "parent"])
@pytest.mark.parametrize("declare_related", [False, True])
def test_qsys_stages_related_input_under_selected_root_symlink_ancestor(
    tmp_path, relative_output, root_kind, declare_related
):
    project = tmp_path / "project"
    project.mkdir()
    external = tmp_path / "external"
    output = external / "build"
    output.mkdir(parents=True)
    (project / "link").symlink_to(external, target_is_directory=True)
    selected_relative = "link/build" if root_kind == "direct" else "link/build/../build"
    selected = project / selected_relative
    source = output / "core.ip"
    source.write_text("related IP")
    (output / "core").mkdir()
    (output / "core/input.hex").write_text("related memory")
    (output / "core/alias.hex").symlink_to("input.hex")
    os.link(output / "core/input.hex", output / "core/hard.hex")
    (output / "quartus").mkdir()
    other = output / "quartus/user.txt"
    other.write_text("keep this input")
    (project / "system.qsys").write_text('<parameter name="logicalView">link/build/core.ip</parameter>')
    spec = project / "project.yml"
    files = f"[system.qsys, {source}, {other}]" if declare_related else "[system.qsys]"
    spec.write_text(f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: {files}\n")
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
    selected_argument = selected_relative if relative_output else str(selected)
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", selected_argument, "quartus"]

    result = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    stage = output / "quartus/quartus_generator/qsys/system/link/build"
    assert (stage / "core.ip").read_text() == "related IP"
    assert (stage / "core/input.hex").read_text() == "related memory"
    assert (stage / "core/alias.hex").read_text() == "related memory"
    assert not (stage / "core/alias.hex").is_symlink()
    assert (stage / "core/hard.hex").read_text() == "related memory"
    assert not os.path.samefile(stage / "core/hard.hex", output / "core/input.hex")
    assert (stage / "quartus/user.txt").read_text() == "keep this input"
    assert not (stage / "quartus/quartus_generator").exists()
    assert source.read_text() == "related IP"
    assert (output / "core/input.hex").read_text() == "related memory"
    assert (output / "core/alias.hex").is_symlink()
    assert other.read_text() == "keep this input"
    assert (project / "link").is_symlink()
    generator_alias = output / "generator-alias"
    generator_alias.symlink_to(output / "quartus/quartus_generator", target_is_directory=True)
    again = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
    assert again.returncode == 0, again.stderr
    assert not (stage / "quartus/quartus_generator").exists()
    assert not (stage / "generator-alias").exists()
    assert generator_alias.is_symlink()
    assert source.read_text() == "related IP"


def test_qsys_source_inside_generator_directory_does_not_copy_its_outputs(tmp_path):
    output = tmp_path / "build"
    generator_dir = output / "quartus/quartus_generator"
    generator_dir.mkdir(parents=True)
    source = generator_dir / "system.qsys"
    source.write_text("source Qsys")
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [{source}]\n")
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
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(output), "quartus"]

    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    second = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode == 0, second.stderr
    stage = generator_dir / "qsys/system"
    assert (stage / "system.qsys").read_text() == "source Qsys"
    assert not (stage / "qsys/system/system.qsys").exists()
    assert source.read_text() == "source Qsys"


def test_qsys_related_ancestor_link_reaches_icarus_without_recursive_staging(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    external = tmp_path / "external"
    output = external / "build"
    output.mkdir(parents=True)
    (project / "link").symlink_to(external, target_is_directory=True)
    source = output / "core.ip"
    source.write_text("related IP")
    (output / "core").mkdir()
    (output / "core/input.hex").write_text("related memory")
    (project / "system.qsys").write_text('<parameter name="logicalView">link/build/core.ip</parameter>')
    spec = project / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\ntop: top\nfiles: [system.qsys]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    compiler = bindir / "iverilog"
    compiler.write_text("#!/bin/sh\nexit 0\n")
    compiler.chmod(0o755)
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nfor arg in "$@"; do case "$arg" in *.ip|*.qsys) input="$arg";; esac; done\n'
        'base="${input%.*}"\nname="${base##*/}"\n/bin/mkdir -p "$base"\n'
        "printf '<sim></sim>' > \"$base/$name.spd\"\n"
    )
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
        str(project / "link/build"),
        "icarus",
        "--step",
        "generate",
    ]

    result = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    stage = output / "icarus/quartus_generator/qsys/system/link/build"
    assert (stage / "core.ip").read_text() == "related IP"
    assert (stage / "core/input.hex").read_text() == "related memory"
    assert not (stage / "icarus/quartus_generator").exists()
    assert source.read_text() == "related IP"


def test_qsys_rejects_related_input_escaping_selected_root_through_ancestor_link(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    external = tmp_path / "external"
    output = external / "build"
    output.mkdir(parents=True)
    (project / "link").symlink_to(external, target_is_directory=True)
    secret = tmp_path / "outside.ip"
    secret.write_text("unrelated source")
    (output / "core.ip").symlink_to(secret)
    (project / "system.qsys").write_text('<parameter name="logicalView">link/build/core.ip</parameter>')
    spec = project / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [system.qsys]\n")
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
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(project / "link/build"),
        "quartus",
    ]

    result = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert secret.read_text() == "unrelated source"
    assert (output / "core.ip").is_symlink()
    assert not calls.exists()


def test_qsys_rejects_related_input_inside_its_generator_output(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    external = tmp_path / "external"
    output = external / "build"
    generator_dir = output / "quartus/quartus_generator"
    generator_dir.mkdir(parents=True)
    (project / "link").symlink_to(external, target_is_directory=True)
    source = generator_dir / "core.ip"
    source.write_text("protected source")
    (project / "system.qsys").write_text(
        '<parameter name="logicalView">link/build/quartus/quartus_generator/core.ip</parameter>'
    )
    spec = project / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [system.qsys]\n")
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
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(project / "link/build"),
        "quartus",
    ]

    result = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert source.read_text() == "protected source"
    assert not (generator_dir / "qsys/system/system.qsys").exists()
    assert not calls.exists()
