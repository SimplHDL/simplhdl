"""Private Vivado working-directory and published-output ownership."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .staging import _atomic_copy, _file_state, _identity


def _write_json(path: Path, value, *, identify_marker=False) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent.resolve(), delete=False) as stream:
        temporary = Path(stream.name)
        if identify_marker:
            info = os.fstat(stream.fileno())
            value = {**value, "marker": [info.st_dev, info.st_ino]}
        json.dump(value, stream)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def record_flow_log(log_path: Path) -> None:
    """Record identities for a newly allocated private Flow log."""
    directory = log_path.parent
    marker = directory / ".simplhdl-log-owner.json"
    with marker.open("x") as stream:
        info = os.fstat(stream.fileno())
        json.dump(
            {
                "root": _identity(directory.parent),
                "directory": _identity(directory),
                "log": _identity(log_path),
                "marker": [info.st_dev, info.st_ino],
            },
            stream,
        )


def prepare_workspace(build_dir: Path, protected: set[Path]) -> Path:
    """Check every existing tool output before Vivado can use its working directory."""
    workspace = build_dir / ".simplhdl-vivado-work"
    marker = workspace / ".simplhdl-workspace.json"
    if workspace.is_symlink() or marker.is_symlink():
        raise ValueError(f"Unsafe Vivado working directory: {workspace}")
    if any(path.is_relative_to(workspace.resolve()) for path in protected):
        raise ValueError(f"Vivado working directory contains a project input: {workspace}")
    if not workspace.exists():
        workspace.mkdir()
        _write_json(marker, {"root": _identity(workspace), "files": {}, "directories": {}}, identify_marker=True)
        return workspace
    if not workspace.is_dir() or not marker.is_file():
        raise ValueError(f"Unknown Vivado working directory ownership: {workspace}")
    try:
        manifest = json.loads(marker.read_text())
        files = manifest["files"]
        directories = manifest["directories"]
        if (
            not isinstance(files, dict)
            or not isinstance(directories, dict)
            or manifest.get("root") != _identity(workspace)
            or manifest.get("marker") != _identity(marker)
        ):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"Unknown Vivado working directory ownership: {marker}") from exc
    for path in workspace.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unsafe Vivado working directory entry: {path}")
        if path.is_dir():
            if directories.get(str(path.relative_to(workspace))) != _identity(path):
                raise ValueError(f"Unknown Vivado working directory ownership: {path}")
            continue
        if path == marker:
            continue
        relative = str(path.relative_to(workspace))
        if not path.is_file() or path.stat().st_nlink > 1 or files.get(relative) != _file_state(path, workspace):
            raise ValueError(f"Unknown Vivado working directory ownership: {path}")
    return workspace


def record_workspace(workspace: Path, protected: set[Path]) -> None:
    """Record outputs of a completed plugin or Vivado operation."""
    marker = workspace / ".simplhdl-workspace.json"
    if workspace.is_symlink() or marker.is_symlink():
        raise ValueError(f"Unsafe Vivado working directory: {workspace}")
    if any(path.is_relative_to(workspace.resolve()) for path in protected):
        raise ValueError(f"Vivado working directory contains a project input: {workspace}")
    files = {}
    directories = {}
    for path in workspace.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unsafe Vivado working directory entry: {path}")
        if path.is_dir():
            directories[str(path.relative_to(workspace))] = _identity(path)
            continue
        if path == marker:
            continue
        if not path.is_file() or path.stat().st_nlink > 1:
            raise ValueError(f"Unsafe Vivado working directory entry: {path}")
        files[str(path.relative_to(workspace))] = _file_state(path, workspace)
    _write_json(
        marker, {"root": _identity(workspace), "files": files, "directories": directories}, identify_marker=True
    )


def copy_scripts(build_dir: Path, workspace: Path, protected: set[Path]) -> None:
    prepare_workspace(build_dir, protected)
    for name in ("project.tcl", "run.tcl"):
        _atomic_copy(build_dir / name, workspace / name)
    record_workspace(workspace, protected)


def marker_state(path: Path, root: Path):
    if path.is_symlink():
        raise ValueError(f"Unsafe Vivado ownership marker: {path}")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f"Unsafe Vivado ownership marker: {path}")
    return _file_state(path, root)


def verify_marker(path: Path, root: Path, expected) -> None:
    if marker_state(path, root) != expected:
        raise ValueError(f"Vivado ownership marker changed during tool execution: {path}")


def check_protected_output(path: Path, protected: set[Path]) -> None:
    if any(source.is_relative_to(path.resolve()) for source in protected):
        raise ValueError(f"Vivado output collides with a project input: {path}")


def check_public_output(path: Path, target: Path, protected: set[Path], marker_name: str) -> None:
    """Reject a published output path unless an existing link is plugin-owned."""
    marker = path.parent / marker_name
    check_protected_output(path, protected)
    if marker.resolve() in protected or marker.is_symlink():
        raise ValueError(f"Vivado output collides with a project input: {path}")
    if not path.exists() and not path.is_symlink() and not marker.exists():
        return
    try:
        owner = json.loads(marker.read_text())
        if (
            not isinstance(owner, dict)
            or owner.get("path") != str(path.absolute())
            or owner.get("target") != str(target.absolute())
            or owner.get("marker") != _identity(marker)
        ):
            raise ValueError
        if path.exists() or path.is_symlink():
            if not path.is_symlink() or path.resolve() != target.resolve():
                raise ValueError
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"Unknown Vivado published output ownership: {path}") from exc


def publish_output(path: Path, target: Path, protected: set[Path], marker_name: str) -> None:
    check_public_output(path, target, protected, marker_name)
    if not target.exists():
        return
    if target.is_symlink() or not (target.is_file() or target.is_dir()):
        raise ValueError(f"Unsafe Vivado output: {target}")
    marker = path.parent / marker_name
    if not path.exists() and not path.is_symlink():
        path.symlink_to(os.path.relpath(target, path.parent), target_is_directory=target.is_dir())
    _write_json(marker, {"path": str(path.absolute()), "target": str(target.absolute())}, identify_marker=True)
