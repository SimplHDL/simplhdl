from __future__ import annotations

import json
import os
import sys

from .context import load_project, serialize_model_files, serialize_model_fileset_tree


def main() -> None:
    # Generators and EDA tools may write directly to stdout, including via its
    # file descriptor. Keep the JSON result on a separate, original descriptor.
    result_fd = os.dup(sys.stdout.fileno())
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    request = json.loads(sys.argv[1])
    project, inspector, declared = load_project(**request["project"], return_inspection=True)
    if request["operation"] == "files":
        result = {
            "result": serialize_model_files(
                project, inspector.project, **request["options"], selected=inspector.files, selection_declared=declared
            ),
            "selection_declared": declared,
        }
    elif request["operation"] == "filesets":
        result = serialize_model_fileset_tree(inspector, **request["options"], selection_declared=declared)
    else:
        raise ValueError(f"Unknown inspection operation: {request['operation']}")
    with os.fdopen(result_fd, "w", encoding="utf-8") as output:
        json.dump(result, output)


if __name__ == "__main__":
    main()
