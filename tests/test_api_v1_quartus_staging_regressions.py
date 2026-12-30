from __future__ import annotations

import os
import subprocess
import sys
from importlib.metadata import EntryPoint
from zipfile import ZipFile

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
from simplhdl_quartus.quartusflow import QuartusFlow
from simplhdl_quartus.spd import QuartusGenerator


def configure(tmp_path, monkeypatch, spec, *, simulation=False):
    class Simulation(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"simulation"}, tools={"modelsim"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pass

    classes = {"parser": SimplHdlParser, "quartus_generator": QuartusGenerator}
    classes["simulation" if simulation else "quartus"] = Simulation if simulation else QuartusFlow
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    monkeypatch.setattr(
        sys,
        "argv",
        ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "simulation" if simulation else "quartus"],
    )

    def run():
        for factory in (ParserFactory, GeneratorFactory, FlowFactory):
            monkeypatch.setattr(factory, "registry", {})
        monkeypatch.setattr(CoreProject, "_instance", None)
        File._cache.clear()
        Fileset._cache.clear()
        return main()

    return run


def fake_tools(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("quartus_sh", "quartus"):
        tool = bindir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    return bindir


@pytest.mark.parametrize("scenario", ["declared", "unowned", "modified-output"])
def test_unowned_or_declared_workspace_data_is_not_overwritten(tmp_path, monkeypatch, scenario):
    source = tmp_path / "core.ip"
    source.write_text("first")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.ip]\n")
    bindir = fake_tools(tmp_path, monkeypatch)
    calls = tmp_path / "calls"
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nbase="${2%.ip}"\n/bin/mkdir -p "$base"\n'
        f'printf "run\\n" >> "{calls}"\n'
        'printf "vendor output" > "$base/user.txt"\n'
        "printf '<sim></sim>' > \"$base/core.spd\"\n"
    )
    tool.chmod(0o755)
    run = configure(tmp_path, monkeypatch, spec, simulation=True)
    assert run() is None
    workspace = tmp_path / "build/simulation/quartus_generator/ips/core"
    user_file = workspace / ("unrelated.txt" if scenario == "unowned" else "user.txt")
    user_file.write_text("user source")
    if scenario == "declared":
        spec.write_text(f"#%SimplAPI=1.0\nfiles:\n  - core.ip\n  - {user_file}\n")
    source.write_text("changed")

    assert run() == 1
    assert user_file.read_text() == "user source"
    assert (workspace.parent / "core.ip").read_text() == "first"
    assert calls.read_text().splitlines() == ["run"]
    assert source.read_text() == "changed"


@pytest.mark.parametrize("kind", ["ip", "qsys"])
def test_safe_source_links_are_materialized_without_links_to_source(tmp_path, monkeypatch, kind):
    src = tmp_path / "source"
    src.mkdir()
    related = src / "core" if kind == "ip" else src
    related.mkdir(exist_ok=True)
    data = related / "data"
    data.mkdir()
    (data / "memory.hex").write_text("source data")
    (related / "alias").symlink_to("data", target_is_directory=True)
    os.link(data / "memory.hex", related / "hard.hex")
    source = src / f"core.{kind}"
    source.write_text("specification")
    spec = src / "project.yml"
    spec.write_text(f"#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [{source.name}]\n")
    fake_tools(tmp_path, monkeypatch)
    run = configure(tmp_path, monkeypatch, spec)

    assert run() is None
    root = tmp_path / "build/quartus/quartus_generator" / ("ips/core" if kind == "ip" else "qsys/core")
    assert (root / "alias/memory.hex").read_text() == "source data"
    assert (root / "hard.hex").read_text() == "source data"
    assert not (root / "alias").is_symlink()
    assert not os.path.samefile(root / "hard.hex", data / "memory.hex")
    assert (related / "alias").is_symlink()
    assert (data / "memory.hex").read_text() == "source data"


def test_removed_archive_member_does_not_remain_in_staging(tmp_path, monkeypatch):
    source = tmp_path / "core.ip.zip"

    def write_archive(include_old):
        with ZipFile(source, "w") as archive:
            archive.writestr("core.ip", "specification")
            if include_old:
                archive.writestr("core/obsolete.hex", "obsolete")

    write_archive(True)
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip.zip]\n")
    fake_tools(tmp_path, monkeypatch)
    run = configure(tmp_path, monkeypatch, spec)
    assert run() is None
    stage = tmp_path / "build/quartus/quartus_generator/ips"
    obsolete = stage / "core/obsolete.hex"
    assert obsolete.read_text() == "obsolete"
    unrelated = stage / "unrelated.txt"
    unrelated.write_text("untouched")
    write_archive(False)

    assert run() is None
    assert not obsolete.exists()
    assert unrelated.read_text() == "untouched"
    assert (stage / "core.ip").read_text() == "specification"


def test_removed_archive_member_is_excluded_before_regeneration(tmp_path, monkeypatch):
    source = tmp_path / "core.ip.zip"

    def write_archive(include_old):
        with ZipFile(source, "w") as archive:
            archive.writestr("core.ip", "specification")
            if include_old:
                archive.writestr("core/obsolete.hex", "obsolete")

    write_archive(True)
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.ip.zip]\n")
    bindir = fake_tools(tmp_path, monkeypatch)
    log = tmp_path / "calls"
    tool = bindir / "qsys-generate"
    tool.write_text(
        '#!/bin/sh\nbase="${2%.ip}"\n/bin/mkdir -p "$base"\n'
        f'if [ -e "$base/obsolete.hex" ]; then printf "present\\n" >> "{log}"; '
        f'else printf "absent\\n" >> "{log}"; fi\n'
        "printf '<sim></sim>' > \"$base/core.spd\"\n"
    )
    tool.chmod(0o755)
    run = configure(tmp_path, monkeypatch, spec, simulation=True)
    assert run() is None
    write_archive(False)

    assert run() is None
    assert log.read_text().splitlines() == ["present", "absent"]


def test_removed_archive_member_with_changed_contents_is_not_deleted(tmp_path, monkeypatch):
    source = tmp_path / "core.ip.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("core.ip", "specification")
        archive.writestr("core/obsolete.hex", "obsolete")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip.zip]\n")
    fake_tools(tmp_path, monkeypatch)
    run = configure(tmp_path, monkeypatch, spec)
    assert run() is None
    obsolete = tmp_path / "build/quartus/quartus_generator/ips/core/obsolete.hex"
    obsolete.write_text("user changed file")
    with ZipFile(source, "w") as archive:
        archive.writestr("core.ip", "specification")

    assert run() == 1
    assert obsolete.read_text() == "user changed file"


def test_removed_archive_member_replaced_with_identical_user_file_is_not_deleted(tmp_path, monkeypatch):
    source = tmp_path / "core.ip.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("core.ip", "specification")
        archive.writestr("core/obsolete.hex", "obsolete")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip.zip]\n")
    fake_tools(tmp_path, monkeypatch)
    run = configure(tmp_path, monkeypatch, spec)
    assert run() is None
    obsolete = tmp_path / "build/quartus/quartus_generator/ips/core/obsolete.hex"
    replacement = tmp_path / "user-file"
    replacement.write_text("obsolete")
    os.replace(replacement, obsolete)
    with ZipFile(source, "w") as archive:
        archive.writestr("core.ip", "specification")

    assert run() == 1
    assert obsolete.read_text() == "obsolete"


def test_replaced_staged_input_with_unknown_owner_is_not_overwritten(tmp_path, monkeypatch):
    source = tmp_path / "core.ip"
    source.write_text("first")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip]\n")
    fake_tools(tmp_path, monkeypatch)
    run = configure(tmp_path, monkeypatch, spec)
    assert run() is None
    staged = tmp_path / "build/quartus/quartus_generator/ips/core.ip"
    replacement = tmp_path / "user-file"
    replacement.write_text("unrelated user data")
    os.replace(replacement, staged)
    source.write_text("changed")

    assert run() == 1
    assert staged.read_text() == "unrelated user data"
    assert source.read_text() == "changed"


def test_obsolete_member_with_symlinked_parent_does_not_remove_external_file(tmp_path, monkeypatch):
    source = tmp_path / "core.ip.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("core.ip", "specification")
        archive.writestr("extra/old.hex", "keep me")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip.zip]\n")
    fake_tools(tmp_path, monkeypatch)
    run = configure(tmp_path, monkeypatch, spec)
    assert run() is None
    stage = tmp_path / "build/quartus/quartus_generator/ips"
    external = tmp_path / "external"
    os.rename(stage / "extra", external)
    (stage / "extra").symlink_to(external, target_is_directory=True)
    with ZipFile(source, "w") as archive:
        archive.writestr("core.ip", "specification")

    assert run() == 1
    assert (external / "old.hex").read_text() == "keep me"


def test_obsolete_member_in_replaced_directory_is_not_deleted(tmp_path, monkeypatch):
    source = tmp_path / "core.ip.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("core.ip", "specification")
        archive.writestr("extra/old.hex", "keep me")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip.zip]\n")
    fake_tools(tmp_path, monkeypatch)
    run = configure(tmp_path, monkeypatch, spec)
    assert run() is None
    stage = tmp_path / "build/quartus/quartus_generator/ips"
    previous = tmp_path / "previous-directory"
    os.rename(stage / "extra", previous)
    (stage / "extra").mkdir()
    os.rename(previous / "old.hex", stage / "extra/old.hex")
    with ZipFile(source, "w") as archive:
        archive.writestr("core.ip", "specification")

    assert run() == 1
    assert (stage / "extra/old.hex").read_text() == "keep me"


def test_source_symlink_escaping_related_directory_is_rejected(tmp_path, monkeypatch):
    (tmp_path / "core.ip").write_text("specification")
    (tmp_path / "core").mkdir()
    outside = tmp_path / "outside.hex"
    outside.write_text("untouched")
    (tmp_path / "core/link.hex").symlink_to(outside)
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip]\n")
    fake_tools(tmp_path, monkeypatch)
    run = configure(tmp_path, monkeypatch, spec)

    assert run() == 1
    assert outside.read_text() == "untouched"


def test_archive_does_not_write_into_unowned_existing_directory(tmp_path, monkeypatch):
    source = tmp_path / "core.ip.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("core.ip", "specification")
        archive.writestr("extra/new.hex", "new")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip.zip]\n")
    stage = tmp_path / "build/quartus/quartus_generator/ips"
    (stage / "extra").mkdir(parents=True)
    (stage / "extra/user.hex").write_text("user data")
    fake_tools(tmp_path, monkeypatch)
    run = configure(tmp_path, monkeypatch, spec)

    assert run() == 1
    assert (stage / "extra/user.hex").read_text() == "user data"
    assert not (stage / "extra/new.hex").exists()


def test_quartus_generated_workspace_outputs_are_owned_on_later_run(tmp_path, monkeypatch):
    (tmp_path / "core.ip").write_text("specification")
    (tmp_path / "core").mkdir()
    (tmp_path / "core/input.hex").write_text("input")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip]\n")
    bindir = fake_tools(tmp_path, monkeypatch)
    stage = tmp_path / "build/quartus/quartus_generator/ips/core"
    tool = bindir / "quartus_sh"
    tool.write_text(f'#!/bin/sh\nprintf "vendor result" > "{stage}/vendor.generated"\n')
    tool.chmod(0o755)
    run = configure(tmp_path, monkeypatch, spec)

    assert run() is None
    assert (stage / "vendor.generated").read_text() == "vendor result"
    assert run() is None
    assert (stage / "vendor.generated").read_text() == "vendor result"
    assert (tmp_path / "core/input.hex").read_text() == "input"


def test_flow_refuses_unowned_workspace_file_created_after_generation(tmp_path, monkeypatch):
    (tmp_path / "core.ip").write_text("specification")
    (tmp_path / "core").mkdir()
    (tmp_path / "core/input.hex").write_text("input")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip]\n")
    bindir = fake_tools(tmp_path, monkeypatch)
    calls = tmp_path / "calls"
    tool = bindir / "quartus_sh"
    tool.write_text(f'#!/bin/sh\nprintf "invoked" > "{calls}"\n')
    tool.chmod(0o755)
    unrelated = tmp_path / "build/quartus/quartus_generator/ips/core/unrelated.txt"

    class OtherGenerator(Generator):
        priority = 1

        def run(self, context, config, project, flow, generator_dir):
            unrelated.write_text("user data")

    classes = {
        "parser": SimplHdlParser,
        "quartus_generator": QuartusGenerator,
        "other": OtherGenerator,
        "quartus": QuartusFlow,
    }
    entries = [EntryPoint(name=name, value=f"tests:{name}", group="simplhdl.plugins") for name in classes]
    monkeypatch.setattr(EntryPoint, "load", lambda entry: classes[entry.name])
    monkeypatch.setattr("simplhdl.plugin.loader.get_external_plugins", lambda group: entries)
    for factory in (ParserFactory, GeneratorFactory, FlowFactory):
        monkeypatch.setattr(factory, "registry", {})
    monkeypatch.setattr(CoreProject, "_instance", None)
    monkeypatch.setattr(sys, "argv", ["simpl", "--projectspec", str(spec), "-o", str(tmp_path / "build"), "quartus"])

    assert main() == 1
    assert unrelated.read_text() == "user data"
    assert not calls.exists()


def test_tool_replaced_staged_copy_is_refreshed_on_later_run(tmp_path, monkeypatch):
    source = tmp_path / "core.ip"
    source.write_text("source IP")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\npart: device\ntop: top\nfiles: [core.ip]\n")
    bindir = fake_tools(tmp_path, monkeypatch)
    staged = tmp_path / "build/quartus/quartus_generator/ips/core.ip"
    log = tmp_path / "calls"
    tool = bindir / "quartus_sh"
    tool.write_text(
        "#!/bin/sh\n"
        f'/bin/cat "{staged}" >> "{log}"\nprintf "\\n" >> "{log}"\n'
        f'printf "tool modified" > "{staged}.tmp"\n/bin/mv "{staged}.tmp" "{staged}"\n'
    )
    tool.chmod(0o755)
    run = configure(tmp_path, monkeypatch, spec)

    assert run() is None
    assert staged.read_text() == "tool modified"
    assert run() is None
    assert log.read_text().splitlines() == ["source IP", "tool modified", "source IP"]
    assert source.read_text() == "source IP"


@pytest.mark.parametrize("flow, ip_expected", [("quartus", True), ("vivado", False)])
def test_inspection_combines_quartus_peakrdl_and_chisel_hints(tmp_path, monkeypatch, flow, ip_expected):
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nfiles: [core.ip, registers.rdl, build.sbt, timing.xdc, top.sv]\n"
    )
    for name in ("core.ip", "registers.rdl", "build.sbt", "timing.xdc", "top.sv"):
        (tmp_path / name).write_text("")
    env = os.environ.copy()
    env.pop("SIMPLHDL_CONFIG", None)
    env.pop("SIMPLHDL_GENERATORS", None)
    result = subprocess.run(
        [sys.executable, "-m", "simplhdl", "info", "--flow", flow, "--files"],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert ("core.ip" in result.stdout) is ip_expected
    assert "registers.rdl" in result.stdout
    assert "build.sbt" in result.stdout
    assert ("timing.xdc" in result.stdout) is (flow == "vivado")
    assert "top.sv" in result.stdout
