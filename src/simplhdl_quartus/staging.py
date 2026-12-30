"""Quartus-owned staging of IP inputs."""

from __future__ import annotations

import json
import os
import stat
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from simplhdl.plugin import GeneratorError


def _check_workspace(directory: Path) -> None:
    if directory.is_symlink():
        raise GeneratorError(f"Unsafe staging workspace: {directory}")
    if not directory.exists():
        return
    if not directory.is_dir():
        raise GeneratorError(f"Unsafe staging workspace: {directory}")
    for path in directory.rglob("*"):
        if path.is_symlink() or (path.is_file() and path.stat().st_nlink != 1):
            raise GeneratorError(f"Unsafe staging workspace path: {path}")


def _stage(source: Path, directory: Path, contents: dict[str, bytes], *, forbidden=()) -> bool:
    if directory.resolve() != directory.absolute():
        raise GeneratorError(f"Unsafe staging directory: {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / source.name
    owner = directory / f".{source.name}.owner.json"
    if owner.name in contents:
        raise GeneratorError(f"Staging input conflicts with ownership record: {owner}")
    if owner.resolve() in forbidden:
        raise GeneratorError(f"Ownership record collides with a source: {owner}")
    identity = str(source.resolve())
    if owner.is_symlink():
        raise GeneratorError(f"Unsafe staging path: {owner}")
    if owner.exists() and owner.stat().st_nlink != 1:
        raise GeneratorError(f"Unsafe staging ownership record: {owner}")
    owned = set()
    previous_digest = None
    if owner.exists():
        try:
            recorded = json.loads(owner.read_text())
            if not isinstance(recorded, dict) or not isinstance(recorded.get("files"), list):
                raise ValueError("Invalid ownership record")
            if recorded.get("source") != identity:
                raise GeneratorError(f"Staging collision at {destination}")
            owned = set(recorded["files"])
            previous_digest = recorded.get("digest")
        except (OSError, ValueError, TypeError) as exc:
            raise GeneratorError(f"Unknown ownership of {destination}") from exc
    digest = sha256()
    for relative, data in sorted(contents.items()):
        digest.update(len(relative.encode()).to_bytes(8, "big"))
        digest.update(relative.encode())
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    current_digest = digest.hexdigest()
    changed = previous_digest != current_digest
    for relative in contents:
        target = directory / relative
        if target.resolve() in forbidden:
            raise GeneratorError(f"Unsafe staging path collides with a source: {target}")
        for component in (target, *target.relative_to(directory).parents):
            path = component if component == target else directory / component
            if path.is_symlink():
                raise GeneratorError(f"Unsafe staging path: {path}")
        if target.is_file() and target.stat().st_nlink != 1:
            raise GeneratorError(f"Unsafe hard-linked staging path: {target}")
        if target.exists() and relative not in owned:
            raise GeneratorError(f"Unknown ownership of {target}")
        if not target.is_file() or target.read_bytes() != contents[relative]:
            changed = True
    for relative, data in contents.items():
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
    owner.write_text(
        json.dumps({"source": identity, "files": sorted(owned | contents.keys()), "digest": current_digest})
    )
    return changed


def stage_ip(source: Path, directory: Path, *, forbidden=()) -> tuple[Path, bool]:
    destination = directory / source.name
    related = source.with_suffix("")
    workspace = directory / source.stem
    owner = directory / f".{source.name}.owner.json"
    if workspace.is_symlink() or (workspace.exists() and not owner.exists()):
        raise GeneratorError(f"Unknown ownership of {workspace}")
    _check_workspace(workspace)
    contents = {}
    if related.exists():
        if not related.is_dir() or related.is_symlink():
            raise GeneratorError(f"Unsafe IP related path: {related}")
        contents[source.name] = source.read_bytes()
        for item in related.rglob("*"):
            if item.is_symlink():
                raise GeneratorError(f"Unsafe IP related path: {item}")
            if item.is_file():
                contents[str(Path(related.name) / item.relative_to(related))] = item.read_bytes()
    else:
        rendered = Environment(loader=FileSystemLoader(source.parent), undefined=StrictUndefined).get_template(
            source.name
        )
        contents[source.name] = rendered.render(os=os).encode()
    changed = _stage(source, directory, contents, forbidden=forbidden)
    return destination.absolute(), changed


def stage_qsys(source: Path, directory: Path, *, build_dir: Path, forbidden=()) -> tuple[Path, bool]:
    target_dir = directory / source.stem
    if target_dir.is_symlink() or (target_dir.exists() and not (target_dir / f".{source.name}.owner.json").exists()):
        raise GeneratorError(f"Unknown ownership of {target_dir}")
    _check_workspace(target_dir)
    contents = {}
    source_dir = source.parent.resolve()
    build_dir = build_dir.resolve()
    for root, dirs, files in os.walk(source_dir, followlinks=False):
        root = Path(root)
        for name in list(dirs):
            path = root / name
            if path.is_symlink():
                raise GeneratorError(f"Unsafe Qsys related path: {path}")
            if path.resolve() == build_dir:
                dirs.remove(name)
        for name in files:
            path = root / name
            if path.is_symlink():
                raise GeneratorError(f"Unsafe Qsys related path: {path}")
            contents[str(path.relative_to(source_dir))] = path.read_bytes()
    changed = _stage(source, target_dir, contents, forbidden=forbidden)
    return (target_dir / source.name).absolute(), changed


def stage_zip(source: Path, directory: Path, *, forbidden=()) -> tuple[Path, bool]:
    owner = directory / f".{source.name}.owner.json"
    output = source.with_suffix("")
    workspace = directory / output.stem if output.suffix == ".ip" else directory
    if workspace.is_symlink() or (workspace.exists() and not owner.exists()):
        raise GeneratorError(f"Unknown ownership of {workspace}")
    _check_workspace(workspace)
    contents = {}
    with ZipFile(source) as archive:
        for item in archive.infolist():
            path = Path(item.filename)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in item.filename
                or stat.S_ISLNK(item.external_attr >> 16)
            ):
                raise GeneratorError(f"Unsafe ZIP member: {item.filename}")
            if item.is_dir():
                continue
            name = str(path)
            if name in contents:
                raise GeneratorError(f"Duplicate ZIP member: {name}")
            contents[name] = archive.read(item)
    name = source.with_suffix("").name
    if name not in contents:
        raise GeneratorError(f"Archive does not contain {name}")
    changed = _stage(source, directory, contents, forbidden=forbidden)
    return (directory / name).absolute(), changed
