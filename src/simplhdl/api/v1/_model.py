"""Temporary v1 view of the existing Project Model, limited to the lifecycle slice.

Unsupported operations fail explicitly; this is not a second model or a legacy API guarantee.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

from . import DiagnosticLocation, EditSession, FileReference, Fileset, Project, ValidationResult
from ...project.attributes import Library
from ...project.files import File, FileFactory, UnknownFile
from ...project.fileset import Fileset as CoreFileset
from ...project.project import ProjectCycleError, ProjectError


class _EditSession(EditSession):
    def __init__(self):
        self._result = None

    @property
    def result(self):
        return self._result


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
        # Core File.path resolves symlinks for legacy consumers. The stored path
        # is shared by both interfaces and preserves the original declaration.
        return self._file._path.absolute()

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


class _DistinctCoreFileset(CoreFileset):
    """A v1-created core Fileset, independent of the legacy name cache."""

    def __new__(cls, name, **attributes):
        return object.__new__(cls)

    def __eq__(self, other):
        return self is other

    __hash__ = object.__hash__


class _Fileset(Fileset):
    def __init__(self, project, fileset):
        self._project = project
        self._fileset = fileset
        self.name = fileset.name

    def __eq__(self, other):
        return isinstance(other, _Fileset) and self._project is other._project and self._fileset is other._fileset

    def __hash__(self):
        return hash((id(self._project), id(self._fileset)))

    @property
    def library(self):
        library = self._fileset._library
        return library.name if library is not None else None

    def depends_on(self, other, *, source_location=None):
        self._project._require_edit()
        if not isinstance(other, _Fileset) or other._project is not self._project:
            raise ProjectError("Fileset does not belong to this project")
        self._fileset.add_fileset(other._fileset)
        if source_location is not None:
            edge = self._fileset._filesets[self._fileset][other._fileset]
            edge.setdefault("source_locations", []).append(source_location)

    def add_file(self, path, *, library=None, file_type=None, usage=None, source_location=None, order=None, before=()):
        self._project._require_edit()
        if any(value is not None for value in (library, file_type, usage)):
            raise NotImplementedError("v1 file properties are not implemented")
        if any(not isinstance(item, _Reference) or item._project is not self._project for item in before):
            raise ProjectError("File reference does not belong to this project")
        path = self._project._new_path(path)
        file = FileFactory.create(path, **({"order": order} if order is not None else {}))
        file._source_location = source_location
        self._fileset.add_file(file)
        for item in before:
            self._fileset._files.add_edge(item._file, file)
        return _Reference(self._project, file)


class ProjectView(Project):
    """Adapt v1 operations to the core-created model used by legacy plugins."""

    def __init__(self, core, context):
        self._core = core
        self._context = context
        self._editing = False
        self._failed = False
        self._pending_diagnostics = []
        self._warned_order_overrides = set()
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

    def _fileset_dependency_locations(self, edges):
        design = self._core.defaultDesign
        locations = []
        seen_filesets = set()
        seen_dependencies = set()
        for first, second in edges:
            dependencies = design._files[first][second].get("fileset_dependencies", {})
            for parent, child in dependencies.values():
                for fileset in (parent, child):
                    if id(fileset) not in seen_filesets:
                        seen_filesets.add(id(fileset))
                        locations.append(
                            DiagnosticLocation(
                                model_object=_Fileset(self, fileset),
                                source_location=getattr(fileset, "_source_location", None),
                            )
                        )
                key = (id(parent), id(child))
                if key not in seen_dependencies:
                    seen_dependencies.add(key)
                    for location in design._filesets[parent][child].get("source_locations", ()):
                        locations.append(DiagnosticLocation(source_location=location))
        return locations

    def validate(self):
        start = len(self._context.diagnostics.diagnostics)
        for message, locations in self._pending_diagnostics:
            self._context.diagnostics.emit("simplhdl.model_validation", message=message, locations=locations)
        self._pending_diagnostics.clear()
        try:
            # Hierarchies must be acyclic before preparation can traverse them.
            # File cycles can be diagnosed after preparation has recorded all
            # Fileset declarations contributing to their ordering edges.
            for design in self._core._designs:
                design.validate_filesets()
            self._core.elaborate()
            self._core.validate()
            for dependent, predecessor in self._core.defaultDesign._files.edges:
                key = (dependent, predecessor, dependent.order, predecessor.order)
                if dependent.order < predecessor.order and key not in self._warned_order_overrides:
                    self._warned_order_overrides.add(key)
                    self._context.diagnostics.emit(
                        "simplhdl.order_override",
                        message=f"File order override places '{dependent}' before dependency '{predecessor}'",
                        locations=[
                            DiagnosticLocation(
                                model_object=_Reference(self, file),
                                source_location=getattr(file, "_source_location", None),
                            )
                            for file in (dependent, predecessor)
                        ]
                        + self._fileset_dependency_locations(((dependent, predecessor),)),
                    )
        except ProjectError as exc:
            locations = []
            if isinstance(exc, ProjectCycleError):
                for obj in exc.objects:
                    if isinstance(obj, CoreFileset):
                        locations.append(
                            DiagnosticLocation(
                                model_object=_Fileset(self, obj),
                                source_location=getattr(obj, "_source_location", None),
                            )
                        )
                    elif isinstance(obj, File):
                        locations.append(
                            DiagnosticLocation(
                                model_object=_Reference(self, obj),
                                source_location=getattr(obj, "_source_location", None),
                            )
                        )
                if exc.objects and isinstance(exc.objects[0], CoreFileset):
                    cycle = (*exc.objects, exc.objects[0])
                    graph = self._core.defaultDesign._filesets
                    for first, second in zip(cycle, cycle[1:]):
                        for location in graph[first][second].get("source_locations", ()):
                            locations.append(DiagnosticLocation(source_location=location))
                elif exc.objects and isinstance(exc.objects[0], File):
                    cycle = (*exc.objects, exc.objects[0])
                    locations.extend(self._fileset_dependency_locations(zip(cycle, cycle[1:])))
            self._context.diagnostics.emit("simplhdl.model_validation", message=str(exc), locations=locations)
        return ValidationResult(self._context.diagnostics.diagnostics[start:])

    def check_healthy(self):
        if self._failed:
            self._context.check_diagnostics()
            raise ProjectError("A v1 project edit failed; the run cannot continue")

    def add_fileset(self, name, *, library=None, source_location=None):
        self._require_edit()
        fileset = _DistinctCoreFileset(name, library=Library(library) if library is not None else None)
        fileset._source_location = source_location
        self._core.defaultDesign.add_fileset(fileset)
        return _Fileset(self, fileset)

    def get_or_create_fileset(self, *, source_id, name, library=None, source_location=None):
        self._require_edit()
        if not hasattr(self._core, "_v1_fileset_sources"):
            self._core._v1_fileset_sources = {}
        sources = self._core._v1_fileset_sources
        if source_id not in sources:
            result = self.add_fileset(name, library=library, source_location=source_location)
            sources[source_id] = result._fileset
            return result, True
        result = _Fileset(self, sources[source_id])
        if result.library != library:
            self._pending_diagnostics.append(
                (
                    f"Incompatible reuse of Fileset source identifier {source_id!r}: "
                    f"libraries {result.library!r} and {library!r}",
                    [
                        DiagnosticLocation(model_object=result, source_location=result._fileset._source_location),
                        DiagnosticLocation(source_location=source_location),
                    ],
                )
            )
        return result, False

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
