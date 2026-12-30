"""Temporary v1 view of the existing Project Model, limited to the lifecycle slice.

Unsupported operations fail explicitly; this is not a second model or a legacy API guarantee.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from threading import RLock, get_ident, local
from types import MappingProxyType

from . import DiagnosticLocation, EditSession, FileReference, Fileset, Project, ValidationResult
from ._values import detached, property_entries
from ._target import Target
from ...project.attributes import Library
from ...project.files import File, UnknownFile
from ...project.fileset import FileOrder, Fileset as CoreFileset
from ...project.project import ProjectCycleError, ProjectError


def _usage(values):
    result = frozenset([str.__str__(values)]) if isinstance(values, str) else frozenset(str.__str__(v) for v in values)
    if not result:
        raise ProjectError("File usage must not be empty")
    return result


def _stable_read(method):
    @wraps(method)
    def read(self, *args, **kwargs):
        project = getattr(self, "_project", self)
        with project._lock:
            return method(self, *args, **kwargs)

    return read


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

    @_stable_read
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

    @_stable_read
    def __iter__(self):
        return iter(self._entries())

    @_stable_read
    def __len__(self):
        return len(self._entries())


class _Reference(FileReference):
    def __init__(self, project, file):
        self._project = project
        self._file = file

    @property
    @_stable_read
    def path(self):
        # Core File.path resolves symlinks for legacy consumers. The stored path
        # is shared by both interfaces and preserves the original declaration.
        return self._file._path.absolute()

    @property
    @_stable_read
    def generated(self):
        return self._file.generated

    @property
    @_stable_read
    def inputs(self):
        inputs = getattr(self._file, "_v1_inputs", None)
        return (
            None
            if inputs is None
            else tuple(
                item if isinstance(item, _SourceReference) else _Reference(self._project, item) for item in inputs
            )
        )

    @property
    @_stable_read
    def inputs_complete(self):
        return getattr(self._file, "_v1_inputs_complete", False)

    @property
    @_stable_read
    def is_active(self):
        return self._file in self._project._core.defaultDesign._files

    @property
    @_stable_read
    def fileset(self):
        return _Fileset(self._project, self._file.parent)

    @property
    @_stable_read
    def file_type(self):
        if hasattr(self._file, "_v1_file_type"):
            return self._file._v1_file_type
        if not isinstance(self._file, UnknownFile):
            name = type(self._file).__name__.lower()
            return name if name in self._project._context.file_types._types else None
        return None

    @property
    @_stable_read
    def declared_file_type(self):
        return getattr(self._file, "_v1_declared_file_type", None)

    @property
    @_stable_read
    def usage(self):
        return frozenset(str.__str__(value) for value in self._file.usedin)

    @property
    @_stable_read
    def library(self):
        override = getattr(self._file, "_v1_library", None)
        library = override if override is not None else getattr(self._file, "library", self._file.parent.library)
        return library.name if isinstance(library, Library) else library

    @property
    @_stable_read
    def properties(self):
        values = dict(getattr(self._file, "_v1_properties", self._project._context.file_types.defaults(self.file_type)))
        registry = self._project._context.file_types
        if self.file_type is not None and registry.is_kind_of(self.file_type, "file"):
            for name in ("encrypt", "scope"):
                if name in values and hasattr(self._file, name):
                    values[name] = getattr(self._file, name)
        return MappingProxyType(detached(values))


class _SourceReference(FileReference):
    """Immutable declaration view, distinct from its live active reference."""

    def __init__(self, reference):
        self._reference = reference
        self._path = reference.path
        self._fileset = reference.fileset
        self._library = reference.library
        self._usage = reference.usage
        self._file_type = reference.file_type
        self._declared_file_type = reference.declared_file_type
        self._properties = detached(dict(reference.properties))

    path = property(lambda self: self._path)
    fileset = property(lambda self: self._fileset)
    library = property(lambda self: self._library)
    usage = property(lambda self: self._usage)
    file_type = property(lambda self: self._file_type)
    declared_file_type = property(lambda self: self._declared_file_type)
    properties = property(lambda self: MappingProxyType(detached(self._properties)))
    generated = property(lambda self: False)
    inputs = property(lambda self: None)
    inputs_complete = property(lambda self: False)
    is_active = property(lambda self: self._reference.is_active)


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
    @_stable_read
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

    def add_file(
        self,
        path,
        *,
        library=None,
        file_type=None,
        detect_type=True,
        usage=None,
        source_location=None,
        order=None,
        before=(),
    ):
        self._project._require_edit()
        before = tuple(self._project._active_reference(item) for item in before)
        registry = self._project._context.file_types
        if file_type is not None:
            file_type = str.__str__(file_type)
        declared_type = file_type
        if file_type is not None and file_type not in registry._types:
            self._project._context.diagnostics.emit(
                "simplhdl.unavailable_file_type",
                message=f"File {path!s} declares unavailable file type {file_type!r}",
                locations=[DiagnosticLocation(source_location=source_location)] if source_location is not None else (),
            )
            file_type = None
        default_usage = usage is None
        usage = registry.default_usage(file_type) if default_usage else _usage(usage)
        path = self._project._new_path(path)
        attributes = {"order": order} if order is not None else {}
        if declared_type is None and detect_type:
            file_type = registry.detect(path)
        core_class = registry._core_class(file_type) if file_type is not None else None
        file = (core_class or UnknownFile)(path, **attributes)
        file._v1_file_type = file_type
        file._v1_declared_file_type = declared_type
        effective_type = _Reference(self._project, file).file_type
        if effective_type is not None and declared_type is None and default_usage:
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
        file._source_location = source_location
        self._fileset.add_file(file)
        for item in before:
            self._fileset._files.add_edge(item, file)
            item._v1_required_after = (*getattr(item, "_v1_required_after", ()), file)
        reference = _Reference(self._project, file)
        self._project._remember_source(reference)
        return reference


class ProjectView(Project):
    """Adapt v1 operations to the core-created model used by legacy plugins."""

    def __init__(self, core, context):
        self._core = core
        self._context = context
        self._editing = False
        self._edit_owner = None
        self._lock = RLock()
        self._execution = local()
        self._failed = False
        self._pending_diagnostics = []
        self._warned_order_overrides = set()
        self.validated_edits = 0

    @property
    @_stable_read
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

    def add_target(self, name, *, flow, args=(), cwd):
        self._require_edit()
        cwd = Path(cwd)
        if not isinstance(name, str) or not name or not isinstance(flow, str) or not flow or not cwd.is_absolute():
            raise ProjectError("Target requires a name, flow and absolute working directory")
        if isinstance(args, (str, bytes)) or any(not isinstance(arg, str) for arg in args):
            raise ProjectError("Target arguments must be a sequence of strings")
        if name in self._core.targets:
            raise ProjectError(f"Target '{name}' already exists")
        self._core.add_target(Target(name, flow, tuple(args), cwd))

    def _require_edit(self):
        if self._failed or self._context.diagnostics.failed or not self._editing or self._edit_owner != get_ident():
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

    def _remember_source(self, reference):
        if not hasattr(self._core, "_v1_source_references"):
            self._core._v1_source_references = []
        if not hasattr(reference._file, "_v1_source_reference"):
            source = _SourceReference(reference)
            reference._file._v1_source_reference = source
            self._core._v1_source_references.append(source)

    def _active_reference(self, reference):
        if isinstance(reference, _SourceReference):
            reference = reference._reference
        if not isinstance(reference, _Reference) or reference._project is not self:
            raise ProjectError("File reference does not belong to this project")
        if not reference.is_active:
            self._failed = True
            error = ProjectError("File reference is inactive")
            self._context.diagnostics.emit("simplhdl.plugin_error", message=str(error), cause=error)
            raise error
        return reference._file

    def _sources_for_generated(self, file):
        # Legacy replacement records its predecessor in parent_file; unlike an
        # inserted output, that predecessor is no longer active.
        seen = set()
        graph = self._core.defaultDesign._files
        while file not in seen:
            seen.add(file)
            if hasattr(file, "_v1_replaced_sources"):
                return file._v1_replaced_sources
            if not file.generated:
                reference = _Reference(self, file)
                self._remember_source(reference)
                return (file._v1_source_reference,)
            file = file.parent_file
            if file is None or file in graph:
                break
        return ()

    def _replace_in_other_fileset(self, old, new, destination):
        """Transfer ordering edges while changing the reference's Fileset."""
        origin = old.parent
        graph = self._core.defaultDesign._files
        graph.add_node(new, **dict(graph.nodes[old]))
        for parent, _, data in list(graph.in_edges(old, data=True)):
            graph.add_edge(parent, new, **dict(data))
        for _, child, data in list(graph.out_edges(old, data=True)):
            graph.add_edge(new, child, **dict(data))
        graph.remove_node(old)
        new.parent = destination
        new.order = old.order
        new.parent_file = old
        for fileset in (origin, destination):
            members = [file for file in graph if file.parent is fileset]
            local = graph.subgraph(members)
            fileset._roots = [file for file in members if local.in_degree(file) == 0]
            fileset._leafs = [file for file in members if local.out_degree(file) == 0]

    @contextmanager
    def legacy_execution(self):
        """Temporarily serialize an unversioned hook against v1 model access."""
        with self._lock:
            self.check_healthy()
            try:
                yield
            except BaseException:
                self._failed = True
                raise

    @contextmanager
    def generator_execution(self, *, deferred=False):
        state = {"edits": 0, "deferred": deferred}
        self._execution.generator = state
        try:
            yield state
        finally:
            del self._execution.generator

    @contextmanager
    def edit(self):
        with self._lock:
            if self._failed or self._context.diagnostics.failed:
                raise ProjectError("A failed project cannot be edited")
            outermost = not self._editing
            if outermost:
                state = getattr(self._execution, "generator", None)
                if state is not None:
                    if state["edits"]:
                        self._failed = True
                        raise ProjectError("A Generator may use only one outermost project edit")
                    state["edits"] += 1
                self._editing = True
                self._edit_owner = get_ident()
            try:
                session = _EditSession()
                yield session
                if outermost and not self._failed and not self._context.diagnostics.failed:
                    state = getattr(self._execution, "generator", None)
                    if state is not None and state["deferred"]:
                        self.prepare()
                    else:
                        session._result = self.validate()
                        self.validated_edits += 1
                        if not session.result.can_continue:
                            self._failed = True
            except BaseException as exc:
                self._failed = True
                if not any(item.cause is exc for item in self._context.diagnostics.diagnostics):
                    self._context.diagnostics.emit(
                        "simplhdl.plugin_error", message=f"Exception escaping project edit: {exc}", cause=exc
                    )
                raise
            finally:
                if outermost:
                    self._editing = False
                    self._edit_owner = None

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

    @_stable_read
    def prepare(self):
        try:
            for design in self._core._designs:
                design.validate_filesets()
            self._core.elaborate()
        except ProjectError as exc:
            self._failed = True
            self._context.diagnostics.emit("simplhdl.model_validation", message=str(exc), cause=exc)

    @_stable_read
    def validate(self):
        self._context.file_types._check_mapping_conflicts()
        diagnostics = []
        for message, locations in self._pending_diagnostics:
            diagnostics.append(
                self._context.diagnostics.emit("simplhdl.model_validation", message=message, locations=locations)
            )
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
                    diagnostics.append(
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
            diagnostics.append(
                self._context.diagnostics.emit("simplhdl.model_validation", message=str(exc), locations=locations)
            )
        return ValidationResult(diagnostics)

    def check_healthy(self):
        self._context.check_diagnostics()
        if self._failed:
            raise ProjectError("A v1 project edit failed; the run cannot continue")

    def add_fileset(self, name, *, library=None, source_location=None):
        self._require_edit()
        fileset = _DistinctCoreFileset(name, library=self._resolve_library(library))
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

    @_stable_read
    def files(self, *, view="active", usage=None, file_type=None, library=None, generated=None, order="compile"):
        if view not in {"active", "source"} or order not in {"compile", "hierarchy"}:
            raise NotImplementedError("This v1 file query is not implemented")
        traversal = FileOrder.COMPILE if order == "compile" else FileOrder.HIERARCHY
        active = [_Reference(self, file) for file in self._core.defaultDesign.files(order=traversal)]
        for reference in active:
            if not reference.generated:
                self._remember_source(reference)
        if view == "active":
            references = active
        else:
            references = []
            for reference in active:
                if reference.generated:
                    for source in self._sources_for_generated(reference._file):
                        if source not in references:
                            references.append(source)
                else:
                    references.append(reference._file._v1_source_reference)
        usages = {usage} if isinstance(usage, str) else set(usage) if usage is not None else None
        return [
            reference
            for reference in references
            if generated is None or reference.generated == generated
            if usages is None or usages.intersection(reference.usage)
            if library is None or reference.library == library
            if file_type is None
            or (reference.file_type is not None and self._context.file_types.is_kind_of(reference.file_type, file_type))
        ]

    def update_file(self, reference, *, properties=None, **fields):
        self._require_edit()
        file = self._active_reference(reference)
        reference = _Reference(self, file)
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

    def relocate_file(self, reference, *, path):
        self._require_edit()
        file = self._active_reference(reference)
        path = self._new_path(path)
        # A symlink may have changed since registration, so resolving the old
        # path now cannot identify the keys that actually belong to this file.
        for key, cached_file in list(File._cache.items()):
            if cached_file is file:
                del File._cache[key]
        file._path = path
        File._cache[path.resolve()] = file

    @_stable_read
    def validate_compile_plan(self, files):
        files = tuple(files)
        positions = {self._active_reference(reference): index for index, reference in enumerate(files)}
        diagnostics = []
        for file in positions:
            for predecessor in getattr(file, "_v1_required_after", ()):
                if predecessor not in positions:
                    message = f"Compile plan for '{file}' is missing required predecessor '{predecessor}'"
                elif positions[predecessor] > positions[file]:
                    message = f"Compile plan places '{file}' before required predecessor '{predecessor}'"
                else:
                    continue
                diagnostics.append(
                    self._context.diagnostics.emit(
                        "simplhdl.model_validation",
                        message=message,
                        locations=[
                            DiagnosticLocation(model_object=_Reference(self, file)),
                            DiagnosticLocation(model_object=_Reference(self, predecessor)),
                        ],
                    )
                )
        return ValidationResult(diagnostics)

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
        library=None,
        usage=None,
        properties=None,
        order=None,
    ):
        self._require_edit()
        if not isinstance(fileset, _Fileset) or fileset._project is not self:
            raise ProjectError("Fileset does not belong to this project")
        after = tuple(self._active_reference(item) for item in after)
        registry = self._context.file_types
        if file_type is not None:
            file_type = str.__str__(file_type)
            if file_type not in registry._types:
                error = ProjectError(f"Unregistered output file type: {file_type}")
                self._context.diagnostics.emit("simplhdl.plugin_error", message=str(error), cause=error)
                raise error
        output_usage = registry.default_usage(file_type) if usage is None else _usage(usage)
        output_properties = registry.defaults(file_type)
        if properties is not None:
            for name, value in property_entries(properties).items():
                if name not in output_properties:
                    raise ProjectError(f"Unknown file property: {name}")
                output_properties[name] = detached(value)
        if library is not None:
            library = str.__str__(library)
        if inputs is not None:
            inputs = tuple(inputs)
            if any(
                not isinstance(item, (_Reference, _SourceReference))
                or (item._reference if isinstance(item, _SourceReference) else item)._project is not self
                for item in inputs
            ):
                raise ProjectError("File reference does not belong to this project")
        elif inputs_complete:
            raise ProjectError("Unknown provenance cannot be complete")
        if replaces is not None:
            replaced_file = self._active_reference(replaces)
            if replaced_file in after:
                raise ProjectError("A replacement cannot require the reference it replaces")
            if not replaced_file.generated:
                self._remember_source(_Reference(self, replaced_file))
        file_class = registry._core_class(file_type) if file_type is not None else None
        file = (file_class or UnknownFile)(self._new_path(path), generated=True)
        file._v1_file_type = file_type
        file._v1_declared_file_type = file_type
        file._v1_properties = output_properties
        file._v1_library = library
        file.usedin = list(output_usage)
        file._v1_inputs = (
            None
            if inputs is None
            else tuple(item if isinstance(item, _SourceReference) else item._file for item in inputs)
        )
        file._v1_inputs_complete = inputs_complete
        file._source_location = source_location
        if replaces is None:
            fileset._fileset.add_file(file)
        else:
            if replaced_file.generated:
                file._v1_replaced_sources = self._sources_for_generated(replaced_file)
            else:
                file._v1_replaced_sources = (replaced_file._v1_source_reference,)
            usage = list(file.usedin)
            encrypt = file.encrypt
            default_core_library = getattr(file, "_library", None)
            scope = getattr(file, "scope", None)
            if replaced_file.parent is fileset._fileset:
                fileset._fileset.replace_file(replaced_file, file)
            else:
                self._replace_in_other_fileset(replaced_file, file, fileset._fileset)
            file.usedin = usage
            file.encrypt = encrypt
            if hasattr(file, "_library"):
                file._library = default_core_library
            if hasattr(file, "scope"):
                file.scope = scope
            file._v1_required_after = getattr(replaced_file, "_v1_required_after", ())
            for dependent in self._core.defaultDesign._files:
                if hasattr(dependent, "_v1_required_after"):
                    dependent._v1_required_after = tuple(
                        file if item is replaced_file else item for item in dependent._v1_required_after
                    )
        if order is not None:
            file.order = order
        if hasattr(file, "_library"):
            file._library = self._resolve_library(library)
        elif library is not None:
            self._resolve_library(library)
        if file_type is not None and registry.is_kind_of(file_type, "file"):
            for name in ("encrypt", "scope"):
                if name in output_properties and hasattr(file, name):
                    setattr(file, name, detached(output_properties[name]))
        file._v1_required_after = (*getattr(file, "_v1_required_after", ()), *after)
        for predecessor in after:
            fileset._fileset._files.add_edge(file, predecessor)
        return _Reference(self, file)
