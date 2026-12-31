from __future__ import annotations

from argparse import Namespace
from pathlib import Path

from ._guarded_settings import (
    GuardedCell,
    GuardedNamespace,
    SettingsCoordinator,
    _copy_value,
    _UnsafeLegacyValue,
    _validate_namespace_keys,
)
from .project import Project, ProjectError


class Library:
    def __init__(self, name: str, path: Path | None = None, external: bool = False) -> None:
        self._name: str = name
        self._path: Path | None = path
        self._external: bool = external
        self._project: Project = Project()

    @property
    def path(self) -> Path | str:
        if not self._path:
            return self._name
        return self._path.resolve()

    @property
    def name(self) -> str:
        return self._name

    @property
    def external(self) -> bool:
        return self._external

    def __str__(self) -> str:
        return self._name

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(name={self._name}, path={self._path}, external={self._external})"

    def __eq__(self, other):
        return isinstance(other, Library) and self.name == other.name and self.path == other.path


class Target:
    def __init__(self, name: str, args: Namespace | None = None, cwd: Path | None = None) -> None:
        self._settings_coordinator = SettingsCoordinator()
        self._name = GuardedCell(self._settings_coordinator, self._name_text(name))
        self._args = self._copy_args(args)
        self._cwd = GuardedCell(self._settings_coordinator, cwd or Path("."))

    @staticmethod
    def _name_text(name):
        if not isinstance(name, str):
            raise ProjectError("Target name must be text")
        return str.__str__(name)

    @staticmethod
    def _copy_args(args):
        if args is None:
            return None
        if not isinstance(args, Namespace):
            raise _UnsafeLegacyValue("Cannot safely represent Target arguments outside an argparse Namespace")
        values = _copy_value(vars(args))
        _validate_namespace_keys(values)
        return values

    @property
    def name(self) -> str:
        return self._name.value

    @name.setter
    def name(self, name: str) -> None:
        with self._settings_coordinator.write():
            self._name.value = self._name_text(name)

    @property
    def args(self) -> Namespace:
        with self._settings_coordinator.read():
            if self._args is None:
                raise FileNotFoundError(f"Target '{self.name}' has no arguments defined")
            return GuardedNamespace(self._settings_coordinator, self._args)

    @args.setter
    def args(self, args: Namespace) -> None:
        with self._settings_coordinator.write():
            self._args = self._copy_args(args)

    @property
    def cwd(self) -> Path:
        cwd = self._cwd.value
        if cwd is None:
            raise FileNotFoundError(f"Target '{self.name}' has no cwd defined")
        return cwd.resolve()

    @cwd.setter
    def cwd(self, path: Path) -> None:
        self._cwd.value = path
