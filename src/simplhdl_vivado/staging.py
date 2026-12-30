"""Vivado-owned staging; no core artifact registry is involved."""

from __future__ import annotations

import filecmp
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
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _document_values(text: str, description: str):
    try:
        if text.lstrip().startswith(("{", "[")):
            return list(_strings(json.loads(text)))
        root = ElementTree.fromstring(text)
        return [value for element in root.iter() for value in (element.text, *element.attrib.values()) if value]
    except (ValueError, ElementTree.ParseError) as exc:
        raise ValueError(f"Unsupported Vivado IP description: {description}") from exc


def _safe_value(value: str, description: str) -> Path | None:
    value = value.strip()
    if not value or "\n" in value:
        return None
    if "$" in value and ("/" in value or "\\" in value):
        raise ValueError(f"Unsafe unresolved path in Vivado IP {description}: {value}")
    path = Path(value.replace("\\", "/"))
    if path.is_absolute() or re.match(r"^[A-Za-z]:/", str(path)):
        raise ValueError(f"Unsafe absolute path in Vivado IP {description}: {value}")
    if ".." in path.parts:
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
            if name in seen:
                raise ValueError(f"Vivado archive member collision: {name}")
            seen.add(name)
            if not member.is_dir() and path.suffix.lower() in (".xml", ".xci", ".json"):
                text = archive.read(member).decode("utf-8-sig")
                for value in _document_values(text, name):
                    _safe_value(value, name)


def _dependencies(source: Path) -> dict[Path, Path]:
    """Find local file references in supported XML/JSON IP descriptions.

    Paths escaping the IP directory cannot be redirected safely without rewriting
    the vendor format, so fail rather than let the tool touch an original.
    """
    base = source.parent
    base_identity = base.resolve(strict=True)
    if not source.resolve(strict=True).is_relative_to(base_identity):
        raise ValueError(f"Unsafe Vivado IP source link: {source}")
    result = {Path(source.name): source}
    pending = [source]
    sidecar = source.with_suffix(".xml")
    if source.suffix.lower() == ".xci" and sidecar.is_file():
        result[Path(sidecar.name)] = sidecar
        pending.append(sidecar)
    seen = set()
    while pending:
        document = pending.pop()
        if document in seen:
            continue
        seen.add(document)
        if not document.resolve(strict=True).is_relative_to(base_identity):
            raise ValueError(f"Unsafe Vivado IP dependency link: {document}")
        text = document.read_text(encoding="utf-8-sig")
        for value in _document_values(text, str(document)):
            path = _safe_value(value, str(document))
            if path is None:
                continue
            candidate = document.parent / path
            if not candidate.exists():
                continue
            if not candidate.resolve(strict=True).is_relative_to(base_identity) or not candidate.is_file():
                raise ValueError(f"Unsupported Vivado IP dependency: {candidate}")
            relative = candidate.relative_to(base)
            result[relative] = candidate
            if candidate.suffix.lower() in (".xml", ".xci"):
                pending.append(candidate)
    return result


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


def unpack_sim_archive(source: Path, root: Path, protected: set[Path]) -> Path:
    """Extract a simulation archive only into paths previously owned by this IP."""
    source = source.resolve(strict=True)
    validate_archive(source)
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
            for name in owned:
                path = Path(name)
                if path.is_absolute() or ".." in path.parts or path == Path(".") or path == Path(marker.name):
                    raise ValueError(f"Unknown Vivado staging ownership: {marker}")
            for path in directory.rglob("*"):
                if path.is_symlink():
                    raise ValueError(f"Unsafe Vivado staging destination: {path}")
                if not path.is_dir() and path != marker and str(path.relative_to(directory)) not in owned:
                    raise ValueError(f"Unknown Vivado staging ownership: {path}")
        else:
            if directory.exists() and any(directory.iterdir()):
                raise ValueError(f"Unknown Vivado staging ownership: {directory}")
            owned = {}
        if source.suffix.lower() == ".xcix":
            validate_archive(source)
            inputs = {Path(source.name): source}
        else:
            inputs = _dependencies(source)
        for relative, input_file in inputs.items():
            destination = directory / relative
            for parent in (destination, *destination.relative_to(directory).parents):
                path = parent if parent == destination else directory / parent
                if path.is_symlink():
                    raise ValueError(f"Unsafe Vivado staging destination: {path}")
            if destination.resolve() in protected:
                raise ValueError(f"Vivado staging destination collides with project input: {destination}")
            if destination.exists() and owned.get(str(relative)) != str(input_file.absolute()):
                raise ValueError(f"Unknown Vivado staging ownership: {destination}")
        plans.append((reference, source, directory, marker, owned, inputs))
    for _, source, directory, marker, owned, inputs in plans:
        for relative, input_file in inputs.items():
            destination = directory / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if (
                not destination.exists()
                or destination.stat().st_nlink > 1
                or not filecmp.cmp(input_file, destination, shallow=False)
            ):
                _atomic_copy(input_file, destination)
            owned[str(relative)] = str(input_file.absolute())
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump({"source": str(source), "files": owned}, stream)
        try:
            os.replace(temporary, marker)
        finally:
            temporary.unlink(missing_ok=True)
    return [(reference, directory / source.name) for reference, source, directory, _, _, _ in plans]
