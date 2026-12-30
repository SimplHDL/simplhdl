"""Quartus-owned staging of IP inputs."""

from __future__ import annotations

import json
import os
import stat
from hashlib import sha256
from html import escape
from pathlib import Path
from zipfile import ZipFile

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from simplhdl.plugin import GeneratorError
from simplhdl.utils import same_path


def anchor_output_root(directory: Path, selected_root: str | Path | None) -> Path:
    """Resolve only the user-selected output root, retaining the relative layout below it."""
    path = Path(directory).absolute()
    if selected_root is None:
        return path
    root = Path(selected_root).absolute()
    try:
        relative = path.relative_to(root)
    except ValueError:
        return path
    return root.resolve() / relative


def _read_owner(owner: Path, source: Path) -> dict:
    if owner.is_symlink() or not owner.is_file() or owner.stat().st_nlink != 1:
        raise GeneratorError(f"Unknown ownership of {owner}")
    try:
        recorded = json.loads(owner.read_text())
        if not isinstance(recorded, dict) or not isinstance(recorded.get("files"), list):
            raise ValueError("Invalid ownership record")
        if recorded.get("source") != str(source.resolve()):
            raise GeneratorError(f"Staging collision at {owner}")
        for key in ("files", "tool_paths", "dir_ids"):
            names = recorded.get(key, [])
            if not isinstance(names, (list, dict)) or (key != "dir_ids" and not isinstance(names, list)):
                raise ValueError("Invalid ownership record")
            for name in names:
                if not isinstance(name, str) or "\\" in name:
                    raise ValueError("Invalid owned path")
                path = Path(name)
                if path.is_absolute() or ".." in path.parts or not path.parts:
                    raise ValueError("Invalid owned path")
        workspace = Path(recorded.get("workspace", "."))
        if workspace.is_absolute() or ".." in workspace.parts:
            raise ValueError("Invalid owned workspace")
        for key in ("file_hashes", "file_ids", "tool_hashes", "tool_ids", "dir_ids"):
            if not isinstance(recorded.get(key, {}), dict):
                raise ValueError("Invalid ownership verification data")
        if recorded.get("simulation_spd") not in (None, "staged", "workdir"):
            raise ValueError("Invalid simulation output location")
        return recorded
    except (OSError, ValueError, TypeError) as exc:
        raise GeneratorError(f"Unknown ownership of {owner}") from exc


def _check_workspace(directory: Path, owner: Path, source: Path, forbidden=()) -> None:
    if directory.is_symlink() or directory.resolve() != directory.absolute():
        raise GeneratorError(f"Unsafe staging workspace: {directory}")
    resolved = directory.resolve()
    if any(path == resolved or path.is_relative_to(resolved) for path in forbidden):
        raise GeneratorError(f"Staging workspace contains a declared source: {directory}")
    if not directory.exists():
        return
    if not directory.is_dir():
        raise GeneratorError(f"Unsafe staging workspace: {directory}")
    recorded = _read_owner(owner, source)
    if _file_id(directory) != recorded.get("workspace_id"):
        raise GeneratorError(f"Unknown ownership of {directory}")
    root = owner.parent
    _check_owned_inputs(recorded, root, forbidden)
    inputs = {root / name for name in recorded["files"]}
    allowed = inputs | {root / name for name in recorded.get("tool_paths", [])}
    allowed.add(owner)
    allowed_dirs = {
        parent for path in allowed for parent in path.parents if parent == directory or directory in parent.parents
    }
    allowed_dirs.update(root / name for name in recorded.get("dir_ids", {}))
    for path in directory.rglob("*"):
        if path.is_symlink() or (path.is_file() and path.stat().st_nlink != 1):
            raise GeneratorError(f"Unsafe staging workspace path: {path}")
        if path not in allowed and (not path.is_dir() or path not in allowed_dirs):
            raise GeneratorError(f"Unknown ownership of {path}")
        if path.is_file() and path != owner and path not in inputs:
            name = str(path.relative_to(root))
            if sha256(path.read_bytes()).hexdigest() != recorded.get("tool_hashes", {}).get(name) or _file_id(
                path
            ) != recorded.get("tool_ids", {}).get(name):
                raise GeneratorError(f"Unknown ownership of {path}")
        if path.is_dir() and str(path.relative_to(root)) in recorded.get("tool_paths", []):
            if _file_id(path) != recorded.get("tool_ids", {}).get(str(path.relative_to(root))):
                raise GeneratorError(f"Unknown ownership of {path}")


def record_tool_outputs(owner: Path, source: Path, forbidden=()) -> None:
    recorded = _read_owner(owner, source)
    root = owner.parent
    workspace = root / recorded["workspace"]
    resolved = workspace.resolve()
    if any(path == resolved or path.is_relative_to(resolved) for path in forbidden):
        raise GeneratorError(f"Staging workspace contains a declared source: {workspace}")
    paths = []
    hashes = {}
    identities = {}
    for path in workspace.rglob("*"):
        if path.is_symlink() or (path.is_file() and path.stat().st_nlink != 1):
            raise GeneratorError(f"Unsafe staging workspace path: {path}")
        if path != owner:
            name = str(path.relative_to(root))
            paths.append(name)
            identities[name] = _file_id(path)
            if path.is_file() and name not in recorded["files"]:
                hashes[name] = sha256(path.read_bytes()).hexdigest()
    recorded["tool_paths"] = sorted(paths)
    recorded["tool_hashes"] = hashes
    recorded["tool_ids"] = identities
    recorded["workspace_id"] = _file_id(workspace) if workspace.exists() else None
    for name in recorded.get("dir_ids", {}):
        path = _owned_path(root, name)
        if path.exists():
            if not path.is_dir():
                raise GeneratorError(f"Unsafe staged directory: {path}")
            recorded["dir_ids"][name] = _file_id(path)
    for name in recorded["files"]:
        path = _owned_path(root, name)
        if path.resolve() in forbidden:
            raise GeneratorError(f"Unsafe staged input path: {path}")
        if path.exists():
            if not path.is_file() or path.stat().st_nlink != 1:
                raise GeneratorError(f"Unsafe staged input path: {path}")
            recorded.setdefault("file_hashes", {})[name] = sha256(path.read_bytes()).hexdigest()
            recorded.setdefault("file_ids", {})[name] = _file_id(path)
    owner.write_text(json.dumps(recorded))


def tool_workspaces(references, forbidden=()):
    """Find and validate Quartus-owned workspaces used by the active flow."""
    result = []
    for reference in references:
        path = reference.path
        for name in (path.name, f"{path.name}.zip"):
            owner = path.parent / f".{name}.owner.json"
            if not owner.exists():
                continue
            if owner.is_symlink() or not owner.is_file() or owner.stat().st_nlink != 1:
                raise GeneratorError(f"Unknown ownership of {owner}")
            try:
                data = json.loads(owner.read_text())
                if not isinstance(data, dict):
                    raise ValueError("Invalid ownership record")
                if data.get("plugin") != "simplhdl.quartus":
                    raise ValueError("Unknown staging owner")
                source = Path(data["source"])
                if not source.is_absolute():
                    raise ValueError("Invalid owner source")
                recorded = _read_owner(owner, source)
                if path.name not in recorded["files"]:
                    raise ValueError("Active file is not owned")
                workspace = owner.parent / recorded["workspace"]
            except (KeyError, OSError, TypeError, ValueError) as exc:
                raise GeneratorError(f"Unknown ownership of {owner}") from exc
            _check_workspace(workspace, owner, source, forbidden)
            if (owner, source) not in result:
                result.append((owner, source))
    return result


def check_tool_workspaces(records, forbidden=()) -> None:
    for owner, source in records:
        recorded = _read_owner(owner, source)
        _check_owned_inputs(recorded, owner.parent, forbidden)
        _check_workspace(owner.parent / recorded["workspace"], owner, source, forbidden)


def owned_input_and_tool_paths(references, forbidden=()):
    """Return Quartus-owned staged paths and their related source inputs."""
    paths = set()
    for owner, source in tool_workspaces(references, forbidden):
        recorded = _read_owner(owner, source)
        paths.add(owner)
        for name in recorded["files"]:
            paths.add(owner.parent / name)
            if source.suffix.lower() != ".zip":
                paths.add(source.parent / name)
        paths.update(owner.parent / name for name in recorded.get("tool_paths", []))
    return paths


def simulation_spd_choice(owner: Path, source: Path) -> str | None:
    return _read_owner(owner, source).get("simulation_spd")


def record_simulation_spd_choice(owner: Path, source: Path, choice: str) -> None:
    if choice not in ("staged", "workdir"):
        raise GeneratorError(f"Invalid simulation output location: {choice}")
    recorded = _read_owner(owner, source)
    recorded["simulation_spd"] = choice
    owner.write_text(json.dumps(recorded))


def _file_id(path: Path) -> list[int]:
    info = path.stat()
    return [info.st_dev, info.st_ino]


def _owned_path(directory: Path, name: str) -> Path:
    if directory.resolve() != directory.absolute():
        raise GeneratorError(f"Unsafe staging directory: {directory}")
    path = directory
    for part in Path(name).parts:
        path = path / part
        if path.is_symlink():
            raise GeneratorError(f"Unsafe staging path: {path}")
    return path


def _check_owned_inputs(recorded: dict, directory: Path, forbidden=()) -> None:
    for name, identity in recorded.get("dir_ids", {}).items():
        path = _owned_path(directory, name)
        if path.exists() and (not path.is_dir() or _file_id(path) != identity):
            raise GeneratorError(f"Unknown ownership of {path}")
    for name in recorded["files"]:
        path = _owned_path(directory, name)
        if path.resolve() in forbidden:
            raise GeneratorError(f"Unsafe staged input path: {path}")
        if path.exists() and (
            not path.is_file() or path.stat().st_nlink != 1 or _file_id(path) != recorded.get("file_ids", {}).get(name)
        ):
            raise GeneratorError(f"Unknown ownership of {path}")


def _selected_root_aliases(roots) -> dict[Path, Path]:
    aliases = {}
    for root in roots:
        path = Path(root).absolute()
        selected = path.resolve()
        prefix = Path(path.anchor)
        for part in path.parts[1:]:
            prefix = prefix / part
            if prefix.is_symlink():
                aliases[prefix.parent.resolve() / prefix.name] = selected
    return aliases


def _source_files(
    directory: Path,
    *,
    excluded: tuple[Path, ...] = (),
    selected_aliases: dict[Path, Path] | None = None,
    keep_excluded=None,
) -> dict[str, bytes]:
    """Materialize links inside the source tree as independent regular staged files."""
    root = directory.resolve(strict=True)
    if not root.is_dir():
        raise GeneratorError(f"Unsafe source directory: {directory}")
    contents = {}

    def visit(path: Path, parents: frozenset[Path], external_root: Path | None = None) -> None:
        try:
            target = path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise GeneratorError(f"Unsafe source link: {path}") from exc
        if any(target == build or target.is_relative_to(build) for build in excluded):
            if keep_excluded is None or not keep_excluded(path, target):
                return
        if not target.is_relative_to(root):
            if external_root is None or not target.is_relative_to(external_root):
                # Only a symlink in the explicitly selected output path may enter that root.
                selected = (
                    (selected_aliases or {}).get(path.parent.resolve() / path.name) if path.is_symlink() else None
                )
                if selected is None:
                    raise GeneratorError(f"Source link escapes its directory: {path}")
                if not target.is_relative_to(selected):
                    return
                external_root = selected
        mode = target.stat().st_mode
        if stat.S_ISDIR(mode):
            if target in parents:
                raise GeneratorError(f"Cyclic source link: {path}")
            for child in sorted(path.iterdir()):
                visit(child, parents | {target}, external_root)
        elif stat.S_ISREG(mode):
            contents[str(path.relative_to(directory))] = path.read_bytes()
        else:
            raise GeneratorError(f"Unsupported source path: {path}")

    visit(directory, frozenset())
    return contents


def _stage(source: Path, directory: Path, contents: dict[str, bytes], *, workspace: Path, forbidden=()) -> bool:
    if directory.resolve() != directory.absolute():
        raise GeneratorError(f"Unsafe staging directory: {directory}")
    resolved = directory.resolve()
    if any(path == resolved or path.is_relative_to(resolved) for path in forbidden):
        raise GeneratorError(f"Staging directory contains a declared source: {directory}")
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
    recorded = {}
    if owner.exists():
        recorded = _read_owner(owner, source)
        _check_owned_inputs(recorded, directory, forbidden)
        owned = set(recorded["files"])
        previous_digest = recorded.get("digest")
    digest = sha256()
    for relative, data in sorted(contents.items()):
        digest.update(len(relative.encode()).to_bytes(8, "big"))
        digest.update(relative.encode())
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    current_digest = digest.hexdigest()
    changed = previous_digest != current_digest
    obsolete = owned - contents.keys()
    owned_dirs = {_owned_path(directory, name) for name in recorded.get("dir_ids", {})}
    for name in (*owned, *recorded.get("tool_paths", [])):
        path = _owned_path(directory, name)
        if path.is_dir():
            owned_dirs.add(path)
        for parent in path.parents:
            if parent == directory:
                break
            owned_dirs.add(parent)
    old_hashes = recorded.get("file_hashes", {})
    if not isinstance(old_hashes, dict):
        raise GeneratorError(f"Unknown ownership of {destination}")
    for relative in obsolete:
        target = _owned_path(directory, relative)
        if target.resolve() in forbidden:
            raise GeneratorError(f"Unsafe obsolete staging path: {target}")
        if target.exists():
            if not target.is_file() or target.stat().st_nlink != 1:
                raise GeneratorError(f"Unsafe obsolete staging path: {target}")
            if sha256(target.read_bytes()).hexdigest() != old_hashes.get(relative) or _file_id(target) != recorded.get(
                "file_ids", {}
            ).get(relative):
                raise GeneratorError(f"Unknown ownership of obsolete staging path: {target}")
    for relative in contents:
        target = _owned_path(directory, relative)
        if target.resolve() in forbidden:
            raise GeneratorError(f"Unsafe staging path collides with a source: {target}")
        for parent in target.parents:
            if parent == directory:
                break
            if parent.exists() and (parent not in owned_dirs or not parent.is_dir()):
                raise GeneratorError(f"Unknown ownership of {parent}")
        if target.is_file() and target.stat().st_nlink != 1:
            raise GeneratorError(f"Unsafe hard-linked staging path: {target}")
        if target.exists() and relative not in owned:
            raise GeneratorError(f"Unknown ownership of {target}")
        if not target.is_file() or target.read_bytes() != contents[relative]:
            changed = True
    for relative in obsolete:
        target = directory / relative
        if target.exists():
            target.unlink()
    for relative, data in contents.items():
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
    # Keep verified, still-existing directories even when their last staged
    # input disappeared. A failed tool run may not have recorded them as
    # tool paths, and they remain ours on the next retry.
    directories = {path for name in recorded.get("dir_ids", {}) if (path := _owned_path(directory, name)).is_dir()}
    for name in contents:
        for parent in (directory / name).parents:
            if parent == directory:
                break
            directories.add(parent)
    owner.write_text(
        json.dumps(
            {
                "plugin": "simplhdl.quartus",
                "source": identity,
                "files": sorted(contents),
                "digest": current_digest,
                "file_hashes": {name: sha256(data).hexdigest() for name, data in contents.items()},
                "file_ids": {name: _file_id(directory / name) for name in contents},
                "dir_ids": {str(path.relative_to(directory)): _file_id(path) for path in directories},
                "workspace": str(workspace.relative_to(directory)),
                "workspace_id": _file_id(workspace) if workspace.exists() else None,
                "tool_paths": sorted(set(recorded.get("tool_paths", [])) - obsolete),
                "tool_hashes": {
                    name: value for name, value in recorded.get("tool_hashes", {}).items() if name not in obsolete
                },
                "tool_ids": {
                    name: value for name, value in recorded.get("tool_ids", {}).items() if name not in obsolete
                },
                "simulation_spd": recorded.get("simulation_spd"),
            }
        )
    )
    return changed


def stage_ip(source: Path, directory: Path, *, forbidden=()) -> tuple[Path, bool]:
    destination = directory / source.name
    related = source.with_suffix("")
    workspace = directory / source.stem
    owner = directory / f".{source.name}.owner.json"
    if workspace.is_symlink() or (workspace.exists() and not owner.exists()):
        raise GeneratorError(f"Unknown ownership of {workspace}")
    _check_workspace(workspace, owner, source, forbidden)
    contents = {}
    if related.is_symlink() and not related.exists():
        raise GeneratorError(f"Unsafe IP related path: {related}")
    if related.exists():
        if not related.is_dir() or not related.resolve().is_relative_to(source.parent.resolve()):
            raise GeneratorError(f"Unsafe IP related path: {related}")
        contents[source.name] = source.read_bytes()
        for name, data in _source_files(related).items():
            contents[str(Path(related.name) / name)] = data
    else:
        rendered = Environment(loader=FileSystemLoader(source.parent), undefined=StrictUndefined).get_template(
            source.name
        )
        contents[source.name] = rendered.render(os=os).encode()
    changed = _stage(source, directory, contents, workspace=workspace, forbidden=forbidden)
    return destination.absolute(), changed


def stage_qsys(
    source: Path, directory: Path, *, selected_roots=(), related=(), forbidden=(), transient_outputs=()
) -> tuple[Path, bool]:
    related_paths = tuple(source.parent / path for path in related)
    transient_outputs = tuple(
        Path(path).resolve()
        for path in transient_outputs
        if not any(same_path(Path(path), other) for other in (*forbidden, *related_paths))
    )
    target_dir = directory / source.stem
    if target_dir.is_symlink() or (target_dir.exists() and not (target_dir / f".{source.name}.owner.json").exists()):
        raise GeneratorError(f"Unknown ownership of {target_dir}")
    owner = target_dir / f".{source.name}.owner.json"
    _check_workspace(target_dir, owner, source, forbidden)
    source_dir = source.parent.resolve()
    # The whole Generator directory is owned output, including qsys-work and other staged IP.
    generator_dir = directory.parent.resolve()
    generator_outputs = (
        generator_dir,
        directory.resolve(),
        generator_dir / "ips",
        generator_dir / "qsys-work",
        target_dir,
    )
    candidates = (*generator_outputs, *transient_outputs)
    excluded = tuple(path.resolve() for path in candidates if not source_dir.is_relative_to(path.resolve()))
    aliases = _selected_root_aliases(selected_roots)
    qsys_text = source.read_text()

    def keep_referenced_output(path, target):
        if target not in transient_outputs or any(target.is_relative_to(root.resolve()) for root in generator_outputs):
            return False
        relative = path.relative_to(source_dir)
        names = {str(relative), str(path.absolute()), str(target)}
        names.update(str(Path(*relative.parts[-length:])) for length in range(2, len(relative.parts)))
        return any(name in qsys_text or escape(name, quote=True) in qsys_text for name in names)

    contents = _source_files(
        source_dir, excluded=excluded, selected_aliases=aliases, keep_excluded=keep_referenced_output
    )
    for selected_root in selected_roots:
        selected = Path(selected_root).absolute()
        actual = selected.resolve(strict=True)
        anchors = set()
        for item in related:
            if str(item) in contents:
                continue
            declared = source_dir / item
            target = declared.resolve(strict=True)
            if not target.is_relative_to(actual):
                continue
            if target.is_relative_to(generator_dir):
                raise GeneratorError(f"Unsafe Qsys related input: {item}")
            for candidate in declared.parents:
                if candidate == source_dir:
                    break
                if candidate.resolve() != actual:
                    continue
                prefix = candidate.relative_to(source_dir)
                probe = source_dir
                for part in prefix.parts:
                    probe = probe / part
                    if probe.is_symlink() and aliases.get(probe.parent.resolve() / probe.name) == actual:
                        anchors.add((candidate, prefix))
                        break
                break
        for anchor, prefix in sorted(anchors):
            # Materialize a selected root reached through an ancestor link at
            # the path used by the Qsys declaration, without copying our outputs.
            for name, data in _source_files(
                anchor, excluded=(generator_dir, *transient_outputs), keep_excluded=keep_referenced_output
            ).items():
                destination = str(prefix / name)
                if destination in contents and contents[destination] != data:
                    raise GeneratorError(f"Conflicting Qsys related input: {destination}")
                contents[destination] = data
    changed = _stage(source, target_dir, contents, workspace=target_dir, forbidden=forbidden)
    return (target_dir / source.name).absolute(), changed


def stage_zip(source: Path, directory: Path, *, forbidden=()) -> tuple[Path, bool]:
    owner = directory / f".{source.name}.owner.json"
    output = source.with_suffix("")
    workspace = directory / output.stem if output.suffix == ".ip" else directory
    if workspace.is_symlink() or (workspace.exists() and not owner.exists()):
        raise GeneratorError(f"Unknown ownership of {workspace}")
    _check_workspace(workspace, owner, source, forbidden)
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
    changed = _stage(source, directory, contents, workspace=workspace, forbidden=forbidden)
    return (directory / name).absolute(), changed


def prepare_tool_workdir(
    source: Path, ip: Path, staging_owner: Path, generator_dir: Path, *, forbidden=()
) -> tuple[Path, Path]:
    """Prepare a dedicated, checked working directory for one qsys invocation."""
    identity = sha256(os.fsencode(str(ip.absolute()))).hexdigest()
    directory = (generator_dir / "qsys-work" / identity).absolute()
    owner = directory / f".{source.name}.owner.json"
    if directory.exists() and not owner.exists():
        raise GeneratorError(f"Unknown ownership of {directory}")
    _check_workspace(directory, owner, source, forbidden)
    recorded = _read_owner(staging_owner, source)
    stage_root = staging_owner.parent
    _check_owned_inputs(recorded, stage_root, forbidden)
    contents = {}
    for name in recorded["files"]:
        path = _owned_path(stage_root, name)
        if path.is_file() and path.is_relative_to(ip.parent):
            contents[str(path.relative_to(ip.parent))] = path.read_bytes()
    _stage(source, directory, contents, workspace=directory, forbidden=forbidden)
    return directory, owner
