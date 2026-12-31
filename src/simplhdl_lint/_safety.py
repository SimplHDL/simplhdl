from __future__ import annotations

import os
from pathlib import Path

from simplhdl.plugin import FlowError
from simplhdl.utils import same_path


def preflight_auxiliary_outputs(project, args, builddir, tools):
    """Protect model and explicit inputs before any lint auxiliary output is written."""
    outputs = []
    inputs = [file.path for view in ("source", "active") for file in project.files(view=view)]
    inputs.extend(Path(path) for path in args.files)
    inputs.append(builddir / "simplhdl.log")
    rules = getattr(args, "rules", None)

    for tool, env_name, output_name in (
        ("verible", "SIMPLHDL_VERIBLE_CONFIG", "rules.cfg"),
        ("vsg", "SIMPLHDL_VSG_CONFIG", "rules.yml"),
    ):
        if tool not in tools:
            continue
        config = rules or os.getenv(env_name)
        if config:
            path = Path(config)
            inputs.append(path)
            if not path.is_absolute():
                inputs.append(builddir / path)
        else:
            outputs.append(builddir / output_name)
    if "vsg" in tools:
        outputs.append(builddir / "files.json")
    if "flake8" in tools:
        config = os.getenv("SIMPLHDL_FLAKE8_CONFIG")
        if config:
            inputs.append(Path(config))
        outputs.append(builddir / "setup.cfg")

    for index, output in enumerate(outputs):
        if any(same_path(output, source) for source in inputs):
            raise FlowError(f"Lint auxiliary output '{output}' would overwrite an input")
        if any(same_path(output, other) for other in outputs[:index]):
            raise FlowError(f"Lint auxiliary outputs collide at '{output}'")
