"""Provisional detached value handling shared by managed v1 values."""

from __future__ import annotations

from copy import deepcopy
from pathlib import PosixPath, PurePosixPath, PureWindowsPath, WindowsPath

from ...project.project import ProjectError


def detached(value):
    seen = set()
    pending = [value]
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        kind = type(item)
        if kind in (
            type(None),
            bool,
            int,
            float,
            complex,
            str,
            bytes,
            bytearray,
            range,
            PosixPath,
            PurePosixPath,
            PureWindowsPath,
            WindowsPath,
        ):
            continue
        if kind is dict:
            pending.extend(item.keys())
            pending.extend(item.values())
        elif kind in (list, tuple, set, frozenset):
            pending.extend(item)
        else:
            raise ProjectError(f"Cannot safely detach project setting value of type {kind.__name__}")
    return deepcopy(value)


def property_entries(properties):
    """Normalize property names without silently merging distinct textual duplicates."""
    entries = {}
    for key, value in properties.items():
        name = str.__str__(key)
        if name in entries:
            raise ProjectError(f"Cannot faithfully represent duplicate file property name {name!r}")
        entries[name] = value
    return entries
