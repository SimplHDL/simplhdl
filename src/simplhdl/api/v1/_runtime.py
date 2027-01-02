"""Provisional run-scoped plugin configuration loading."""

from __future__ import annotations

import os
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

try:
    import tomllib
except ImportError:
    import tomli as tomllib

from . import DiagnosticFailure, RunContext


@contextmanager
def plugin_errors(context: RunContext):
    """Report unexpected exceptions at a v1 plugin boundary without losing their tracebacks."""
    try:
        yield
    except DiagnosticFailure:
        raise
    except Exception as exc:
        if not any(item.cause is exc for item in context.diagnostics.diagnostics):
            context.diagnostics.emit("simplhdl.plugin_error", message=f"Unexpected plugin failure: {exc}", cause=exc)
        raise DiagnosticFailure from exc


def plugin_config(context: RunContext, role: str, name: str) -> dict[str, object]:
    """Load once, then return the requested role/name section detached from other hooks."""
    if context._plugin_config is None:
        path = os.getenv("SIMPLHDL_CONFIG")
        try:
            if path:
                with Path(path).open("rb") as stream:
                    config = tomllib.load(stream)
            else:
                config = {}
            plugins = config.get("plugins", {})
            if not isinstance(plugins, dict):
                raise TypeError("[plugins] must be a table")
            for plugin_role, group in plugins.items():
                if plugin_role not in ("parser", "generator", "flow") or not isinstance(group, dict):
                    raise ValueError(f"Invalid plugins role table: {plugin_role}")
                if any(not isinstance(section, dict) for section in group.values()):
                    raise ValueError(f"Plugin sections in plugins.{plugin_role} must be tables")
            file_types = config.get("file_types", {})
            if not isinstance(file_types, dict) or not isinstance(file_types.get("extensions", {}), dict):
                raise ValueError("[file_types.extensions] must be a table")
            diagnostics = config.get("diagnostics", {})
            if not isinstance(diagnostics, dict) or not isinstance(diagnostics.get("severity", {}), dict):
                raise ValueError("[diagnostics.severity] must be a table")
            severities = diagnostics.get("severity", {})
            if any(not isinstance(key, str) or not isinstance(value, str) for key, value in severities.items()):
                raise ValueError("[diagnostics.severity] must map identifiers to severity strings")
            context.diagnostics._configure_config(severities)
            context.file_types._configure_extensions(file_types.get("extensions", {}))
            context._plugin_config = plugins
        except (OSError, TypeError, ValueError) as exc:
            context.diagnostics.emit(
                "simplhdl.invalid_plugin_config", message=f"Cannot load plugin configuration: {exc}"
            )
            raise DiagnosticFailure from exc
    return deepcopy(context._plugin_config.get(role, {}).get(name, {}))
