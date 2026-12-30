from __future__ import annotations

import logging

from argparse import Namespace
from pathlib import Path
from typing import Dict, Set
from abc import ABCMeta, abstractmethod
from enum import Flag, auto

from ..api.v1 import Generator as V1Generator
from ..project.project import Project
from ..project.files import File, UsedIn
from ..project.fileset import FileOrder, Fileset
from ..utils import same_path

__all__ = ["FlowBase", "FlowError", "FlowTools", "FlowCategory"]


class _FlowLogHandler(logging.FileHandler):
    users: int


def _record_flow_failure(handler: _FlowLogHandler, exc: BaseException) -> None:
    record = logging.LogRecord(__name__, logging.ERROR, __file__, 0, str(exc), (), None)
    handler.handle(record)


class FlowBase(metaclass=ABCMeta):
    # None means the plugin has not declared a complete selection contract.
    supported_file_types: tuple[type[File], ...] | None = None
    usedin: UsedIn | None = None

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        self.name: str = name
        self.args: Namespace = args
        self.project: Project = project
        self.builddir: Path = builddir
        self.category: FlowCategory = FlowCategory.DEFAULT
        self.tools: Set = set()
        self.builddir.mkdir(parents=True, exist_ok=True)
        log_path = self.builddir / "simplhdl.log"
        self._check_output_destinations([log_path], "Flow log")
        root = logging.getLogger()
        self._log_handler: _FlowLogHandler | None = None
        for handler in root.handlers:
            if isinstance(handler, _FlowLogHandler) and same_path(Path(handler.baseFilename), log_path):
                handler.users += 1
                self._log_handler = handler
                return
        file = _FlowLogHandler(log_path, mode="w")
        file.setLevel(logging.NOTSET)
        file.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s:%(filename)s:%(lineno)d - %(message)s"))
        file.users = 1
        root.addHandler(file)
        self._log_handler = file

    def _protected_input_paths(self):
        project = self.project
        design = project.defaultDesign
        paths = [file.path for file in design.files()] if design is not None else []
        paths.extend(ref.path for ref in getattr(project, "_v1_source_references", ()))
        return paths

    def _check_output_destinations(self, destinations, description):
        paths = self._protected_input_paths()
        for destination in destinations:
            if any(same_path(destination, path) for path in paths):
                raise FlowError(f"{description} {destination} would overwrite a declared project source")

    def _close_log(self):
        handler = self._log_handler
        if handler is not None:
            self._log_handler = None
            handler.users -= 1
            if not handler.users:
                logging.getLogger().removeHandler(handler)
                handler.close()

    def _log_failure(self, exc: BaseException):
        if self._log_handler is not None:
            _record_flow_failure(self._log_handler, exc)

    @classmethod
    @abstractmethod
    def parse_args(self, parser) -> None:
        pass

    @abstractmethod
    def run(self) -> None:
        pass

    def accepts_file(self, file: File) -> bool:
        return (self.usedin is None or self.usedin in file.usedin) and (
            self.supported_file_types is None or isinstance(file, self.supported_file_types)
        )

    def get_files(
        self, fileset: Fileset | None = None, order: FileOrder = FileOrder.COMPILE, include_generated: bool = True
    ) -> list[File]:
        target = fileset if fileset is not None else self.project.defaultDesign
        if target is None:
            return []
        return [
            file
            for file in target.files(order=order)
            if self.accepts_file(file) and (include_generated or not file.generated)
        ]


class FlowTools(Flag):
    VCS = auto()
    QUESTASIM = auto()
    MODELSIM = auto()
    XCELIUM = auto()
    RIVIERAPRO = auto()
    XSIM = auto()
    VERILATOR = auto()
    ICARUS = auto()
    GHDL = auto()
    ISE = auto()
    VIVADO = auto()
    QUARTUS = auto()
    NCSIM = auto()
    UNKNOWN = auto()


class FlowCategory(Flag):
    DEFAULT = auto()
    SIMULATION = auto()
    IMPLEMENTATION = auto()


class FlowError(Exception):
    pass


def inspection_files(project, flow=None, generators=(), fileset=None, include_generator_inputs=False, file_types=None):
    """Select an inspection view using the same selectors as flow and generator plugins."""
    target = fileset if fileset is not None else project.defaultDesign
    if target is None:
        return []
    ordered = list(target.files(order=FileOrder.COMPILE))
    if flow is None:
        return ordered
    # Legacy plugins may already use get_files() for an unrelated API.
    # Without a declared contract, retain a conservative project view.
    if flow.supported_file_types is None:
        selected = {file for file in ordered if flow.usedin is None or flow.usedin in file.usedin}
    else:
        selected = set(flow.get_files(fileset))
    if include_generator_inputs:
        for generator in generators:
            if isinstance(generator, V1Generator):
                # Optional inspection hint only; it never controls whether a generator runs.
                try:
                    accepts = getattr(generator, "accepts_inspection_input", None)
                    input_type = getattr(generator, "inspection_input_type", None)
                except Exception as exc:
                    logging.getLogger(__name__).warning("Generator inspection is incomplete; ignoring hint: %s", exc)
                    selected.update(ordered)
                    continue
                if not callable(accepts) or (input_type is not None and file_types is None):
                    logging.getLogger(__name__).warning("Generator inspection is incomplete; showing all files")
                    selected.update(ordered)
                else:
                    try:
                        if input_type is not None:
                            input_types = (input_type,) if isinstance(input_type, str) else tuple(input_type)
                            if not input_types:
                                raise ValueError("Inspection type union must not be empty")
                            for kind in input_types:
                                file_types.get(kind)
                        matches = []
                        for file in ordered:
                            name = getattr(file, "_v1_file_type", type(file).__name__.lower())
                            if input_type is not None and name is not None:
                                file_types.get(name)
                            if input_type is not None and (
                                name is None or not any(file_types.is_kind_of(name, kind) for kind in input_types)
                            ):
                                matches.append((file, False))
                            else:
                                matches.append((file, accepts(file, flow)))
                        if any(not isinstance(accepted, bool) for _, accepted in matches):
                            raise ValueError("Inspection hint must return a boolean")
                    except Exception as exc:
                        logging.getLogger(__name__).warning(
                            "Generator inspection is incomplete; ignoring hint: %s", exc
                        )
                        selected.update(ordered)
                    else:
                        selected.update(file for file, accepted in matches if accepted)
            elif generator.supported_file_types is not None:
                selected.update(generator.get_files(flow, fileset))
    return [file for file in ordered if file in selected]


class FlowFactory:
    """
    Factory for creating flows
    """

    registry: Dict[str, FlowBase] = dict()

    @classmethod
    def register(cls, name: str, _class: FlowBase) -> None:
        if name in cls.registry:
            raise Exception(f"Flow {name} already exists.")
        cls.registry[name] = _class

    @classmethod
    def get_flow(cls, name: str, args: Namespace, project: Project, builddir: Path) -> "FlowBase":
        if name in cls.registry:
            root = logging.getLogger()
            previous = {handler: handler.users for handler in root.handlers if isinstance(handler, _FlowLogHandler)}
            try:
                return cls.registry[name](name, args, project, builddir)
            except BaseException as exc:
                for handler in list(root.handlers):
                    if not isinstance(handler, _FlowLogHandler) or handler.users <= previous.get(handler, 0):
                        continue
                    _record_flow_failure(handler, exc)
                    handler.users = previous.get(handler, 0)
                    if not handler.users:
                        root.removeHandler(handler)
                        handler.close()
                raise
        raise Exception(f"Couldn't find Flow named {name}")

    @classmethod
    def get_flows(cls) -> Dict[str, "FlowBase"]:
        return cls.registry
