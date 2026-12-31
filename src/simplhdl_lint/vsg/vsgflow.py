from __future__ import annotations

import json
import os
from pathlib import Path

try:
    from importlib.resources import files as resources_files
except ImportError:
    from importlib_resources import files as resources_files

from jinja2 import Environment, FileSystemLoader

from simplhdl.api.v1 import Flow, FlowInfo
from simplhdl.plugin import FlowError
from simplhdl.utils import CalledShError, generate_from_template, sh

from .._safety import preflight_auxiliary_outputs
from ..resources.templates import vsg as templates


class VsgFlow(Flow):
    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument("--output-format", choices=["vsg", "syntastic", "summary"], default=None)
        parser.add_argument("--fix", action="store_true", help="Fix style formatting (Note: this modifies the source)")
        parser.add_argument("-r", "--rules", action="store", help="Rule configuration file")
        parser.add_argument("-f", "--files", type=lambda p: Path(p).absolute(), nargs="+", default=[])

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"default"}, build_dir=build_dir)

    def run(self, context, config, project, info):
        run_vsg(context.cli.args, project, info.build_dir)


def run_vsg(args, project, builddir):
    preflight_auxiliary_outputs(project, args, builddir, {"vsg"})
    builddir.mkdir(parents=True, exist_ok=True)
    files = [f.path for f in project.files(file_type="vhdlfile")]
    (builddir / "files.json").write_text(json.dumps({"file_list": [str(f) for f in files]}))
    if args.rules:
        rules = args.rules
    elif os.getenv("SIMPLHDL_VSG_CONFIG"):
        rules = os.environ["SIMPLHDL_VSG_CONFIG"]
        if not Path(rules).exists():
            raise FlowError(f"Rules file {rules} does not exist")
    else:
        environment = Environment(loader=FileSystemLoader(resources_files(templates)), trim_blocks=True)
        generate_from_template(environment.get_template("rules.yml.j2"), builddir)
        rules = "rules.yml"
    command = ["vsg"]
    if args.fix:
        command.append("--fix")
    else:
        output_format = args.output_format or ("summary" if len(args.files or files) > 5 else "vsg")
        command += ["-ap", "-of", output_format]
    if args.files:
        command += ["-c", rules, "-f", *[str(f.absolute()) for f in args.files]]
    elif files:
        command += ["-c", rules, "files.json"]
    else:
        raise FlowError("No VHDL files")
    try:
        sh(command, cwd=builddir, output=True)
    except CalledShError as exc:
        print(exc)
        raise SystemError from exc
