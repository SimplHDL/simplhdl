from __future__ import annotations

import logging
import os

from simplhdl.api.v1 import Generator
from simplhdl.utils import jinja2_copy

logger = logging.getLogger(__name__)


class Jinja2Generator(Generator):
    priority = 100

    def run(self, context, config, project, flow, generator_dir):
        purposes = flow.categories & {"simulation", "implementation"}
        files = project.files(file_type="jinja2file", usage=purposes or None)
        if not files:
            return
        destinations = [generator_dir.joinpath(file.path.name).with_suffix("") for file in files]
        if len({path.resolve() for path in destinations}) != len(destinations):
            raise ValueError("Jinja2 templates would generate the same output path")
        protected = {file.path.resolve() for view in ("source", "active") for file in project.files(view=view)}
        if any(path.resolve() in protected for path in destinations):
            raise ValueError("Jinja2 output would overwrite a project input")
        logger.debug("Running Jinja2 Generator")
        with project.edit():
            for file, dest_file in zip(files, destinations):
                jinja2_copy(file.path, dest_file, os=os)
                project.add_generated_file(
                    dest_file,
                    fileset=file.fileset,
                    file_type=context.file_types.detect(dest_file),
                    inputs=[file],
                    replaces=file,
                    library=file.library,
                    usage=file.usage,
                )
