from __future__ import annotations

import logging

try:
    from importlib.metadata import EntryPoint, entry_points
except ImportError:
    from importlib_metadata import EntryPoint, entry_points

from typing import Iterator

from ..api.v1 import DiagnosticFailure, Flow, Generator, Parser, RunContext
from ..api.v1._runtime import plugin_config
from ..cli.info import Info
from ..cli.run import Run
from .flow import FlowBase, FlowFactory
from .generator import GeneratorBase, GeneratorFactory
from .parser import ParserBase, ParserFactory

logger = logging.getLogger(__name__)


def get_external_plugins(group_name: str) -> Iterator[EntryPoint]:
    """
    Retrieves all EntryPoint objects registered under a specific group name.

    Args:
        group_name: The string identifying the entry point group
                    (e.g., 'simplhdl.plugins').

    Returns:
        An iterator of EntryPoint objects.
    """
    try:
        # Use importlib.metadata to find registered entry points
        plugins = entry_points(group=group_name)
    except TypeError:
        # Fallback for older versions of Python that might not support the 'group' argument
        # This requires iterating through all entry points and filtering manually.
        all_entries = entry_points()
        # Note: entry_points() returns a dictionary-like object in Python < 3.10
        plugins = all_entries.get(group_name, [])

    return plugins


def load_external_plugins(context: RunContext | None = None) -> None:
    """
    Loads external plugins.
    """
    for plugin in get_external_plugins("simplhdl.plugins"):
        try:
            PluginClass = plugin.load()
        except Exception as e:
            # An unloadable entry point has no knowable API version. Preserve the
            # legacy migration behavior rather than disabling unrelated workflows.
            logger.error(f"Failed to load plugin {plugin.name}: {e}")
            logger.debug("Plugin load failed", exc_info=True)
            continue

        try:
            if not isinstance(PluginClass, type) or not issubclass(
                PluginClass, (ParserBase, GeneratorBase, FlowBase, Parser, Generator, Flow)
            ):
                logger.warning(f"Plugin {plugin.name} is not a valid ParserBase, GeneratorBase, FlowBase.")
                continue

            if context is not None and issubclass(PluginClass, (Parser, Generator, Flow)):
                register = getattr(PluginClass, "register_diagnostics", None)
                if register is not None:
                    register(context.diagnostic_registry)
                register_types = getattr(PluginClass, "register_file_types", None)
                if register_types is not None:
                    # The core mapping must be available before conflicting defaults are activated.
                    plugin_config(context, "parser", "")
                    register_types(context.file_types)

            if issubclass(PluginClass, (ParserBase, Parser)):
                ParserFactory.register(plugin.name, PluginClass)
                logger.debug(f"Registered external parser: {plugin.name}")

            if issubclass(PluginClass, (GeneratorBase, Generator)):
                GeneratorFactory.register(plugin.name, PluginClass)
                logger.debug(f"Registered external generator: {plugin.name}")

            if issubclass(PluginClass, (FlowBase, Flow)):
                FlowFactory.register(plugin.name, PluginClass)
                logger.debug(f"Registered external flow: {plugin.name}")

        except DiagnosticFailure:
            raise
        except Exception as e:
            if context is None:
                logger.error(f"Failed to load or register plugin {plugin.name}: {e}")
            else:
                logger.debug("Plugin loading or registration failed", exc_info=True)
                context.diagnostics.emit(
                    "simplhdl.plugin_registration",
                    message=f"Failed to load or register plugin {plugin.name}: {e}",
                    cause=e,
                )
                try:
                    context.check_diagnostics()
                except DiagnosticFailure as failure:
                    raise failure from e


def load_plugins(context: RunContext | None = None) -> None:
    """
    Loads all plugins, both builtin and external.
    """
    if context is not None:
        plugin_config(context, "parser", "")
    FlowFactory.register("info", Info)
    FlowFactory.register("run", Run)
    load_external_plugins(context)
