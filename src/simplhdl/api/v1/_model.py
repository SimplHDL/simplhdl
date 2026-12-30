"""Temporary v1 view of the existing Project Model, limited to the lifecycle slice.

Unsupported operations fail explicitly; this is not a second model or a legacy API guarantee.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

from . import EditSession, FileReference, Fileset, Project
from ...project.files import File, FileFactory, UnknownFile
from ...project.fileset import Fileset as CoreFileset
from ...project.project import ProjectError


class _EditSession(EditSession):
    def __init__(self):
        pass

    @property
    def result(self):
        raise NotImplementedError("v1 structured validation results are not implemented")


class _Settings(MutableMapping[str, object]):
    """Edit-guarded view of a setting category in the shared core model."""

    @staticmethod
    def _detached(value):
        # Arbitrary copy hooks can return the original object or retain references
        # into it. Only copy graphs whose built-in types have known semantics.
        seen = set()
        pending = [value]
        while pending:
            item = pending.pop()
            if id(item) in seen:
                continue
            seen.add(id(item))
            kind = type(item)
            if kind in (type(None), bool, int, float, complex, str, bytes, bytearray):
                continue
            if kind is dict:
                pending.extend(item.keys())
                pending.extend(item.values())
            elif kind in (list, tuple, set, frozenset):
                pending.extend(item)
            else:
                raise ProjectError(f"Cannot safely detach project setting value of type {kind.__name__}")
        return deepcopy(value)

    def __init__(self, project, settings):
        self._project = project
        self._settings = settings

    def _entries(self):
        # Legacy plugins can still insert a str subclass directly. Compare its
        # underlying text without invoking mutable hash or equality overrides.
        entries = {}
        for key, value in self._settings.items():
            name = str.__str__(key)
            if name in entries:
                raise ProjectError(f"Cannot faithfully represent duplicate project setting name {name!r}")
            entries[name] = value
        return entries

    def _canonicalize_names(self, entries):
        if any(type(key) is not str for key in self._settings):
            self._settings.clear()
            self._settings.update(entries)

    def __getitem__(self, key):
        return self._detached(self._entries()[str.__str__(key)])

    def __setitem__(self, key, value):
        self._project._require_edit()
        name = str.__str__(key)
        detached = self._detached(value)
        entries = self._entries()
        self._canonicalize_names(entries)
        self._settings[name] = detached

    def __delitem__(self, key):
        self._project._require_edit()
        name = str.__str__(key)
        entries = self._entries()
        if name not in entries:
            raise KeyError(name)
        self._canonicalize_names(entries)
        del self._settings[name]

    def __iter__(self):
        return iter(self._entries())

    def __len__(self):
        return len(self._entries())


class _Reference(FileReference):
    def __init__(self, project, file):
        self._project = project
        self._file = file

    @property
    def path(self):
        return self._file.path

    @property
    def generated(self):
        return self._file.generated

    @property
    def fileset(self):
        return _Fileset(self._project, self._file.parent)

    @property
    def file_type(self):
        if not isinstance(self._file, UnknownFile):
            raise NotImplementedError("v1 file type translation is not implemented")
        return None


class _Fileset(Fileset):
    def __init__(self, project, fileset):
        self._project = project
        self._fileset = fileset
        self.name = fileset.name

    def add_file(self, path, *, library=None, file_type=None, usage=None, source_location=None):
        self._project._require_edit()
        if any(value is not None for value in (library, file_type, usage, source_location)):
            raise NotImplementedError("v1 file properties are not implemented")
        path = self._project._new_path(path)
        file = FileFactory.create(path)
        self._fileset.add_file(file)
        return _Reference(self._project, file)


class ProjectView(Project):
    """Adapt v1 operations to the core-created model used by legacy plugins."""

    def __init__(self, core):
        self._core = core
        self._editing = False
        self._failed = False

    @property
    def name(self):
        return self._core.name

    @property
    def defines(self):
        return _Settings(self, self._core.defines)

    @property
    def parameters(self):
        return _Settings(self, self._core.parameters)

    @property
    def generics(self):
        return _Settings(self, self._core.generics)

    @property
    def plusargs(self):
        return _Settings(self, self._core.plusargs)

    def _require_edit(self):
        if self._failed or not self._editing:
            raise ProjectError("v1 model mutations require a healthy project edit")

    def _new_path(self, path):
        path = Path(path)
        if not path.is_absolute():
            raise ProjectError("v1 file paths must be absolute")
        if path.resolve() in File._cache:
            raise ProjectError(f"Cannot faithfully represent another file reference to '{path}' yet")
        return path

    @contextmanager
    def edit(self):
        if self._failed or self._editing:
            raise ProjectError("Nested or failed v1 project edits are not supported yet")
        self._editing = True
        try:
            yield _EditSession()
            self._core.elaborate()
            self._core.validate()
        except BaseException:
            self._failed = True
            raise
        finally:
            self._editing = False

    def check_healthy(self):
        if self._failed:
            raise ProjectError("A v1 project edit failed; the run cannot continue")

    def add_fileset(self, name, *, library=None, source_location=None):
        self._require_edit()
        if library is not None or source_location is not None:
            raise NotImplementedError("v1 fileset properties are not implemented")
        if name in CoreFileset._cache:
            raise ProjectError(f"Cannot faithfully represent another fileset named '{name}' yet")
        fileset = CoreFileset(name)
        self._core.defaultDesign.add_fileset(fileset)
        return _Fileset(self, fileset)

    def files(self, *, view="active", usage=None, file_type=None, library=None, generated=None, order="compile"):
        if view != "active" or usage is not None or file_type is not None or library is not None or order != "compile":
            raise NotImplementedError("This v1 file query is not implemented")
        return [
            _Reference(self, file)
            for file in self._core.defaultDesign.files()
            if generated is None or file.generated == generated
        ]

    def add_generated_file(
        self,
        path,
        *,
        inputs=None,
        inputs_complete=False,
        fileset,
        file_type,
        replaces=None,
        after=(),
        source_location=None,
    ):
        self._require_edit()
        if (
            file_type is not None
            or inputs is not None
            or inputs_complete
            or replaces is not None
            or after
            or source_location
        ):
            raise NotImplementedError(
                "v1 generated file types, provenance, replacement and ordering are not implemented"
            )
        if not isinstance(fileset, _Fileset) or fileset._project is not self:
            raise ProjectError("Fileset does not belong to this project")
        file = UnknownFile(self._new_path(path), generated=True)
        fileset._fileset.add_file(file)
        return _Reference(self, file)
