from __future__ import annotations

import argparse
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path

import argcomplete

from .. import __version__
from ..api.v1 import Flow, RunContext
from ..api.v1._runtime import plugin_errors
from ..plugin.flow import FlowFactory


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
    args: Sequence[str] = None, namespace: None = None, *, context: RunContext | None = None
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="simpl",
        description="Simple framework for simulation and implementation of HDL designs",
    )
    parser.add_argument("--projectspec", type=Path, help="Project specification file")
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
