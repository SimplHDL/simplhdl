from __future__ import annotations

import logging
import os

from simplhdl.api.v1 import Generator
from simplhdl.plugin.flow import FlowCategory
from simplhdl.project.files import UsedIn
from simplhdl.utils import jinja2_copy

logger = logging.getLogger(__name__)


def _file_identity(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino


class Jinja2Generator(Generator):
    priority = 100
    # Temporary inspection bridge; the core checks specializations in its registry.
    inspection_input_type = "jinja2file"

    @staticmethod
    def inspection_applies(flow):
        """The registered template type and Flow usage cover all possible inputs."""
        return True

    def accepts_inspection_input(self, file, flow):
        """Provide a legacy inspection hint; execution uses the v1 model query."""
        category = getattr(flow, "category", FlowCategory.DEFAULT)
        if category == FlowCategory.SIMULATION:
            return UsedIn.SIMULATION in file.usedin
        if category == FlowCategory.IMPLEMENTATION:
            return UsedIn.IMPLEMENTATION in file.usedin
        return True

    def run(self, context, config, project, flow, generator_dir):
        purposes = flow.categories & {"simulation", "implementation"}
        files = project.files(file_type="jinja2file", usage=purposes or None)
        if not files:
            return
        destinations = [generator_dir.joinpath(file.path.name).with_suffix("") for file in files]
        if len({path.resolve() for path in destinations}) != len(destinations):
            raise ValueError("Jinja2 templates would generate the same output path")
        destination_identities = [_file_identity(path) for path in destinations]
        existing_identities = [identity for identity in destination_identities if identity is not None]
        if len(set(existing_identities)) != len(existing_identities):
            raise ValueError("Jinja2 output paths refer to the same existing file")
        protected = {file.path.resolve() for view in ("source", "active") for file in project.files(view=view)}
        identities = {identity for path in protected if (identity := _file_identity(path)) is not None}
        if any(
            path.resolve() in protected or identity in identities
            for path, identity in zip(destinations, destination_identities)
        ):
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
                    insert_after=file,
                    library=file.library,
                    usage=file.usage,
                )
