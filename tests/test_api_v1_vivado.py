from __future__ import annotations

import os
import subprocess
import sys
from importlib.metadata import EntryPoint
from zipfile import ZipFile

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import FileProperty, FileType, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowBase, FlowCategory, FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.files import SystemVerilogFile, UsedIn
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


def test_vivado_refuses_unstaged_ip_when_the_generator_is_unavailable(tmp_path, monkeypatch):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\nprintf touched > "$ORIGINAL"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("ORIGINAL", str(ip))
    classes = {"parser": SimplHdlParser, "vivado": VivadoFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vivado", "--step", "project"]
    )

    assert main() == 1
    assert ip.read_text() == "<component/>"


def test_vivado_rechecks_unowned_workspace_data_after_other_generators(tmp_path, monkeypatch):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\nprintf touched > "$UNOWNED"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    unowned = tmp_path / "build/vivado/vivado_generator/ips/core/unowned.txt"
    monkeypatch.setenv("UNOWNED", str(unowned))

    class OtherGenerator(Generator):
        priority = 0

        def run(self, context, config, project, flow, generator_dir):
            unowned.write_text("keep")

    classes = {
        "parser": SimplHdlParser,
        "vivado_generator": VivadoGenerator,
        "other": OtherGenerator,
        "vivado": VivadoFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vivado", "--step", "project"]
    )

    assert main() == 1
    assert unowned.read_text() == "keep"
    assert ip.read_text() == "<component/>"


def test_vivado_default_relative_build_directory_stages_ip(tmp_path):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "vivado", "--step", "project"],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert ip.read_text() == "<component/>"
    assert (tmp_path / "_build/vivado/vivado_generator/ips/core/core.xci").is_file()


def test_vivado_accepts_a_safe_symlinked_output_root(tmp_path):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    actual_build = tmp_path / "actual-build"
    actual_build.mkdir()
    selected_build = tmp_path / "build"
    selected_build.symlink_to(actual_build, target_is_directory=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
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
        str(selected_build),
        "vivado",
        "--step",
        "project",
    ]
    result = subprocess.run(command, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert ip.read_text() == "<component/>"
    assert (actual_build / "vivado/vivado_generator/ips/core/core.xci").read_text() == "modified"


def test_vivado_tcl_preserves_special_characters_in_ip_paths(tmp_path):
    ip = tmp_path / "core[1] $test.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    spec.write_text(
        '#%SimplAPI=1.0\nproject: "demo[1] $test"\npart: device\ntop: top\nfiles:\n  - "core[1] $test.xci"\n'
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'path = re.search(r\'import_ip "([^"]+)"\', script).group(1)\n'
        'assert chr(92) + "[" in path and chr(92) + "$" in path\n'
        'for char in "[]$": path = path.replace(chr(92) + char, char)\n'
        'pathlib.Path(path).write_text("modified")\n'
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
    assert ip.read_text() == "<component/>"
    assert (tmp_path / "build/vivado/vivado_generator/ips/core[1] $test/core[1] $test.xci").read_text() == "modified"
    assert '"demo\\[1\\] \\$test"' in (tmp_path / "build/vivado/project.tcl").read_text()


def test_vivado_rejects_project_names_that_escape_the_build_directory(tmp_path):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    spec.write_text('#%SimplAPI=1.0\nproject: "../../escape"\npart: device\ntop: top\nfiles:\n  - core.xci\n')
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
    assert not (tmp_path / "called").exists()
    assert ip.read_text() == "<component/>"


def test_existing_style_vivado_target_stages_ip(tmp_path):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        "targets:\n  synth: vivado --step project\nfiles:\n  - core.xci\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'ip.write_text("modified")\n'
    )
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "run", "-t", "synth"], cwd=tmp_path, env=env, text=True, capture_output=True
    )
    assert result.returncode == 0, result.stderr
    assert ip.read_text() == "<component/>"
    assert (tmp_path / "_build/vivado/vivado_generator/ips/core/core.xci").read_text() == "modified"


@pytest.mark.parametrize("flow_args", [["--gui"], ["--archive", "project"]])
def test_vivado_refuses_to_open_an_unowned_existing_project(tmp_path, flow_args):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    build = tmp_path / "build/vivado"
    build.mkdir(parents=True)
    (build / "demo.xpr").write_text(str(ip))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\nprintf touched > "$ORIGINAL"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", ORIGINAL=str(ip))
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(spec),
        "-o",
        str(tmp_path / "build"),
        "vivado",
        *flow_args,
    ]
    result = subprocess.run(command, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert ip.read_text() == "<component/>"
    assert (build / "demo.xpr").read_text() == str(ip)


@pytest.mark.parametrize("flow_args", [["--gui"], ["--archive", "project"]])
def test_vivado_can_reopen_its_own_project(tmp_path, flow_args):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\necho project > demo.xpr\necho called >> "$TOOL_LOG"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", TOOL_LOG=str(tmp_path / "called"))
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vivado"]
    first = subprocess.run([*command, "--step", "project"], env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    second = subprocess.run([*command, *flow_args], env=env, text=True, capture_output=True)
    assert second.returncode == 0, second.stderr
    assert ip.read_text() == "<component/>"
    assert (tmp_path / "called").read_text().splitlines() == ["called", "called"]


def test_vivado_does_not_open_an_owned_project_with_stale_ip_selection(tmp_path):
    first_ip = tmp_path / "first.xci"
    second_ip = tmp_path / "second.xci"
    first_ip.write_text("<component/>")
    second_ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    header = "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n"
    spec.write_text(header + "  - first.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\necho project > demo.xpr\nif [ -e "$UNOWNED" ]; then printf touched > "$UNOWNED"; fi\n')
    tool.chmod(0o755)
    unowned = tmp_path / "build/vivado/vivado_generator/ips/first/important.txt"
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", UNOWNED=str(unowned))
    command = [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "vivado"]
    first = subprocess.run([*command, "--step", "project"], env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    unowned.write_text("keep")
    spec.write_text(header + "  - second.xci\n")

    second = subprocess.run([*command, "--gui"], env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert unowned.read_text() == "keep"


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


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_vivado_copies_linked_ip_sources_without_linking_the_staged_copy(tmp_path, monkeypatch, link):
    original = tmp_path / "original.xci"
    original.write_text("<component/>")
    ip = tmp_path / "linked.xci"
    if link == "symlink":
        ip.symlink_to(original.name)
    else:
        os.link(original, ip)
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'ip.write_text("modified")\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.part = "device"
                project.top_levels = ["top"]
                project.add_fileset("inputs").add_file(ip)

    classes = {"parser": TestParser, "vivado_generator": VivadoGenerator, "vivado": VivadoFlow}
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
    assert original.read_text() == "<component/>"
    assert ip.read_text() == "<component/>"
    staged = tmp_path / "build/vivado/vivado_generator/ips/linked/linked.xci"
    assert not staged.is_symlink()
    assert staged.read_text() == "modified"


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
        "size = len(ip.read_bytes())\n"
        'ip.write_text("x" * size)\n'
        'stamp = pathlib.Path(os.environ["ORIGINAL"]).stat().st_mtime_ns\n'
        "os.utime(ip, ns=(stamp, stamp))\n"
    )
    tool.chmod(0o755)
    env = dict(
        os.environ, PATH=f"{bindir}:{os.environ['PATH']}", VIVADO_TEST_LOG=str(tmp_path / "seen"), ORIGINAL=str(ip)
    )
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


def test_vivado_preserves_its_owned_vendor_outputs_on_rerun(tmp_path):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'output = ip.parent / "generated.txt"\n'
        'output.write_text((output.read_text() if output.exists() else "") + "vendor\\n")\n'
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
    second = subprocess.run(command, env=env, text=True, capture_output=True)
    assert second.returncode == 0, second.stderr
    output = tmp_path / "build/vivado/vivado_generator/ips/core/generated.txt"
    assert output.read_text() == "vendor\nvendor\n"
    assert ip.read_text() == "<component/>"
    output.write_text("unrelated replacement")
    third = subprocess.run(command, env=env, text=True, capture_output=True)
    assert third.returncode != 0
    assert output.read_text() == "unrelated replacement"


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


def test_vivado_rejects_external_file_uris_in_ip_descriptions(tmp_path):
    original = tmp_path / "source.coe"
    original.write_text("keep")
    ip = tmp_path / "core.xci"
    ip.write_text(f"<component><value>{original.as_uri()}</value></component>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\nprintf touched > "$OUTSIDE"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OUTSIDE=str(original))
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
    assert original.read_text() == "keep"


def test_vivado_rejects_multiline_external_paths_in_ip_descriptions(tmp_path):
    original = tmp_path / "source\nfile.coe"
    original.write_text("keep")
    ip = tmp_path / "core.xci"
    ip.write_text(f"<component><value>{original}</value></component>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\nprintf touched > "$OUTSIDE"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OUTSIDE=str(original))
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


def test_vivado_stages_safe_parent_relative_dependencies(tmp_path):
    ipdir = tmp_path / "ip"
    ipdir.mkdir()
    ip = ipdir / "core.xci"
    ip.write_text("<component><value>../shared/init.coe</value></component>")
    related = tmp_path / "shared/init.coe"
    related.parent.mkdir()
    related.write_text("keep")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - ip/core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        '(ip.parent / "../shared/init.coe").write_text("modified")\n'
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
    assert related.read_text() == "keep"
    assert (tmp_path / "build/vivado/vivado_generator/ips/core/shared/init.coe").read_text() == "modified"


def test_vivado_preserves_parent_traversal_through_an_internal_directory_link(tmp_path):
    ipdir = tmp_path / "ip"
    (ipdir / "shared/deep").mkdir(parents=True)
    (ipdir / "alias").symlink_to("shared/deep", target_is_directory=True)
    (ipdir / "data.coe").write_text("wrong")
    related = ipdir / "shared/data.coe"
    related.write_text("right")
    (ipdir / "core.xci").write_text("<component><value>alias/../data.coe</value></component>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - ip/core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'related = ip.parent / "alias/../data.coe"\n'
        'assert related.read_text() == "right"\n'
        'related.write_text("modified")\n'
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
    assert related.read_text() == "right"
    assert (ipdir / "data.coe").read_text() == "wrong"


def test_vivado_ip_expands_for_legacy_simulation_workflows(tmp_path, monkeypatch):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    hdl = tmp_path / "core.sv"
    hdl.write_text("module core; endmodule")
    dependent = tmp_path / "dependent.sv"
    dependent.write_text("module dependent; core instance(); endmodule")
    (tmp_path / "core.xml").write_text(
        '<component xmlns="http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009">'
        "<model><views><view><name>verilogsimulation</name><fileSetRef><localName>sim</localName></fileSetRef>"
        "</view></views></model><fileSets><fileSet><name>sim</name><file><name>core.sv</name>"
        "<fileType>systemVerilogSource</fileType><logicalName>work</logicalName></file></fileSet></fileSets></component>"
    )
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    observed = []
    order = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                fileset = project.add_fileset("inputs")
                fileset.add_file(ip)
                fileset.add_file(dependent)

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"questasim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(project.files(generated=True))
            order.extend(ref.path for ref in project.files(file_type="hdlfile", usage="simulation"))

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
    assert order == [hdl, dependent]


@pytest.mark.parametrize("first_parent", ["file", "quartusipfile"])
def test_legacy_inspection_includes_specialized_vivado_ip_inputs(tmp_path, monkeypatch, capsys, first_parent):
    ip = tmp_path / "core.custom"
    ip.write_text("source")
    spec = tmp_path / "project.spec"
    spec.write_text("project")

    class Inputs(Parser):
        @classmethod
        def register_file_types(cls, registry):
            registry.register(FileType("custom.ip", parents=[first_parent, "vivadoxcifile"]), extensions=[".custom"])

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(ip, usage=["simulation"])

    class Simulation(FlowBase):
        usedin = UsedIn.SIMULATION
        supported_file_types = (SystemVerilogFile,)

        def __init__(self, *args):
            super().__init__(*args)
            self.category = FlowCategory.SIMULATION

        @classmethod
        def parse_args(cls, subparsers):
            subparsers.add_parser("simulation")

        def run(self):
            raise AssertionError("inspection must not run the inspected Flow")

    classes = {"parser": Inputs, "vivado_generator": VivadoGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "simulation", "--files"],
    )

    assert main() is None
    assert "core.custom" in capsys.readouterr().out.replace("\n", "")


@pytest.mark.parametrize("tool, included", [("vivado", True), ("quartus", False)])
def test_vivado_generator_inspection_hint_matches_the_target_tool(tmp_path, monkeypatch, capsys, tool, included):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.spec"
    spec.write_text("project")

    class Inputs(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(ip, usage="implementation")

    class Target(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, tools={tool}, build_dir=build_dir)

        @staticmethod
        def inspection_files(context, config, project, info):
            return ()

        def run(self, context, config, project, info):
            raise AssertionError("inspection must not run the target Flow")

    classes = {"parser": Inputs, "vivado_generator": VivadoGenerator, "target": Target}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "info", "--flow", "target", "--files"],
    )

    assert main() is None
    output = capsys.readouterr().out.replace("\n", "")
    assert ("core.xci" in output) is included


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


def test_vivado_stages_each_equivalent_active_ip_declaration(tmp_path, monkeypatch):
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
                fileset.add_file(ip, usage=["implementation"])
                fileset.add_file(ip, usage=["implementation"])

    class Observe(Generator):
        priority = 0

        def run(self, context, config, project, flow, generator_dir):
            observed.append((project.files(usage="implementation"), project.files(view="source")))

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
    active, source = observed[0]
    assert active and all(ref.path != ip for ref in active)
    assert [ref.path for ref in source] == [ip, ip]
    assert ip.read_text() == "<component/>"


def test_vivado_preserves_ip_properties_and_compile_order(tmp_path, monkeypatch):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    before = tmp_path / "before.sv"
    before.write_text("module before; endmodule")
    after = tmp_path / "after.sv"
    after.write_text("module after; endmodule")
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
        @classmethod
        def register_file_types(cls, registry):
            registry.register(
                FileType("vendor.ip", parents=["vivadoxcifile"], properties={"variant": FileProperty("")})
            )

        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.part = "device"
                project.top_levels = ["top"]
                fileset = project.add_fileset("inputs")
                fileset.add_file(before)
                reference = fileset.add_file(ip, file_type="vendor.ip", usage=["implementation"], library="custom")
                project.update_file(reference, properties={"variant": "configured"})
                fileset.add_file(after)

    class Observe(Generator):
        def run(self, context, config, project, flow, generator_dir):
            observed.extend(project.files())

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
    assert [ref.path.name for ref in observed] == ["before.sv", "core.xci", "after.sv"]
    assert observed[1].path != ip
    assert observed[1].library == "custom"
    assert observed[1].usage == {"implementation"}
    assert observed[1].file_type == "vendor.ip"
    assert observed[1].properties["variant"] == "configured"
    script = (tmp_path / "build/vivado/project.tcl").read_text()
    assert script.index(str(before)) < script.index(str(observed[1].path)) < script.index(str(after))


def test_vivado_preserves_existing_file_selection_and_step_options(tmp_path):
    default_vhdl = tmp_path / "default.vhd"
    custom_vhdl = tmp_path / "custom.vhd"
    rtl = tmp_path / "top.sv"
    constraint = tmp_path / "timing.xdc"
    excluded = tmp_path / "quartus.qsf"
    for path in (default_vhdl, custom_vhdl, rtl, constraint, excluded):
        path.write_text("source")
    (tmp_path / "dependency.yml").write_text("#%SimplAPI=1.0\nlibrary: work\nfiles:\n  - default.vhd\n")
    spec = tmp_path / "project.yml"
    spec.write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\n"
        "dependencies:\n  - dependency.yml\nfiles:\n  - custom.vhd\n  - top.sv\n  - timing.xdc\n  - quartus.qsf\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\necho "$*" >> "$TOOL_LOG"\necho project > demo.xpr\n')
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
        "synthesis",
    ]
    result = subprocess.run(command, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    script = (tmp_path / "build/vivado/project.tcl").read_text()
    assert f'read_vhdl -vhdl2008 "{default_vhdl}"' in script
    assert f'read_vhdl -vhdl2008 "{custom_vhdl}"' in script
    assert f'read_verilog -sv "{rtl}"' in script
    assert f'read_xdc "{constraint}"' in script
    assert str(excluded) not in script
    assert (tmp_path / "called").read_text().splitlines() == [
        "-mode batch -notrace -source project.tcl",
        "demo.xpr -mode batch -notrace -source run.tcl -tclargs synthesis",
    ]


def test_vivado_respects_nondefault_v1_vhdl_libraries(tmp_path, monkeypatch):
    vhdl = tmp_path / "custom.vhd"
    vhdl.write_text("source")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.part = "device"
                project.top_levels = ["top"]
                project.add_fileset("inputs", library="custom").add_file(vhdl)

    classes = {"parser": TestParser, "vivado_generator": VivadoGenerator, "vivado": VivadoFlow}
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
    script = (tmp_path / "build/vivado/project.tcl").read_text()
    assert f'read_vhdl -vhdl2008 -library custom "{vhdl}"' in script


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


def test_vivado_accepts_safe_internal_parent_references_in_an_xcix(tmp_path):
    ip = tmp_path / "core.xcix"
    with ZipFile(ip, "w") as archive:
        archive.writestr("core/core.xml", "<component><value>simulation/../core.sv</value></component>")
        archive.writestr("core/core.sv", "module core; endmodule")
    original = ip.read_bytes()
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xcix\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text("#!/bin/sh\nexit 0\n")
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


def test_vivado_stages_block_designs_before_the_vendor_can_update_them(tmp_path):
    bd = tmp_path / "design.bd"
    bd.write_text('{"design": {}}')
    (tmp_path / "design").mkdir()
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - design.bd\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'bd = pathlib.Path(re.search(r\'import_bd_file "([^"]+)"\', script).group(1))\n'
        'bd.write_text("modified")\n'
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
    assert bd.read_text() == '{"design": {}}'
    assert (tmp_path / "build/vivado/vivado_generator/ips/design/design.bd").read_text() == "modified"


def test_vivado_rejects_unsafe_paths_used_as_json_keys(tmp_path):
    original = tmp_path / "source.coe"
    original.write_text("keep")
    bd = tmp_path / "design.bd"
    bd.write_text('{"files": {"' + str(original) + '": {}}}')
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - design.bd\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text('#!/bin/sh\nprintf touched > "$OUTSIDE"\n')
    tool.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OUTSIDE=str(original))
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
    assert original.read_text() == "keep"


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


def test_vivado_rejects_unowned_data_at_the_staging_root(tmp_path):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - core.xci\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text(
        "#!/usr/bin/env python3\nimport pathlib, re\n"
        'script = pathlib.Path("project.tcl").read_text()\n'
        'ip = pathlib.Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        'other = ip.parent.parent / "unowned.txt"\n'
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
    unowned = tmp_path / "build/vivado/vivado_generator/ips/unowned.txt"
    unowned.write_text("keep")
    second = subprocess.run(command, env=env, text=True, capture_output=True)
    assert second.returncode != 0
    assert unowned.read_text() == "keep"


@pytest.mark.parametrize("name", ["project.tcl", "run.tcl"])
@pytest.mark.parametrize("is_declared", [False, True])
def test_vivado_never_overwrites_unowned_flow_scripts(tmp_path, name, is_declared):
    ip = tmp_path / "core.xci"
    ip.write_text("<component/>")
    build = tmp_path / "build/vivado"
    build.mkdir(parents=True)
    declared = build / name
    declared.write_text("source script")
    spec = tmp_path / "project.yml"
    files = f"  - core.xci\n  - {declared}\n" if is_declared else "  - core.xci\n"
    spec.write_text(f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n{files}")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text("#!/bin/sh\nexit 0\n")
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
    assert result.returncode != 0
    assert declared.read_text() == "source script"
