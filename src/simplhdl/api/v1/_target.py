"""Provisional representation of a named v1 Flow invocation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Target:
    name: str
    flow: str
    args: tuple[str, ...]
    cwd: Path
