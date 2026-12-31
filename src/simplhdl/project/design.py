from __future__ import annotations

import logging
from collections.abc import MutableSequence
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Type

import networkx as nx

from .files import filter_files
from ._guarded_settings import GuardedCell, SettingsCoordinator
from .project import ProjectCycleError
from .fileset import FileOrder, FilesetOrder

if TYPE_CHECKING:
    from .attributes import Library
    from .files import File
    from .fileset import Fileset
    from .project import Project

__all__ = ["Design"]

logger = logging.getLogger(__name__)


def _read_model(method):
    @wraps(method)
    def read(self, *args, **kwargs):
        with self._settings_coordinator.read():
            return method(self, *args, **kwargs)

    return read


def _write_model(method):
    @wraps(method)
    def write(self, *args, **kwargs):
        with self._settings_coordinator.write():
            return method(self, *args, **kwargs)

    return write


class Design:
    def __init__(self, name: str, **attributes) -> None:
        self._name = name
        self._project: Project | None = None
        self._filesets = nx.DiGraph()
        self._files = nx.DiGraph()
        self._settings_coordinator = SettingsCoordinator()
        self._toplevels = GuardedCell(self._settings_coordinator, [])
        self._libraries: dict[str, Library] = {}
        self._default_library: Library | None = None

    @property
    def name(self) -> str:
        return self._name

    @property
    @_read_model
    def defaultLibrary(self) -> Library | None:
        return self._default_library

    @defaultLibrary.setter
    @_write_model
    def defaultLibrary(self, library: Library) -> None:
        if library.name not in self._libraries:
            self.add_library(library)  # Ensure the library is added if it's new
        self._default_library = library

    @property
    def toplevels(self) -> MutableSequence[str]:
        return self._toplevels.value

    @toplevels.setter
    def toplevels(self, top: list[str] | str) -> None:
        if isinstance(top, str):
            self._toplevels.value = [top]
        elif isinstance(top, list) and type(top) is not list:
            self._toplevels.value = list(top)
        else:
            self._toplevels.value = top

    @property
    @_read_model
    def libraries(self) -> list[Library]:
        return list(self._libraries.values())

    @_read_model
    def files(
        self,
        type: Type[File] | tuple[Type[File], ...] | None = None,
        order: FileOrder = FileOrder.COMPILE,
        **filters,
    ) -> list[File]:
        """
        Retrieves files from the design, with optional filtering.
        If no arguments are provided, all files are returned.
        """
        # A v1 participant may supply a derived compile graph while the shared
        # declaration graph remains intact for edits and diagnostics.
        graph = self._compile_graph(filters.get("usedin"))[0] if hasattr(self, "_compile_graph") else self._files
        all_files = list(nx.topological_sort(graph))
        all_files.sort(reverse=True, key=lambda f: f.order)
        if hasattr(self, "_compile_graph") and filters.get("usedin") is not None:
            all_files = [file for file in all_files if graph.nodes[file]["selected"]]

        if type is None and not filters:
            file_collection = all_files
        else:
            file_collection = list(filter_files(all_files, file_type=type, **filters))
        if order == FileOrder.COMPILE:
            return list(reversed(file_collection))
        elif order == FileOrder.STRATA:
            raise NotImplementedError("FileOrder.STRATA not implemented yet")
        return file_collection

    @_read_model
    def filesets(self, order: FilesetOrder = FilesetOrder.COMPILE) -> list[File]:
        fs = list(nx.topological_sort(self._filesets))
        if order == FilesetOrder.HIERARCHY:
            return fs
        return list(reversed(fs))

    @property
    @_read_model
    def roots(self) -> list[Fileset]:
        graph = self._filesets
        return [n for n in graph.nodes() if graph.in_degree(n) == 0]

    @_write_model
    def add_fileset(self, fileset: Fileset) -> None:
        fileset._project = self._project
        self._filesets.add_node(fileset)

    @_write_model
    def add_toplevel(self, name: str, type: str = "") -> None:
        self.toplevels.append(name)

    @_write_model
    def add_library(self, library: Library) -> None:
        if library.name in self._libraries:
            # logger.warning(f'Library {library.name} already exists')
            return
        if not self._libraries:
            self._default_library = library
        self._libraries[library.name] = library

    @_read_model
    def validate_filesets(self) -> None:
        """Check hierarchy cycles before preparing file dependencies."""
        is_dag_fileset = nx.is_directed_acyclic_graph(self._filesets)
        logger.debug(f"Fileset DAG check: {is_dag_fileset}")
        if not is_dag_fileset:
            cycle_edges = nx.find_cycle(self._filesets)
            # Format the cycle into a human-readable string like "A -> C -> A"
            path = " -> ".join(str(u) for u, v in cycle_edges) + f" -> {cycle_edges[0][0]}"
            raise ProjectCycleError(f"Cyclic dependency found: {path}", tuple(u for u, _ in cycle_edges))

    @_read_model
    def validate(self) -> None:
        self.validate_filesets()
        is_dag_file = nx.is_directed_acyclic_graph(self._files)
        logger.debug(f"Files DAG check: {is_dag_file}")
        if not is_dag_file:
            cycle_edges = nx.find_cycle(self._files)
            # Format the cycle into a human-readable string like "A -> C -> A"
            path = " -> ".join(str(u) for u, v in cycle_edges) + f" -> {cycle_edges[0][0]}"
            raise ProjectCycleError(f"Cyclic dependency found: {path}", tuple(u for u, _ in cycle_edges))

    @_write_model
    def elaborate(self) -> None:
        """
        Establish file dependencies based on fileset relationships.

        For now all the root node files in the parent fileset is connected to
        the leaf node files in the child fileset.
        """
        for fileset in self.filesets(order=FilesetOrder.COMPILE):
            fileset.connect_files_to_parents()

    @_read_model
    def get_file(self, path: Path | str) -> File:
        if isinstance(path, str):
            path = Path(path).resolve()
        for file in self._files.nodes():
            if file.path.resolve() == path.resolve():
                return file
