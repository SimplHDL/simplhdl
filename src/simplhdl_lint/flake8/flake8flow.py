from __future__ import annotations

import os
import shutil
from pathlib import Path

try:
    from importlib.resources import files as resources_files
except ImportError:
    from importlib_resources import files as resources_files

from jinja2 import Environment, FileSystemLoader

from simplhdl.api.v1 import Flow, FlowInfo
from simplhdl.utils import CalledShError, generate_from_template, sh

from .._safety import preflight_auxiliary_outputs
from ..resources.templates import flake8 as templates


class Flake8Flow(Flow):
    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument("--fix", action="store_true", help="Fix style formatting (Note: this modifies the source)")
        parser.add_argument("-f", "--files", type=lambda p: Path(p).absolute(), nargs="+", default=[])

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"default"}, build_dir=build_dir)

    def run(self, context, config, project, info):
        run_flake8(context.cli.args, project, info.build_dir)


def run_flake8(args, project, builddir):
    preflight_auxiliary_outputs(project, args, builddir, {"flake8"})
    builddir.mkdir(parents=True, exist_ok=True)
    files = (
        [Path(f) for f in args.files if Path(f).suffix == ".py"]
        if args.files
        else [f.path for f in project.files(file_type="cocotbpythonfile")]
    )
    config = os.getenv("SIMPLHDL_FLAKE8_CONFIG")
    if config:
        shutil.copy(config, builddir / "setup.cfg")
    else:
        environment = Environment(loader=FileSystemLoader(resources_files(templates)), trim_blocks=True)
        generate_from_template(environment.get_template("setup.cfg.j2"), builddir)
    if args.fix:
        for file in files:
            sh(["black", str(file.absolute())])
    else:
        try:
            sh(["flake8", *[str(f.absolute()) for f in files]], cwd=builddir, output=True)
        except CalledShError as exc:
            print(exc)
            raise SystemError from exc
