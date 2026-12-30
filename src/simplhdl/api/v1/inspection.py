"""Reusable inspection of the public v1 Project Model.

An Inspector accepts a Project and, optionally, a selection of its active File References.
It renders shared Filesets once and constructs plotting graphs locally without modifying the model.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import networkx as nx
from rich.console import Console
from rich.style import Style
from rich.tree import Tree

if TYPE_CHECKING:
    from collections.abc import Sequence

    from . import FileReference, Fileset, Project


class Inspector:
    """Render a Project or a selected set of its active references.

    Selection membership is captured at construction; the references remain live model objects. Model edits do not
    occur during rendering. The plotting methods write ``files.png`` and ``filesets.png`` in the supplied directory.
    """

    def __init__(
        self, project: Project, *, files: Sequence[FileReference] | None = None, console: Console | None = None
    ):
        self.project = project
        self.files = tuple(project.files() if files is None else files)
        self.console = console if console is not None else Console()
        self.styles = {
            "fileset": Style(color="color(4)", reverse=True),
            "implementation": Style(color="color(2)"),
            "simulation": Style(color="color(3)"),
            "file": Style(color="default"),
        }

    def print_files(self) -> None:
        """Print selected active File References in their given order."""
        for file in self.files:
            suffix = " (generated)" if file.generated else ""
            self.console.print(f"{file.path}{suffix}")

    def print_source_files(self) -> None:
        """Print all original declarations, independently of the active-reference selection."""
        for file in self.project.files(view="source"):
            self.console.print(str(file.path))

    def print_source_view(self, *, force: bool = False) -> None:
        """Label and print original declarations when they differ from active references or are requested."""

        def fields(file):
            return (file.path, file.fileset, file.library, file.usage, file.file_type, file.generated, file.properties)

        source = self.project.files(view="source")
        active = self.project.files(view="active")
        try:
            differs = [fields(file) for file in source] != [fields(file) for file in active]
        except RecursionError:
            differs = True
        if force or differs:
            self.console.print("SOURCE FILES:")
            self.print_source_files()
            self.console.print("ACTIVE FILES:")

    def print_hooks(self) -> None:
        """Print the project's named hook commands."""
        self.console.print("HOOKS:")
        for name, value in self.project.hooks.items():
            self.console.print(f"  - {name}: {list(value)}")

    def print_libraries(self) -> None:
        """Print the project's library names."""
        self.console.print("LIBRARIES:")
        for library in self.project.libraries:
            self.console.print(f"  - {library.name}")

    def print_info(self, output_dir: str | Path | None = None, *, force_source: bool = False) -> None:
        """Print project metadata and selected Filesets, optionally writing their graphs.

        Original declarations are labeled separately when the source and active views differ or ``force_source`` is
        True. Only public Project Model queries are used; calling this method does not run a Flow or Generator.
        """
        self.console.print("PROJECTNAME")
        self.console.print(f"  - {self.project.name}")
        self.console.print()
        self.console.print("PART")
        self.console.print(f"  - {self.project.part}")
        self.console.print()
        self.console.print("TOPLEVELS")
        for top in self.project.top_levels:
            self.console.print(f"  - {top}")
        for heading, values in (
            ("PLUSARGS", self.project.plusargs),
            ("DEFINES", self.project.defines),
            ("PARAMETERS", self.project.parameters),
            ("GENERICS", self.project.generics),
        ):
            self.console.print()
            self.console.print(heading)
            for name, value in values.items():
                self.console.print(f"  - {name}: {value}")
        self.console.print()
        self.print_hooks()
        self.console.print()
        self.console.print("RESOURCES")
        for library in self.project.libraries:
            if library.external:
                self.console.print(f"  - {library.name}: {library.path}")
        self.console.print()
        self.print_libraries()
        self.console.print()
        self.print_source_view(force=force_source)
        self.print_filesets()
        if output_dir is not None:
            self.graphs(output_dir)

    def ordering(self) -> Sequence[tuple[FileReference, FileReference]]:
        """Return selected ordering pairs, including constraints from equivalent declarations."""
        return self.project.ordering(self.files)

    def print_filesets(self) -> None:
        """Print Fileset hierarchy and selected references; shared Filesets are visited once."""
        tree = Tree("FILESETS:")
        filesets = self.project.filesets()
        children = {dep for fileset in filesets for dep in fileset.dependencies}
        visited: set[Fileset] = set()

        def append(fileset: Fileset, parent: Tree) -> None:
            if fileset in visited:
                parent.add(f"{fileset.name} (shared)")
                return
            visited.add(fileset)
            node = parent.add(f"[bold]{fileset.name}[/bold] ({fileset.library})", style=self.styles["fileset"])
            for file in self.files:
                if file.fileset != fileset:
                    continue
                if "implementation" in file.usage and "simulation" not in file.usage:
                    style = self.styles["implementation"]
                elif "simulation" in file.usage and "implementation" not in file.usage:
                    style = self.styles["simulation"]
                else:
                    style = self.styles["file"]
                suffix = " (generated)" if file.generated else ""
                node.add(f"{file.path}{suffix}", style=style)
            for dependency in fileset.dependencies:
                append(dependency, node)

        for fileset in filesets:
            if fileset not in children:
                append(fileset, tree)
        self.console.print(tree)

    def graph_files(self, output_dir: str | Path) -> None:
        """Write a graph of the selected active references and their selected dependencies."""
        self._check_graph_destinations(output_dir, ("files.png",))
        import matplotlib
        import matplotlib.pyplot as plt

        graph = nx.DiGraph()
        graph.add_nodes_from(self.files)
        graph.add_edges_from(self.ordering())
        labels = {}
        for layer, nodes in enumerate(nx.topological_generations(graph)):
            for node in sorted(nodes, key=lambda item: item.fileset.name):
                graph.nodes[node]["layer"] = layer
                labels[node] = node.path.name
        parents = sorted({node.fileset for node in graph}, key=lambda item: item.name)
        cmap = matplotlib.colormaps["tab20"].resampled(len(parents))
        colors = {parent: cmap(index) for index, parent in enumerate(parents)}
        pos = nx.multipartite_layout(graph, subset_key="layer")
        pos = {node: (x * 4.0, y * 1.5) for node, (x, y) in pos.items()}
        fig = plt.figure(figsize=(25, 15))
        nx.draw_networkx(
            graph,
            pos=pos,
            labels=labels,
            node_color=[colors[node.fileset] for node in graph],
            node_size=3500,
            arrowsize=20,
            font_size=9,
        )
        plt.margins(0.15)
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        fig.savefig(output / "files.png", format="PNG", bbox_inches="tight")
        plt.close(fig)

    def graph_filesets(self, output_dir: str | Path) -> None:
        """Write a graph of Fileset dependencies without modifying the shared model."""
        self._check_graph_destinations(output_dir, ("filesets.png",))
        import matplotlib.pyplot as plt

        filesets = self.project.filesets()
        graph = nx.DiGraph()
        graph.add_nodes_from(filesets)
        graph.add_edges_from((fileset, dep) for fileset in filesets for dep in fileset.dependencies)
        labels = {}
        for layer, nodes in enumerate(nx.topological_generations(graph)):
            for node in nodes:
                graph.nodes[node]["layer"] = layer
                labels[node] = node.name
        pos = nx.multipartite_layout(graph, subset_key="layer")
        fig, ax = plt.subplots()
        nx.draw_networkx(graph, pos=pos, ax=ax, labels=labels, with_labels=False)
        ax.set_title("DAG layout in topological order")
        fig.tight_layout()
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        fig.savefig(output / "filesets.png", format="PNG")
        plt.close(fig)

    def graphs(self, output_dir: str | Path) -> None:
        """Write both graphs after checking their destinations against project inputs."""
        self._check_graph_destinations(output_dir, ("files.png", "filesets.png"))
        self.graph_files(output_dir)
        self.graph_filesets(output_dir)

    def _check_graph_destinations(self, output_dir: str | Path, names: tuple[str, ...]) -> None:
        references = [file for view in ("source", "active") for file in self.project.files(view=view)]
        for name in names:
            destination = Path(output_dir) / name
            for reference in references:
                source = reference.path
                same = destination.resolve() == source.resolve()
                if not same:
                    try:
                        same = os.path.samefile(destination, source)
                    except FileNotFoundError:
                        pass
                if same:
                    raise ValueError(f"Graph output '{destination}' would overwrite a project input '{source}'")
