"""Verify Quartus export outputs before omitting them from Qsys staging."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from simplhdl.plugin.flow import _FlowLogHandler
from simplhdl.plugin import FlowError
from simplhdl.utils import same_path

from ..quartusflow import _check_export_log_guard


def _verified_legacy_export_record(builddir: Path, marker: Path):
    """Recognize the prior format only from its own still-matching project outputs."""
    record = json.loads(marker.read_text())
    files = record.get("files")
    if record.get("plugin") != "simplhdl.quartus-export" or not isinstance(files, dict):
        return False
    required = {builddir / "project.tcl", builddir / "run.tcl"}
    for name in files:
        if not isinstance(name, str) or not Path(name).is_absolute():
            return False
        path = Path(name)
        if path.parent == builddir and (
            path.name in {"project.tcl", "run.tcl", "quartus.log"} or path.suffix == ".zip"
        ):
            continue
        if not path.is_relative_to(builddir / "src"):
            return False
    for path in required:
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            return False
        info = path.stat()
        if files.get(str(path)) != [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]:
            return False
    return True


def verified_export_log(builddir: Path, inputs):
    """Check the existing Flow-log ownership evidence, including an active core handler."""
    builddir = builddir.resolve()
    marker = builddir / ".simplhdl-quartus-export-log.json"
    log = builddir / "simplhdl.log"
    if marker.is_symlink() or not marker.is_file() or marker.stat().st_nlink != 1:
        return False
    if log.is_symlink() or not log.is_file() or log.stat().st_nlink != 1:
        return False
    if any(same_path(marker, source) or same_path(log, source) for source in inputs):
        return False
    try:
        record = json.loads(marker.read_text())
        expected = record.get("log")
        if (
            record.get("plugin") != "simplhdl.quartus-export"
            or not isinstance(expected, list)
            or len(expected) != 4
            or any(type(value) is not int for value in expected)
        ):
            return False
        export_marker = builddir / ".simplhdl-quartus-export.json"
        if export_marker.is_symlink() or not export_marker.is_file() or export_marker.stat().st_nlink != 1:
            return False
        info = export_marker.stat()
        if "export_record" in record:
            if record["export_record"] != [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]:
                return False
        elif export_marker.stat().st_ctime_ns >= marker.stat().st_ctime_ns or not _verified_legacy_export_record(
            builddir, export_marker
        ):
            # The legacy log record was written after the export record closed.
            # An independently changed record cannot inherit its authority.
            return False
        stat = log.stat()
        current = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
        active = any(
            isinstance(handler, _FlowLogHandler)
            and not getattr(handler, "deferred", False)
            and same_path(Path(handler.baseFilename), log)
            for handler in logging.getLogger().handlers
        )
        if active:
            # The core opens this log only after the Flow's guard verifies the prior stamp.
            try:
                _check_export_log_guard(builddir)
            except FlowError:
                return False
            return current[:2] == expected[:2]
        return current == expected
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def verified_export_outputs(builddir: Path, inputs, archivefile: Path | None = None):
    """Return only unchanged, singly linked export outputs and their valid owner record."""
    builddir = builddir.resolve()
    marker = builddir / ".simplhdl-quartus-export.json"
    if marker.is_symlink() or not marker.is_file() or marker.stat().st_nlink != 1:
        return ()
    if any(same_path(marker, source) for source in inputs):
        return ()
    if not verified_export_log(builddir, inputs):
        return ()
    try:
        record = json.loads(marker.read_text())
        if record.get("plugin") != "simplhdl.quartus-export" or not isinstance(record.get("files"), dict):
            return ()
        verified = []
        for name, stamp in record["files"].items():
            if not isinstance(name, str) or not Path(name).is_absolute():
                continue
            path = Path(name)
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                continue
            info = path.stat()
            if stamp != [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]:
                continue
            if not path.resolve().is_relative_to(builddir) and (
                archivefile is None or not same_path(path, archivefile)
            ):
                continue
            if any(same_path(path, source) for source in inputs):
                continue
            verified.append(path.resolve())
        log_record = json.loads((builddir / ".simplhdl-quartus-export-log.json").read_text())
        return (*verified, marker) if verified or log_record.get("export_record") is not None else ()
    except (OSError, ValueError, TypeError, AttributeError):
        return ()
