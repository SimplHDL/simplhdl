"""Temporary v1 view of the existing Project Model, limited to the lifecycle slice.

Unsupported operations fail explicitly; this is not a second model or a legacy API guarantee.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType

from . import DiagnosticLocation, EditSession, FileReference, Fileset, Project, ValidationResult
from ._values import detached, property_entries
from ...project.attributes import Library
from ...project.files import File, FileFactory, UnknownFile
from ...project.fileset import Fileset as CoreFileset
from ...project.project import ProjectCycleError, ProjectError


def _usage(values):
    result = frozenset([str.__str__(values)]) if isinstance(values, str) else frozenset(str.__str__(v) for v in values)
    if not result:
        raise ProjectError("File usage must not be empty")
    return result


class _EditSession(EditSession):
    def __init__(self):
        self._result = None

    @property
    def result(self):
        return self._result


class _Settings(MutableMapping[str, object]):
    """Edit-guarded view of a setting category in the shared core model."""

    _detached = staticmethod(detached)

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
        if hasattr(self._file, "_v1_file_type"):
            return self._file._v1_file_type
        if not isinstance(self._file, UnknownFile):
            name = type(self._file).__name__.lower()
            return name if name in self._project._context.file_types._types else None
        return None

    @property
    def declared_file_type(self):
        return getattr(self._file, "_v1_file_type", None)

    @property
    def usage(self):
        return frozenset(str.__str__(value) for value in self._file.usedin)

    @property
    def library(self):
        override = getattr(self._file, "_v1_library", None)
        library = override if override is not None else getattr(self._file, "library", self._file.parent.library)
        return library.name if isinstance(library, Library) else library

    @property
    def properties(self):
        values = dict(getattr(self._file, "_v1_properties", self._project._context.file_types.defaults(self.file_type)))
        registry = self._project._context.file_types
        if self.file_type is not None and registry.is_kind_of(self.file_type, "file"):
            for name in ("encrypt", "scope"):
                if name in values and hasattr(self._file, name):
                    values[name] = getattr(self._file, name)
        return MappingProxyType(detached(values))


class _Fileset(Fileset):
    def __init__(self, project, fileset):
        self._project = project
        self._fileset = fileset
        self.name = fileset.name

    @property
    def library(self):
        library = self._fileset.library
        return library.name if isinstance(library, Library) else library

    def depends_on(self, other, *, source_location=None):
        self._project._require_edit()
        if source_location is not None:
            raise NotImplementedError("v1 fileset dependency locations are not implemented")
        if not isinstance(other, _Fileset) or other._project is not self._project:
            raise ProjectError("Fileset does not belong to this project")
        self._fileset.add_fileset(other._fileset)

    def add_file(self, path, *, library=None, file_type=None, usage=None, source_location=None):
        self._project._require_edit()
        if source_location is not None:
            raise NotImplementedError("v1 file properties are not implemented")
        registry = self._project._context.file_types
        if file_type is not None:
            file_type = str.__str__(file_type)
        if file_type is not None and file_type not in registry._types:
            raise ProjectError(f"Unregistered file type: {file_type}")
        default_usage = usage is None
        usage = registry.default_usage(file_type) if default_usage else _usage(usage)
        path = self._project._new_path(path)
        if file_type is None:
            file = FileFactory.create(path)
        else:
            file = (registry._core_class(file_type) or UnknownFile)(path)
            file._v1_file_type = file_type
        effective_type = _Reference(self._project, file).file_type
        if effective_type is not None and file_type is None and default_usage:
            usage = registry.default_usage(effective_type)
        file.usedin = list(usage)
        file._v1_library = None if library is None else str.__str__(library)
        file._v1_properties = registry.defaults(effective_type)
        core_library = self._project._resolve_library(file._v1_library)
        if hasattr(file, "_library"):
            file._library = core_library
        if effective_type is not None and registry.is_kind_of(effective_type, "file"):
            for name in ("encrypt", "scope"):
                if name in file._v1_properties and hasattr(file, name):
                    setattr(file, name, file._v1_properties[name])
        self._fileset.add_file(file)
        return _Reference(self._project, file)


class ProjectView(Project):
    """Adapt v1 operations to the core-created model used by legacy plugins."""

    def __init__(self, core, context):
        self._core = core
        self._context = context
        self._editing = False
        self._failed = False
        self.validated_edits = 0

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

    def _resolve_library(self, name):
        if name is None:
            return None
        name = str.__str__(name)
        design = self._core.defaultDesign
        library = next((item for item in design.libraries if item.name == name), None)
        if library is None:
            library = Library(name)
            design.add_library(library)
        return library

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
            session = _EditSession()
            yield session
            session._result = self.validate()
            self.validated_edits += 1
            if not session.result.can_continue:
                self._failed = True
        except BaseException:
            self._failed = True
            raise
        finally:
            self._editing = False

    def validate(self):
        start = len(self._context.diagnostics.diagnostics)
        try:
            # Detect cycles before preparation performs a topological traversal.
            self._core.validate()
            self._core.elaborate()
            self._core.validate()
        except ProjectError as exc:
            locations = []
            if isinstance(exc, ProjectCycleError):
                for obj in exc.objects:
                    if isinstance(obj, CoreFileset):
                        locations.append(DiagnosticLocation(model_object=_Fileset(self, obj)))
                    elif isinstance(obj, File):
                        locations.append(DiagnosticLocation(model_object=_Reference(self, obj)))
            self._context.diagnostics.emit("simplhdl.model_validation", message=str(exc), locations=locations)
        return ValidationResult(self._context.diagnostics.diagnostics[start:])

    def check_healthy(self):
        if self._failed:
            self._context.check_diagnostics()
            raise ProjectError("A v1 project edit failed; the run cannot continue")

    def add_fileset(self, name, *, library=None, source_location=None):
        self._require_edit()
        if source_location is not None:
            raise NotImplementedError("v1 fileset properties are not implemented")
        if name in CoreFileset._cache:
            raise ProjectError(f"Cannot faithfully represent another fileset named '{name}' yet")
        fileset = CoreFileset(name, library=self._resolve_library(library))
        self._core.defaultDesign.add_fileset(fileset)
        return _Fileset(self, fileset)

    def files(self, *, view="active", usage=None, file_type=None, library=None, generated=None, order="compile"):
        if view != "active" or order != "compile":
            raise NotImplementedError("This v1 file query is not implemented")
        usages = {usage} if isinstance(usage, str) else set(usage) if usage is not None else None
        return [
            _Reference(self, file)
            for file in self._core.defaultDesign.files()
            if generated is None or file.generated == generated
            if usages is None or usages.intersection(_Reference(self, file).usage)
            if library is None or _Reference(self, file).library == library
            if file_type is None
            or (
                _Reference(self, file).file_type is not None
                and self._context.file_types.is_kind_of(_Reference(self, file).file_type, file_type)
            )
        ]

    def update_file(self, reference, *, properties=None, **fields):
        self._require_edit()
        if not isinstance(reference, _Reference) or reference._project is not self:
            raise ProjectError("File reference does not belong to this project")
        if fields.keys() - {"library", "usage"}:
            raise ProjectError("Unsupported file field")
        updates = {}
        definitions = self._context.file_types.defaults(reference.file_type)
        if properties is not None:
            for name, value in property_entries(properties).items():
                if name not in definitions:
                    raise ProjectError(f"Unknown file property: {name}")
                updates[name] = detached(value)
        usage = _usage(fields["usage"]) if "usage" in fields else None
        library = fields.get("library")
        if library is not None:
            library = str.__str__(library)
        if not hasattr(reference._file, "_v1_properties"):
            reference._file._v1_properties = definitions
        reference._file._v1_properties.update(updates)
        registry = self._context.file_types
        if reference.file_type is not None and registry.is_kind_of(reference.file_type, "file"):
            for name in ("encrypt", "scope"):
                if name in updates and hasattr(reference._file, name):
                    setattr(reference._file, name, detached(updates[name]))
        if usage is not None:
            reference._file.usedin = list(usage)
        if "library" in fields:
            core_library = self._resolve_library(library)
            reference._file._v1_library = library
            if hasattr(reference._file, "_library"):
                reference._file._library = core_library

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
