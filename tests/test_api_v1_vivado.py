from __future__ import annotations

import os
import subprocess
import sys
from importlib.metadata import EntryPoint
from zipfile import ZipFile

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_vivado.ipxact import VivadoGenerator
from simplhdl_vivado.vivadoflow import VivadoFlow


def test_vivado_stages_ip_before_vendor_tool_and_preserves_source_view(tmp_path, monkeypatch):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    rtl = tmp_path / "top.sv"
    rtl.write_text("module top; endmodule")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: xc7z007sclg225-2\ntop: top\nfiles:\n  - top.sv\n  - core.xci\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = re.search(r\'import_ip "([^"]+)"\', script).group(1)\n'
        'pathlib.Path(ip).write_text("modified by vendor")\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    observed = []

    class Observe(Generator):
        def run(self, context, config, project, flow, generator_dir):
            observed.append((project.files(view="source"), project.files()))

    classes = {"parser": SimplHdlParser, "vivado_generator": VivadoGenerator, "observe": Observe, "vivado": VivadoFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vivado", "--step", "project"]
    )

    assert main() is None
    source, active = observed[0]
    assert [ref.path for ref in source] == [rtl, ip]
    assert active[0].path == rtl
    assert active[1].path != ip
    assert active[1].path.read_text() == "modified by vendor"
    assert ip.read_text() == "<component/>"
    assert "create_project -force -part xc7z007sclg225-2 demo" in (tmp_path / "build/vivado/project.tcl").read_text()
    assert issubclass(VivadoFlow, Flow)


@pytest.mark.parametrize("link", ["plain", "symlink", "hardlink"])
def test_vivado_stages_relative_ip_dependencies(tmp_path, monkeypatch, link):
    ip = tmp_path / "core.xci"
    ip.write_text("<component><value>data/init.coe</value></component>")
    related = tmp_path / "data/init.coe"
    related.parent.mkdir()
    if link != "plain":
        original = related.parent / "original.coe"
        original.write_text("original data")
        if link == "symlink":
            related.symlink_to("original.coe")
        else:
            os.link(original, related)
    else:
        related.write_text("original data")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        '(ip.parent / "data/init.coe").write_text("modified data")\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    classes = {"parser": SimplHdlParser, "vivado_generator": VivadoGenerator, "vivado": VivadoFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vivado", "--step", "project"]
    )

    assert main() is None
    assert related.read_text() == "original data"
    if link != "plain":
        assert original.read_text() == "original data"
    staged = tmp_path / "build/vivado/vivado_generator/ips/core/data/init.coe"
    assert not staged.is_symlink()
    assert staged.read_text() == "modified data"


def test_vivado_refreshes_a_tool_modified_copy_and_changed_source_on_later_runs(tmp_path):
    ip = tmp_path / "core.xci"
    ip.write_text("<component>first</component>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\n"
        "import os, pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'with open(os.environ["VIVADO_TEST_LOG"], "a") as log: log.write(ip.read_text() + "\\n")\n'
        'ip.write_text("vendor modified")\n'
    )
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", VIVADO_TEST_LOG=str(tmp_path / "seen"))
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "vivado",
        "--step",
        "project",
    ]
    for index, contents in enumerate(
        ("<component>first</component>", "<component>first</component>", "<component>other</component>")
    ):
        ip.write_text(contents)
        if index == 1:
            staged = tmp_path / "build/vivado/vivado_generator/ips/core/core.xci"
            staged.unlink()
            os.link(ip, staged)
        result = subprocess.run(command, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        assert ip.read_text() == contents
    assert (tmp_path / "seen").read_text().splitlines() == [
        "<component>first</component>",
        "<component>first</component>",
        "<component>other</component>",
    ]


def test_vivado_rejects_unresolved_environment_paths_before_tool_execution(tmp_path):
    ip = tmp_path / "core.xci"
    ip.write_text("<component><value>$IP_ROOT/init.coe</value></component>")
    original = tmp_path / "init.coe"
    original.write_text("keep")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\nprintf touched > "$IP_ROOT/init.coe"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", IP_ROOT=str(tmp_path))
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "vivado",
        "--step",
        "project",
    ]
    result = subprocess.run(command, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert "Unsafe" in result.stderr
    assert original.read_text() == "keep"


def test_vivado_rejects_dependency_symlinks_outside_the_ip_directory(tmp_path):
    ipdir = tmp_path / "ip"
    ipdir.mkdir()
    ip = ipdir / "core.xci"
    ip.write_text("<component><value>linked.coe</value></component>")
    outside = tmp_path / "outside.coe"
    outside.write_text("keep")
    (ipdir / "linked.coe").symlink_to(outside)
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - ip/core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\nprintf touched > "$OUTSIDE"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OUTSIDE=str(outside))
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "vivado",
        "--step",
        "project",
    ]
    result = subprocess.run(command, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert outside.read_text() == "keep"


def test_vivado_ip_expands_for_legacy_simulation_workflows(tmp_path, monkeypatch):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    hdl = tmp_path / "core.sv"
    hdl.write_text("module core; endmodule")
    (tmp_path / "core.xml").write_text(
        '<component xmlns="http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009">'
        "<model><views><view><name>verilogsimulation</name><fileSetRef><localName>sim</localName></fileSetRef>"
        "</view></views></model><fileSets><fileSet><name>sim</name><file><name>core.sv</name>"
        "<fileType>systemVerilogSource</fileType><logicalName>work</logicalName></file></fileSet></fileSets></component>"
    )
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(ip)

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"questasim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(project.files(generated=True))

    classes = {"parser": TestParser, "vivado_generator": VivadoGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "simulation"])

    assert main() is None
    assert [ref.path for ref in observed] == [hdl]
    assert observed[0].library == "work"
    assert [ref.path for ref in observed[0].inputs] == [ip]


def test_vivado_relocates_only_implementation_use_of_a_shared_path(tmp_path, monkeypatch):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    observed = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.part = "device"
                project.top_levels = ["top"]
                fileset = project.add_fileset("inputs")
                fileset.add_file(ip, usage=["implementation"], library="impl")
                fileset.add_file(ip, usage=["simulation"], library="sim")

    class Observe(Generator):
        def run(self, context, config, project, flow, generator_dir):
            observed.append(
                (project.files(usage="implementation"), project.files(usage="simulation"), project.files(view="source"))
            )

    classes = {"parser": TestParser, "vivado_generator": VivadoGenerator, "observe": Observe, "vivado": VivadoFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vivado", "--step", "project"]
    )

    assert main() is None
    implementation, simulation, source = observed[0]
    assert implementation[0].path != ip and implementation[0].library == "impl"
    assert simulation[0].path == ip and simulation[0].library == "sim"
    assert [ref.path for ref in source] == [ip, ip]


@pytest.mark.parametrize("case", ["unknown", "collision"])
def test_vivado_reports_staging_conflicts_without_overwriting_inputs(tmp_path, case):
    first = tmp_path / "first/core.xci"
    first.parent.mkdir()
    first.write_text("<component>first</component>")
    spec = tmp_path / "project.yml"
    files = "  - first/core.xci\n"
    if case == "collision":
        second = tmp_path / "second/core.xci"
        second.parent.mkdir()
        second.write_text("<component>second</component>")
        files += "  - second/core.xci\n"
    else:
        unrelated = tmp_path / "build/vivado/vivado_generator/ips/core/core.xci"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text("unrelated")
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n" + files)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\ntouch "$TOOL_CALLED"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", TOOL_CALLED=str(tmp_path / "called"))
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "vivado",
        "--step",
        "project",
    ]

    result = subprocess.run(command, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert ("ownership" if case == "unknown" else "collision") in result.stderr.lower()
    assert first.read_text() == "<component>first</component>"
    assert not (tmp_path / "called").exists()
    if case == "unknown":
        assert unrelated.read_text() == "unrelated"
    else:
        assert second.read_text() == "<component>second</component>"


def test_vivado_rejects_unsafe_paths_in_xcix_archives(tmp_path):
    original = tmp_path / "init.coe"
    original.write_text("keep")
    ip = tmp_path / "core.xcix"
    with ZipFile(ip, "w") as archive:
        archive.writestr("core/core.xml", f"<component><value>{original}</value></component>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xcix\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\nprintf touched > "$IP_ROOT/init.coe"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", IP_ROOT=str(tmp_path))
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "vivado",
        "--step",
        "project",
    ]
    result = subprocess.run(command, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert "Unsafe" in result.stderr
    assert original.read_text() == "keep"


def test_vivado_uses_a_staged_xcix_archive(tmp_path):
    ip = tmp_path / "core.xcix"
    with ZipFile(ip, "w") as archive:
        archive.writestr("core/core.xml", "<component/>")
    original = ip.read_bytes()
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xcix\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'add_files -norecurse "([^"]+)"\', script).group(1))\n'
        'ip.write_text("modified")\n'
    )
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "vivado",
        "--step",
        "project",
    ]
    result = subprocess.run(command, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert ip.read_bytes() == original
    assert (tmp_path / "build/vivado/vivado_generator/ips/core/core.xcix").read_text() == "modified"


def test_simulation_refuses_to_overwrite_unowned_xcix_extraction(tmp_path, monkeypatch):
    ip = tmp_path / "core.xcix"
    with ZipFile(ip, "w") as archive:
        archive.writestr("core/core.xml", "<component/>")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    unrelated = tmp_path / "build/simulation/vivado_generator/ips/core/core.xml"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("unrelated")
    ran_flow = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(ip)

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"questasim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            ran_flow.append(True)

    classes = {"parser": TestParser, "vivado_generator": VivadoGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "simulation"])

    assert main() == 1
    assert unrelated.read_text() == "unrelated"
    assert not ran_flow


def test_simulation_refresh_removes_only_owned_obsolete_archive_members(tmp_path):
    ip = tmp_path / "core.xcix"
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles:\n  - core.xcix\n")
    runner = tmp_path / "run.py"
    runner.write_text(
        "import sys\n"
        "from importlib.metadata import EntryPoint\n"
        "from simplhdl.__main__ import main\n"
        "from simplhdl.api.v1 import Flow, FlowInfo\n"
        "from simplhdl_parser.simplhdlparser import SimplHdlParser\n"
        "from simplhdl_vivado.ipxact import VivadoGenerator\n"
        "import simplhdl.plugin.loader as loader\n"
        "class Sim(Flow):\n"
        " def describe(self, context, config, project, build_dir):\n"
        '  return FlowInfo(categories={"simulation"}, tools={"questasim"}, build_dir=build_dir)\n'
        " def run(self, context, config, project, info): pass\n"
        'classes = {"parser": SimplHdlParser, "vivado_generator": VivadoGenerator, "simulation": Sim}\n'
        'loader.get_external_plugins = lambda group: [EntryPoint(name=n, value="test:"+n, group=group) for n in classes]\n'
        "EntryPoint.load = lambda self: classes[self.name]\n"
        'sys.argv = ["simpl", "--projectspec", sys.argv[1], "-o", sys.argv[2], "simulation"]\n'
        "raise SystemExit(main() or 0)\n"
    )
    command = [sys.executable, str(runner), str(spec), str(tmp_path / "build")]
    with ZipFile(ip, "w") as archive:
        archive.writestr("core/core.xml", "<component/>")
        archive.writestr("core/stale.sv", "old")
    first = subprocess.run(command, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    extracted = tmp_path / "build/simulation/vivado_generator/ips/core"
    assert (extracted / "stale.sv").read_text() == "old"
    with ZipFile(ip, "w") as archive:
        archive.writestr("core/core.xml", "<component/>")
    (extracted / "stale.sv").write_text("replacement")
    second = subprocess.run(command, text=True, capture_output=True)
    assert second.returncode != 0
    assert (extracted / "stale.sv").read_text() == "replacement"
    (extracted / "stale.sv").write_text("old")
    unrelated = extracted / "unrelated.txt"
    unrelated.write_text("keep")
    second = subprocess.run(command, text=True, capture_output=True)
    assert second.returncode != 0
    assert (extracted / "stale.sv").read_text() == "old"
    assert unrelated.read_text() == "keep"
    retained = tmp_path / "retained.txt"
    unrelated.rename(retained)
    third = subprocess.run(command, text=True, capture_output=True)
    assert third.returncode == 0, third.stderr
    assert not (extracted / "stale.sv").exists()
    assert retained.read_text() == "keep"


@pytest.mark.parametrize("name", ["data/init.coe", ".simplhdl-owner.json"])
def test_vivado_protects_declared_source_paths_inside_the_staging_workspace(tmp_path, name):
    ip = tmp_path / "core.xci"
    ip.write_text("<component><value>data/init.coe</value></component>")
    related = tmp_path / "data/init.coe"
    related.parent.mkdir()
    related.write_text("source data")
    spec = tmp_path / "project.yml"
    header = "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n"
    spec.write_text(header)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\necho called >> "$TOOL_LOG"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", TOOL_LOG=str(tmp_path / "called"))
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "vivado",
        "--step",
        "project",
    ]
    first = subprocess.run(command, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    declared = tmp_path / "build/vivado/vivado_generator/ips/core" / name
    contents = declared.read_bytes()
    spec.write_text(header + f"  - {declared}\n")

    second = subprocess.run(command, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert declared.read_bytes() == contents
    assert (tmp_path / "called").read_text().splitlines() == ["called"]


@pytest.mark.parametrize("declared_source", [False, True])
def test_vivado_rejects_other_data_inside_the_ip_workspace(tmp_path, declared_source):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    header = "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n"
    spec.write_text(header)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'other = ip.parent / "important.txt"\n'
        'if other.exists(): other.write_text("touched")\n'
    )
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "vivado",
        "--step",
        "project",
    ]
    first = subprocess.run(command, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    declared = tmp_path / "build/vivado/vivado_generator/ips/core/important.txt"
    declared.write_text("keep")
    if declared_source:
        spec.write_text(header + f"  - {declared}\n")

    second = subprocess.run(command, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert declared.read_text() == "keep"
