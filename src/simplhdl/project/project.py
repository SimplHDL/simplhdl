from __future__ import annotations

import logging
from collections.abc import MutableMapping, MutableSequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path
    from .attributes import Target
    from .design import Design

__all__ = ["Project", "ProjectError"]

logger = logging.getLogger(__name__)


class ProjectError(Exception):
    pass


class ProjectCycleError(ProjectError):
    """A dependency cycle with its participating core model objects."""

    def __init__(self, message: str, objects: tuple[object, ...]) -> None:
        super().__init__(message)
        self.objects = objects


class _ProjectSingleton(type):
    """Keep one project instance until its state is explicitly reset."""

    def __call__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__call__(*args, **kwargs)
        return cls._instance


class Project(metaclass=_ProjectSingleton):
    _instance: Project | None = None

    def __init__(self, name: str, **attributes) -> None:
        from ._guarded_settings import GuardedCell, GuardedSettings, SettingsCoordinator
        from ._guarded_targets import GuardedTargets

        self._settings_coordinator = SettingsCoordinator()
        self._name = GuardedCell(self._settings_coordinator, name)
        self._designs: list[Design] = []
        self._part = GuardedCell(self._settings_coordinator, None)
        self._generics = GuardedSettings(self._settings_coordinator)
        self._parameters = GuardedSettings(self._settings_coordinator)
        self._defines = GuardedSettings(self._settings_coordinator)
        self._plusargs = GuardedSettings(self._settings_coordinator)
        self._hooks = GuardedSettings(self._settings_coordinator)
        self._targets = GuardedTargets(self._settings_coordinator)
        self._builddir = GuardedCell(self._settings_coordinator, None)

    @property
    def name(self) -> str:
        return self._name.value

    @name.setter
    def name(self, name: str) -> None:
        self._name.value = name

    @property
    def buildDir(self) -> Path | None:
        return self._builddir.value

    @buildDir.setter
    def buildDir(self, path: Path):
        self._builddir.value = path

    @property
    def defaultDesign(self) -> Design | None:
        with self._settings_coordinator.read():
            return self._designs[0] if self._designs else None

    @property
    def part(self) -> str | None:
        return self._part.value

    @part.setter
    def part(self, part: str) -> None:
        self._part.value = part

    @property
    def generics(self) -> MutableMapping[str, object]:
        return self._generics

    @property
    def parameters(self) -> MutableMapping[str, object]:
        return self._parameters

    @property
    def defines(self) -> MutableMapping[str, object]:
        return self._defines

    @property
    def plusargs(self) -> MutableMapping[str, object]:
        return self._plusargs

    @property
    def hooks(self) -> MutableMapping[str, MutableSequence[str]]:
        return self._hooks

    @property
    def targets(self) -> MutableMapping[str, Target]:
        return self._targets

    @property
    def defaultTarget(self) -> Target:
        try:
            return next(iter(self._targets.values()))
        except StopIteration:
            raise ProjectError("No target defined")

    def get_target(self, name: str) -> Target:
        try:
            return self._targets[name]
        except KeyError:
            raise ProjectError(f"Target '{name}' not found")

    def add_design(self, design: Design) -> None:
        with self._settings_coordinator.write():
            design._settings_coordinator.attach(self._settings_coordinator)
            design._project = self
            self._designs.append(design)

    def add_define(self, name: str, value: str) -> None:
        if name in self._defines:
            logger.warning(f"Define '{name}' already exists")
        else:
            self._defines[name] = value

    def add_parameter(self, name: str, value: str) -> None:
        if name in self._parameters:
            logger.warning(f"Parameter '{name}' already exists")
        else:
            self._parameters[name] = value

    def add_generic(self, name: str, value: str) -> None:
        if name in self._generics:
            logger.warning(f"Generic '{name}' already exists")
        else:
            self._generics[name] = value

    def add_plusarg(self, name: str, value: str) -> None:
        if name in self._plusargs:
            logger.warning(f"Plusarg '{name}' already exists")
        else:
            self._plusargs[name] = value

    def add_hook(self, name: str, command: str) -> None:
        try:
            self._hooks[name].append(command)
        except KeyError:
            self._hooks[name] = [command]

    def add_target(self, target: Target) -> None:
        with self._settings_coordinator.write():
            if target.name in self._targets:
                logger.warning(f"Ignore '{target.name}', target already exists")
            else:
                self._targets[target.name] = target

    def validate(self) -> None:
        for design in self._designs:
            design.validate()

    def elaborate(self) -> None:
        for design in self._designs:
            design.elaborate()
