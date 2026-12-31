from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

from simplhdl.api.v1 import Flow, FlowInfo
from simplhdl.utils import CalledShError, same_path, sh

from ..staging import (
    check_staging_root,
    known_flow_scripts,
    known_staged_outputs,
    require_staged,
    stage_ip,
    staged_input_paths,
)
from ..vivadoflow import VivadoFlow, render_project
from ..workspace import known_public_outputs, known_workspace_outputs, marker_state, verify_marker


class VivadoExportFlow(Flow):
    """Export a Vivado project from the prepared shared model."""

    _flow_log_acquired = staticmethod(VivadoFlow._flow_log_acquired)
    _read_flow_log = staticmethod(VivadoFlow._read_flow_log)

    @staticmethod
    def _flow_log_directory(project, builddir):
        directory = VivadoFlow._flow_log_directory(project, builddir.resolve())
        return builddir / directory.name

    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument("--encrypt", action="store_true", help="Encrypt HDL source files")
        parser.add_argument(
            "-o",
            "--output",
            action="store",
            metavar="FILE",
            dest="archivefile",
            type=Path,
            help="Output zip file",
        )
        parser.add_argument(
            "-s",
            "--structure",
            action="store",
            choices=["flat", "hierarchy"],
            default="hierarchy",
            help="Output zip file",
        )

    @classmethod
    def parse_args(cls, subparsers):
        cls.add_arguments(subparsers.add_parser("vivado-export", help="Export Vivado project"))

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"implementation"}, tools={"vivado"}, build_dir=build_dir)

    def preflight(self, context, config, project, info):
        args = context.cli.args
        archivefile = getattr(args, "archivefile", None)
        builddir = info.build_dir.resolve()
        default_output = builddir / f"{project.name}.zip"
        marker = builddir / ".simplhdl-vivado-export.json"
        output = Path(archivefile).absolute() if archivefile is not None else default_output
        protected = _known_project_inputs(context, project)
        protected.update(ref.path.resolve() for ref in project.files())
        protected.update(_known_sibling_vivado_outputs(info.build_dir))
        _check_export_collisions(output, protected)
        if archivefile is None or _selected_owned_default(output, default_output, marker):
            _check_export_collisions(marker, protected)

    inspection_files = staticmethod(VivadoFlow.inspection_files)

    def run(self, context, config, project, info):
        args = context.cli.args
        builddir = info.build_dir.resolve()
        if (
            not isinstance(project.name, str)
            or not project.name
            or project.name in (".", "..")
            or "/" in project.name
            or "\\" in project.name
        ):
            raise ValueError(f"Unsafe Vivado project name: {project.name!r}")
        references = project.files(usage="implementation")
        selected = self.inspection_files(context, config, project, info)
        if not project.validate_compile_plan(selected).can_continue:
            return
        ip_refs = [
            ref
            for ref in references
            if ref.file_type is not None
            and any(
                context.file_types.is_kind_of(ref.file_type, kind)
                for kind in ("vivadoxcifile", "vivadoxcixfile", "vivadobdfile")
            )
        ]
        protected = _known_project_inputs(context, project)
        protected.update(ref.path.resolve() for ref in project.files() if ref not in ip_refs)

        def staging_path(ref):
            try:
                return builddir / ref.path.relative_to(info.build_dir)
            except ValueError:
                return ref.path

        workspaces = {require_staged(staging_path(ref), builddir, protected) for ref in ip_refs}
        for root in {workspace.parent for workspace in workspaces}:
            workspaces.update(check_staging_root(root, protected))
        for workspace in workspaces:
            protected.update(staged_input_paths(workspace))
            protected.update(path for path in workspace.rglob("*") if path.is_file())
        protected.update(ref.path for ref in project.files())
        protected.update(ref.path for ref in project.files(view="source"))
        protected.update(_known_export_outputs(builddir))
        protected.update(_known_sibling_vivado_outputs(info.build_dir))
        for handler in logging.getLogger().handlers:
            filename = getattr(handler, "baseFilename", None)
            if filename:
                protected.add(Path(filename))

        default = args.archivefile is None
        marker = builddir / ".simplhdl-vivado-export.json"
        default_output = builddir / f"{project.name}.zip"
        output = Path(args.archivefile).absolute() if args.archivefile else default_output
        if default:
            _check_export_destination(marker, protected | {output})
            protected.add(marker)
        elif marker.exists() or marker.is_symlink():
            try:
                _check_default_archive(default_output, marker)
            except ValueError:
                # The output may have gained a hard link or been modified since
                # publication. Its recorded identity still prevents aliasing it.
                if _known_default_archive(default_output, marker):
                    protected.update((marker, default_output))
            else:
                if _same_archive_entry(output, default_output):
                    default = True
                    _check_export_destination(marker, protected | {output})
                    protected.add(marker)
                else:
                    protected.update((marker, default_output))
        _check_export_destination(output, protected)
        if default:
            _check_default_archive(output, marker)
        if shutil.which("vivado") is None:
            raise FileNotFoundError("vivado: not found in PATH")

        workspace = Path(tempfile.mkdtemp(prefix=".simplhdl-vivado-export-", dir=builddir))
        paths = {}
        excluded = {workspace / "project.tcl", workspace / ".simplhdl-export-owner.json"}
        ip_markers = []
        if ip_refs:
            export_refs = [SimpleNamespace(path=ref.path.resolve()) for ref in ip_refs]
            staged = stage_ip(export_refs, workspace / "src/ips", protected, selected_root=builddir)
            for ref, (_, destination) in zip(ip_refs, staged):
                paths[ref] = destination.relative_to(workspace)
                ip_marker = workspace / "src/ips" / ref.path.stem / ".simplhdl-owner.json"
                excluded.add(ip_marker)
                ip_markers.append((ip_marker, marker_state(ip_marker, ip_marker.parent)))

        ordinary = [ref for ref in references if ref not in ip_refs]
        roots = [
            ref.path.resolve().parent for ref in ordinary if not ref.path.resolve().is_relative_to(builddir.resolve())
        ]
        root = Path(os.path.commonpath(roots)) if roots else None
        copied = {}
        for ref in ordinary:
            source = ref.path
            if args.encrypt and ref.properties.get("encrypt", False):
                raise NotImplementedError("Encryption of HDL source files is not implemented yet for Vivado export")
            if not source.is_file():
                raise ValueError(f"Unsupported Vivado export input: {source}")
            resolved = source.resolve()
            relative = (
                resolved.relative_to(root)
                if args.structure == "hierarchy" and root is not None and resolved.is_relative_to(root)
                else Path(source.name)
            )
            destination = workspace / "src" / relative
            if destination in copied:
                if not same_path(source, copied[destination]):
                    raise ValueError(f"Vivado export input collision: {destination}")
            else:
                if destination.exists() or destination.is_symlink():
                    raise ValueError(f"Vivado export input collision: {destination}")
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
                copied[destination] = source
            paths[ref] = destination.relative_to(workspace)
        render_project(context, project, selected, workspace, paths=paths)
        failure = None
        try:
            sh(["vivado", "-mode", "batch", "-notrace", "-source", "project.tcl"], cwd=workspace, output=True)
        except CalledShError as exc:
            failure = exc
        for ip_marker, state in ip_markers:
            verify_marker(ip_marker, ip_marker.parent, state)
        _record_export_workspace(workspace)
        if failure is not None:
            raise failure
        sibling_outputs = _known_sibling_vivado_outputs(info.build_dir)
        protected.update(sibling_outputs)
        _check_export_destination(output, protected)
        if default:
            _check_export_collisions(marker, sibling_outputs)
            _check_default_archive(output, marker)
        _write_export_archive(workspace, output, excluded)
        if default:
            _record_default_archive(output, marker)


def _identity(path: Path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def _known_project_inputs(context, project) -> set[Path]:
    """Return declared sources and the selected root specification, when known."""
    paths = {ref.path.resolve() for ref in project.files(view="source")}
    if context.specification_path is not None:
        paths.add(context.specification_path.resolve())
    return paths


def _known_sibling_vivado_outputs(flow_builddir: Path) -> set[Path]:
    builddir = flow_builddir.parent.resolve() / "vivado"
    outputs = known_workspace_outputs(builddir)
    outputs.update(known_public_outputs(builddir, outputs))
    outputs.update(known_flow_scripts(builddir))
    outputs.update(known_staged_outputs(builddir))
    outputs.update(_known_export_outputs(builddir))
    return outputs


def _known_export_outputs(builddir: Path) -> set[Path]:
    """Use only verified plugin records; a similar directory name is not ownership."""
    outputs = set()
    for directory in builddir.glob(".simplhdl-vivado-export-*"):
        marker = directory / ".simplhdl-export-owner.json"
        try:
            if directory.is_symlink() or marker.is_symlink() or not marker.is_file():
                continue
            data = json.loads(marker.read_text())
            if data["root"] != _identity(directory) or data["marker"] != _identity(marker):
                continue
            files = data["files"]
            if not isinstance(files, dict):
                continue
            if any(not isinstance(name, str) for name in files):
                continue
            relatives = [Path(name) for name in files]
            if any(path.is_absolute() or ".." in path.parts for path in relatives):
                continue
            outputs.add(marker)
            for name, state in files.items():
                path = directory / name
                if (
                    isinstance(state, list)
                    and len(state) == 5
                    and not path.is_symlink()
                    and path.is_file()
                    and _identity(path) == state[:2]
                ):
                    outputs.add(path)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for directory in builddir.glob(".simplhdl-vivado-log-*"):
        marker = directory / ".simplhdl-log-owner.json"
        log = directory / "simplhdl.log"
        try:
            if directory.is_symlink() or marker.is_symlink() or log.is_symlink():
                continue
            data = json.loads(marker.read_text())
            if data == {
                "root": _identity(builddir),
                "directory": _identity(directory),
                "log": _identity(log),
                "marker": _identity(marker),
            }:
                outputs.update((marker, log))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return outputs


def _record_export_workspace(workspace: Path) -> None:
    files = {}
    for path in workspace.rglob("*"):
        if path.is_symlink() or (not path.is_dir() and (not path.is_file() or path.stat().st_nlink > 1)):
            raise ValueError(f"Unsafe Vivado export entry: {path}")
        if path.is_file():
            files[str(path.relative_to(workspace))] = _archive_state(path)
    marker = workspace / ".simplhdl-export-owner.json"
    with marker.open("x") as stream:
        info = os.fstat(stream.fileno())
        json.dump({"root": _identity(workspace), "marker": [info.st_dev, info.st_ino], "files": files}, stream)


def _check_export_destination(output: Path, protected) -> None:
    if not output.parent.is_dir():
        raise FileNotFoundError(f"Output directory {output.parent.resolve()} does not exist")
    if output.is_dir():
        raise ValueError(f"Vivado export destination is a directory: {output}")
    if output.exists() and not output.is_file():
        raise ValueError(f"Unsupported Vivado export destination: {output}")
    _check_export_collisions(output, protected)


def _check_export_collisions(output: Path, protected) -> None:
    if any(same_path(output, source) or source.resolve().is_relative_to(output.resolve()) for source in protected):
        raise ValueError(f"Vivado export destination collides with an input or output: {output}")


def _archive_state(path: Path):
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _same_archive_entry(output: Path, default_output: Path) -> bool:
    return not output.is_symlink() and output.parent.resolve() / output.name == default_output


def _selected_owned_default(output: Path, default_output: Path, marker: Path) -> bool:
    if not _same_archive_entry(output, default_output) or not (marker.exists() or marker.is_symlink()):
        return False
    try:
        _check_default_archive(default_output, marker)
    except ValueError:
        return False
    return True


def _check_default_archive(output: Path, marker: Path) -> None:
    if not output.exists() and not output.is_symlink() and not marker.exists() and not marker.is_symlink():
        return
    try:
        if (
            output.is_symlink()
            or marker.is_symlink()
            or not output.is_file()
            or not marker.is_file()
            or marker.stat().st_nlink > 1
        ):
            raise ValueError
        data = json.loads(marker.read_text())
        info = marker.stat()
        if data != {"output": _archive_state(output), "marker_identity": [info.st_dev, info.st_ino]}:
            raise ValueError
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"Unknown Vivado export archive ownership: {output}") from exc


def _known_default_archive(output: Path, marker: Path) -> bool:
    try:
        if output.is_symlink() or marker.is_symlink() or not output.is_file() or not marker.is_file():
            return False
        data = json.loads(marker.read_text())
        return data["marker_identity"] == _identity(marker) and data["output"][:2] == _identity(output)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _record_default_archive(output: Path, marker: Path) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=marker.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write("{}")
    # Record the marker identity after writing; timestamps are not stable until the contents are complete.
    marker_info = temporary.stat()
    data = {"output": _archive_state(output), "marker_identity": [marker_info.st_dev, marker_info.st_ino]}
    temporary.write_text(json.dumps(data))
    os.replace(temporary, marker)


def _write_export_archive(workspace: Path, output: Path, excluded: set[Path]) -> None:
    with tempfile.NamedTemporaryFile(dir=output.parent.resolve(), delete=False) as stream:
        temporary = Path(stream.name)
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as result:
        for path in workspace.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"Unsafe Vivado export entry: {path}")
            if path.is_file():
                if path.stat().st_nlink > 1:
                    raise ValueError(f"Unsafe Vivado export entry: {path}")
                if path not in excluded:
                    result.write(path, Path(output.stem) / path.relative_to(workspace))
    os.replace(temporary, output)
