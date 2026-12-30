from __future__ import annotations

import json
from argparse import REMAINDER

from ..api.v1 import Flow, FlowInfo


class Run(Flow):
    @classmethod
    def add_arguments(cls, parser) -> None:
        parser.add_argument(
            "-l", "--list", nargs="?", const="text", choices=["text", "json"], help="List project targets"
        )
        parser.add_argument("-t", "--target", help="Project target to run")
        parser.add_argument("flow_args", nargs=REMAINDER, help="Flow arguments following --")

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"default"}, build_dir=build_dir)

    def run(self, context, config, project, info):
        targets = project.target_names()
        if context.cli.args.list == "json":
            print(json.dumps(targets))
        else:
            print("TARGETS:")
            for name in targets:
                print(f"  - {name}")
