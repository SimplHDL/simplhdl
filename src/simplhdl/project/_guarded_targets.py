"""Temporary coordination for legacy and v1 Target references."""

from __future__ import annotations

from collections.abc import MutableMapping
from pathlib import PurePath

from ._guarded_settings import _GuardedValue, _UnsafeLegacyValue, _copy_value, _expose
from .attributes import Target as LegacyTarget


class GuardedTargets(MutableMapping):
    def __init__(self, coordinator):
        self._coordinator = coordinator
        self._values = {}

    def __getitem__(self, key):
        with self._coordinator.read():
            return _expose(self._coordinator, self._values[key])

    def __setitem__(self, key, value):
        from ..api.v1._target import Target as V1Target

        with self._coordinator.write():
            key = _copy_value(key)
            if (
                isinstance(value, _GuardedValue)
                and value._coordinator is self._coordinator
                and key in self._values
                and self._values[key] is value._value
            ):
                return
            if type(value) is LegacyTarget:
                current = value._settings_coordinator._target
                target_root = self._coordinator._target
                if current is not value._settings_coordinator and current is not target_root:
                    raise _UnsafeLegacyValue("Target belongs to another Project Model")
                value._settings_coordinator.attach(self._coordinator)
                target = value
            elif type(value) is V1Target:
                name, flow, args, cwd = _copy_value((value.name, value.flow, value.args, value.cwd))
                if (
                    not isinstance(name, str)
                    or not isinstance(flow, str)
                    or type(args) is not tuple
                    or any(not isinstance(arg, str) for arg in args)
                    or not isinstance(cwd, PurePath)
                ):
                    raise _UnsafeLegacyValue("Cannot safely isolate malformed v1 Target values")
                target = V1Target(name, flow, args, cwd)
            else:
                target = _copy_value(value)
            self._values[key] = target

    def __delitem__(self, key):
        with self._coordinator.write():
            del self._values[key]

    def __iter__(self):
        with self._coordinator.read():
            return iter(tuple(self._values))

    def __len__(self):
        with self._coordinator.read():
            return len(self._values)

    def copy(self):
        with self._coordinator.read():
            return {key: _expose(self._coordinator, value) for key, value in self._values.items()}

    def update(self, *args, **kwargs):
        with self._coordinator.write():
            for key, value in dict(*args, **kwargs).items():
                self[key] = value

    def clear(self):
        with self._coordinator.write():
            self._values.clear()

    def pop(self, key, *default):
        with self._coordinator.write():
            return _expose(self._coordinator, self._values.pop(key, *default))

    def popitem(self):
        with self._coordinator.write():
            key, value = self._values.popitem()
            return key, _expose(self._coordinator, value)

    def setdefault(self, key, default=None):
        with self._coordinator.write():
            key = _copy_value(key)
            if key not in self._values:
                self[key] = default
            return _expose(self._coordinator, self._values[key])

    def __ior__(self, other):
        self.update(other)
        return self
