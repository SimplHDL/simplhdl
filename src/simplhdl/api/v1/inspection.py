"""Reusable inspection of the public v1 Project Model.

An Inspector accepts a Project and, optionally, a selection of its active File References.
It renders shared Filesets once and constructs plotting graphs locally without modifying the model.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import networkx as nx
from rich.cells import cell_len
from rich.console import Console
from rich.segment import Segments
from rich.style import Style
from rich.text import Text
from rich.tree import Tree

from ...utils import same_path

if TYPE_CHECKING:
    from collections.abc import Sequence

    from . import FileReference, Fileset, Project


_GRAPH_NAMES = ("files.png", "filesets.png")


class Inspector:
    """Render a Project or a selected set of its active references.

    Selection membership is captured at construction; the references remain live model objects. Model edits do not
    occur during rendering. The plotting methods write ``files.png`` and ``filesets.png`` in the supplied directory.
    Each graph destination must be distinct from the other standard graph destination, even when writing only one.
    Callers may supply known output paths that graph rendering must not overwrite via ``protected_outputs``.
    """

    def __init__(
        self,
        project: Project,
        *,
        files: Sequence[FileReference] | None = None,
        console: Console | None = None,
        protected_outputs: Sequence[str | Path] = (),
    ):
        self.project = project
        self.files = tuple(project.files() if files is None else files)
        self.console = console if console is not None else Console()
        self.protected_outputs = tuple(Path(path) for path in protected_outputs)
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
            self.console.print(Text(f"{file.path}{suffix}"), no_wrap=True, overflow="ignore", crop=False)

    def print_source_files(self) -> None:
        """Print all original declarations, independently of the active-reference selection."""
        for file in self.project.files(view="source"):
            self.console.print(Text(str(file.path)), no_wrap=True, overflow="ignore", crop=False)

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
            self.console.print(Text(f"  - {name}: {list(value)}"))

    def print_libraries(self) -> None:
        """Print the project's library names."""
        self.console.print("LIBRARIES:")
        for library in self.project.libraries:
            self.console.print(Text(f"  - {library.name}"))

    def print_info(self, output_dir: str | Path | None = None, *, force_source: bool = False) -> None:
        """Print project metadata and selected Filesets, optionally writing their graphs.

        Original declarations are labeled separately when the source and active views differ or ``force_source`` is
        True. Only public Project Model queries are used; calling this method does not run a Flow or Generator.
        """
        self.console.print("PROJECTNAME")
        self.console.print(Text(f"  - {self.project.name}"))
        self.console.print()
        self.console.print("PART")
        self.console.print(Text(f"  - {self.project.part}"))
        self.console.print()
        self.console.print("TOPLEVELS")
        for top in self.project.top_levels:
            self.console.print(Text(f"  - {top}"))
        for heading, values in (
            ("PLUSARGS", self.project.plusargs),
            ("DEFINES", self.project.defines),
            ("PARAMETERS", self.project.parameters),
            ("GENERICS", self.project.generics),
        ):
            self.console.print()
            self.console.print(heading)
            for name, value in values.items():
                self.console.print(Text(f"  - {name}: {value}"))
        self.console.print()
        self.print_hooks()
        self.console.print()
        self.console.print("RESOURCES")
        for library in self.project.libraries:
            if library.external:
                self.console.print(
                    Text(f"  - {library.name}: {library.path}"), no_wrap=True, overflow="ignore", crop=False
                )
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
        width = self.console.width

        def append(fileset: Fileset, parent: Tree, depth: int) -> None:
            nonlocal width
            if fileset in visited:
                label = f"{fileset.name} (shared)"
                width = max(width, 4 * depth + cell_len(label))
                parent.add(Text(label))
                return
            visited.add(fileset)
            library = fileset.library if fileset.library is not None else self.project.default_library
            label = Text(str(fileset.name), style="bold")
            label.append(f" ({library})")
            width = max(width, 4 * depth + cell_len(label.plain))
            node = parent.add(label, style=self.styles["fileset"])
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
                label = f"{file.path}{suffix}"
                width = max(width, 4 * (depth + 1) + cell_len(label))
                node.add(Text(label), style=style)
            for dependency in fileset.dependencies:
                append(dependency, node, depth + 1)

        for fileset in filesets:
            if fileset not in children:
                append(fileset, tree, 1)
        # Rich's tree renderer otherwise folds labels at the console width, inserting newlines into paths.
        rendered = self.console.render(tree, self.console.options.update(width=width))
        self.console.print(Segments(rendered), crop=False)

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
        destinations = [Path(output_dir) / name for name in names]
        for destination in destinations:
            for reference in references:
                source = reference.path
                if same_path(destination, source):
                    raise ValueError(f"Graph output '{destination}' would overwrite a project input '{source}'")
            other_graphs = (Path(output_dir) / name for name in _GRAPH_NAMES if name != destination.name)
            for other in (*self.protected_outputs, *other_graphs):
                if same_path(destination, other):
                    raise ValueError(f"Graph output '{destination}' would overwrite output '{other}'")
