"""Temporary v1 view of the existing Project Model, limited to the lifecycle slice.

Unsupported operations fail explicitly; this is not a second model or a legacy API guarantee.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType

import networkx as nx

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
        if any(not isinstance(item, _Reference) or item._project is not self._project for item in before):
            raise ProjectError("File reference does not belong to this project")
        registry = self._project._context.file_types
        if file_type is not None:
            file_type = str.__str__(file_type)
        if file_type is not None and file_type not in registry._types:
            raise ProjectError(f"Unregistered file type: {file_type}")
        default_usage = usage is None
        usage = registry.default_usage(file_type) if default_usage else _usage(usage)
        path = self._project._new_path(path)
        attributes = {"_distinct_reference": True}
        if order is not None:
            attributes["order"] = order
        if file_type is None:
            file = FileFactory.create(path, **attributes)
        else:
            file = (registry._core_class(file_type) or UnknownFile)(path, **attributes)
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
        file._source_location = source_location
        self._fileset.add_file(file)
        self._project._core.defaultDesign._compile_graph = self._project._compilation_graph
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
        self._warned_duplicates = set()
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
        return path

    def _compilation_identity(self, file):
        reference = _Reference(self, file)
        try:
            path = reference.path.resolve()
        except (OSError, RuntimeError):
            path = reference.path
        return path, reference.file_type, reference.library, reference.generated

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
        buckets = {}
        for file in self._core.defaultDesign._files:
            buckets.setdefault(self._compilation_identity(file), []).append(file)
        for files in buckets.values():
            for index, first in enumerate(files):
                for second in files[index + 1 :]:
                    self._warn_duplicate_pair(first, second)

    def _warn_duplicate_pair(self, first, second):
        key = frozenset((first, second))
        if key in self._warned_duplicates or not set(first.usedin).intersection(second.usedin):
            return
        if self._equivalent(first, second):
            self._warned_duplicates.add(key)
            self._context.diagnostics.emit(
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
        """Derive a compile plan without changing or losing declaration nodes."""
        source = self._core.defaultDesign._files
        graph = nx.DiGraph()
        groups = {}
        representatives = {}
        buckets = {}
        if usages is not None:
            # Overlap within the requested union is transitive. Keep each
            # declaration and every edge, including those outside the filter.
            for file in source:
                buckets.setdefault(self._compilation_identity(file), []).append(file)
            for files in buckets.values():
                if len(files) == 1:
                    file = files[0]
                    groups[file] = [file]
                    representatives[file] = file
                    continue
                overlaps = nx.Graph()
                overlaps.add_nodes_from(files)
                for index, first in enumerate(files):
                    for second in files[index + 1 :]:
                        if usages.intersection(first.usedin, second.usedin) and self._equivalent(first, second):
                            overlaps.add_edge(first, second)
                for component in nx.connected_components(overlaps):
                    members = [file for file in files if file in component]
                    representative = max(members, key=lambda file: len(usages.intersection(file.usedin)))
                    groups[representative] = members
                    representatives.update((file, representative) for file in members)
        else:
            for file in source:
                identity = self._compilation_identity(file)
                candidates = buckets.setdefault(identity, [])
                eligible = usage is None or usage in file.usedin
                representative = next(
                    (
                        candidate
                        for candidate in candidates
                        if eligible
                        and (
                            usage in candidate.usedin
                            if usage is not None
                            else set(candidate.usedin) == set(file.usedin)
                        )
                        and self._equivalent(candidate, file)
                    ),
                    file,
                )
                if representative is file:
                    candidates.append(file)
                groups.setdefault(representative, []).append(file)
                representatives[file] = representative
        for file in source:
            graph.add_node(representatives[file])
        for first, second in source.edges:
            a, b = representatives[first], representatives[second]
            if a is not b:
                graph.add_edge(a, b)
                graph[a][b].setdefault("declarations", []).append((first, second))
        return graph, groups

    def _validate_compilation_orders(self):
        files = self._core.defaultDesign._files
        usages = {usage for file in files for usage in file.usedin}
        selections = [(usage, None) for usage in (None, *sorted(usages))]
        if len(usages) > 1:
            selections.append((None, usages))
        for usage, selected in selections:
            graph, groups = self._compilation_graph(usage, usages=selected)
            if nx.is_directed_acyclic_graph(graph):
                continue
            self._report_compilation_cycle(graph, groups, f"usage {usage!r}" if usage else "the ordered union")
            return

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
        self._context.diagnostics.emit(
            "simplhdl.model_validation",
            message=f"Contradictory compilation order for {selection}",
            locations=locations,
        )

    def _warn_compilation_overrides(self):
        usages = {usage for file in self._core.defaultDesign._files for usage in file.usedin}
        selections = [(usage, None) for usage in (None, *sorted(usages))]
        if len(usages) > 1:
            selections.append((None, usages))
        for usage, selected in selections:
            graph, groups = self._compilation_graph(usage, usages=selected)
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
                self._context.diagnostics.emit(
                    "simplhdl.order_override",
                    message=f"File order override places '{dependent}' before dependency '{predecessor}'",
                    locations=locations,
                )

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
            self._warn_duplicate_references()
            self._validate_compilation_orders()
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
            self._warn_compilation_overrides()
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

    def files(self, *, view="active", usage=None, file_type=None, library=None, generated=None, order="compile"):
        if view != "active" or order != "compile":
            raise NotImplementedError("This v1 file query is not implemented")
        usages = {usage} if isinstance(usage, str) else set(usage) if usage is not None else None
        if usages is not None and usages:
            graph, groups = (
                self._compilation_graph(next(iter(usages)))
                if len(usages) == 1
                else self._compilation_graph(usages=usages)
            )
            # A subset of three or more configured usages can have a cycle
            # even when the full union and every single usage are acyclic.
            if not nx.is_directed_acyclic_graph(graph):
                self._report_compilation_cycle(graph, groups, f"usages {sorted(usages)!r}")
                self._context.check_diagnostics()
            files = list(nx.topological_sort(graph))
            files.sort(reverse=True, key=lambda file: file.order)
            files.reverse()
        else:
            files = self._core.defaultDesign.files()
        return [
            _Reference(self, file)
            for file in files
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
        file = UnknownFile(self._new_path(path), generated=True, _distinct_reference=True)
        fileset._fileset.add_file(file)
        self._core.defaultDesign._compile_graph = self._compilation_graph
        return _Reference(self, file)
