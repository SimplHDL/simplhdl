"""Temporary checks for capabilities not yet implemented in the v1 lifecycle."""

from __future__ import annotations

import os

from ...project.project import ProjectError


def require_unconfigured_v1() -> None:
    if os.getenv("SIMPLHDL_CONFIG"):
        raise ProjectError("API v1 plugin configuration is not implemented; cannot use SIMPLHDL_CONFIG yet")
