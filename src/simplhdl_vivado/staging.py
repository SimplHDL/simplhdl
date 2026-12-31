"""Vivado-owned staging; no core artifact registry is involved."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import stat
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile


class UnverifiedObsoleteInput(ValueError):
    """An older staging record cannot prove an obsolete copy's current contents."""


def _local_name(value: str) -> str:
    return value.rsplit("}", 1)[-1]


def _field_kind(name: str) -> str | None:
    """Recognize IP-XACT/Vivado file parameters and generation directories."""
    name = name.rsplit(".", 1)[-1].lower().replace("-", "_")
    compact = name.replace("_", "")
    if compact in {"outputdir", "outputdirectory", "gendirectory", "elaborationdir", "celaborationdir", "shareddir"}:
        return "output"
    # A FILE token alone does not imply a path: FILE_FORMAT and FILE_TYPE are metadata.
    if re.search(r"(?:^|_)file(?:_(?:name|path))?(?:_(?:\d+|a|b))?$", name) or re.search(
        r"(?:filename|filepath)\d*$", compact
    ):
        return "input"
    return None


def _looks_like_path(value: str) -> bool:
    value = value.strip()
    return bool(
        value.startswith(("/", "\\", "../", "..\\", "./", ".\\", "$", "~"))
        or value.lower().startswith("file:")
        or re.match(r"^[A-Za-z]:[/\\]", value)
        or Path(value.replace("\\", "/")).suffix.lower()
        in {
            ".bin",
            ".coe",
            ".csv",
            ".dat",
            ".hex",
            ".mem",
            ".mif",
            ".txt",
            ".xci",
            ".xcix",
            ".bd",
            ".xml",
            ".json",
            ".sv",
            ".svh",
            ".v",
            ".vh",
            ".vhd",
            ".vhdl",
            ".tcl",
        }
    )


def _json_paths(value, inherited=None, *, file_map=False, parameter_map=False):
    if isinstance(value, str):
        if inherited or file_map:
            yield value, inherited or "input"
    elif isinstance(value, list):
        for item in value:
            if file_map and not isinstance(item, (str, dict)):
                raise ValueError(f"Invalid explicit file entry: {item!r}")
            entries = tuple(_json_paths(item, inherited, file_map=file_map, parameter_map=parameter_map))
            if file_map and not entries:
                raise ValueError(f"Explicit file entry has no path: {item!r}")
            yield from entries
    elif isinstance(value, dict):
        entry_fields = {"name", "path", "file", "filename", "file_name", "filepath", "file_path"}
        metadata_fields = entry_fields | {"description", "type", "file_type", "filetype", "format", "usage"}
        is_descriptor = file_map and any(
            key.lower() in entry_fields and isinstance(item, str) for key, item in value.items()
        )
        for key, item in value.items():
            key_name = key.lower()
            is_metadata = key_name in metadata_fields or bool(
                re.search(r"(?:^|_)file_(?:format|type|mode|width|depth|count|exists|enabled)$", key_name)
            )
            descriptor = (
                file_map
                and isinstance(item, dict)
                and any(isinstance(field, str) and field.lower() in entry_fields for field in item)
            )
            if (
                file_map
                and not is_descriptor
                and isinstance(item, (str, dict))
                and not descriptor
                and (not is_metadata or item == {})
            ):
                yield key, "input"
            kind = _field_kind(key)
            role = "parameter" if kind == "input" and parameter_map and not file_map else kind
            if isinstance(item, str):
                if file_map and key_name in entry_fields:
                    yield item, "input"
                elif key.lower() == "value" and inherited:
                    yield item, inherited
                elif role:
                    yield item, role
            else:
                yield from _json_paths(
                    item,
                    role,
                    file_map=descriptor or key_name in {"files", "file_set", "fileset"},
                    parameter_map=parameter_map
                    or key_name in {"parameters", "component_parameters", "model_parameters"},
                )


def _xml_paths(root):
    def visit(element, parent=None):
        name = _local_name(element.tag).lower()
        parent_name = _local_name(parent.tag).lower() if parent is not None else ""
        attributes = {_local_name(key).lower(): value for key, value in element.attrib.items()}
        text = element.text or ""
        if name == "configurableelementvalue":
            reference = attributes.get("referenceid", "")
            kind = _field_kind(reference)
            if kind:
                yield (
                    text,
                    "optional"
                    if kind == "input" and reference.upper().startswith("MODELPARAM_VALUE.")
                    else "parameter"
                    if kind == "input"
                    else kind,
                )
        elif name == "name" and parent_name == "file":
            yield text, "input"
        elif name == "value" and parent_name == "parameter":
            reference = attributes.get("id", "")
            if not reference:
                reference = next((child.text or "" for child in parent if _local_name(child.tag).lower() == "name"), "")
            kind = _field_kind(reference)
            if kind:
                yield (
                    text,
                    "optional"
                    if kind == "input" and reference.upper().startswith("MODELPARAM_VALUE.")
                    else "parameter"
                    if kind == "input"
                    else kind,
                )
        elif name == "value" and parent_name in {"component", "design"} and _looks_like_path(text):
            # Minimal unqualified component descriptions also occur in existing projects.
            yield text, "heuristic"
        elif name not in {"name", "description", "value"}:
            kind = _field_kind(name)
            if kind and text.strip():
                yield text, kind
        for key, value in attributes.items():
            kind = _field_kind(key)
            if kind:
                yield value, kind
        for child in element:
            yield from visit(child, element)

    yield from visit(root)


def _document_values(text: str, description: str):
    try:
        if text.lstrip().startswith(("{", "[")):
            return list(_json_paths(json.loads(text)))
        root = ElementTree.fromstring(text)
        return list(_xml_paths(root))
    except (ValueError, ElementTree.ParseError) as exc:
        raise ValueError(f"Unsupported Vivado IP description {description}: {exc}") from exc


def _safe_value(value: str, description: str, *, allow_parent: bool = False) -> Path | None:
    value = value.strip()
    if not value:
        return None
    if "\n" in value or "\r" in value:
        if any(character in value for character in ("/", "\\", "$")):
            raise ValueError(f"Unsafe multiline path in Vivado IP {description}: {value!r}")
        return None
    if re.search(r"(?:^|\s)(?:/|[A-Za-z]:[/\\]|file:|~[^/\\\s]*(?:[/\\]|$))", value, re.IGNORECASE):
        raise ValueError(f"Unsafe external path in Vivado IP {description}: {value}")
    if "$" in value:
        raise ValueError(f"Unsafe unresolved path in Vivado IP {description}: {value}")
    path = Path(value.replace("\\", "/"))
    if path.is_absolute() or re.match(r"^[A-Za-z]:/", str(path)):
        raise ValueError(f"Unsafe absolute path in Vivado IP {description}: {value}")
    if not allow_parent:
        depth = 0
        for part in path.parts:
            depth += -1 if part == ".." else 1
            if depth < 0:
                raise ValueError(f"Unsafe relative path in Vivado IP {description}: {value}")
    return path


def validate_archive(source: Path) -> None:
    """Reject archive members or embedded references that may escape staging."""
    with ZipFile(source) as archive:
        seen = set()
        for member in archive.infolist():
            name = member.filename.replace("\\", "/")
            path = Path(name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or re.match(r"^[A-Za-z]:/", name)
                or stat.S_ISLNK(member.external_attr >> 16)
            ):
                raise ValueError(f"Unsafe Vivado archive member: {name}")
            normalized = str(path)
            if normalized in seen:
                raise ValueError(f"Vivado archive member collision: {name}")
            seen.add(normalized)
            if not member.is_dir() and path.suffix.lower() in (".xml", ".xci", ".json"):
                text = archive.read(member).decode("utf-8-sig")
                for value, _ in _document_values(text, name):
                    _safe_value(value, name)


def _dependencies(
    source: Path, *, selected_root: Path | None, generator_root: Path
) -> tuple[dict[Path, Path], Path, set[Path]]:
    """Find local file references in supported XML/JSON IP descriptions.

    Parent-relative references are preserved by reproducing the necessary
    common source hierarchy beneath the private staging directory.
    """
    files = {source: source}
    directories = set()
    parents = {source.parent}
    pending = [source]
    sidecar = source.with_suffix(".xml")
    if source.suffix.lower() == ".xci" and sidecar.is_file():
        files[sidecar] = sidecar
        pending.append(sidecar)
    seen = set()
    while pending:
        document = pending.pop()
        if document in seen:
            continue
        seen.add(document)
        if len(seen) > 1024:
            raise ValueError(f"Vivado IP dependency traversal is too deep: {document}")
        text = document.read_text(encoding="utf-8-sig")
        for value, kind in _document_values(text, str(document)):
            if kind in {"parameter", "optional", "heuristic"} and value.strip().lower() in {
                "",
                "true",
                "false",
                "none",
                "null",
                "no_coe_file_loaded",
                "no_mem_loaded",
            }:
                continue
            path = _safe_value(value, str(document), allow_parent=True)
            if path is None:
                if kind in {"input", "parameter"}:
                    raise ValueError(f"Invalid Vivado IP file reference in {document}: {value!r}")
                continue
            depth = len(Path(os.path.abspath(document.parent)).parts) - 1
            for part in path.parts:
                depth += -1 if part == ".." else 1
                if depth < 0:
                    raise ValueError(f"Unsafe relative path in Vivado IP {document}: {value}")
            candidate = document.parent / path
            logical = Path(os.path.abspath(candidate))
            if kind == "output":
                current = document.parent
                for part in path.parts[:-1]:
                    current = current / part
                    logical_directory = Path(os.path.abspath(current))
                    directories.add(logical_directory)
                    parents.add(logical_directory)
                parents.add(logical)
                directories.add(logical)
                continue
            if ".." in path.parts:
                parents.add(logical.parent)
            if candidate.exists() or ".." in path.parts:
                current = document.parent
                for part in path.parts[:-1]:
                    current = current / part
                    logical_directory = Path(os.path.abspath(current))
                    directories.add(logical_directory)
                    parents.add(logical_directory)
            if candidate.is_symlink() and not candidate.exists():
                raise ValueError(f"Unsafe Vivado IP dependency link: {candidate}")
            if not candidate.exists():
                if kind in {"input", "parameter"}:
                    raise FileNotFoundError(f"Vivado IP dependency not found: {candidate}")
                continue
            if not candidate.is_file():
                raise ValueError(f"Unsupported Vivado IP dependency: {candidate}")
            if logical in files and files[logical].resolve() != candidate.resolve():
                raise ValueError(f"Vivado IP dependency destination collision: {logical}")
            files[logical] = candidate
            parents.add(logical.parent)
            if candidate.suffix.lower() in (".xml", ".xci", ".json", ".bd"):
                pending.append(candidate)
    base = Path(os.path.commonpath(parents))
    base_identity = base.resolve(strict=True)
    output_identity = selected_root.resolve() if selected_root is not None else None
    generator_identity = generator_root.resolve()
    for path in files.values():
        identity = path.resolve(strict=True)
        if identity.is_relative_to(generator_identity):
            raise ValueError(f"Vivado IP input is inside its Generator workspace: {path}")
        if not identity.is_relative_to(base_identity) and (
            output_identity is None or not identity.is_relative_to(output_identity)
        ):
            raise ValueError(f"Unsafe Vivado IP dependency link: {path}")
    return (
        {logical.relative_to(base): path for logical, path in files.items()},
        source.relative_to(base),
        {path.relative_to(base) for path in directories},
    )


def _atomic_copy(source: Path, destination: Path) -> None:
    with tempfile.NamedTemporaryFile(dir=destination.parent.resolve(), delete=False) as stream:
        temporary = Path(stream.name)
    try:
        shutil.copyfile(source, temporary)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _identity(path: Path) -> list[int]:
    info = path.stat()
    return [info.st_dev, info.st_ino]


def _write_owner_marker(marker: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=marker.parent.resolve(), delete=False) as stream:
        temporary = Path(stream.name)
        info = os.fstat(stream.fileno())
        json.dump({**value, "marker_identity": [info.st_dev, info.st_ino]}, stream)
    try:
        os.replace(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)


def _file_state(path: Path, root: Path) -> dict:
    info = path.stat()
    parents = {}
    parent = path.parent
    while True:
        parents[str(parent.relative_to(root))] = _identity(parent)
        if parent == root:
            break
        parent = parent.parent
    return {
        "identity": [info.st_dev, info.st_ino],
        "size": info.st_size,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
        "digest": _digest(path),
        "parents": parents,
    }


def recorded_file_matches(root: Path, name: str, state: object) -> bool:
    """Check a recorded file's identity and its recorded, non-symlink parents."""
    if not isinstance(name, str) or not isinstance(state, dict):
        return False
    relative = Path(name)
    parents = state.get("parents")
    if relative.is_absolute() or ".." in relative.parts or relative == Path(".") or not isinstance(parents, dict):
        return False
    path = root / relative
    try:
        if path.is_symlink() or not path.is_file() or state.get("identity") != _identity(path):
            return False
        parent = path.parent
        while True:
            if parent.is_symlink() or parents.get(str(parent.relative_to(root))) != _identity(parent):
                return False
            if parent == root:
                return True
            parent = parent.parent
    except (OSError, ValueError, TypeError):
        return False


def known_staged_outputs(build_dir: Path) -> set[Path]:
    """Read verified outputs from Vivado-owned IP staging records only."""
    outputs = set()
    if not build_dir.is_dir():
        return outputs
    try:
        generators = tuple(build_dir.iterdir())
    except OSError:
        return outputs
    for generator in generators:
        if not generator.is_dir():
            continue
        try:
            roots = tuple(generator.iterdir())
        except OSError:
            continue
        for root in roots:
            if root.name != "ips" and not root.name.startswith("ips-preserved-"):
                continue
            if root.is_symlink() or not root.is_dir():
                continue
            try:
                directories = tuple(root.iterdir())
            except OSError:
                continue
            for directory in directories:
                if directory.is_symlink() or not directory.is_dir():
                    continue
                marker = directory / ".simplhdl-owner.json"
                try:
                    if marker.is_symlink() or not marker.is_file():
                        continue
                    manifest = json.loads(marker.read_text())
                    copied = manifest["files"]
                    copy_states = manifest["copy_states"]
                    tool_states = manifest["tool_states"]
                    tool_outputs = manifest["tool_outputs"]
                    if (
                        manifest.get("marker_identity") != _identity(marker)
                        or not isinstance(copied, dict)
                        or not isinstance(copy_states, dict)
                        or not isinstance(tool_states, dict)
                        or not isinstance(tool_outputs, dict)
                    ):
                        continue
                    found = {
                        directory / name
                        for states, names in ((copy_states, copied), (tool_states, tool_outputs))
                        for name, state in states.items()
                        if name in names and recorded_file_matches(directory, name, state)
                    }
                    if found:
                        outputs.add(marker)
                        outputs.update(found)
                except (OSError, ValueError, KeyError, TypeError):
                    continue
    return outputs


def _same_contents(first: Path, second: Path) -> bool:
    with first.open("rb") as left, second.open("rb") as right:
        while True:
            chunk = left.read(1024 * 1024)
            if chunk != right.read(1024 * 1024):
                return False
            if not chunk:
                return True


def check_staging_root(root: Path, protected: set[Path], *, repair_names=()) -> list[Path]:
    """Reject unowned data throughout the IP staging workspace."""
    if root.is_symlink():
        raise ValueError(f"Unsafe Vivado staging directory: {root}")
    if root.resolve() in protected:
        raise ValueError(f"Vivado staging workspace is a project input: {root}")
    if not root.exists():
        return []
    workspaces = []
    for directory in root.iterdir():
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"Unknown Vivado staging ownership: {directory}")
        if any(path.is_relative_to(directory.resolve()) for path in protected):
            raise ValueError(f"Vivado staging workspace contains a project input: {directory}")
        marker = directory / ".simplhdl-owner.json"
        extracted = directory / ".simplhdl-extracted.json"
        if marker.is_symlink() or extracted.is_symlink():
            raise ValueError(f"Unsafe Vivado staging ownership: {directory}")
        if marker.is_file() and not extracted.exists():
            is_extracted = False
        elif extracted.is_file() and not marker.exists():
            marker = extracted
            is_extracted = True
        else:
            raise ValueError(f"Unknown Vivado staging ownership: {directory}")
        try:
            manifest = json.loads(marker.read_text())
            owned = manifest["files"]
            outputs = {} if is_extracted else manifest.get("tool_outputs", {})
            output_states = {} if is_extracted else manifest.get("tool_states", {})
            copy_states = {} if is_extracted else manifest.get("copy_states", {})
            if (
                not isinstance(owned, dict)
                or not isinstance(outputs, dict)
                or not isinstance(output_states, dict)
                or not isinstance(copy_states, dict)
            ):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Unknown Vivado staging ownership: {marker}") from exc
        if "marker_identity" not in manifest:
            raise UnverifiedObsoleteInput(f"Cannot verify prior Vivado ownership marker: {marker}")
        if manifest["marker_identity"] != _identity(marker):
            raise ValueError(f"Unknown Vivado staging ownership: {marker}")
        for path in directory.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"Unsafe Vivado staging destination: {path}")
            if path.is_dir() or path == marker:
                continue
            relative = str(path.relative_to(directory))
            if not path.is_file():
                raise ValueError(f"Unknown Vivado staging ownership: {path}")
            if relative in owned:
                if path.stat().st_nlink > 1 and (is_extracted or directory.name not in repair_names):
                    raise ValueError(f"Unsafe Vivado staging destination: {path}")
                if not is_extracted and directory.name not in repair_names:
                    if relative not in copy_states:
                        raise UnverifiedObsoleteInput(f"Cannot verify prior Vivado staged copy: {path}")
                    if copy_states[relative] != _file_state(path, directory):
                        raise ValueError(f"Unknown Vivado staging ownership: {path}")
            else:
                if relative in outputs and relative not in output_states:
                    raise UnverifiedObsoleteInput(f"Cannot verify prior Vivado tool output: {path}")
                if (
                    relative not in outputs
                    or path.stat().st_nlink > 1
                    or output_states.get(relative) != _file_state(path, directory)
                ):
                    raise ValueError(f"Unknown Vivado staging ownership: {path}")
        if not is_extracted:
            workspaces.append(directory)
    return workspaces


def require_staged(path: Path, build_dir: Path, source_paths: set[Path]) -> Path:
    """Refuse vendor execution when an IP reference has no safe staging owner."""
    path = path.absolute()
    build_dir = build_dir.absolute()
    if path.resolve() in source_paths or path.is_symlink() or not path.is_file() or path.stat().st_nlink > 1:
        raise ValueError(f"Vivado IP is not safely staged: {path}")
    for directory in path.parents:
        if not directory.is_relative_to(build_dir) or directory == build_dir:
            break
        marker = directory / ".simplhdl-owner.json"
        if marker.is_symlink():
            break
        if not marker.is_file():
            continue
        try:
            manifest = json.loads(marker.read_text())
            if manifest.get("marker_identity") != _identity(marker):
                raise ValueError(f"Unknown Vivado staging ownership: {marker}")
            source = manifest["source"]
            files = manifest["files"]
            if (
                isinstance(source, str)
                and isinstance(files, dict)
                and files.get(str(path.relative_to(directory))) == source
            ):
                if any(item.is_relative_to(directory.resolve()) for item in source_paths):
                    raise ValueError(f"Vivado staging workspace contains a project input: {directory}")
                outputs = manifest.get("tool_outputs", {})
                copy_states = manifest.get("copy_states", {})
                output_states = manifest.get("tool_states", {})
                if (
                    not isinstance(outputs, dict)
                    or not isinstance(copy_states, dict)
                    or not isinstance(output_states, dict)
                ):
                    raise ValueError(f"Unknown Vivado staging ownership: {marker}")
                for item in directory.rglob("*"):
                    if item.is_symlink():
                        raise ValueError(f"Unsafe Vivado staging destination: {item}")
                    if item.is_dir() or item == marker:
                        continue
                    relative = str(item.relative_to(directory))
                    if relative in files:
                        original = Path(files[relative])
                        if (
                            not original.is_file()
                            or original.resolve().is_relative_to(directory.resolve())
                            or item.stat().st_nlink > 1
                            or copy_states.get(relative) != _file_state(item, directory)
                            or not _same_contents(original, item)
                        ):
                            raise ValueError(f"Unsafe Vivado staged copy: {item}")
                    elif (
                        relative not in outputs
                        or not item.is_file()
                        or item.stat().st_nlink > 1
                        or output_states.get(relative) != _file_state(item, directory)
                    ):
                        raise ValueError(f"Unknown Vivado staging ownership: {item}")
                return directory
        except json.JSONDecodeError as exc:
            raise ValueError(f"Unknown Vivado staging ownership: {marker}") from exc
        except (OSError, KeyError, TypeError):
            break
    raise ValueError(f"Vivado IP has unknown staging ownership: {path}")


def staged_input_paths(directory: Path) -> set[Path]:
    """Return the sources recorded by a checked plugin-owned IP workspace."""
    marker = directory / ".simplhdl-owner.json"
    try:
        files = json.loads(marker.read_text())["files"]
        if not isinstance(files, dict) or any(not isinstance(path, str) for path in files.values()):
            raise ValueError
        return {Path(path).resolve() for path in files.values()}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"Unknown Vivado staging ownership: {marker}") from exc


def record_vendor_outputs(directory: Path, source_paths: set[Path]) -> None:
    """Record files created by a successful Vivado invocation in a checked workspace."""
    marker = directory / ".simplhdl-owner.json"
    if marker.is_symlink() or marker.resolve() in source_paths:
        raise ValueError(f"Unsafe Vivado staging marker: {marker}")
    manifest = json.loads(marker.read_text())
    if manifest.get("marker_identity") != _identity(marker):
        raise ValueError(f"Unknown Vivado staging ownership: {marker}")
    copied = manifest["files"]
    outputs = {}
    copy_digests = {}
    copy_states = {}
    output_states = {}
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unsafe Vivado staging destination: {path}")
        if path.is_dir() or path == marker:
            continue
        if path.resolve() in source_paths:
            raise ValueError(f"Vivado staging workspace contains a project input: {path}")
        relative = str(path.relative_to(directory))
        if relative in copied:
            if not path.is_file() or path.stat().st_nlink > 1:
                raise ValueError(f"Unsafe Vivado staged copy: {path}")
            copy_digests[relative] = _digest(path)
            copy_states[relative] = _file_state(path, directory)
        else:
            if not path.is_file() or path.stat().st_nlink > 1:
                raise ValueError(f"Unsafe Vivado tool output: {path}")
            outputs[relative] = _digest(path)
            output_states[relative] = _file_state(path, directory)
    manifest["tool_outputs"] = outputs
    manifest["copy_digests"] = copy_digests
    manifest["copy_states"] = copy_states
    manifest["tool_states"] = output_states
    _write_owner_marker(marker, manifest)


def check_project_ownership(
    projectfile: Path, source_paths: set[Path], *, required: bool = False, identity=None
) -> None:
    marker = projectfile.parent / ".simplhdl-vivado-project.json"
    if projectfile.resolve() in source_paths or marker.resolve() in source_paths:
        raise ValueError(f"Vivado project workspace contains a declared source: {projectfile}")
    if projectfile.is_symlink() or marker.is_symlink():
        raise ValueError(f"Unsafe Vivado project path: {projectfile}")
    if not projectfile.exists():
        if required:
            raise FileNotFoundError(f"Vivado project not found: {projectfile}")
        if marker.exists():
            raise ValueError(f"Unknown Vivado project ownership: {marker}")
        return
    if not projectfile.is_file() or projectfile.stat().st_nlink > 1:
        raise ValueError(f"Unsafe Vivado project path: {projectfile}")
    try:
        owner = json.loads(marker.read_text())
        if (
            not isinstance(owner, dict)
            or owner.get("project") != str(projectfile.absolute())
            or owner.get("digest") != _digest(projectfile)
            or ((required or identity is not None) and owner.get("complete", True) is not True)
            or (identity is not None and owner.get("inputs") != identity)
        ):
            raise ValueError
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"Unknown Vivado project ownership: {projectfile}") from exc


def record_project_ownership(projectfile: Path, identity, *, complete: bool = True) -> None:
    if not projectfile.exists():
        return
    if projectfile.is_symlink() or not projectfile.is_file() or projectfile.stat().st_nlink > 1:
        raise ValueError(f"Unsafe Vivado project path: {projectfile}")
    marker = projectfile.parent / ".simplhdl-vivado-project.json"
    with tempfile.NamedTemporaryFile(mode="w", dir=marker.parent.resolve(), delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(
            {
                "project": str(projectfile.absolute()),
                "digest": _digest(projectfile),
                "inputs": identity,
                "complete": complete,
            },
            stream,
        )
    try:
        os.replace(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)


def check_flow_scripts(build_dir: Path, protected: set[Path], *, required: bool = False) -> None:
    marker = build_dir / ".simplhdl-vivado-scripts.json"
    if marker.is_symlink() or marker.resolve() in protected:
        raise ValueError(f"Unsafe Vivado script ownership path: {marker}")
    try:
        manifest = json.loads(marker.read_text()) if marker.exists() else None
    except (OSError, ValueError) as exc:
        raise ValueError(f"Unknown Vivado script ownership: {marker}") from exc
    if manifest is None:
        owned = {}
    elif (
        not isinstance(manifest, dict)
        or manifest.get("marker_identity") != _identity(marker)
        or not isinstance(manifest.get("files"), dict)
    ):
        raise ValueError(f"Unknown Vivado script ownership: {marker}")
    else:
        owned = manifest["files"]
    for name in ("project.tcl", "run.tcl"):
        path = build_dir / name
        if path.resolve() in protected or path.is_symlink():
            raise ValueError(f"Unsafe Vivado flow script path: {path}")
        if path.exists():
            if not path.is_file() or path.stat().st_nlink > 1 or owned.get(name) != _digest(path):
                raise ValueError(f"Unknown Vivado flow script ownership: {path}")
        elif required:
            raise FileNotFoundError(f"Vivado flow script not found: {path}")


def record_flow_scripts(build_dir: Path) -> None:
    marker = build_dir / ".simplhdl-vivado-scripts.json"
    scripts = {name: _digest(build_dir / name) for name in ("project.tcl", "run.tcl")}
    _write_owner_marker(marker, {"files": scripts})


def known_flow_scripts(build_dir: Path) -> set[Path]:
    """Return existing scripts verified by Vivado's own script record."""
    marker = build_dir / ".simplhdl-vivado-scripts.json"
    try:
        if marker.is_symlink() or not marker.is_file():
            return set()
        manifest = json.loads(marker.read_text())
        if (
            not isinstance(manifest, dict)
            or manifest.get("marker_identity") != _identity(marker)
            or not isinstance(manifest.get("files"), dict)
        ):
            return set()
        outputs = {marker}
        for name in ("project.tcl", "run.tcl"):
            path = build_dir / name
            if not path.is_symlink() and path.is_file() and manifest["files"].get(name) == _digest(path):
                outputs.add(path)
        return outputs
    except (OSError, ValueError, TypeError):
        return set()


def unpack_sim_archive(source: Path, root: Path, protected: set[Path]) -> Path:
    """Extract a simulation archive only into paths previously owned by this IP."""
    source = source.resolve(strict=True)
    validate_archive(source)
    check_staging_root(root, protected)
    directory = root / source.stem
    marker = directory / ".simplhdl-extracted.json"
    if root.is_symlink() or directory.is_symlink() or marker.is_symlink():
        raise ValueError(f"Unsafe Vivado archive destination: {directory}")
    if any(path.is_relative_to(directory.resolve()) for path in protected):
        raise ValueError(f"Vivado archive workspace contains a project input: {directory}")
    if marker.exists():
        try:
            manifest = json.loads(marker.read_text())
        except (OSError, ValueError) as exc:
            raise ValueError(f"Unknown Vivado archive ownership: {marker}") from exc
        if not isinstance(manifest, dict) or manifest.get("source") != str(source):
            raise ValueError(f"Vivado archive destination collision: {directory}")
        owned = manifest.get("files")
        states = manifest.get("states", {})
        if not isinstance(owned, dict) or not isinstance(states, dict):
            raise ValueError(f"Unknown Vivado archive ownership: {marker}")
        for path in directory.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"Unsafe Vivado archive destination: {path}")
            if not path.is_dir() and path != marker and str(path.relative_to(directory)) not in owned:
                raise ValueError(f"Unknown Vivado archive ownership: {path}")
    else:
        if directory.exists() and any(directory.iterdir()):
            raise ValueError(f"Unknown Vivado archive ownership: {directory}")
        owned = {}
        states = {}
    if marker.resolve() in protected:
        raise ValueError(f"Vivado archive destination collides with project input: {marker}")
    for name in owned:
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or path == Path(".") or path == Path(marker.name):
            raise ValueError(f"Unknown Vivado archive ownership: {marker}")
    with ZipFile(source) as archive:
        files = []
        for member in archive.infolist():
            path = Path(member.filename.replace("\\", "/"))
            if not path.parts or path.parts[0] != source.stem:
                raise ValueError(f"Unsafe Vivado archive layout: {member.filename}")
            relative = Path(*path.parts[1:])
            if member.is_dir() or relative == Path("."):
                continue
            destination = directory / relative
            if relative == Path(marker.name):
                raise ValueError(f"Vivado archive destination collision: {destination}")
            for item in (destination, *[directory / parent for parent in relative.parents]):
                if item.is_symlink():
                    raise ValueError(f"Unsafe Vivado archive destination: {item}")
            if destination.resolve() in protected:
                raise ValueError(f"Vivado archive destination collides with project input: {destination}")
            if destination.exists() and str(relative) not in owned:
                raise ValueError(f"Unknown Vivado archive ownership: {destination}")
            if destination.exists():
                previous = states.get(str(relative))
                if previous is None:
                    raise UnverifiedObsoleteInput(f"Cannot verify prior Vivado archive member: {destination}")
                current_state = _file_state(destination, directory)
                if (
                    not isinstance(previous, dict)
                    or previous.get("identity") != current_state["identity"]
                    or previous.get("parents") != current_state["parents"]
                ):
                    raise ValueError(f"Unknown Vivado archive ownership: {destination}")
            files.append((member, relative, destination))
        current = {str(relative) for _, relative, _ in files}
        obsolete = []
        for name in owned.keys() - current:
            path = directory / name
            if path.is_symlink() or any((directory / parent).is_symlink() for parent in Path(name).parents):
                raise ValueError(f"Unsafe Vivado archive destination: {path}")
            if path.resolve() in protected:
                raise ValueError(f"Vivado archive destination collides with project input: {path}")
            if path.exists():
                previous = states.get(name)
                if previous is None:
                    raise UnverifiedObsoleteInput(f"Cannot verify obsolete Vivado archive member: {path}")
                if not path.is_file() or _file_state(path, directory) != previous:
                    raise ValueError(f"Unknown Vivado archive ownership: {path}")
                obsolete.append((path, previous))
        directory.mkdir(parents=True, exist_ok=True)
        for member, relative, destination in files:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=destination.parent.resolve(), delete=False) as stream:
                temporary = Path(stream.name)
                with archive.open(member) as input_stream:
                    shutil.copyfileobj(input_stream, stream)
            try:
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
            owned[str(relative)] = _digest(destination)
            states[str(relative)] = _file_state(destination, directory)
        for path, previous in obsolete:
            if path.is_symlink() or _file_state(path, directory) != previous:
                raise ValueError(f"Unknown Vivado archive ownership: {path}")
            path.unlink()
        owned = {name: owned[name] for name in current}
        states = {name: states[name] for name in current}
    _write_owner_marker(marker, {"source": str(source), "files": owned, "states": states})
    return directory / f"{source.stem}.xml"


def stage_ip(references, root: Path, protected: set[Path], *, selected_root: Path | None = None):
    """Stage selected references, rejecting unknown ownership and collisions."""
    if root.is_symlink():
        raise ValueError(f"Unsafe Vivado staging directory: {root}")
    check_staging_root(root, protected, repair_names={ref.path.stem for ref in references})
    root.mkdir(parents=True, exist_ok=True)
    plans = []
    owners = {}
    for reference in references:
        source = reference.path.absolute()
        if source.resolve(strict=True).is_relative_to(root.parent.resolve()):
            raise ValueError(f"Vivado IP input is inside its Generator workspace: {source}")
        directory = root / source.stem
        if directory.is_symlink():
            raise ValueError(f"Unsafe Vivado staging directory: {directory}")
        if any(path.is_relative_to(directory.resolve()) for path in protected):
            raise ValueError(f"Vivado staging workspace contains a project input: {directory}")
        previous = owners.setdefault(directory, source)
        if previous != source:
            raise ValueError(f"Vivado staging destination collision: {directory}")
        marker = directory / ".simplhdl-owner.json"
        if marker.is_symlink():
            raise ValueError(f"Unknown Vivado staging ownership: {marker}")
        if marker.resolve() in protected:
            raise ValueError(f"Vivado staging destination collides with project input: {marker}")
        if marker.exists():
            try:
                manifest = json.loads(marker.read_text())
            except (OSError, ValueError) as exc:
                raise ValueError(f"Unknown Vivado staging ownership: {marker}") from exc
            if not isinstance(manifest, dict) or manifest.get("source") != str(source):
                raise ValueError(f"Vivado staging destination collision: {directory}")
            owned = manifest.get("files")
            if not isinstance(owned, dict):
                raise ValueError(f"Unknown Vivado staging ownership: {marker}")
            tool_outputs = manifest.get("tool_outputs", {})
            if not isinstance(tool_outputs, dict):
                raise ValueError(f"Unknown Vivado staging ownership: {marker}")
            copy_digests = manifest.get("copy_digests", {})
            copy_states = manifest.get("copy_states", {})
            tool_states = manifest.get("tool_states", {})
            if (
                not isinstance(copy_digests, dict)
                or not isinstance(copy_states, dict)
                or not isinstance(tool_states, dict)
            ):
                raise ValueError(f"Unknown Vivado staging ownership: {marker}")
            for name in owned:
                path = Path(name)
                if path.is_absolute() or ".." in path.parts or path == Path(".") or path == Path(marker.name):
                    raise ValueError(f"Unknown Vivado staging ownership: {marker}")
            for path in directory.rglob("*"):
                if path.is_symlink():
                    raise ValueError(f"Unsafe Vivado staging destination: {path}")
                if not path.is_dir() and path != marker:
                    relative = str(path.relative_to(directory))
                    if relative not in owned and (
                        relative not in tool_outputs
                        or not path.is_file()
                        or path.stat().st_nlink > 1
                        or _digest(path) != tool_outputs[relative]
                    ):
                        raise ValueError(f"Unknown Vivado staging ownership: {path}")
        else:
            if directory.exists() and any(directory.iterdir()):
                raise ValueError(f"Unknown Vivado staging ownership: {directory}")
            owned = {}
            tool_outputs = {}
            copy_digests = {}
            copy_states = {}
            tool_states = {}
        if source.suffix.lower() == ".xcix":
            validate_archive(source)
            inputs = {Path(source.name): source}
            source_relative = Path(source.name)
            input_directories = set()
        else:
            inputs, source_relative, input_directories = _dependencies(
                source, selected_root=selected_root, generator_root=root.parent
            )
        if any(path.resolve().is_relative_to(directory.resolve()) for path in inputs.values()):
            raise ValueError(f"Vivado staging workspace contains an IP input: {directory}")
        for relative in input_directories:
            destination = directory / relative
            if relative in inputs or destination.is_symlink() or (destination.exists() and not destination.is_dir()):
                raise ValueError(f"Vivado staging directory collision: {destination}")
        for relative, input_file in inputs.items():
            destination = directory / relative
            if relative == Path(marker.name):
                raise ValueError(f"Vivado staging destination collision: {destination}")
            for parent in (destination, *destination.relative_to(directory).parents):
                path = parent if parent == destination else directory / parent
                if path.is_symlink():
                    raise ValueError(f"Unsafe Vivado staging destination: {path}")
            if destination.resolve() in protected:
                raise ValueError(f"Vivado staging destination collides with project input: {destination}")
            if destination.exists() and owned.get(str(relative)) != str(input_file.absolute()):
                raise ValueError(f"Unknown Vivado staging ownership: {destination}")
            if destination.exists() and not os.path.samefile(destination, input_file):
                state = copy_states.get(str(relative))
                if state is None:
                    raise UnverifiedObsoleteInput(f"Cannot verify prior Vivado staged copy: {destination}")
                if not isinstance(state, dict):
                    raise ValueError(f"Unknown Vivado staging ownership: {destination}")
                current_state = _file_state(destination, directory)
                if (
                    state.get("identity") != current_state["identity"]
                    or state.get("parents") != current_state["parents"]
                ):
                    raise ValueError(f"Unknown Vivado staging ownership: {destination}")
        current = {str(relative) for relative in inputs}
        obsolete = {}
        for name in owned.keys() - current:
            destination = directory / name
            if destination.is_symlink() or destination.resolve() in protected:
                raise ValueError(f"Unsafe obsolete Vivado staged copy: {destination}")
            if not destination.exists():
                obsolete[name] = None
                continue
            if not destination.is_file() or destination.stat().st_nlink > 1:
                raise ValueError(f"Unknown Vivado staging ownership: {destination}")
            expected = copy_states.get(name)
            if expected is None:
                raise UnverifiedObsoleteInput(f"Cannot verify obsolete Vivado staged copy: {destination}")
            if _file_state(destination, directory) != expected:
                raise ValueError(f"Unknown Vivado staging ownership: {destination}")
            obsolete[name] = expected
        plans.append(
            (
                reference,
                source,
                directory,
                marker,
                inputs,
                source_relative,
                tool_outputs,
                tool_states,
                input_directories,
                obsolete,
            )
        )
    deleted = set()
    for _, source, directory, marker, inputs, _, tool_outputs, tool_states, input_directories, obsolete in plans:
        for name, expected in obsolete.items():
            destination = directory / name
            if expected is not None and destination not in deleted:
                if (
                    destination.is_symlink()
                    or destination.stat().st_nlink > 1
                    or _file_state(destination, directory) != expected
                ):
                    raise ValueError(f"Unknown Vivado staging ownership: {destination}")
                destination.unlink()
                deleted.add(destination)
        for relative in input_directories:
            (directory / relative).mkdir(parents=True, exist_ok=True)
        owned = {}
        copy_digests = {}
        copy_states = {}
        for relative, input_file in inputs.items():
            destination = directory / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if (
                not destination.exists()
                or destination.stat().st_nlink > 1
                or not _same_contents(input_file, destination)
            ):
                _atomic_copy(input_file, destination)
            owned[str(relative)] = str(input_file.absolute())
            copy_digests[str(relative)] = _digest(destination)
            copy_states[str(relative)] = _file_state(destination, directory)
        _write_owner_marker(
            marker,
            {
                "source": str(source),
                "files": owned,
                "tool_outputs": tool_outputs,
                "copy_digests": copy_digests,
                "copy_states": copy_states,
                "tool_states": tool_states,
            },
        )
    return [(reference, directory / relative) for reference, _, directory, _, _, relative, _, _, _, _ in plans]
