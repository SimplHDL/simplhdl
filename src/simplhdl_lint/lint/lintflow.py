from __future__ import annotations

from argparse import Namespace
from pathlib import Path

from simplhdl.api.v1 import Flow, FlowInfo

from .._safety import preflight_auxiliary_outputs
from ..flake8.flake8flow import run_flake8
from ..verible.veribleflow import run_verible
from ..vsg.vsgflow import run_vsg


class LintFlow(Flow):
    @classmethod
    def parse_args(cls, subparsers):
        # Temporary bridge for the legacy MCP argument introspector (ticket 27).
        cls.add_arguments(subparsers.add_parser("lint", help="Lint Flow for Design and Verification code"))

    @classmethod
    def add_arguments(cls, parser) -> None:
        parser.add_argument("--fix", action="store_true", help="Fix style formatting (Note: this modifies the source)")
        parser.add_argument(
            "-f", "--files", type=lambda p: Path(p).absolute(), nargs="+", default=[], help="Manually specify file list"
        )

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"default"}, build_dir=build_dir)

    def run(self, context, config, project, info):
        args = context.cli.args
        preflight_auxiliary_outputs(project, args, info.build_dir, {"verible", "vsg", "flake8"})
        verible_args = Namespace(rules=None, files=args.files, fix=args.fix)
        vsg_args = Namespace(rules=None, files=args.files, fix=args.fix, output_format="syntastic")
        failures = False
        actions = (
            lambda: run_verible(verible_args, project, info.build_dir, context.file_types),
            lambda: run_vsg(vsg_args, project, info.build_dir),
            lambda: run_flake8(args, project, info.build_dir),
        )
        for action in actions:
            try:
                action()
            except SystemError:
                failures = True
        if failures:
            raise SystemError
