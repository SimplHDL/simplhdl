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


def _strings(value):
    if isinstance(value, str):
        yield value, False
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key, True
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _document_values(text: str, description: str):
    try:
        if text.lstrip().startswith(("{", "[")):
            return list(_strings(json.loads(text)))
        root = ElementTree.fromstring(text)
        return [
            (value, False) for element in root.iter() for value in (element.text, *element.attrib.values()) if value
        ]
    except (ValueError, ElementTree.ParseError) as exc:
        raise ValueError(f"Unsupported Vivado IP description: {description}") from exc


def _safe_value(value: str, description: str, *, allow_parent: bool = False) -> Path | None:
    value = value.strip()
    if not value:
        return None
    if "\n" in value or "\r" in value:
        if any(character in value for character in ("/", "\\", "$")):
            raise ValueError(f"Unsafe multiline path in Vivado IP {description}: {value!r}")
        return None
    if re.search(r"(?:^|\s)(?:/|[A-Za-z]:[/\\]|file:|~[^/\\]*[/\\])", value, re.IGNORECASE):
        raise ValueError(f"Unsafe external path in Vivado IP {description}: {value}")
    if "$" in value and ("/" in value or "\\" in value):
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


def _dependencies(source: Path) -> tuple[dict[Path, Path], Path, set[Path]]:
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
        for value, is_key in _document_values(text, str(document)):
            path = _safe_value(value, str(document), allow_parent=True)
            if path is None:
                continue
            if is_key and "/" not in value and "\\" not in value and "." not in value:
                continue
            depth = len(document.parent.parts) - 1
            for part in path.parts:
                depth += -1 if part == ".." else 1
                if depth < 0:
                    raise ValueError(f"Unsafe relative path in Vivado IP {document}: {value}")
            candidate = document.parent / path
            logical = Path(os.path.abspath(candidate))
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
    for path in files.values():
        if not path.resolve(strict=True).is_relative_to(base_identity):
            raise ValueError(f"Unsafe Vivado IP dependency link: {path}")
    return (
        {logical.relative_to(base): path for logical, path in files.items()},
        source.relative_to(base),
        {path.relative_to(base) for path in directories},
    )


def _atomic_copy(source: Path, destination: Path) -> None:
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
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
            if not isinstance(owned, dict) or not isinstance(outputs, dict):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Unknown Vivado staging ownership: {marker}") from exc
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
            elif relative not in outputs or path.stat().st_nlink > 1 or _digest(path) != outputs[relative]:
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
                if not isinstance(outputs, dict):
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
                            or not _same_contents(original, item)
                        ):
                            raise ValueError(f"Unsafe Vivado staged copy: {item}")
                    elif (
                        relative not in outputs
                        or not item.is_file()
                        or item.stat().st_nlink > 1
                        or _digest(item) != outputs[relative]
                    ):
                        raise ValueError(f"Unknown Vivado staging ownership: {item}")
                return directory
        except json.JSONDecodeError as exc:
            raise ValueError(f"Unknown Vivado staging ownership: {marker}") from exc
        except (OSError, KeyError, TypeError):
            break
    raise ValueError(f"Vivado IP has unknown staging ownership: {path}")


def record_vendor_outputs(directory: Path, source_paths: set[Path]) -> None:
    """Record files created by a successful Vivado invocation in a checked workspace."""
    marker = directory / ".simplhdl-owner.json"
    if marker.is_symlink() or marker.resolve() in source_paths:
        raise ValueError(f"Unsafe Vivado staging marker: {marker}")
    manifest = json.loads(marker.read_text())
    copied = manifest["files"]
    outputs = {}
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unsafe Vivado staging destination: {path}")
        if path.is_dir() or path == marker:
            continue
        if path.resolve() in source_paths:
            raise ValueError(f"Vivado staging workspace contains a project input: {path}")
        relative = str(path.relative_to(directory))
        if relative not in copied:
            if not path.is_file() or path.stat().st_nlink > 1:
                raise ValueError(f"Unsafe Vivado tool output: {path}")
            outputs[relative] = _digest(path)
    manifest["tool_outputs"] = outputs
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(manifest, stream)
    try:
        os.replace(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)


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
            or (identity is not None and owner.get("inputs") != identity)
        ):
            raise ValueError
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"Unknown Vivado project ownership: {projectfile}") from exc


def record_project_ownership(projectfile: Path, identity) -> None:
    if not projectfile.exists():
        return
    if projectfile.is_symlink() or not projectfile.is_file() or projectfile.stat().st_nlink > 1:
        raise ValueError(f"Unsafe Vivado project path: {projectfile}")
    marker = projectfile.parent / ".simplhdl-vivado-project.json"
    with tempfile.NamedTemporaryFile(mode="w", dir=marker.parent, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump({"project": str(projectfile.absolute()), "digest": _digest(projectfile), "inputs": identity}, stream)
    try:
        os.replace(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)


def check_flow_scripts(build_dir: Path, protected: set[Path], *, required: bool = False) -> None:
    marker = build_dir / ".simplhdl-vivado-scripts.json"
    if marker.is_symlink() or marker.resolve() in protected:
        raise ValueError(f"Unsafe Vivado script ownership path: {marker}")
    try:
        owned = json.loads(marker.read_text()) if marker.exists() else {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"Unknown Vivado script ownership: {marker}") from exc
    if not isinstance(owned, dict):
        raise ValueError(f"Unknown Vivado script ownership: {marker}")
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
    with tempfile.NamedTemporaryFile(mode="w", dir=build_dir, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(scripts, stream)
    try:
        os.replace(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)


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
        if not isinstance(owned, dict):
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
                if not path.is_file() or _digest(path) != owned[name]:
                    raise ValueError(f"Unknown Vivado archive ownership: {path}")
                obsolete.append(path)
        directory.mkdir(parents=True, exist_ok=True)
        for member, relative, destination in files:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
                temporary = Path(stream.name)
                with archive.open(member) as input_stream:
                    shutil.copyfileobj(input_stream, stream)
            try:
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
            owned[str(relative)] = _digest(destination)
        for path in obsolete:
            path.unlink()
        owned = {name: owned[name] for name in current}
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump({"source": str(source), "files": owned}, stream)
    try:
        os.replace(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)
    return directory / f"{source.stem}.xml"


def stage_ip(references, root: Path, protected: set[Path]):
    """Stage selected references, rejecting unknown ownership and collisions."""
    if root.is_symlink():
        raise ValueError(f"Unsafe Vivado staging directory: {root}")
    check_staging_root(root, protected, repair_names={ref.path.stem for ref in references})
    root.mkdir(parents=True, exist_ok=True)
    plans = []
    owners = {}
    for reference in references:
        source = reference.path.absolute()
        source.resolve(strict=True)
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
        if source.suffix.lower() == ".xcix":
            validate_archive(source)
            inputs = {Path(source.name): source}
            source_relative = Path(source.name)
            input_directories = set()
        else:
            inputs, source_relative, input_directories = _dependencies(source)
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
        plans.append(
            (reference, source, directory, marker, owned, inputs, source_relative, tool_outputs, input_directories)
        )
    for _, source, directory, marker, owned, inputs, _, tool_outputs, input_directories in plans:
        for relative in input_directories:
            (directory / relative).mkdir(parents=True, exist_ok=True)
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
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump({"source": str(source), "files": owned, "tool_outputs": tool_outputs}, stream)
        try:
            os.replace(temporary, marker)
        finally:
            temporary.unlink(missing_ok=True)
    return [(reference, directory / relative) for reference, _, directory, _, _, _, relative, _, _ in plans]
