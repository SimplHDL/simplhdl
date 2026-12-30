from __future__ import annotations

import os
import json
import subprocess
import sys
from zipfile import ZipFile

import pytest


def run_vivado(tmp_path, *, body='printf "vendor-log\\n" > vivado.log\n', flow_args=("--step", "project")):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    tool = bindir / "vivado"
    tool.write_text("#!/bin/sh\n" + body)
    tool.chmod(0o755)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "simplhdl",
            "--projectspec",
            str(tmp_path / "project.yml"),
            "-o",
            str(tmp_path / "build"),
            "vivado",
            *flow_args,
        ],
        env=dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", TOOL_CALLED=str(tmp_path / "called")),
        text=True,
        capture_output=True,
    )


def write_project(tmp_path, text, *, extra_files=()):
    (tmp_path / "core.xci").write_text(text)
    files = "  - core.xci\n" + "".join(f"  - {path}\n" for path in extra_files)
    (tmp_path / "project.yml").write_text("#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n" + files)


def test_vivado_can_retry_after_a_failed_tool_creates_a_log(tmp_path):
    write_project(tmp_path, "<component/>")

    failed = run_vivado(tmp_path, body="echo failure > vivado.log\nexit 1\n")
    assert failed.returncode != 0
    retried = run_vivado(tmp_path, body='echo success > vivado.log\ntouch "$TOOL_CALLED"\n')

    assert retried.returncode == 0, retried.stderr
    assert (tmp_path / "called").exists()
    assert (tmp_path / "core.xci").read_text() == "<component/>"


def test_vivado_does_not_open_or_archive_project_created_by_failed_tool(tmp_path):
    write_project(tmp_path, "<component/>")
    failed = run_vivado(tmp_path, body="echo partial > demo.xpr\necho failure > vivado.log\nexit 1\n")
    assert failed.returncode != 0

    for args in [("--gui",), ("--archive", "project")]:
        result = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n', flow_args=args)
        assert result.returncode != 0
        assert not (tmp_path / "called").exists()

    retried = run_vivado(tmp_path, body='echo complete > demo.xpr\ntouch "$TOOL_CALLED"\n')
    assert retried.returncode == 0, retried.stderr
    assert (tmp_path / "called").exists()


@pytest.mark.parametrize("declared", [False, True])
def test_vivado_tool_outputs_do_not_overwrite_existing_build_data(tmp_path, declared):
    log = tmp_path / "build/vivado/vivado.log"
    log.parent.mkdir(parents=True)
    log.write_text("keep this data")
    unrelated = log.parent / "unrelated.txt"
    unrelated.write_text("also keep")
    write_project(tmp_path, "<component/>", extra_files=[log] if declared else [])

    body = 'printf "vendor-log\\n" > vivado.log\necho called >> "$TOOL_CALLED"\n'
    result = run_vivado(tmp_path, body=body)

    assert result.returncode == 0, result.stderr
    assert log.read_text() == "keep this data"
    assert unrelated.read_text() == "also keep"
    assert (tmp_path / "core.xci").read_text() == "<component/>"
    second = run_vivado(tmp_path, body=body)
    assert second.returncode == 0, second.stderr
    assert (tmp_path / "called").read_text().splitlines() == ["called", "called"]
    assert log.read_text() == "keep this data"


@pytest.mark.parametrize("declared", [False, True])
def test_vivado_flow_log_preserves_existing_build_data(tmp_path, declared):
    log = tmp_path / "build/vivado/simplhdl.log"
    log.parent.mkdir(parents=True)
    log.write_text("keep this data")
    write_project(tmp_path, "<component/>", extra_files=[log] if declared else [])

    result = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n')

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "called").exists()
    assert log.read_text() == "keep this data"
    second = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n')
    assert second.returncode == 0, second.stderr
    assert log.read_text() == "keep this data"
    assert len(list(log.parent.glob(".simplhdl-vivado-log-*/simplhdl.log"))) == 2


@pytest.mark.parametrize("declared", [False, True])
def test_vivado_refuses_unowned_or_declared_data_in_its_tool_workspace(tmp_path, declared):
    write_project(tmp_path, "<component/>")
    first = run_vivado(tmp_path)
    assert first.returncode == 0, first.stderr
    unowned = tmp_path / "build/vivado/.simplhdl-vivado-work/unowned.txt"
    unowned.write_text("keep")
    if declared:
        write_project(tmp_path, "<component/>", extra_files=[unowned])

    second = run_vivado(tmp_path, body='printf changed > unowned.txt\ntouch "$TOOL_CALLED"\n')

    assert second.returncode != 0
    assert unowned.read_text() == "keep"
    assert not (tmp_path / "called").exists()


def test_vivado_refuses_an_unowned_directory_in_its_tool_workspace(tmp_path):
    write_project(tmp_path, "<component/>")
    first = run_vivado(tmp_path)
    assert first.returncode == 0, first.stderr
    unowned = tmp_path / "build/vivado/.simplhdl-vivado-work/unowned-dir"
    unowned.mkdir()

    second = run_vivado(tmp_path, body='rmdir unowned-dir\ntouch "$TOOL_CALLED"\n')

    assert second.returncode != 0
    assert unowned.is_dir()
    assert not (tmp_path / "called").exists()


def test_vivado_refuses_identical_replacement_of_a_tool_workspace_file(tmp_path):
    write_project(tmp_path, "<component/>")
    first = run_vivado(tmp_path)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "build/vivado/.simplhdl-vivado-work/vivado.log"
    replacement = tmp_path / "unrelated.log"
    replacement.write_bytes(output.read_bytes())
    os.replace(replacement, output)

    second = run_vivado(tmp_path, body='printf changed > vivado.log\ntouch "$TOOL_CALLED"\n')

    assert second.returncode != 0
    assert output.read_text() == "vendor-log\n"
    assert not (tmp_path / "called").exists()


@pytest.mark.parametrize("kind", ["tool", "ip", "public"])
def test_vivado_refuses_identically_replaced_ownership_markers(tmp_path, kind):
    write_project(tmp_path, "<component/>")
    first = run_vivado(tmp_path, body="printf project > demo.xpr\nprintf vendor > vivado.log\n")
    assert first.returncode == 0, first.stderr
    build = tmp_path / "build/vivado"
    marker = {
        "tool": build / ".simplhdl-vivado-work/.simplhdl-workspace.json",
        "ip": build / "vivado_generator/ips/core/.simplhdl-owner.json",
        "public": build / ".simplhdl-vivado-public.json",
    }[kind]
    original = marker.read_bytes()
    replacement = tmp_path / "unrelated-marker.json"
    replacement.write_bytes(original)
    os.replace(replacement, marker)

    second = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n')

    assert second.returncode != 0
    assert marker.read_bytes() == original
    assert not (tmp_path / "called").exists()


@pytest.mark.parametrize("kind", ["tool", "ip", "project"])
def test_vivado_does_not_overwrite_tool_modified_workspace_marker(tmp_path, kind):
    write_project(tmp_path, "<component/>")
    build = tmp_path / "build/vivado"
    if kind == "ip":
        marker = build / "vivado_generator/ips/core/.simplhdl-owner.json"
        body = (
            "python3 - <<'PY'\n"
            "from pathlib import Path\n"
            "import re\n"
            "script = Path('project.tcl').read_text()\n"
            'ip = Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
            "(ip.parent / '.simplhdl-owner.json').write_text('unrelated replacement')\n"
            "PY\n"
        )
    else:
        marker = (
            build
            / ".simplhdl-vivado-work"
            / (".simplhdl-workspace.json" if kind == "tool" else ".simplhdl-vivado-project.json")
        )
        body = f'printf "unrelated replacement" > {marker.name}\n'

    result = run_vivado(tmp_path, body=body)

    assert result.returncode != 0
    assert marker.read_text() == "unrelated replacement"


def test_vivado_protects_related_input_in_its_tool_workspace(tmp_path):
    write_project(tmp_path, "<component/>")
    first = run_vivado(tmp_path, body='printf "source data" > data.coe\n')
    assert first.returncode == 0, first.stderr
    related = tmp_path / "build/vivado/.simplhdl-vivado-work/data.coe"
    assert related.read_text() == "source data"
    (tmp_path / "core.xci").write_text(
        "<component><value>build/vivado/.simplhdl-vivado-work/data.coe</value></component>"
    )

    second = run_vivado(tmp_path, body='printf changed > data.coe\ntouch "$TOOL_CALLED"\n')

    assert second.returncode != 0
    assert related.read_text() == "source data"
    assert not (tmp_path / "called").exists()


def test_vivado_publishes_owned_project_and_archive_from_tool_workspace(tmp_path):
    write_project(tmp_path, "<component/>")
    original_log = tmp_path / "build/vivado/vivado.log"
    original_log.parent.mkdir(parents=True)
    original_log.write_text("keep")
    body = (
        'case "$*" in\n'
        "  *project.tcl*) printf project > demo.xpr ;;\n"
        "  *run.tcl*) printf archive > demo.zip ;;\n"
        "esac\n"
        "printf vendor > vivado.log\n"
    )
    first = run_vivado(tmp_path, body=body)
    assert first.returncode == 0, first.stderr
    project = tmp_path / "build/vivado/demo.xpr"
    assert project.read_text() == "project"

    second = run_vivado(tmp_path, body=body, flow_args=("--archive", "project"))

    assert second.returncode == 0, second.stderr
    assert project.read_text() == "project"
    assert (tmp_path / "build/vivado/demo.zip").read_text() == "archive"
    assert original_log.read_text() == "keep"


def test_vivado_publishes_owned_project_run_outputs(tmp_path):
    write_project(tmp_path, "<component/>")
    body = "printf project > demo.xpr\nmkdir -p demo.runs/synth_1\nprintf result > demo.runs/synth_1/output.bit\n"

    result = run_vivado(tmp_path, body=body)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "build/vivado/demo.xpr").read_text() == "project"
    assert (tmp_path / "build/vivado/demo.runs/synth_1/output.bit").read_text() == "result"
    assert (tmp_path / "core.xci").read_text() == "<component/>"


def test_vivado_does_not_replace_unowned_project_run_outputs(tmp_path):
    write_project(tmp_path, "<component/>")
    unowned = tmp_path / "build/vivado/demo.runs/synth_1/output.bit"
    unowned.parent.mkdir(parents=True)
    unowned.write_text("unrelated")
    body = "printf project > demo.xpr\nmkdir -p demo.runs/synth_1\nprintf vendor > demo.runs/synth_1/output.bit\n"

    result = run_vivado(tmp_path, body=body)

    assert result.returncode != 0
    assert unowned.read_text() == "unrelated"


def test_vivado_leaves_unrelated_public_run_directory_when_not_produced(tmp_path):
    write_project(tmp_path, "<component/>")
    unowned = tmp_path / "build/vivado/demo.runs/user.txt"
    unowned.parent.mkdir(parents=True)
    unowned.write_text("unrelated")

    result = run_vivado(tmp_path)

    assert result.returncode == 0, result.stderr
    assert unowned.read_text() == "unrelated"


def test_vivado_does_not_publish_over_a_missing_declared_source_path(tmp_path):
    declared = tmp_path / "build/vivado/demo.runs/synth_1/output.bit"
    write_project(tmp_path, "<component/>", extra_files=[declared])
    body = (
        "printf project > demo.xpr\n"
        "mkdir -p demo.runs/synth_1\n"
        "printf vendor > demo.runs/synth_1/output.bit\n"
        'touch "$TOOL_CALLED"\n'
    )

    result = run_vivado(tmp_path, body=body)

    assert result.returncode != 0
    assert not declared.exists()
    assert not (tmp_path / "called").exists()


def test_vivado_gui_preserves_declared_log_in_build_directory(tmp_path):
    log = tmp_path / "build/vivado/vivado.log"
    log.parent.mkdir(parents=True)
    log.write_text("declared source")
    write_project(tmp_path, "<component/>", extra_files=[log])
    body = "printf project > demo.xpr\nprintf vendor > vivado.log\n"
    first = run_vivado(tmp_path, body=body)
    assert first.returncode == 0, first.stderr

    second = run_vivado(tmp_path, body=body, flow_args=("--gui",))

    assert second.returncode == 0, second.stderr
    assert log.read_text() == "declared source"


def test_vivado_archive_does_not_replace_an_unowned_public_archive(tmp_path):
    write_project(tmp_path, "<component/>")
    first = run_vivado(tmp_path, body="printf project > demo.xpr\n")
    assert first.returncode == 0, first.stderr
    archive = tmp_path / "build/vivado/demo.zip"
    archive.write_text("unrelated archive")

    second = run_vivado(
        tmp_path, body='touch "$TOOL_CALLED"\nprintf vendor > demo.zip\n', flow_args=("--archive", "project")
    )

    assert second.returncode != 0
    assert archive.read_text() == "unrelated archive"
    assert not (tmp_path / "called").exists()


@pytest.mark.parametrize(
    "text",
    [
        "<component><description>Input / Output ports</description></component>",
        "<component><name>core</name></component>",
        "<component><value>release-notes.txt</value></component>",
    ],
)
def test_vivado_accepts_non_path_ip_metadata(tmp_path, text):
    (tmp_path / "core").mkdir()
    write_project(tmp_path, text)

    result = run_vivado(tmp_path)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "core.xci").read_text() == text


@pytest.mark.parametrize("format", ["xml", "ipxact", "json"])
def test_vivado_stages_file_parameters_but_not_ordinary_metadata(tmp_path, format):
    data = tmp_path / "data/init.coe"
    data.parent.mkdir()
    data.write_text("source coefficients")
    (tmp_path / "core").mkdir()
    if format == "xml":
        text = (
            '<s:design xmlns:s="http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009">'
            "<s:name>core</s:name><s:description>Input / Output ports</s:description>"
            '<s:configurableElementValue s:referenceId="PARAM_VALUE.Coe_File">data/init.coe'
            "</s:configurableElementValue>"
            '<s:configurableElementValue s:referenceId="RUNTIME_PARAM.OUTPUTDIR">../generated'
            "</s:configurableElementValue></s:design>"
        )
    elif format == "ipxact":
        text = (
            '<s:component xmlns:s="http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009">'
            "<s:name>core</s:name><s:description>Input / Output ports</s:description>"
            "<s:parameters><s:parameter><s:name>Coe_File</s:name>"
            '<s:value s:id="PARAM_VALUE.Coe_File">data/init.coe</s:value>'
            "</s:parameter></s:parameters></s:component>"
        )
    else:
        text = json.dumps(
            {
                "schema": "xilinx.com:schema:json_instance:1.0",
                "ip_inst": {
                    "xci_name": "core",
                    "gen_directory": ".",
                    "parameters": {
                        "component_parameters": {
                            "Coe_File": [{"value": "data/init.coe"}],
                            "Link_Speed": [{"value": "5.0_GT/s"}],
                            "Component_Name": [{"value": "core"}],
                        }
                    },
                },
            }
        )
    write_project(tmp_path, text)
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import re\n"
        "script = Path('project.tcl').read_text()\n"
        'ip = Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        "data = ip.parent / 'data/init.coe'\n"
        "assert data.read_text() == 'source coefficients'\n"
        "data.write_text('vendor updated')\n"
        "PY\n"
    )

    result = run_vivado(tmp_path, body=body)

    assert result.returncode == 0, result.stderr
    assert data.read_text() == "source coefficients"
    assert (tmp_path / "core.xci").read_text() == text


@pytest.mark.parametrize("format", ["xml", "ipxact", "json"])
@pytest.mark.parametrize("name", ["FILE_FORMAT", "FILE_TYPE", "FILE_MODE", "FILE_WIDTH", "MEMORY_FILE_FORMAT"])
def test_vivado_treats_file_format_as_metadata_not_a_dependency(tmp_path, format, name):
    (tmp_path / "hex").mkdir()
    if format == "xml":
        text = (
            '<s:design xmlns:s="http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009">'
            f'<s:configurableElementValue s:referenceId="PARAM_VALUE.{name}">hex'
            "</s:configurableElementValue></s:design>"
        )
    elif format == "ipxact":
        text = (
            '<s:component xmlns:s="http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009">'
            f"<s:parameters><s:parameter><s:name>{name}</s:name>"
            f'<s:value s:id="PARAM_VALUE.{name}">hex</s:value>'
            "</s:parameter></s:parameters></s:component>"
        )
    else:
        text = json.dumps({"ip_inst": {"parameters": {"component_parameters": {name: [{"value": "hex"}]}}}})
    write_project(tmp_path, text)

    result = run_vivado(tmp_path)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "core.xci").read_text() == text


def test_vivado_stages_explicit_input_inside_symlinked_output_root(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    actual = tmp_path / "external/build"
    (actual / "shared").mkdir(parents=True)
    (project / "build").symlink_to(actual, target_is_directory=True)
    related = actual / "shared/init.coe"
    related.write_text("source coefficients")
    write_project(project, "<component><value>build/shared/init.coe</value></component>")
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import re\n"
        "script = Path('project.tcl').read_text()\n"
        'ip = Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        "related = ip.parent / 'build/shared/init.coe'\n"
        "assert related.read_text() == 'source coefficients'\n"
        "related.write_text('vendor updated')\n"
        "PY\n"
    )

    result = run_vivado(project, body=body)

    assert result.returncode == 0, result.stderr
    assert related.read_text() == "source coefficients"


@pytest.mark.parametrize("case", ["escaped", "generator"])
def test_vivado_rejects_unsafe_related_inputs_in_selected_output_root(tmp_path, case):
    project = tmp_path / "project"
    project.mkdir()
    actual = tmp_path / "external/build"
    actual.mkdir(parents=True)
    (project / "build").symlink_to(actual, target_is_directory=True)
    if case == "escaped":
        target = tmp_path / "outside.coe"
        target.write_text("keep")
        related = actual / "shared/init.coe"
        related.parent.mkdir()
        related.symlink_to(target)
        relative = "build/shared/init.coe"
    else:
        target = actual / "vivado/vivado_generator/protected.coe"
        target.parent.mkdir(parents=True)
        target.write_text("keep")
        relative = "build/vivado/vivado_generator/protected.coe"
    write_project(project, f"<component><value>{relative}</value></component>")
    body = 'printf changed > "$OUTSIDE"\ntouch "$TOOL_CALLED"\n'
    bindir = project / "bin"
    bindir.mkdir()
    tool = bindir / "vivado"
    tool.write_text("#!/bin/sh\n" + body)
    tool.chmod(0o755)
    command = [
        sys.executable,
        "-m",
        "simplhdl",
        "--projectspec",
        str(project / "project.yml"),
        "-o",
        str(project / "build"),
        "vivado",
        "--step",
        "project",
    ]
    env = dict(
        os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OUTSIDE=str(target), TOOL_CALLED=str(project / "called")
    )

    result = subprocess.run(command, env=env, text=True, capture_output=True)

    assert result.returncode != 0
    assert target.read_text() == "keep"
    assert not (project / "called").exists()


@pytest.mark.parametrize("output_path", ["../generated", "intermediate/../generated"])
def test_vivado_keeps_relative_ip_generation_directories_in_staging(tmp_path, output_path):
    ipdir = tmp_path / "ip"
    ipdir.mkdir()
    ip = ipdir / "core.xci"
    ip.write_text(
        '<s:design xmlns:s="http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009">'
        f'<s:configurableElementValue s:referenceId="RUNTIME_PARAM.OUTPUTDIR">{output_path}'
        "</s:configurableElementValue></s:design>"
    )
    original_output = (tmp_path if output_path.startswith("../") else ipdir) / "generated/keep.txt"
    original_output.parent.mkdir()
    original_output.write_text("user data")
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - ip/core.xci\n"
    )
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import re\n"
        "script = Path('project.tcl').read_text()\n"
        'ip = Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        f"(ip.parent / {output_path!r} / 'keep.txt').write_text('vendor updated')\n"
        "PY\n"
    )

    result = run_vivado(tmp_path, body=body)

    assert result.returncode == 0, result.stderr
    assert original_output.read_text() == "user data"
    staged_root = tmp_path / "build/vivado/vivado_generator/ips/core"
    staged_output = staged_root / "generated/keep.txt"
    assert staged_output.read_text() == "vendor updated"


@pytest.mark.parametrize("file_entry", ["data/init.coe", {"name": "data/init.coe"}])
def test_vivado_stages_files_listed_in_block_design_json(tmp_path, file_entry):
    data = tmp_path / "data/init.coe"
    data.parent.mkdir()
    data.write_text("source coefficients")
    bd = tmp_path / "design.bd"
    bd.write_text(json.dumps({"description": "Input / Output ports", "files": [file_entry]}))
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - design.bd\n"
    )
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import re\n"
        "script = Path('project.tcl').read_text()\n"
        'bd = Path(re.search(r\'import_bd_file "([^"]+)"\', script).group(1))\n'
        "data = bd.parent / 'data/init.coe'\n"
        "assert data.read_text() == 'source coefficients'\n"
        "data.write_text('vendor updated')\n"
        "PY\n"
    )

    result = run_vivado(tmp_path, body=body)

    assert result.returncode == 0, result.stderr
    assert data.read_text() == "source coefficients"


@pytest.mark.parametrize("name", ["timing.xdc", "vendor.custom", "no_extension"])
def test_vivado_stages_explicit_file_list_entries_regardless_of_suffix(tmp_path, name):
    source = tmp_path / "data" / name
    source.parent.mkdir()
    source.write_text("source data")
    bd = tmp_path / "design.bd"
    bd.write_text(json.dumps({"files": [f"data/{name}"]}))
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - design.bd\n"
    )
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import json, re\n"
        "script = Path('project.tcl').read_text()\n"
        'bd = Path(re.search(r\'import_bd_file "([^"]+)"\', script).group(1))\n'
        "related = bd.parent / json.loads(bd.read_text())['files'][0]\n"
        "assert related.read_text() == 'source data'\n"
        "related.write_text('vendor updated')\n"
        "PY\n"
    )

    result = run_vivado(tmp_path, body=body)

    assert result.returncode == 0, result.stderr
    assert source.read_text() == "source data"
    staged = tmp_path / "build/vivado/vivado_generator/ips/design/data" / name
    assert staged.read_text() == "vendor updated"


@pytest.mark.parametrize(
    "form", ["name", "name-with-format", "path", "mapping", "mapping-with-format", "mapped-id", "field"]
)
def test_vivado_stages_explicit_file_entries_with_custom_suffix(tmp_path, form):
    source = tmp_path / "data/timing.xdc"
    source.parent.mkdir()
    source.write_text("source constraint")
    documents = {
        "name": {"files": [{"name": "data/timing.xdc"}]},
        "name-with-format": {"files": [{"name": "data/timing.xdc", "FILE_FORMAT": "hex"}]},
        "path": {"files": [{"path": "data/timing.xdc"}]},
        "mapping": {"files": {"data/timing.xdc": {}}},
        "mapping-with-format": {"files": {"data/timing.xdc": {}, "FILE_FORMAT": "hex"}},
        "mapped-id": {
            "files": {"source_1": {"path": "data/timing.xdc", "description": "Input / Output", "FILE_FORMAT": "hex"}}
        },
        "field": {"source_file": "data/timing.xdc"},
    }
    bd = tmp_path / "design.bd"
    bd.write_text(json.dumps(documents[form]))
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - design.bd\n"
    )
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import re\n"
        "script = Path('project.tcl').read_text()\n"
        'bd = Path(re.search(r\'import_bd_file "([^"]+)"\', script).group(1))\n'
        "related = bd.parent / 'data/timing.xdc'\n"
        "assert related.read_text() == 'source constraint'\n"
        "related.write_text('vendor updated')\n"
        "PY\n"
    )

    result = run_vivado(tmp_path, body=body)

    assert result.returncode == 0, result.stderr
    assert source.read_text() == "source constraint"


@pytest.mark.parametrize("form", ["list", "mapping", "field", "nested-parameter", "xml"])
@pytest.mark.parametrize("filename", ["none", "name", "format"])
def test_vivado_stages_explicit_files_named_like_parameter_sentinels(tmp_path, form, filename):
    source = tmp_path / filename
    source.write_text("source data")
    documents = {
        "list": json.dumps({"files": [filename]}),
        "mapping": json.dumps({"files": {filename: {}}}),
        "field": json.dumps({"source_file": filename}),
        "nested-parameter": json.dumps({"parameters": {"files": [{"file_name": filename}]}}),
        "xml": f"<component><file><name>{filename}</name></file></component>",
    }
    bd = tmp_path / "design.bd"
    bd.write_text(documents[form])
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - design.bd\n"
    )
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import re\n"
        "script = Path('project.tcl').read_text()\n"
        'bd = Path(re.search(r\'import_bd_file "([^"]+)"\', script).group(1))\n'
        f"related = bd.parent / {filename!r}\n"
        "assert related.read_text() == 'source data'\n"
        "related.write_text('vendor updated')\n"
        "PY\n"
    )

    result = run_vivado(tmp_path, body=body)

    assert result.returncode == 0, result.stderr
    assert source.read_text() == "source data"


@pytest.mark.parametrize("entry", [None, False, 7, {}, {"name": None}])
def test_vivado_reports_invalid_explicit_file_list_entries(tmp_path, entry):
    bd = tmp_path / "design.bd"
    text = json.dumps({"files": [entry]})
    bd.write_text(text)
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - design.bd\n"
    )

    result = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n')

    assert result.returncode != 0
    assert not (tmp_path / "called").exists()
    assert bd.read_text() == text


@pytest.mark.parametrize("name", ["missing.xdc", "missing.custom", "none"])
def test_vivado_reports_missing_explicit_files_regardless_of_suffix(tmp_path, name):
    bd = tmp_path / "design.bd"
    text = json.dumps({"files": [name]})
    bd.write_text(text)
    (tmp_path / "project.yml").write_text(
        "#%SimplAPI=1.0\nproject: demo\npart: device\ntop: top\nfiles:\n  - design.bd\n"
    )

    result = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n')

    assert result.returncode != 0
    assert name in result.stderr
    assert not (tmp_path / "called").exists()
    assert bd.read_text() == text


def test_vivado_stages_generic_data_file_references(tmp_path):
    data = tmp_path / "data/image.dat"
    data.parent.mkdir()
    data.write_text("source data")
    write_project(tmp_path, "<component><value>data/image.dat</value></component>")
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import re\n"
        "script = Path('project.tcl').read_text()\n"
        'ip = Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        "data = ip.parent / 'data/image.dat'\n"
        "assert data.read_text() == 'source data'\n"
        "data.write_text('vendor updated')\n"
        "PY\n"
    )

    result = run_vivado(tmp_path, body=body)

    assert result.returncode == 0, result.stderr
    assert data.read_text() == "source data"


def test_vivado_reports_missing_declared_file_parameter_before_tool_execution(tmp_path):
    text = (
        '<s:design xmlns:s="http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009">'
        '<s:configurableElementValue s:referenceId="PARAM_VALUE.Coe_File">missing.coe'
        "</s:configurableElementValue></s:design>"
    )
    write_project(tmp_path, text)

    result = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n')

    assert result.returncode != 0
    assert "missing.coe" in result.stderr
    assert not (tmp_path / "called").exists()
    assert (tmp_path / "core.xci").read_text() == text


@pytest.mark.parametrize("value", ["$IP_ROOT", "~"])
def test_vivado_rejects_unresolved_generation_directory_before_tool_execution(tmp_path, value):
    text = json.dumps({"ip_inst": {"gen_directory": value}})
    write_project(tmp_path, text)

    result = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n')

    assert result.returncode != 0
    assert "Unsafe" in result.stderr
    assert not (tmp_path / "called").exists()


def test_vivado_rechecks_staging_ownership_between_tool_invocations(tmp_path):
    write_project(tmp_path, "<component/>")
    body = (
        "python3 - \"$*\" <<'PY'\n"
        "from pathlib import Path\n"
        "import os, re, sys\n"
        "script = Path('project.tcl').read_text()\n"
        'ip = Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        "unowned = ip.parent.parent / 'unowned.txt'\n"
        "if 'project.tcl' in sys.argv[1]:\n"
        " unowned.write_text('keep')\n"
        " Path('demo.xpr').write_text('project')\n"
        "else:\n"
        " unowned.write_text('modified')\n"
        " Path(os.environ['TOOL_CALLED']).touch()\n"
        "PY\n"
    )

    result = run_vivado(tmp_path, body=body, flow_args=("--step", "synthesis"))

    assert result.returncode != 0
    assert (tmp_path / "build/vivado/vivado_generator/ips/unowned.txt").read_text() == "keep"
    assert not (tmp_path / "called").exists()


def test_vivado_accepts_disabled_and_generated_file_parameters(tmp_path):
    text = (
        '<s:design xmlns:s="http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009">'
        '<s:configurableElementValue s:referenceId="PARAM_VALUE.Coe_File">no_coe_file_loaded'
        "</s:configurableElementValue>"
        '<s:configurableElementValue s:referenceId="MODELPARAM_VALUE.C_INIT_FILE_NAME">future.mif'
        "</s:configurableElementValue></s:design>"
    )
    write_project(tmp_path, text)

    result = run_vivado(tmp_path)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "core.xci").read_text() == text


@pytest.mark.parametrize("value", ["none", "no_coe_file_loaded"])
def test_vivado_does_not_treat_disabled_parameter_as_a_file(tmp_path, value):
    unrelated = tmp_path / value
    unrelated.write_text("unrelated")
    text = json.dumps({"ip_inst": {"parameters": {"component_parameters": {"Coe_File": [{"value": value}]}}}})
    write_project(tmp_path, text)

    result = run_vivado(tmp_path)

    assert result.returncode == 0, result.stderr
    assert unrelated.read_text() == "unrelated"
    assert not (tmp_path / "build/vivado/vivado_generator/ips/core" / value).exists()


@pytest.mark.parametrize("remove_source", [False, True])
@pytest.mark.parametrize("modified_by_tool", [False, True])
def test_vivado_removes_verified_obsolete_staged_inputs(tmp_path, remove_source, modified_by_tool):
    related = tmp_path / "init.coe"
    related.write_text("source coefficients")
    write_project(tmp_path, "<component><value>init.coe</value></component>")
    body = 'printf "vendor-log\\n" > vivado.log\n'
    if modified_by_tool:
        body = (
            "python3 - <<'PY'\n"
            "from pathlib import Path\n"
            "import re\n"
            "script = Path('project.tcl').read_text()\n"
            'ip = Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
            "(ip.parent / 'init.coe').write_text('vendor updated')\n"
            "PY\n"
        )
    first = run_vivado(tmp_path, body=body)
    assert first.returncode == 0, first.stderr
    staged = tmp_path / "build/vivado/vivado_generator/ips/core/init.coe"
    assert staged.read_text() == ("vendor updated" if modified_by_tool else "source coefficients")
    unrelated = tmp_path / "build/vivado/unrelated.txt"
    unrelated.write_text("keep")
    (tmp_path / "core.xci").write_text("<component/>")
    if remove_source:
        related.unlink()

    second = run_vivado(tmp_path)

    assert second.returncode == 0, second.stderr
    assert not staged.exists()
    assert unrelated.read_text() == "keep"
    if not remove_source:
        assert related.read_text() == "source coefficients"


@pytest.mark.parametrize("declared", [False, True])
def test_vivado_never_deletes_unverified_or_declared_obsolete_inputs(tmp_path, declared):
    related = tmp_path / "init.coe"
    related.write_text("source coefficients")
    write_project(tmp_path, "<component><value>init.coe</value></component>")
    first = run_vivado(tmp_path)
    assert first.returncode == 0, first.stderr
    staged = tmp_path / "build/vivado/vivado_generator/ips/core/init.coe"
    if declared:
        write_project(tmp_path, "<component/>", extra_files=[staged])
        expected = "source coefficients"
    else:
        staged.write_text("unrelated replacement")
        (tmp_path / "core.xci").write_text("<component/>")
        expected = "unrelated replacement"
    related.unlink()

    second = run_vivado(tmp_path)

    assert second.returncode != 0
    assert staged.read_text() == expected


@pytest.mark.parametrize("replacement", ["file", "parent"])
def test_vivado_does_not_delete_identical_data_with_changed_ownership(tmp_path, replacement):
    related = tmp_path / "data/init.coe"
    related.parent.mkdir()
    related.write_text("source coefficients")
    write_project(tmp_path, "<component><value>data/init.coe</value></component>")
    first = run_vivado(tmp_path)
    assert first.returncode == 0, first.stderr
    staged = tmp_path / "build/vivado/vivado_generator/ips/core/data/init.coe"
    if replacement == "file":
        user_file = tmp_path / "user-file.coe"
        user_file.write_text("source coefficients")
        os.replace(user_file, staged)
    else:
        previous = tmp_path / "previous-data"
        os.rename(staged.parent, previous)
        staged.parent.mkdir()
        os.rename(previous / staged.name, staged)
    related.unlink()
    (tmp_path / "core.xci").write_text("<component/>")

    second = run_vivado(tmp_path)

    assert second.returncode != 0
    assert staged.read_text() == "source coefficients"


def test_vivado_refuses_to_refresh_an_identical_unowned_replacement(tmp_path):
    related = tmp_path / "init.coe"
    related.write_text("source coefficients")
    write_project(tmp_path, "<component><value>init.coe</value></component>")
    first = run_vivado(tmp_path)
    assert first.returncode == 0, first.stderr
    staged = tmp_path / "build/vivado/vivado_generator/ips/core/init.coe"
    replacement = tmp_path / "unrelated.coe"
    replacement.write_bytes(staged.read_bytes())
    os.replace(replacement, staged)
    related.write_text("new source")

    second = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n')

    assert second.returncode != 0
    assert staged.read_text() == "source coefficients"
    assert related.read_text() == "new source"
    assert not (tmp_path / "called").exists()


def test_vivado_refuses_an_identical_replacement_of_a_vendor_output(tmp_path):
    write_project(tmp_path, "<component/>")
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import re\n"
        "script = Path('project.tcl').read_text()\n"
        'ip = Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        "(ip.parent / 'vendor.txt').write_text('vendor output')\n"
        "PY\n"
    )
    first = run_vivado(tmp_path, body=body)
    assert first.returncode == 0, first.stderr
    output = tmp_path / "build/vivado/vivado_generator/ips/core/vendor.txt"
    replacement = tmp_path / "unrelated.txt"
    replacement.write_bytes(output.read_bytes())
    os.replace(replacement, output)

    second = run_vivado(tmp_path, body='touch "$TOOL_CALLED"\n')

    assert second.returncode != 0
    assert output.read_text() == "vendor output"
    assert not (tmp_path / "called").exists()


def test_vivado_refreshes_a_tool_replaced_ip_copy_on_the_next_run(tmp_path):
    write_project(tmp_path, "<component/>")
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import os, re\n"
        "script = Path('project.tcl').read_text()\n"
        'ip = Path(re.search(r\'import_ip "([^"]+)"\', script).group(1))\n'
        "with open(os.environ['TOOL_CALLED'], 'a') as log: log.write(ip.read_text() + '\\n')\n"
        "replacement = ip.with_suffix('.tmp')\n"
        "replacement.write_text('vendor updated')\n"
        "os.replace(replacement, ip)\n"
        "PY\n"
    )

    first = run_vivado(tmp_path, body=body)
    second = run_vivado(tmp_path, body=body)

    assert first.returncode == second.returncode == 0, (first.stderr, second.stderr)
    assert (tmp_path / "called").read_text().splitlines() == ["<component/>", "<component/>"]
    assert (tmp_path / "core.xci").read_text() == "<component/>"


@pytest.mark.parametrize("replacement", ["file", "parent", "modified"])
def test_vivado_archive_refresh_preserves_identically_replaced_unowned_data(tmp_path, replacement):
    ip = tmp_path / "core.xcix"
    with ZipFile(ip, "w") as archive:
        archive.writestr("core/core.xml", "<component/>")
        archive.writestr("core/data/stale.sv", "old")
    spec = tmp_path / "project.yml"
    spec.write_text("#%SimplAPI=1.0\nfiles: [core.xcix]\n")
    runner = tmp_path / "simulation.py"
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
        "  return FlowInfo(categories={'simulation'}, tools={'questasim'}, build_dir=build_dir)\n"
        " def run(self, context, config, project, info): pass\n"
        "classes = {'parser': SimplHdlParser, 'vivado_generator': VivadoGenerator, 'simulation': Sim}\n"
        "loader.get_external_plugins = lambda group: [EntryPoint(name=n, value='test:'+n, group=group) for n in classes]\n"
        "EntryPoint.load = lambda self: classes[self.name]\n"
        "sys.argv = ['simpl', '--projectspec', sys.argv[1], '-o', sys.argv[2], 'simulation']\n"
        "raise SystemExit(main() or 0)\n"
    )
    command = [sys.executable, str(runner), str(spec), str(tmp_path / "build")]
    first = subprocess.run(command, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    stale = tmp_path / "build/simulation/vivado_generator/ips/core/data/stale.sv"
    if replacement == "file":
        other = tmp_path / "unrelated.sv"
        other.write_text("old")
        os.replace(other, stale)
    elif replacement == "parent":
        previous = tmp_path / "previous-data"
        os.rename(stale.parent, previous)
        stale.parent.mkdir()
        os.rename(previous / stale.name, stale)
    else:
        stale.write_text("user changed")
    with ZipFile(ip, "w") as archive:
        archive.writestr("core/core.xml", "<component/>")

    second = subprocess.run(command, text=True, capture_output=True)

    assert second.returncode != 0
    assert stale.read_text() == ("user changed" if replacement == "modified" else "old")


def test_vivado_preserves_old_unverifiable_staging_when_related_input_disappears(tmp_path):
    related = tmp_path / "init.coe"
    related.write_text("source coefficients")
    write_project(tmp_path, "<component><value>init.coe</value></component>")
    first = run_vivado(tmp_path)
    assert first.returncode == 0, first.stderr
    old_dir = tmp_path / "build/vivado/vivado_generator/ips/core"
    old_copy = old_dir / "init.coe"
    marker = old_dir / ".simplhdl-owner.json"
    manifest = json.loads(marker.read_text())
    manifest.pop("copy_digests")  # Format written before input fingerprints were recorded.
    manifest.pop("copy_states")
    marker.write_text(json.dumps(manifest))
    old_copy.write_text("unverifiable data")
    related.unlink()
    (tmp_path / "core.xci").write_text("<component/>")
    body = (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        "import os, re\n"
        "script = Path('project.tcl').read_text()\n"
        'ip = re.search(r\'import_ip "([^"]+)"\', script).group(1)\n'
        "Path(os.environ['TOOL_CALLED']).write_text(ip)\n"
        "PY\n"
    )

    second = run_vivado(tmp_path, body=body)

    assert second.returncode == 0, second.stderr
    assert old_copy.read_text() == "unverifiable data"
    assert (tmp_path / "core.xci").read_text() == "<component/>"
    staged_ip = (tmp_path / "called").read_text()
    assert str(old_dir) not in staged_ip
    third = run_vivado(tmp_path, body=body)
    assert third.returncode == 0, third.stderr
    assert (tmp_path / "called").read_text() == staged_ip
    assert old_copy.read_text() == "unverifiable data"
