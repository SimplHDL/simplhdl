"""Temporary v1 view of the existing Project Model, limited to the lifecycle slice.

Unsupported operations fail explicitly; this is not a second model or a legacy API guarantee.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from threading import get_ident
from types import MappingProxyType

import networkx as nx

from . import UNSET, DiagnosticLocation, EditSession, FileReference, Fileset, LibraryInfo, Project, ValidationResult
from ._values import detached, property_entries
from ._target import Target
from ...project.attributes import Library
from ...project.files import File, UnknownFile
from ...project.fileset import Fileset as CoreFileset
from ...project.fileset import FilesetOrder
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


def _part_text(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProjectError("Project part must be text or None")
    return str.__str__(value)


def _top_levels(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise ProjectError("Project top_levels must be text or a sequence, not bytes")
    tops = [value] if isinstance(value, str) else list(value)
    return detached([str.__str__(top) if isinstance(top, str) else top for top in tops])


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
        # Compare underlying text without exposing mutable key aliases.
        entries = {}
        for key, value in self._settings._snapshot().items():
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

    def __eq__(self, other):
        return isinstance(other, _Reference) and self._project is other._project and self._file is other._file

    def __hash__(self):
        return hash((id(self._project), id(self._file)))

    @property
    @_stable_read
    def path(self):
        # Core File.path resolves symlinks for legacy consumers. The stored path
        # is shared by both interfaces and preserves the original declaration.
        return self._file._path.absolute()

    @property
    @_stable_read
    def generated(self):
        generated = self._file.generated
        if not isinstance(generated, bool):
            raise ProjectError("File generated status must be boolean")
        return generated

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
    def dependencies(self):
        file = self._project._active_reference(self)
        graph = self._project._core.defaultDesign._files
        return tuple(_Reference(self._project, item) for item in graph.successors(file))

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
        values = tuple(self._file.usedin)
        if not values or any(not isinstance(value, str) for value in values):
            raise ProjectError("File usage must contain one or more text values")
        return frozenset(str.__str__(value) for value in values)

    @property
    @_stable_read
    def library(self):
        override = getattr(self._file, "_v1_library", None)
        library = override if override is not None else getattr(self._file, "library", self._file.parent.library)
        return library.name if isinstance(library, Library) else library

    @property
    @_stable_read
    def properties(self):
        registry = self._project._context.file_types
        effective_type = self.file_type
        if (
            effective_type is None
            and not hasattr(self._file, "_v1_file_type")
            and not isinstance(self._file, UnknownFile)
        ):
            # A legacy subclass may not have a v1 type identifier. Its known core
            # ancestors still define properties that must retain their actual values.
            for base in type(self._file).__mro__:
                name = base.__name__.lower()
                if registry._core_classes.get(name) is base:
                    effective_type = name
                    break
        values = dict(getattr(self._file, "_v1_properties", registry.defaults(effective_type)))
        if effective_type is not None and registry.is_kind_of(effective_type, "file"):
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
    dependencies = property(lambda self: self._reference.dependencies)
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

    @property
    @_stable_read
    def dependencies(self):
        return tuple(_Fileset(self._project, item) for item in self._fileset.children)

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
        attributes = {"_distinct_reference": True}
        if order is not None:
            attributes["order"] = order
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
        self._project._core.defaultDesign._compile_graph = self._project._compilation_graph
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
        self._lock = core._settings_coordinator.lock
        self._generation = None
        self._failed = False
        self._pending_diagnostics = []
        self._warned_order_overrides = set()
        self._warned_duplicates = set()
        core._settings_coordinator.bind(
            self._check_legacy_write, self._check_legacy_conflict, self._report_legacy_error
        )

    def _check_legacy_write(self):
        if self._failed or self._context.diagnostics.failed:
            raise ProjectError("A failed project cannot be modified through the legacy model")

    def _check_legacy_conflict(self):
        if self._editing and self._edit_owner != get_ident():
            error = ProjectError("Legacy model write conflicts with an active project edit")
            self._report_legacy_error(error)
            raise error

    def _report_legacy_error(self, error):
        self._failed = True
        if not any(item.cause is error for item in self._context.diagnostics.diagnostics):
            self._context.diagnostics.emit("simplhdl.plugin_error", message=str(error), cause=error)

    @property
    @_stable_read
    def name(self):
        name = self._core.name
        if not isinstance(name, str):
            raise ProjectError("Project name must be text")
        return str.__str__(name)

    @name.setter
    def name(self, value):
        self._require_edit()
        if not isinstance(value, str):
            raise ProjectError("Project name must be text")
        self._core.name = str.__str__(value)

    @property
    @_stable_read
    def part(self):
        return _part_text(self._core.part)

    @part.setter
    def part(self, value):
        self._require_edit()
        self._core.part = _part_text(value)

    @property
    @_stable_read
    def top_levels(self):
        return _top_levels(self._core.defaultDesign._toplevels._snapshot())

    @top_levels.setter
    def top_levels(self, value):
        self._require_edit()
        self._core.defaultDesign.toplevels = _top_levels(value)

    @property
    def defines(self):
        return _Settings(self, self._core.defines)

    @property
    @_stable_read
    def libraries(self):
        return tuple(
            LibraryInfo(str.__str__(library.name), Path(library.path), library.external)
            for library in self._core.defaultDesign.libraries
        )

    @property
    @_stable_read
    def default_library(self):
        library = self._core.defaultDesign.defaultLibrary
        return str.__str__(library.name) if library is not None else None

    @property
    @_stable_read
    def hooks(self):
        return MappingProxyType({name: tuple(commands) for name, commands in self._core.hooks._snapshot().items()})

    @property
    def parameters(self):
        return _Settings(self, self._core.parameters)

    @property
    def generics(self):
        return _Settings(self, self._core.generics)

    @property
    def plusargs(self):
        return _Settings(self, self._core.plusargs)

    def set_library(self, name, *, path=UNSET, external=UNSET):
        self._require_edit()
        if not isinstance(name, str) or not name:
            raise ProjectError("Library name must be nonempty text")
        if path is not UNSET and path is not None and not isinstance(path, (str, Path)):
            raise ProjectError("Library path must be text, a path, or None")
        if external is not UNSET and not isinstance(external, bool):
            raise ProjectError("Library external flag must be a boolean")
        name = str.__str__(name)
        new_path = None if path is None or path is UNSET else Path(path)
        design = self._core.defaultDesign
        files = list(design._files)
        filesets = list(design._filesets)
        filesets.extend(file.parent for file in files if file.parent is not None)
        candidates = [*design.libraries, design.defaultLibrary]
        candidates.extend(getattr(fileset, "_library", None) for fileset in filesets)
        candidates.extend(getattr(file, "_library", None) for file in files)
        libraries = {
            id(library): library for library in candidates if isinstance(library, Library) and library.name == name
        }
        if libraries:
            reference = next(iter(libraries.values()))
            expected = (Path(reference.path), reference.external)
            if any((Path(library.path), library.external) != expected for library in libraries.values()):
                raise ProjectError(f"Conflicting metadata for library '{name}'; refusing to update")
            if not any(library.name == name for library in design.libraries):
                design.add_library(reference)
        else:
            library = self._resolve_library(name)
            libraries[id(library)] = library
        for library in libraries.values():
            if path is not UNSET:
                library._path = new_path
            if external is not UNSET:
                library._external = external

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

    @_stable_read
    def target_names(self):
        return tuple(self._core.targets)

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
        return path

    def _compilation_identity(self, file):
        reference = _Reference(self, file)
        try:
            path = reference.path.resolve()
        except (OSError, RuntimeError):
            path = reference.path
        file_type = reference.file_type
        declared_unknown = reference.declared_file_type if file_type is None else None
        return path, file_type, declared_unknown, reference.library, reference.generated

    def _equivalent(self, first, second):
        """Compare properties after grouping by provisional path/type/library identity."""
        a, b = _Reference(self, first), _Reference(self, second)
        if self._compilation_identity(first) != self._compilation_identity(second):
            return False
        definitions = {} if a.file_type is None else self._context.file_types.get(a.file_type).properties
        return all(
            a.properties[name] == b.properties[name] for name, prop in definitions.items() if prop.affects_compilation
        )

    def _warn_duplicate_references(self):
        diagnostics = []
        buckets = {}
        for file in self._core.defaultDesign._files:
            buckets.setdefault(self._compilation_identity(file), []).append(file)
        for files in buckets.values():
            for index, first in enumerate(files):
                for second in files[index + 1 :]:
                    diagnostic = self._warn_duplicate_pair(first, second)
                    if diagnostic is not None:
                        diagnostics.append(diagnostic)
        return diagnostics

    def _warn_duplicate_pair(self, first, second):
        key = frozenset((first, second))
        if key in self._warned_duplicates or not _Reference(self, first).usage.intersection(
            _Reference(self, second).usage
        ):
            return
        if self._equivalent(first, second):
            self._warned_duplicates.add(key)
            return self._context.diagnostics.emit(
                "simplhdl.duplicate_reference",
                message=f"Equivalent overlapping file declarations: '{first}' and '{second}'",
                locations=[
                    DiagnosticLocation(
                        model_object=_Reference(self, file),
                        source_location=getattr(file, "_source_location", None),
                    )
                    for file in (first, second)
                ],
            )

    def _compilation_graph(self, usage=None, *, usages=None):
        """Project declaration constraints onto independently selected active references.

        One graph covers every usage, so every ordered union is a filtered
        view of the same acyclic plan rather than a new coalescing decision.
        """
        source = self._core.defaultDesign._files
        graph = nx.DiGraph()
        groups = {}
        representatives = {file: set() for file in source}
        node_usages = {}
        buckets = {}
        for file in source:
            identity = self._compilation_identity(file)
            for item in sorted(_Reference(self, file).usage):
                buckets.setdefault((identity, item), []).append(file)
            if not file.usedin:
                representatives[file].add(file)

        for (_, item), files in buckets.items():
            equivalent_groups = []
            for file in files:
                members = next((members for members in equivalent_groups if self._equivalent(members[0], file)), None)
                if members is None:
                    members = []
                    equivalent_groups.append(members)
                members.append(file)
            for members in equivalent_groups:
                # Prefer a declaration applicable to more usages; ties keep
                # declaration order. The choice remains provisional.
                representative = max(members, key=lambda file: len(set(file.usedin)))
                node_usages.setdefault(representative, set()).add(item)
                for file in members:
                    representatives[file].add(representative)
                    group = groups.setdefault(representative, [])
                    if file not in group:
                        group.append(file)

        for file in source:
            if file in node_usages:
                graph.add_node(file, usages=node_usages[file])
            elif not file.usedin:
                graph.add_node(file)
                groups[file] = [file]
        positions = {file: index for index, file in enumerate(source)}
        for first, second in source.edges:
            first_refs, second_refs = representatives[first], representatives[second]
            for a in sorted(first_refs, key=positions.get):
                for b in sorted(second_refs, key=positions.get):
                    # Ordering a coalesced reference against itself is redundant.
                    if a is b:
                        continue
                    graph.add_edge(a, b)
                    graph[a][b].setdefault("declarations", []).append((first, second))
        selected = {usage} if usage is not None else usages
        if selected is not None:
            for node in graph:
                graph.nodes[node]["selected"] = bool(set(selected).intersection(graph.nodes[node].get("usages", ())))
        return graph, groups

    def _validate_compilation_orders(self):
        graph, groups = self._compilation_graph()
        if not nx.is_directed_acyclic_graph(graph):
            return [self._report_compilation_cycle(graph, groups, "the ordered union")]
        return []

    def _report_compilation_cycle(self, graph, groups, selection):
        edges = nx.find_cycle(graph)
        locations = [
            DiagnosticLocation(
                model_object=_Reference(self, file), source_location=getattr(file, "_source_location", None)
            )
            for node, _ in edges
            for file in groups[node]
        ]
        declarations = [edge for first, second in edges for edge in graph[first][second]["declarations"]]
        locations.extend(self._fileset_dependency_locations(declarations))
        return self._context.diagnostics.emit(
            "simplhdl.model_validation",
            message=f"Contradictory compilation order for {selection}",
            locations=locations,
        )

    def _warn_compilation_overrides(self):
        graph, groups = self._compilation_graph()
        diagnostics = []
        for dependent, predecessor in graph.edges:
            key = (dependent, predecessor, dependent.order, predecessor.order)
            if dependent.order >= predecessor.order or key in self._warned_order_overrides:
                continue
            self._warned_order_overrides.add(key)
            locations = [
                DiagnosticLocation(
                    model_object=_Reference(self, file), source_location=getattr(file, "_source_location", None)
                )
                for node in (dependent, predecessor)
                for file in groups[node]
            ]
            locations.extend(self._fileset_dependency_locations(graph[dependent][predecessor]["declarations"]))
            diagnostics.append(
                self._context.diagnostics.emit(
                    "simplhdl.order_override",
                    message=f"File order override places '{dependent}' before dependency '{predecessor}'",
                    locations=locations,
                )
            )
        return diagnostics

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
        """Check a temporary legacy hook without holding the model lock across plugin code."""
        with self._lock:
            self.check_healthy()
        try:
            yield
        except BaseException:
            self.abort()
            raise

    @contextmanager
    def generation(self, *, debug=False):
        """Validate at stable Generator boundaries and before leaving generation."""
        state = {"debug": debug, "revision": 0, "validated_revision": None}
        with self._lock:
            previous = self._generation
            self._generation = state
        completed = False
        try:
            yield
            completed = True
        finally:
            with self._lock:
                try:
                    if completed:
                        self.check_healthy()
                        if not debug or state["validated_revision"] != state["revision"]:
                            self.validate()
                            self.check_healthy()
                finally:
                    self._generation = previous

    def generator_completed(self):
        with self._lock:
            self.check_healthy()
            state = self._generation
            if state is not None and state["debug"]:
                self.validate()
                self.check_healthy()
                state["validated_revision"] = state["revision"]

    @contextmanager
    def edit(self):
        with self._lock:
            if self._failed or self._context.diagnostics.failed:
                raise ProjectError("A failed project cannot be edited")
            outermost = not self._editing
            if outermost:
                self._editing = True
                self._edit_owner = get_ident()
            try:
                session = _EditSession()
                yield session
                if outermost and not self._failed and not self._context.diagnostics.failed:
                    session._result = self.prepare()
                    if self._generation is not None:
                        self._generation["revision"] += 1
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
        diagnostics = []
        try:
            for design in self._core._designs:
                design.validate_filesets()
            self._core.elaborate()
        except ProjectError as exc:
            self._failed = True
            diagnostics.append(
                self._context.diagnostics.emit(
                    "simplhdl.model_validation", message=str(exc), locations=self._validation_locations(exc), cause=exc
                )
            )
        return self._validation_result(diagnostics)

    def _validation_result(self, diagnostics):
        return ValidationResult(diagnostics, can_continue=not (self._failed or self._context.diagnostics.failed))

    def _validation_locations(self, exc):
        locations = []
        if isinstance(exc, ProjectCycleError):
            for obj in exc.objects:
                if isinstance(obj, CoreFileset):
                    locations.append(
                        DiagnosticLocation(
                            model_object=_Fileset(self, obj), source_location=getattr(obj, "_source_location", None)
                        )
                    )
                elif isinstance(obj, File):
                    locations.append(
                        DiagnosticLocation(
                            model_object=_Reference(self, obj), source_location=getattr(obj, "_source_location", None)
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
        return locations

    @_stable_read
    def validate(self):
        self._context.file_types._check_mapping_conflicts()
        diagnostics = []
        for message, locations in self._pending_diagnostics:
            diagnostics.append(
                self._context.diagnostics.emit("simplhdl.model_validation", message=message, locations=locations)
            )
        self._pending_diagnostics.clear()
        if self._failed or self._context.diagnostics.failed:
            return self._validation_result(diagnostics)
        try:
            # Hierarchies must be acyclic before preparation can traverse them.
            # File cycles can be diagnosed after preparation has recorded all
            # Fileset declarations contributing to their ordering edges.
            for design in self._core._designs:
                design.validate_filesets()
            self._core.elaborate()
            self._core.validate()
            diagnostics.extend(self._warn_duplicate_references())
            diagnostics.extend(self._validate_compilation_orders())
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
            diagnostics.extend(self._warn_compilation_overrides())
        except ProjectError as exc:
            diagnostics.append(
                self._context.diagnostics.emit(
                    "simplhdl.model_validation", message=str(exc), locations=self._validation_locations(exc)
                )
            )
        return self._validation_result(diagnostics)

    def check_healthy(self):
        self._context.check_diagnostics()
        if self._failed:
            raise ProjectError("A v1 project edit failed; the run cannot continue")

    def abort(self):
        """Immediately prevent further mutations, including in an already active edit."""
        self._failed = True

    @_stable_read
    def filesets(self):
        return tuple(_Fileset(self, item) for item in self._core.defaultDesign.filesets(order=FilesetOrder.HIERARCHY))

    @_stable_read
    def ordering(self, files):
        files = tuple(files)
        selected = {self._active_reference(reference): reference for reference in files}
        graph, groups = self._compilation_graph()

        def choices(node):
            if node in selected:
                return (selected[node],)
            return tuple(selected[item] for item in groups[node] if item in selected)

        result = []
        for dependent, predecessor in graph.edges:
            for first in choices(dependent):
                for second in choices(predecessor):
                    if first != second and (first, second) not in result:
                        result.append((first, second))
        return tuple(result)

    @_stable_read
    def _references_for_core_selection(self, files):
        """Adapt a temporary legacy selector to public active model references."""
        selected = set(files)
        return [reference for reference in self.files() if reference._file in selected]

    def _reference_for_core_inspection(self, file):
        """Adapt a core File for temporary inspection serialization."""
        return _Reference(self, file)

    @_stable_read
    def _core_files_for_inspection(self, references):
        """Adapt active public references for temporary core inspection selection."""
        files = []
        for reference in references:
            if not isinstance(reference, _Reference) or reference._project is not self or not reference.is_active:
                raise ValueError("Inspection selection requires active references from this project")
            files.append(reference._file)
        return tuple(files)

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
        usages = {usage} if isinstance(usage, str) else set(usage) if usage is not None else None
        if view == "active":
            graph, groups = self._compilation_graph(usages=usages)
            if not nx.is_directed_acyclic_graph(graph):
                self._report_compilation_cycle(graph, groups, "the ordered union")
                self._context.check_diagnostics()
            files = list(nx.topological_sort(graph))
            files.sort(reverse=True, key=lambda file: file.order)
            if order == "compile":
                files.reverse()
            references = [_Reference(self, file) for file in files if usages is None or graph.nodes[file]["selected"]]
        else:
            # Source inspection traverses declarations, not the coalesced
            # compile plan, so distinct original contexts remain visible.
            graph = self._core.defaultDesign._files
            files = list(nx.topological_sort(graph))
            files.sort(reverse=True, key=lambda file: file.order)
            if order == "compile":
                files.reverse()
            references = []
            for file in files:
                reference = _Reference(self, file)
                if reference.generated:
                    for source in self._sources_for_generated(reference._file):
                        if source not in references:
                            references.append(source)
                else:
                    self._remember_source(reference)
                    references.append(reference._file._v1_source_reference)
        return [
            reference
            for reference in references
            if generated is None or reference.generated == generated
            if view == "active" or usages is None or usages.intersection(reference.usage)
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
        _, groups = self._compilation_graph()
        diagnostics = []
        for file in positions:
            for declaration in groups.get(file, (file,)):
                for predecessor in getattr(declaration, "_v1_required_after", ()):
                    selected = [
                        candidate
                        for candidate in positions
                        if candidate is predecessor or predecessor in groups.get(candidate, ())
                    ]
                    if not selected:
                        message = f"Compile plan for '{file}' is missing required predecessor '{predecessor}'"
                    elif any(positions[candidate] > positions[file] for candidate in selected):
                        message = f"Compile plan places '{file}' before required predecessor '{predecessor}'"
                    else:
                        continue
                    diagnostics.append(
                        self._context.diagnostics.emit(
                            "simplhdl.model_validation",
                            message=message,
                            locations=[
                                DiagnosticLocation(model_object=_Reference(self, declaration)),
                                DiagnosticLocation(model_object=_Reference(self, predecessor)),
                            ],
                        )
                    )
        return self._validation_result(diagnostics)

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
        insert_after=None,
        insert_before=None,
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
        if insert_after is not None and insert_before is not None:
            raise ProjectError("Cannot insert an output both before and after a reference")
        placement = insert_after if insert_after is not None else insert_before
        anchor = self._active_reference(placement) if placement is not None else None
        if anchor is not None and (replaces is not None or anchor.parent is not fileset._fileset):
            raise ProjectError("Insertion anchor must belong to the output Fileset and cannot accompany replacement")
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
        file = (file_class or UnknownFile)(self._new_path(path), generated=True, _distinct_reference=True)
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
        if anchor is not None and insert_after is not None:
            graph = fileset._fileset._files
            incoming = list(graph.in_edges(anchor, data=True))
            graph.add_node(file)
            file.parent = fileset._fileset
            if order is None:
                file.order = anchor.order
            for predecessor, _, data in incoming:
                graph.remove_edge(predecessor, anchor)
                graph.add_edge(predecessor, file, **dict(data))
            graph.add_edge(file, anchor)
            fileset._fileset._roots = [file if item is anchor else item for item in fileset._fileset._roots]
        elif anchor is not None:
            fileset._fileset.insert_file_after(anchor, file)
        elif replaces is None:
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
        self._core.defaultDesign._compile_graph = self._compilation_graph
        return _Reference(self, file)
