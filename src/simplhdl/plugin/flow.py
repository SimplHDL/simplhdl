from __future__ import annotations

import logging
import os
from io import StringIO
from inspect import getattr_static

from argparse import Namespace
from pathlib import Path
from typing import Dict, Set
from abc import ABCMeta, abstractmethod
from enum import Flag, auto

from ..api.v1 import Generator as V1Generator
from ..api.v1 import FlowInfo
from ..project.project import Project
from ..project.files import File, UnknownFile, UsedIn
from ..project.fileset import FileOrder, Fileset
from ..utils import same_path

__all__ = ["FlowBase", "FlowError", "FlowTools", "FlowCategory"]


class _FlowLogHandler(logging.FileHandler):
    users: int


class _BufferedFlowLogHandler(_FlowLogHandler):
    """Capture a Flow log without opening its eventual destination."""

    deferred = True

    def __init__(self, path):
        logging.StreamHandler.__init__(self, StringIO())
        self.baseFilename = str(path.resolve())
        self.mode = "w"
        self.encoding = "utf-8"
        self.errors = None
        self.delay = False
        self.users = 1
        self.setLevel(logging.NOTSET)
        self.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s:%(filename)s:%(lineno)d - %(message)s"))


def _acquire_buffered_flow_log(log_path):
    root = logging.getLogger()
    if any(
        isinstance(handler, _FlowLogHandler) and same_path(Path(handler.baseFilename), log_path)
        for handler in root.handlers
    ):
        raise FlowError(f"Flow log is already active: {log_path}")
    handler = _BufferedFlowLogHandler(log_path)
    root.addHandler(handler)
    return handler


def _publish_buffered_flow_log(buffer, inherited_fd=None):
    buffer.acquire()
    try:
        if buffer.users != 1:
            raise FlowError(f"Flow log is still in use: {buffer.baseFilename}")
        previous = buffer.stream
        stream = (
            open(buffer.baseFilename, mode="w", encoding=buffer.encoding)
            if inherited_fd is None
            else os.fdopen(os.dup(inherited_fd), "a", encoding=buffer.encoding)
        )
        try:
            stream.write(previous.getvalue())
            stream.flush()
        except Exception:
            stream.close()
            raise
        buffer.stream = stream
        if inherited_fd is not None:
            buffer.mode = "a"
        buffer.deferred = False
        previous.close()
        return buffer
    finally:
        buffer.release()


def _abandon_buffered_flow_log(buffer):
    logging.getLogger().removeHandler(buffer)
    buffer.users = 0
    buffer.close()


def _record_flow_failure(handler: _FlowLogHandler, exc: BaseException) -> None:
    record = logging.LogRecord(__name__, logging.ERROR, __file__, 0, str(exc), (), None)
    handler.handle(record)


def _check_input_collisions(destinations, paths, description):
    for destination in destinations:
        if any(same_path(destination, path) for path in paths):
            raise FlowError(f"{description} {destination} would overwrite a declared project source")


def _acquire_flow_log(log_path, inherited_fd=None):
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(handler, _FlowLogHandler) and same_path(Path(handler.baseFilename), log_path):
            if inherited_fd is not None:
                if getattr(handler, "deferred", False):
                    raise FlowError(f"Flow log has not been acquired: {log_path}")
                current, held = os.fstat(handler.stream.fileno()), os.fstat(inherited_fd)
                if (current.st_dev, current.st_ino) != (held.st_dev, held.st_ino):
                    raise FlowError("Session Flow log identity changed before acquisition")
            handler.users += 1
            return handler
    # FileHandler normalizes '..' lexically; resolve only the log path so symlinked roots keep filesystem semantics.
    if inherited_fd is None:
        handler = _FlowLogHandler(log_path.resolve(), mode="w")
    else:
        handler = _FlowLogHandler.__new__(_FlowLogHandler)
        logging.StreamHandler.__init__(handler, os.fdopen(os.dup(inherited_fd), "a", encoding="utf-8"))
        handler.baseFilename = str(log_path.resolve())
        handler.mode = "a"
        handler.encoding = "utf-8"
        handler.errors = None
        handler.delay = False
    handler.setLevel(logging.NOTSET)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s:%(filename)s:%(lineno)d - %(message)s"))
    handler.users = 1
    root.addHandler(handler)
    return handler


def _release_flow_log(handler):
    if handler.users <= 0:
        return
    handler.users -= 1
    if not handler.users:
        logging.getLogger().removeHandler(handler)
        handler.close()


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
        self._log_handler: _FlowLogHandler | None = _acquire_flow_log(log_path)

    def _protected_input_paths(self):
        project = self.project
        design = project.defaultDesign
        paths = [file.path for file in design.files()] if design is not None else []
        paths.extend(ref.path for ref in getattr(project, "_v1_source_references", ()))
        return paths

    def _check_output_destinations(self, destinations, description):
        _check_input_collisions(destinations, self._protected_input_paths(), description)

    def _close_log(self):
        handler = self._log_handler
        if handler is not None:
            self._log_handler = None
            _release_flow_log(handler)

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


def inspection_selection(
    project,
    flow=None,
    generators=(),
    fileset=None,
    include_generator_inputs=False,
    file_types=None,
    *,
    flow_files=None,
    warn=True,
):
    """Return the selected files and whether all relevant selectors were available."""
    target = fileset if fileset is not None else project.defaultDesign
    if target is None:
        return [], True
    ordered = list(target.files(order=FileOrder.COMPILE))
    if flow is None:
        return ordered, True
    v1_flow = isinstance(flow, FlowInfo)
    complete = flow_files is not None if v1_flow else flow.supported_file_types is not None

    def incomplete(generator, reason):
        nonlocal complete
        complete = False
        if warn:
            logging.getLogger(__name__).warning(
                "Generator '%s' %s; displaying a conservative view that may be incomplete and may contain "
                "possible inputs that may not be selected by the Flow",
                generator.__name__,
                reason,
            )
        selected.update(ordered)

    # Legacy plugins may already use get_files() for an unrelated API.
    # Without a declared contract, retain a conservative project view.
    if v1_flow:
        # A description alone is not a declaration of the files that Flow consumes.
        if flow_files is None and warn:
            logging.getLogger(__name__).warning(
                "V1 Flow file selection is not declared; displaying a conservative view that may be incomplete "
                "and may contain possible inputs that may not be selected by the Flow"
            )
        selected = set(ordered if flow_files is None else flow_files)
    elif flow.supported_file_types is None:
        selected = {file for file in ordered if flow.usedin is None or flow.usedin in file.usedin}
    else:
        selected = set(flow.get_files(fileset))
    if include_generator_inputs:
        for generator in generators:
            if not isinstance(generator, type):
                generator = type(generator)
            if isinstance(generator, type):
                # Read only class metadata here: inspection must not instantiate Generators.
                hint = getattr_static(generator, "inspection_applies", None)
                has_static_hint = isinstance(hint, (staticmethod, classmethod))
                if hint is not None and not has_static_hint:
                    incomplete(generator, "has an unevaluated inspection hint")
                    continue
                if has_static_hint:
                    description = (
                        flow
                        if v1_flow
                        else FlowInfo(
                            categories={
                                category.name.lower() for category in FlowCategory if category in flow.category
                            },
                            tools={getattr(tool, "name", str(tool)).lower() for tool in flow.tools},
                            build_dir=flow.builddir,
                        )
                    )
                    try:
                        applies = generator.inspection_applies(description)
                    except Exception:
                        applies = None
                    if not isinstance(applies, bool):
                        incomplete(generator, "has an unusable inspection hint")
                        continue
                    if not applies:
                        continue
                elif getattr_static(generator, "accepts_inspection_input", None) is not None:
                    incomplete(generator, "has an unevaluated inspection hint")
                    continue
                elif issubclass(generator, V1Generator):
                    incomplete(generator, "has no safe static inspection hint")
                    continue
                else:
                    # Legacy custom selectors can widen the advertised type set.
                    from .generator import GeneratorBase

                    if issubclass(generator, GeneratorBase) and (
                        getattr_static(generator, "accepts_file") is not getattr_static(GeneratorBase, "accepts_file")
                        or getattr_static(generator, "get_files") is not getattr_static(GeneratorBase, "get_files")
                    ):
                        incomplete(generator, "has an unevaluated inspection selector")
                        continue
                input_type = getattr_static(generator, "inspection_input_type", None)
                if input_type is not None:
                    try:
                        if file_types is None:
                            raise ValueError("File type registry is unavailable")
                        input_types = (input_type,) if isinstance(input_type, str) else tuple(input_type)
                        if not input_types or not all(isinstance(item, str) for item in input_types):
                            raise ValueError("Invalid inspection input types")
                        for item in input_types:
                            file_types.get(item)
                        matches = []
                        for file in ordered:
                            name = getattr(file, "_v1_file_type", type(file).__name__.lower())
                            if name is None or (isinstance(file, UnknownFile) and name == "unknownfile"):
                                continue
                            file_types.get(name)
                            if any(file_types.is_kind_of(name, item) for item in input_types):
                                matches.append(file)
                    except Exception:
                        incomplete(generator, "has an unusable inspection type hint")
                        continue
                else:
                    types = getattr_static(generator, "supported_file_types", None)
                    if isinstance(types, type):
                        types = (types,)
                    if not isinstance(types, tuple) or not all(isinstance(item, type) for item in types):
                        incomplete(generator, "has no static inspection hint")
                        continue
                    matches = [file for file in ordered if isinstance(file, types)]
                if issubclass(generator, V1Generator):
                    purposes = description.categories & {"simulation", "implementation"}
                    selected.update(file for file in matches if not purposes or purposes.intersection(file.usedin))
                    continue
                if v1_flow:
                    purposes = flow.categories & {"simulation", "implementation"}
                    generator_usage = getattr_static(generator, "usedin", None)
                    if generator_usage is not None and not isinstance(generator_usage, str):
                        incomplete(generator, "has an unusable inspection usage hint")
                        continue
                    selected.update(
                        file
                        for file in matches
                        if (not purposes or purposes.intersection(file.usedin))
                        and (generator_usage is None or generator_usage in file.usedin)
                    )
                    continue
                usage = flow.usedin
                if usage is None and flow.category == FlowCategory.SIMULATION:
                    usage = UsedIn.SIMULATION
                elif usage is None and flow.category == FlowCategory.IMPLEMENTATION:
                    usage = UsedIn.IMPLEMENTATION
                generator_usage = getattr_static(generator, "usedin", None)
                if generator_usage is not None and not isinstance(generator_usage, str):
                    incomplete(generator, "has an unusable inspection usage hint")
                    continue
                selected.update(
                    file
                    for file in matches
                    if (usage is None or usage in file.usedin)
                    and (generator_usage is None or generator_usage in file.usedin)
                )
    return [file for file in ordered if file in selected], complete


def inspection_files(
    project, flow=None, generators=(), fileset=None, include_generator_inputs=False, file_types=None, *, flow_files=None
):
    """Select an inspection view using the same selectors as flow and generator plugins."""
    selected, _ = inspection_selection(
        project, flow, generators, fileset, include_generator_inputs, file_types, flow_files=flow_files
    )
    return selected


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
