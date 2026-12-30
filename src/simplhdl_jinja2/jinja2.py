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
        logger.debug("Running Jinja2 Generator")
        with project.edit():
            for file in files:
                dest_file = generator_dir.joinpath(file.path.name).with_suffix("")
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
