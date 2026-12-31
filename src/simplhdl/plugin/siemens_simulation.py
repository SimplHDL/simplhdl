from __future__ import annotations

from ..utils import same_path
from .flow import FlowError


def preflight_outputs(flow, outputs):
    """Protect declared inputs and reject collisions among planned outputs."""
    flow.check_output_destinations(outputs)
    memory = [flow.builddir / file.path.name for file in flow.files if flow.is_type(file, "memoryfile")]
    for index, output in enumerate(outputs):
        for other in [*outputs[:index], *memory]:
            if same_path(output, other):
                raise FlowError(f"Simulation outputs {output} and {other} conflict")
