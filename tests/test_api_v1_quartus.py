from __future__ import annotations

import sys
import os
import subprocess
from importlib.metadata import EntryPoint
from zipfile import ZipFile

from simplhdl.__main__ import main
import pytest

from simplhdl.api.v1 import FileType, Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.flow import FlowFactory
from simplhdl.plugin.generator import GeneratorFactory
from simplhdl.plugin.parser import ParserFactory
from simplhdl.project.project import Project as CoreProject
from simplhdl.project.project import ProjectError
from simplhdl.project.files import File
from simplhdl.project.fileset import Fileset
from simplhdl_parser.simplhdlparser import SimplHdlParser
from simplhdl_quartus.quartusflow import QuartusFlow
from simplhdl_quartus.spd import QuartusGenerator


def test_quartus_plugins_use_v1_interfaces():
    assert issubclass(QuartusFlow, Flow)
    assert issubclass(QuartusGenerator, Generator)


def test_quartus_archive_remains_active_for_later_generators(tmp_path, monkeypatch):
    archive_path = tmp_path / "core.ip.zip"
    with ZipFile(archive_path, "w") as archive:
        archive.writestr("core.ip", "specification")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.ip.zip]\n")
    observed = []

    class Observe(Generator):
        priority = 0

        def run(self, context, config, project, flow, generator_dir):
            archives = project.files(file_type="quartusipzipfile")
            outputs = project.files(file_type="quartusipfile")
            observed.append(([file.path for file in archives], [file.path for file in outputs]))
            assert outputs[0].inputs[0].path == archive_path

    class Inspect(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"implementation"}, tools={"quartus"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            assert [file.path.name for file in project.files(file_type="quartusipfile")] == ["core.ip"]

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "observe": Observe, "inspect": Inspect}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "inspect"])

    assert main() is None
    assert observed == [([archive_path], [tmp_path / "build/inspect/quartus_generator/ips/core.ip"])]


def test_project_part_and_tops_are_shared_edit_guarded_and_detached(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    seen = []

    class SettingsParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.part = "part-a"
                tops = ["top-a"]
                project.top_levels = tops
                tops.append("bad")
            with pytest.raises(ProjectError, match="edit"):
                project.part = "bad"
            with pytest.raises(ProjectError, match="edit"):
                project.top_levels = ["bad"]

    class SettingsGenerator(Generator):
        def run(self, context, config, project, flow, generator_dir):
            assert project.part == "part-a"
            assert list(project.top_levels) == ["top-a"]
            tops = project.top_levels
            if isinstance(tops, list):
                tops.append("bad")
            assert list(project.top_levels) == ["top-a"]
            with project.edit():
                project.part = "part-b"
                project.top_levels = ["top-b"]

    class SettingsFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"test"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            seen.append((project.part, list(project.top_levels)))

    classes = {"parser": SettingsParser, "generator": SettingsGenerator, "settings": SettingsFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "settings"])

    assert main() is None
    assert seen == [("part-b", ["top-b"])]


def test_existing_project_stages_ip_before_real_quartus_flow(tmp_path, monkeypatch):
    source = tmp_path / "core.ip"
    source.write_text("original IP")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, core.ip]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("quartus_sh", "quartus"):
        executable = bindir / tool
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    observed = []

    class Observe(Generator):
        priority = 1

        def run(self, context, config, project, flow, generator_dir):
            assert project.part == "device"
            assert project.top_levels == ["top"]
            observed.append(([ref.path for ref in project.files(view="source")], [ref.path for ref in project.files()]))

    classes = {
        "parser": SimplHdlParser,
        "quartus_generator": QuartusGenerator,
        "observe": Observe,
        "quartus": QuartusFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    assert main() is None
    staged = tmp_path / "build/quartus/quartus_generator/ips/core.ip"
    assert observed == [([tmp_path / "top.sv", source], [tmp_path / "top.sv", staged])]
    assert source.read_text() == staged.read_text() == "original IP"
    assert str(staged) in (tmp_path / "build/quartus/project.tcl").read_text()


def test_ip_related_files_are_staged_and_refreshed_on_later_runs(tmp_path, monkeypatch):
    source = tmp_path / "core.ip"
    source.write_text("original")
    related = tmp_path / "core"
    related.mkdir()
    (related / "memory.hex").write_text("source memory")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [core.ip]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("quartus_sh", "quartus"):
        executable = bindir / tool
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "quartus": QuartusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    def run():
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        File._cache.clear()
        Fileset._cache.clear()
        return main()

    assert run() is None
    staged_dir = tmp_path / "build/quartus/quartus_generator/ips"
    staged = staged_dir / "core.ip"
    staged_related = staged_dir / "core/memory.hex"
    assert staged_related.read_text() == "source memory"
    staged.write_text("tool modified")
    staged_related.write_text("tool modified memory")
    assert run() is None
    assert staged.read_text() == source.read_text() == "original"
    assert staged_related.read_text() == (related / "memory.hex").read_text() == "source memory"
    source.write_text("updated")
    (related / "memory.hex").write_text("updated memory")
    assert run() is None
    assert staged.read_text() == "updated"
    assert staged_related.read_text() == "updated memory"
    unsafe_link = staged_dir / "core/link"
    unsafe_link.symlink_to(source)
    assert run() == 1
    assert source.read_text() == "updated"
    unsafe_link.unlink()
    staged.unlink()
    os.link(source, staged)
    assert run() == 1
    assert source.read_text() == "updated"


@pytest.mark.parametrize("case", ["collision", "unknown", "unknown-related"])
def test_staging_refuses_collisions_and_unknown_ownership(tmp_path, monkeypatch, capsys, case):
    (tmp_path / "a").mkdir()
    (tmp_path / "a/core.ip").write_text("first")
    paths = ["a/core.ip"]
    staged_dir = tmp_path / "build/quartus/quartus_generator/ips"
    if case == "collision":
        (tmp_path / "b").mkdir()
        (tmp_path / "b/core.ip").write_text("second")
        paths.append("b/core.ip")
    elif case == "unknown":
        staged_dir.mkdir(parents=True)
        (staged_dir / "core.ip").write_text("unrelated")
    else:
        (staged_dir / "core").mkdir(parents=True)
        (staged_dir / "core/unrelated").write_text("untouched")
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: {paths!r}\n")
    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "quartus": QuartusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    assert main() == 1
    error = capsys.readouterr().err.lower()
    assert ("collision" if case == "collision" else "unknown ownership") in error
    if case == "unknown-related":
        assert (staged_dir / "core/unrelated").read_text() == "untouched"
        assert not (staged_dir / "core.ip").exists()
    else:
        assert (staged_dir / "core.ip").read_text() == ("first" if case == "collision" else "unrelated")
    assert (tmp_path / "a/core.ip").read_text() == "first"


def test_qsys_stages_relative_inputs_and_reaches_quartus(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source = source_dir / "system.qsys"
    source.write_text('<parameter name="logicalView">sub/core.ip</parameter>\n')
    (source_dir / "sub").mkdir()
    (source_dir / "sub/core.ip").write_text("ip contents")
    (source_dir / "sub/memory.hex").write_text("abc")
    (source_dir / "top.sv").write_text("module top; endmodule")
    spec = source_dir / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [system.qsys, top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("quartus_sh", "quartus"):
        executable = bindir / tool
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "quartus": QuartusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    assert main() is None
    staged = tmp_path / "build/quartus/quartus_generator/qsys/system/system.qsys"
    assert staged.read_text() == source.read_text()
    assert (staged.parent / "sub/core.ip").read_text() == "ip contents"
    assert (staged.parent / "sub/memory.hex").read_text() == "abc"
    tcl = (tmp_path / "build/quartus/project.tcl").read_text()
    assert f'QSYS_FILE "{staged}"' in tcl
    assert f'IP_FILE "{staged.parent / "sub/core.ip"}"' in tcl
    assert tcl.index(str(staged.parent / "sub/core.ip")) < tcl.index(str(source_dir / "top.sv"))
    assert source.read_text() == '<parameter name="logicalView">sub/core.ip</parameter>\n'


@pytest.mark.parametrize("extension", ["ip", "qsys"])
def test_archived_ip_reaches_quartus_with_related_files(tmp_path, monkeypatch, extension):
    archive = tmp_path / f"core.{extension}.zip"
    with ZipFile(archive, "w") as zf:
        zf.writestr(
            f"core.{extension}",
            '<parameter name="logicalView">sub/child.ip</parameter>' if extension == "qsys" else "ip specification",
        )
        zf.writestr("core/memory.hex", "memory")
        if extension == "qsys":
            zf.writestr("sub/child.ip", "child ip")
    original = archive.read_bytes()
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [{archive.name}]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("quartus_sh", "quartus"):
        executable = bindir / tool
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "quartus": QuartusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    assert main() is None
    stage_root = tmp_path / "build/quartus/quartus_generator" / ("ips" if extension == "ip" else "qsys/core")
    staged = stage_root / f"core.{extension}"
    assert staged.read_text() == (
        '<parameter name="logicalView">sub/child.ip</parameter>' if extension == "qsys" else "ip specification"
    )
    assert (stage_root / "core/memory.hex").read_text() == "memory"
    assert f'{extension.upper()}_FILE "{staged}"' in (tmp_path / "build/quartus/project.tcl").read_text()
    if extension == "qsys":
        assert f'IP_FILE "{stage_root / "sub/child.ip"}"' in (tmp_path / "build/quartus/project.tcl").read_text()
    assert archive.read_bytes() == original
    staged.write_text("tool modified")
    (stage_root / "core/memory.hex").write_text("tool modified memory")
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    File._cache.clear()
    Fileset._cache.clear()
    assert main() is None
    assert staged.read_text() == (
        '<parameter name="logicalView">sub/child.ip</parameter>' if extension == "qsys" else "ip specification"
    )
    assert (stage_root / "core/memory.hex").read_text() == "memory"
    assert archive.read_bytes() == original


def test_ip_simulation_uses_staged_copy_and_generated_spd_files(tmp_path, monkeypatch):
    source = tmp_path / "core.ip"
    source.write_text("original IP")
    (tmp_path / "top.sv").write_text("module top; endmodule")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\ntop: top\nfiles: [core.ip, top.sv]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nbase="${2%.ip}"\n/bin/mkdir -p "$base"\n'
        '/bin/cat "$2" > "$base/hdl.sv"\n'
        'printf "run\\n" >> "$base/calls"\n'
        'printf \'<sim><file path="hdl.sv" type="SYSTEM_VERILOG" library="work"/></sim>\' > "$base/core.spd"\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    observed = []

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend((ref.path, ref.file_type, ref.library) for ref in project.files(usage="simulation"))

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "simulation"])

    assert main() is None
    staged = tmp_path / "build/simulation/quartus_generator/ips/core.ip"
    generated = staged.parent / "core/hdl.sv"
    assert (generated, "systemverilogfile", "work") in observed
    assert [path for path, _, _ in observed].index(generated) < [path for path, _, _ in observed].index(
        tmp_path / "top.sv"
    )
    assert generated.read_text() == "original IP"
    assert source.read_text() == "original IP"
    staged.write_text("tool modified")

    def rerun():
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        File._cache.clear()
        Fileset._cache.clear()
        return main()

    assert rerun() is None
    assert staged.read_text() == "original IP"
    assert (staged.parent / "core/calls").read_text().splitlines() == ["run", "run"]
    source.write_text("new IP")
    assert rerun() is None
    assert staged.read_text() == "new IP"
    assert generated.read_text() == "new IP"
    assert (staged.parent / "core/calls").read_text().splitlines() == ["run", "run", "run"]


def test_ip_relocation_retains_reference_properties_and_order(tmp_path, monkeypatch):
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    source = tmp_path / "core.ip"
    source.write_text("IP")
    (tmp_path / "before.sv").write_text("before")
    (tmp_path / "after.sv").write_text("after")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("quartus_sh", "quartus"):
        executable = bindir / tool
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    observed = []

    class ModelParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            context.file_types.register(FileType("example.special_ip", parents=["quartusipfile"]))
            with project.edit():
                project.part = "part"
                project.top_levels = ["top"]
                fileset = project.add_fileset("inputs", library="custom")
                fileset.add_file(tmp_path / "before.sv")
                ip = fileset.add_file(source, file_type="example.special_ip", usage=["implementation"])
                project.update_file(ip, properties={"encrypt": True})
                fileset.add_file(tmp_path / "after.sv")

    class Observe(Generator):
        priority = 1

        def run(self, context, config, project, flow, generator_dir):
            active = project.files()
            sources = project.files(view="source")
            observed.append(
                (
                    [ref.path.name for ref in active],
                    [ref.path for ref in sources],
                    active[1].path,
                    active[1].library,
                    active[1].usage,
                    dict(active[1].properties),
                )
            )

    classes = {"parser": ModelParser, "quartus_generator": QuartusGenerator, "observe": Observe, "quartus": QuartusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    assert main() is None
    assert observed == [
        (
            ["before.sv", "core.ip", "after.sv"],
            [tmp_path / "before.sv", source, tmp_path / "after.sv"],
            tmp_path / "build/quartus/quartus_generator/ips/core.ip",
            "custom",
            {"implementation"},
            {"encrypt": True},
        )
    ]


def test_simulation_rejects_ip_without_compatible_simulator(tmp_path, monkeypatch, capsys):
    (tmp_path / "core.ip").write_text("IP")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.ip]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nbase="${2%.ip}"\n/bin/mkdir -p "$base"\n'
        'printf \'<sim><file path="hdl.sv" type="SYSTEM_VERILOG" library="work" simulator="vcs"/></sim>\' > "$base/core.spd"\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    reached = []

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            reached.append(True)

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "simulation"])

    assert main() == 1
    assert "does not support" in capsys.readouterr().err
    assert not reached


def test_archive_rejects_path_traversal_without_writing_unrelated_files(tmp_path, monkeypatch, capsys):
    archive = tmp_path / "core.ip.zip"
    with ZipFile(archive, "w") as zf:
        zf.writestr("core.ip", "IP")
        zf.writestr("../unrelated", "overwrite")
    unrelated = tmp_path / "unrelated"
    unrelated.write_text("untouched")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.ip.zip]\n")
    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "quartus": QuartusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    assert main() == 1
    assert "unsafe zip member" in capsys.readouterr().err.lower()
    assert unrelated.read_text() == "untouched"


@pytest.mark.parametrize(
    "options, expected",
    [
        (["--step", "elaborate"], "quartus_sh -t run.tcl elaborate -project demo"),
        (["--gui"], "quartus demo"),
        (
            ["--archive", "project-source"],
            "quartus_sh --archive -use_file_set basic -revision demo -no_discover -output demo.qar demo",
        ),
    ],
)
def test_quartus_cli_options_reach_fake_vendor_tools(tmp_path, monkeypatch, options, expected):
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: []\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls"
    for tool in ("quartus_sh", "quartus"):
        executable = bindir / tool
        executable.write_text(f'#!/bin/sh\nprintf "%s %s\\n" "{tool}" "$*" >> "$FAKE_LOG"\n')
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("FAKE_LOG", str(log))
    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "quartus": QuartusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(
        sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus", *options]
    )

    assert main() is None
    assert expected in log.read_text().splitlines()


def test_qsys_staging_does_not_create_directories_through_symlink(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "system.qsys").write_text("Qsys")
    spec = source_dir / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [system.qsys]\n")
    victim = tmp_path / "victim"
    victim.mkdir()
    stage_parent = tmp_path / "build/quartus/quartus_generator"
    stage_parent.mkdir(parents=True)
    (stage_parent / "qsys").symlink_to(victim, target_is_directory=True)
    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "quartus": QuartusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    assert main() == 1
    assert list(victim.iterdir()) == []


def test_installed_plugins_run_real_quartus_lifecycle(tmp_path):
    (tmp_path / "core.ip").write_text("source IP")
    (tmp_path / "top.sv").write_text("module top; endmodule\n")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles: [top.sv, core.ip]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("quartus_sh", "quartus"):
        executable = bindir / tool
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)

    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    staged = tmp_path / "build/quartus/quartus_generator/ips/core.ip"
    assert staged.read_text() == (tmp_path / "core.ip").read_text() == "source IP"
    assert str(staged) in (tmp_path / "build/quartus/project.tcl").read_text()


def test_combined_flow_does_not_simulate_implementation_only_ip(tmp_path, monkeypatch):
    source = tmp_path / "core.ip"
    source.write_text("IP")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    reached = []

    class ModelParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.add_fileset("inputs").add_file(source, usage="implementation")

    class Combined(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(
                categories={"implementation", "simulation"}, tools={"quartus", "modelsim"}, build_dir=build_dir
            )

        def run(self, context, config, project, info):
            reached.append([file.path for file in project.files()])

    classes = {"parser": ModelParser, "quartus_generator": QuartusGenerator, "combined": Combined}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "combined"])

    assert main() is None
    assert reached == [[tmp_path / "build/combined/quartus_generator/ips/core.ip"]]


def test_staging_one_context_does_not_relocate_distinct_same_path_reference(tmp_path, monkeypatch):
    source = tmp_path / "core.ip"
    source.write_text("original IP")
    spec = tmp_path / "project.spec"
    spec.write_text("project")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("quartus_sh", "quartus"):
        executable = bindir / tool
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    observed = []

    class ModelParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                project.part = "part"
                project.top_levels = ["top"]
                fileset = project.add_fileset("inputs")
                fileset.add_file(source, library="build_lib", usage="implementation")
                fileset.add_file(source, library="sim_lib", usage="simulation")

    class Observe(Generator):
        priority = 1

        def run(self, context, config, project, flow, generator_dir):
            observed.append(
                (
                    [(ref.path, ref.library, ref.usage) for ref in project.files()],
                    [(ref.path, ref.library) for ref in project.files(view="source")],
                )
            )

    classes = {"parser": ModelParser, "quartus_generator": QuartusGenerator, "observe": Observe, "quartus": QuartusFlow}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    assert main() is None
    staged = tmp_path / "build/quartus/quartus_generator/ips/core.ip"
    assert observed == [
        (
            [(staged, "build_lib", {"implementation"}), (source, "sim_lib", {"simulation"})],
            [(source, "build_lib"), (source, "sim_lib")],
        )
    ]
    assert source.read_text() == staged.read_text() == "original IP"


@pytest.mark.parametrize("archived", [False, True])
def test_qsys_simulation_generates_root_and_related_ip(tmp_path, monkeypatch, archived):
    text = '<parameter name="logicalView">sub/core.ip</parameter>'
    if archived:
        source = tmp_path / "system.qsys.zip"
        with ZipFile(source, "w") as archive:
            archive.writestr("system.qsys", text)
            archive.writestr("sub/core.ip", "child IP")
    else:
        source = tmp_path / "system.qsys"
        source.write_text(text)
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub/core.ip").write_text("child IP")
    original = source.read_bytes()
    spec = tmp_path / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\nfiles: [{source.name}]\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nfor arg in "$@"; do case "$arg" in *.ip|*.qsys) input="$arg";; esac; done\n'
        'base="${input%.*}"\nname="${base##*/}"\n/bin/mkdir -p "$base"\n'
        'printf "generated %s\\n" "$name" > "$base/$name.sv"\n'
        'printf \'<sim><file path="%s.sv" type="SYSTEM_VERILOG" library="work"/></sim>\' "$name" > "$base/$name.spd"\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    observed = []

    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            observed.extend(ref.path for ref in project.files(file_type="systemverilogfile", usage="simulation"))

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator, "simulation": Simulation}
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "simulation"])

    assert main() is None
    stage = tmp_path / "build/simulation/quartus_generator/qsys/system"
    assert observed == [stage / "system/system.sv", stage / "sub/core/core.sv"]
    assert source.read_bytes() == original
