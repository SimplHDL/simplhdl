from __future__ import annotations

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
from ..resources.templates import verible as templates


class VeribleFlow(Flow):
    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument("--fix", action="store_true", help="Fix style formatting (Note: this modifies the source)")
        parser.add_argument("-r", "--rules", action="store", help="Rule configuration file")
        parser.add_argument("-f", "--files", type=lambda p: Path(p).absolute(), nargs="+", default=[])

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"default"}, build_dir=build_dir)

    def run(self, context, config, project, info):
        run_verible(context.cli.args, project, info.build_dir, context.file_types)


def run_verible(args, project, builddir, file_types):
    preflight_auxiliary_outputs(project, args, builddir, {"verible"})
    builddir.mkdir(parents=True, exist_ok=True)
    if args.rules:
        rules = args.rules
    elif os.getenv("SIMPLHDL_VERIBLE_CONFIG"):
        rules = os.environ["SIMPLHDL_VERIBLE_CONFIG"]
        if not Path(rules).exists():
            raise FlowError(f"Rules file {rules} does not exist")
    else:
        environment = Environment(loader=FileSystemLoader(resources_files(templates)), trim_blocks=True)
        generate_from_template(environment.get_template("rules.cfg.j2"), builddir)
        rules = "rules.cfg"
    command = ["verible-verilog-lint", "--check_syntax=false", "--ruleset=none", "--rules_config", rules]
    if args.fix:
        command.append("--autofix=inplace")
    if args.files:
        files = [Path(f) for f in args.files if Path(f).suffix.lower() in (".v", ".sv", ".vh", ".svh")]
    else:
        files = [
            f.path
            for f in project.files()
            if f.file_type is not None
            and any(
                file_types.is_kind_of(f.file_type, kind)
                for kind in ("verilogfile", "systemverilogfile", "verilogincludefile")
            )
        ]
    errors = False
    for file in files:
        try:
            sh([*command, str(file)], cwd=builddir, output=True)
        except CalledShError as exc:
            errors = True
            print(exc)
    if errors:
        raise SystemError
