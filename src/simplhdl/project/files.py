from __future__ import annotations

import logging
from collections.abc import MutableSequence
from contextlib import nullcontext
from copy import deepcopy
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Generator, Iterable, Type
from weakref import WeakValueDictionary

from ._guarded_settings import GuardedCell, GuardedSettings, SettingsCoordinator, _UnsafeLegacyValue

if TYPE_CHECKING:
    import networkx as nx

    from .attributes import Library
    from .fileset import Fileset

logger = logging.getLogger(__name__)


class UsedIn(str, Enum):
    SIMULATION = "simulation"
    IMPLEMENTATION = "implementation"


class FileOrder(float, Enum):
    EARLY = 25.0
    NORMAL = 50.0
    LATE = 75.0


class File:
    _cache = WeakValueDictionary()
    _default_usedin: list[str] = [UsedIn.SIMULATION, UsedIn.IMPLEMENTATION]
    _default_order: FileOrder = FileOrder.NORMAL
    _default_encrypt: bool = False
    _path_relative_to: Path | None = None

    def __getattribute__(self, name):
        if not name.startswith("_"):
            try:
                attributes = object.__getattribute__(self, "_extra_attributes")
            except AttributeError:
                pass
            else:
                try:
                    return attributes[name]
                except KeyError:
                    pass
        return object.__getattribute__(self, name)

    def __setattr__(self, name, value):
        if name.startswith("_") or hasattr(getattr(type(self), name, None), "__set__"):
            object.__setattr__(self, name, value)
            return
        try:
            attributes = object.__getattribute__(self, "_extra_attributes")
        except AttributeError:
            object.__setattr__(self, name, value)
        else:
            attributes[name] = value

    def __delattr__(self, name):
        if not name.startswith("_"):
            try:
                attributes = object.__getattribute__(self, "_extra_attributes")
            except AttributeError:
                pass
            else:
                if name in attributes:
                    del attributes[name]
                    return
        object.__delattr__(self, name)

    def __new__(cls, file: Path | str, **attributes) -> File:
        # A v1 declaration is a distinct use, even when another declaration
        # names the same physical path. Legacy construction keeps its cache.
        if attributes.get("_distinct_reference", False):
            instance = super().__new__(cls)
            try:
                path = Path(file).resolve()
            except (OSError, RuntimeError):
                return instance
            if path not in cls._cache:
                cls._cache[path] = instance
            return instance
        file = Path(file) if isinstance(file, str) else file
        if file.resolve() in cls._cache:
            return cls._cache[file.resolve()]

        instance = super().__new__(cls)
        cls._cache[file.resolve()] = instance
        return instance

    def __init__(self, file: Path | str, **attributes) -> None:
        if hasattr(self, "_initialized"):
            logger.debug(f"File {self._path} already initialized")
            return

        self._settings_coordinator = SettingsCoordinator()
        self._extra_attributes = GuardedSettings(self._settings_coordinator)
        for name in tuple(self.__dict__):
            if not name.startswith("_"):
                self._extra_attributes[name] = self.__dict__.pop(name)
        self._path: Path = Path(file) if isinstance(file, str) else file
        self._graph: nx.DiGraph[File] | None = None
        self._parent: Fileset | None = None
        self._usedin = GuardedCell(self._settings_coordinator, attributes.get("usedin", self._default_usedin))
        order = attributes.get("order", self._default_order)
        self._order = GuardedCell(self._settings_coordinator, float(order) if isinstance(order, FileOrder) else order)
        self._encrypt = GuardedCell(self._settings_coordinator, attributes.get("encrypt", self._default_encrypt))
        self._generated = GuardedCell(self._settings_coordinator, attributes.get("generated", False))
        self._parent_file: File | None = attributes.get("parent_file")
        self._initialized = True

    def __copy__(self):
        with self._settings_coordinator.read():
            result = object.__new__(type(self))
            result.__dict__ = self.__dict__.copy()
            result._settings_coordinator = SettingsCoordinator()
            result._settings_coordinator.attach(self._settings_coordinator)
            result._extra_attributes = GuardedSettings(result._settings_coordinator)
            result._extra_attributes._value = self._extra_attributes._snapshot()
            for name in ("_usedin", "_order", "_encrypt", "_generated", "_scope"):
                cell = getattr(self, name, None)
                if isinstance(cell, GuardedCell):
                    setattr(result, name, GuardedCell(result._settings_coordinator, cell._snapshot()))
            if hasattr(self, "_v1_properties"):
                result._v1_properties = deepcopy(self._v1_properties)
            return result

    @classmethod
    def set_path_relative_to(cls, path: Path | None) -> None:
        from .project import Project

        project = Project._instance
        guard = project._settings_coordinator.write() if project is not None else nullcontext()
        with guard:
            if path is not None:
                path = path.resolve()
            cls._path_relative_to = path

    @property
    def path(self) -> Path:
        with self._settings_coordinator.read():
            try:
                if self._path_relative_to is not None:
                    return self._path.resolve().relative_to(self._path_relative_to.resolve())
            except ValueError:
                pass
            return self._path.resolve()

    @property
    def parent(self) -> Fileset:
        with self._settings_coordinator.read():
            return self._parent

    @parent.setter
    def parent(self, parent: Fileset) -> None:
        if parent is not None:
            self._check_model_compatibility(parent.project._settings_coordinator)
        guard = parent.project._settings_coordinator.write() if parent is not None else nullcontext()
        with guard:
            with self._settings_coordinator.write():
                if parent is not None:
                    self._attach_model(parent.project._settings_coordinator)
                self._parent = parent

    def _check_model_compatibility(self, coordinator):
        current = self._settings_coordinator._target
        if current is not self._settings_coordinator and current is not coordinator._target:
            with self._settings_coordinator.write():
                raise _UnsafeLegacyValue("File reference belongs to another Project Model")

    def _attach_model(self, coordinator):
        seen = set()
        chain = []
        target = coordinator._target
        file = self
        while file is not None and id(file) not in seen:
            seen.add(id(file))
            current = file._settings_coordinator._target
            if current is not file._settings_coordinator and current is not target:
                raise _UnsafeLegacyValue("File reference belongs to another Project Model")
            chain.append(file)
            file = file._parent_file
        for file in chain:
            file._settings_coordinator.attach(coordinator)

    @property
    def usedin(self) -> MutableSequence[str]:
        return self._usedin.value

    @usedin.setter
    def usedin(self, usedin: list[str]) -> None:
        if isinstance(usedin, MutableSequence):
            self._usedin.value = usedin
        else:
            self._usedin.value = [usedin]

    @property
    def encrypt(self) -> bool:
        return self._encrypt.value

    @encrypt.setter
    def encrypt(self, encrypt: bool) -> None:
        self._encrypt.value = encrypt

    @property
    def order(self) -> float:
        return self._order.value

    @order.setter
    def order(self, order: float) -> None:
        self._order.value = float(order) if isinstance(order, FileOrder) else order

    @property
    def generated(self) -> bool:
        return self._generated.value

    @generated.setter
    def generated(self, generated: bool) -> None:
        self._generated.value = generated

    @property
    def parent_file(self) -> File | None:
        with self._settings_coordinator.read():
            return self._parent_file

    @parent_file.setter
    def parent_file(self, file: File | None) -> None:
        coordinator = self._settings_coordinator
        if file is not None and file._settings_coordinator._target is not file._settings_coordinator:
            self._check_model_compatibility(file._settings_coordinator)
            coordinator = file._settings_coordinator
        with coordinator.write():
            with self._settings_coordinator.write():
                if file is not None:
                    if self._settings_coordinator._target is not self._settings_coordinator:
                        file._attach_model(self._settings_coordinator)
                    elif file._settings_coordinator._target is not file._settings_coordinator:
                        self._attach_model(file._settings_coordinator)
                self._parent_file = file

    def __str__(self) -> str:
        with self._settings_coordinator.read():
            return str(self._path)

    def __repr__(self) -> str:
        with self._settings_coordinator.read():
            if self._parent is None:
                parent_name = None
            else:
                parent_name = self._parent.name
            return f"{self.__class__.__name__}(path={self._path}, parent={parent_name})"


FileClass = Type[File]


def filter_files(
    files: Iterable[File],
    file_type: Type[File] | tuple[Type[File], ...] | None = None,
    **filters,
) -> Generator[File, None, None]:
    """
    Filters a sequence of files based on type and arbitrary attributes.

    Args:
        files: An iterable of `File` objects to filter.
        file_type: A file class or a tuple of file classes to filter by.
        **filters: Arbitrary keyword arguments to filter on file attributes.
                   For most attributes, an exact match is performed.
                   For the 'usedin' attribute, a membership check is performed
                   (i.e., it checks if the value is `in` the file's `usedin` list).

    Yields:
        A generator of `File` objects that match the filter criteria.
    """
    for file in files:
        # Check file type
        if file_type is not None and not isinstance(file, file_type):
            continue

        # Check other attributes from filters
        all_filters_match = True
        for key, value in filters.items():
            if not hasattr(file, key):
                all_filters_match = False
                break
            if key == "usedin":  # Special case for membership check
                if value not in getattr(file, key):
                    all_filters_match = False
                    break
            elif getattr(file, key) != value:
                all_filters_match = False
                break

        if all_filters_match:
            yield file


class FileFactory:
    _registered_types: dict[str, type[File]] = {}
    _registered_extensions: dict[str, type[File]] = {}

    @classmethod
    def register(cls, extension: str | list[str] = list()) -> Callable[[FileClass], FileClass]:
        """
        The decorator factory. It takes the extension argument and returns
        the actual decorator function.
        """
        if isinstance(extension, str):
            extensions = [extension]
        else:
            extensions = extension

        def decorator(file_class: FileClass) -> FileClass:
            """
            The actual decorator. It registers the class and returns it unmodified.
            """
            for ext in extensions:
                if ext in cls._registered_extensions:
                    raise ValueError(
                        f"Extension '{ext}' already registered by {cls._registered_extensions[ext].__name__}"
                    )
                # Register the class with its normalized extension
                cls._registered_extensions[ext] = file_class
                logger.debug(f"Registered {file_class.__name__} for extension '{ext}'")

            class_name = file_class.__name__.lower()
            if class_name in cls._registered_types:
                raise ValueError(f"Class '{class_name}' already registered.")
            # Register the class with its class name
            cls._registered_types[class_name] = file_class
            return file_class

        return decorator

    @classmethod
    def create(cls, file: Path, type: str | None = None, **attributes) -> File:
        filename_lower = file.name.lower()
        if type is None:
            type = ""
        type_lower = type.lower()

        # If type is not None, we lookup registered type
        # Else we lookup extension
        if type_lower and type_lower in cls._registered_types:
            file_class = cls._registered_types[type_lower]
            return file_class(file, **attributes)
        else:
            # Sort extensions by length, descending, to find the longest match first.
            # This handles cases like '.step.tcl' before '.tcl'.
            sorted_extensions = sorted(cls._registered_extensions.keys(), key=len, reverse=True)

            for ext in sorted_extensions:
                if filename_lower.endswith(ext):
                    file_class = cls._registered_extensions[ext]
                    return file_class(file, **attributes)

        return UnknownFile(file, **attributes)


@FileFactory.register()
class UnknownFile(File): ...


class HdlFile(File):
    """Represents a Hardware Description Language (HDL) source file.

    This class serves as a base for specific HDL file types like Verilog or VHDL.
    It manages common attributes applicable to HDL source files.
    """

    _default_encrypt = True

    def __init__(self, file: Path, **attributes) -> None:
        """Initializes the HdlFile instance.

        Args:
            file: The path to the HDL file.
            **attributes: A dictionary of attributes for the file.

        Attributes:
            usedin: A list of strings specifying the contexts where the file is used.
                Defaults to `['simulation', 'implementation']`.
            encrypt: A boolean indicating whether the file should be encrypted.
                Defaults to `True`.
            library: The HDL library this file belongs to. Defaults to `None`.
        """
        if hasattr(self, "_initialized"):
            return
        super().__init__(file, **attributes)
        self._library: Library = attributes.get("library", None)

    @property
    def library(self) -> Library:
        with self._settings_coordinator.read():
            if not self._library:
                return self.parent.library
            return self._library

    def __repr__(self) -> str:
        with self._settings_coordinator.read():
            if self._parent is None:
                parent_name = None
            else:
                parent_name = self._parent.name
            return f"{self.__class__.__name__}(path={self._path}, parent={parent_name}, library={self._library})"


@FileFactory.register(extension=".sv")
class SystemVerilogFile(HdlFile): ...


@FileFactory.register(extension=".svp")
class SystemVerilogEncryptedFile(HdlFile): ...


@FileFactory.register(extension=".v")
class VerilogFile(HdlFile): ...


@FileFactory.register(extension=".vp")
class VerilogEncryptedFile(HdlFile): ...


@FileFactory.register(extension=[".vh", ".svh"])
class VerilogIncludeFile(HdlFile):
    @property
    def includeDir(self) -> Path:
        return self.path.parent


@FileFactory.register(extension=[".vhp", ".svhp"])
class VerilogIncludeEncryptedFile(HdlFile): ...


@FileFactory.register(extension=[".vhd", ".vhdl"])
class VhdlFile(HdlFile): ...


class ImplementationFile(File):
    _default_usedin = [UsedIn.IMPLEMENTATION]


class ConstraintFile(ImplementationFile):
    _default_scope: str | None = None

    def __init__(self, file: Path, **attributes) -> None:
        if hasattr(self, "_initialized"):
            return
        super().__init__(file, **attributes)
        self._scope = GuardedCell(self._settings_coordinator, attributes.get("scope", self._default_scope))

    @property
    def scope(self) -> str | None:
        return self._scope.value

    @scope.setter
    def scope(self, scope: str | None) -> None:
        self._scope.value = scope


class SimulationFile(File):
    _default_usedin = [UsedIn.SIMULATION]


class IPSpecificationFile(File): ...


class MemoryFile(File): ...


@FileFactory.register(extension=".sdc")
class SdcFile(ConstraintFile): ...


@FileFactory.register(extension=[".edn", ".edif"])
class EdifFile(ImplementationFile): ...


@FileFactory.register(extension=[".c", ".s"])
class CFile(File): ...


@FileFactory.register(extension=".h")
class CHeaderFile(File): ...


class SystemCFile(File): ...


@FileFactory.register(extension=".cpp")
class CppFile(File): ...


@FileFactory.register(extension=".py")
class CocotbPythonFile(SimulationFile): ...


@FileFactory.register(extension=".qsf")
class QuartusQsfFile(ImplementationFile): ...


@FileFactory.register(extension=".qip")
class QuartusQipFile(ImplementationFile): ...


@FileFactory.register(extension=".qsys")
class QuartusQsysFile(IPSpecificationFile): ...


@FileFactory.register(extension=".qsys.zip")
class QuartusQsysZipFile(IPSpecificationFile): ...


@FileFactory.register(extension=".ip")
class QuartusIpFile(IPSpecificationFile): ...


@FileFactory.register(extension=".ip.zip")
class QuartusIpZipFile(IPSpecificationFile): ...


@FileFactory.register(extension=".ipx")
class QuartusIpxFile(IPSpecificationFile): ...


@FileFactory.register(extension=".source.tcl")
class QuartusSourceTclFile(ImplementationFile): ...


@FileFactory.register(extension="quartus.ini")
class QuartusIniFile(ImplementationFile): ...


@FileFactory.register(extension=".stp")
class QuartusStpFile(ImplementationFile): ...


@FileFactory.register(extension=".xdc")
class VivadoXdcFile(ConstraintFile): ...


@FileFactory.register(extension=".dcp")
class VivadoDcpFile(ImplementationFile): ...


@FileFactory.register(extension=".xci")
class VivadoXciFile(IPSpecificationFile): ...


@FileFactory.register(extension=".xcix")
class VivadoXcixFile(IPSpecificationFile): ...


@FileFactory.register(extension=".bd")
class VivadoBdFile(IPSpecificationFile): ...


@FileFactory.register(extension=".bd.tcl")
class VivadoBdTclFile(IPSpecificationFile): ...


@FileFactory.register(extension=".steps.tcl")
class VivadoStepFile(ImplementationFile): ...


@FileFactory.register(extension=".sbt")
class ChiselBuildFile(File): ...


class HdlSearchPath(VerilogIncludeFile):
    @property
    def includeDir(self) -> Path:
        return self.path


@FileFactory.register(extension=".hex")
class MemoryHexFile(MemoryFile): ...


@FileFactory.register(extension=".mif")
class MemoryInitFile(MemoryFile): ...


@FileFactory.register(extension="modelsim.ini")
class ModelsimIniFile(SimulationFile): ...


@FileFactory.register(extension=".rdl")
class SystemRdlFile(File): ...


@FileFactory.register(extension=".tcl")
class TclFile(File): ...


@FileFactory.register(extension=".j2")
class Jinja2File(File): ...
