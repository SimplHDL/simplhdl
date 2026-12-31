from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path

import argcomplete

from .. import __version__
from ..api.v1 import Flow, RunContext
from ..api.v1._runtime import plugin_errors
from ..plugin.flow import FlowFactory


def _positive_workers(value: str) -> int:
    try:
        workers = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("worker limit must be a positive integer") from exc
    if workers < 1:
        raise argparse.ArgumentTypeError("worker limit must be a positive integer")
    return workers


class _GuardedAction(argparse.Action):
    """Delegate to a plugin Action without changing or subclassing its class."""

    __slots__ = ("_action", "_context")

    def __init__(self, action: argparse.Action, context: RunContext) -> None:
        object.__setattr__(self, "_action", action)
        object.__setattr__(self, "_context", context)
        object.__setattr__(self, "__dict__", action.__dict__)

    # Keep isinstance checks against the plugin's Action class working for argparse clients.
    @property  # type: ignore[misc]
    def __class__(self):
        return type(self._action)

    def __getattr__(self, name):
        return getattr(self._action, name)

    def __setattr__(self, name, value):
        setattr(self._action, name, value)

    def __repr__(self):
        return repr(self._action)

    def __call__(self, parser, namespace, values, option_string=None):
        try:
            return self._action(parser, namespace, values, option_string)
        except argparse.ArgumentError:
            raise
        except Exception:
            with plugin_errors(self._context):
                raise


def _guard_v1_callbacks(parser: argparse.ArgumentParser, context: RunContext, seen: set[int]) -> None:
    """Guard v1 callbacks while leaving legacy parsers and argparse internals unwrapped."""
    if id(parser) in seen:
        return
    seen.add(id(parser))
    registry_get = parser._registry_get

    def guarded_registry_get(registry_name, value, default=None):
        result = registry_get(registry_name, value, default)
        if registry_name != "type" or not callable(result):
            return result
        if value is None and getattr(result, "__module__", None) == "argparse":
            return result

        def guarded_type(argument):
            try:
                return result(argument)
            except (argparse.ArgumentError, argparse.ArgumentTypeError, TypeError, ValueError):
                raise
            except Exception:
                with plugin_errors(context):
                    raise

        return guarded_type

    parser._registry_get = guarded_registry_get  # type: ignore[method-assign]
    replacements = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for subparser in action.choices.values():
                _guard_v1_callbacks(subparser, context, seen)
        if getattr(type(action).__call__, "__module__", None) != "argparse":
            replacements[id(action)] = _GuardedAction(action, context)
    if replacements:
        parser._actions[:] = [replacements.get(id(action), action) for action in parser._actions]
        for group in (*parser._action_groups, *parser._mutually_exclusive_groups):
            group._group_actions[:] = [replacements.get(id(action), action) for action in group._group_actions]
        for name, action in parser._option_string_actions.items():
            parser._option_string_actions[name] = replacements.get(id(action), action)


def _track_actions(parser: argparse.ArgumentParser, explicit: set[str], destinations: set[str]) -> None:
    """Track consumed argument strings without changing plugin-defined Action classes."""
    for action in parser._actions:
        if action.dest != argparse.SUPPRESS:
            destinations.add(action.dest)
        if isinstance(action, argparse._SubParsersAction):
            for subparser in action.choices.values():
                _track_actions(subparser, explicit, destinations)
    get_values = parser._get_values

    def tracked_values(action, arg_strings):
        value = get_values(action, arg_strings)
        if value is not argparse.SUPPRESS and (action.option_strings or arg_strings):
            explicit.add(action.dest)
        return value

    # argparse calls this bound parser hook before invoking any Action.
    parser._get_values = tracked_values  # type: ignore[method-assign]


def parse_arguments(
    args: Sequence[str] = None, namespace: argparse.Namespace | None = None, *, context: RunContext | None = None
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="simpl",
        description="Simple framework for simulation and implementation of HDL designs",
    )
    parser.add_argument("--projectspec", type=Path, help="Project specification file")
    parser.add_argument(
        "--validate-after-each-generator", action="store_true", help="Debug: validate the model after each Generator"
    )
    parser.add_argument(
        "--parallel-generators", action="store_true", help="Run independent Generator peers in parallel"
    )
    parser.add_argument(
        "--generator-workers", type=_positive_workers, default=os.cpu_count() or 1, help="Maximum parallel Generators"
    )
    parser.add_argument(
        "--diagnostic-severity",
        action="append",
        default=[],
        metavar="IDENTIFIER=SEVERITY",
        help="Provisional diagnostic severity override; namespace patterns end in .*",
    )
    parser.add_argument("--version", action="version", version=f"SimplHDL version {__version__}")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="Increase verbosity")
    parser.add_argument(
        "-o",
        "--outputdir",
        default="_build",
        type=Path,
        help="output directory for build files",
    )
    subparsers = parser.add_subparsers(
        title="Flows",
        description="""Different work flows for simulation and implementation
                       of HDL designs""",
        dest="flow",
    )
    for name, flow_class in FlowFactory.get_flows().items():
        if issubclass(flow_class, Flow):
            flow_parser = subparsers.add_parser(name)
            with plugin_errors(context) if context is not None else nullcontext():
                flow_class.add_arguments(flow_parser)
            if context is not None:
                _guard_v1_callbacks(flow_parser, context, set())
        else:
            flow_class.parse_args(subparsers)

    argcomplete.autocomplete(parser)
    explicit: set[str] = set()
    destinations: set[str] = set()
    _track_actions(parser, explicit, destinations)
    parsed = parser.parse_args(args=args, namespace=namespace)
    parsed._simplhdl_explicit = explicit
    parsed._simplhdl_destinations = destinations
    return parsed
