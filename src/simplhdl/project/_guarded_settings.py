"""Run-scoped protection for temporary legacy model values."""

from __future__ import annotations

from argparse import Namespace
from collections.abc import MutableMapping, MutableSequence, MutableSet
from contextlib import contextmanager
from copy import deepcopy
from pathlib import PosixPath, PurePosixPath, PureWindowsPath, WindowsPath
from threading import RLock

from .project import ProjectError


class _UnsafeLegacyValue(ProjectError):
    pass


class SettingsCoordinator:
    def __init__(self):
        self._lock = RLock()
        self._target = self
        self._check = None
        self._conflict = None
        self._unsafe = None

    @property
    def lock(self):
        return self._target._lock

    def attach(self, target):
        with self._lock:
            self._target = target._target

    @contextmanager
    def read(self):
        while True:
            target = self._target
            with target._lock:
                if target is self._target:
                    yield target
                    return

    def bind(self, check, conflict, unsafe):
        with self.read() as target:
            target._check = check
            target._conflict = conflict
            target._unsafe = unsafe

    @contextmanager
    def write(self):
        target = self._target
        if target._check is not None:
            target._check()
        if target._conflict is not None:
            target._conflict()
        with self.read() as target:
            if target._check is not None:
                target._check()
            try:
                yield
            except _UnsafeLegacyValue as exc:
                current = self._target
                if current._unsafe is not None:
                    current._unsafe(exc)
                elif target._unsafe is not None:
                    target._unsafe(exc)
                raise


def _copy_value(value):
    """Copy supported built-in values, rejecting aliases that cannot be isolated."""
    seen = set()
    pending = [value]
    memo = {}
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, _GuardedValue):
            # Guarded values already contain isolated data; their deepcopy
            # takes the owning coordinator lock when the snapshot is made.
            continue
        if isinstance(item, str):
            text = str.__str__(item)
            if type(item) is not str:
                try:
                    safe_text = type(item).__hash__ is str.__hash__ and (item == text) is True
                except Exception as exc:
                    raise _UnsafeLegacyValue("Cannot safely isolate legacy model text") from exc
                if not safe_text:
                    raise _UnsafeLegacyValue("Cannot safely isolate legacy model text with custom hashing or equality")
            memo[id(item)] = text
            continue
        kind = type(item)
        if kind in (
            type(None),
            bool,
            int,
            float,
            complex,
            bytes,
            bytearray,
            range,
            PosixPath,
            PurePosixPath,
            PureWindowsPath,
            WindowsPath,
        ):
            continue
        if kind is dict:
            pending.extend(item.keys())
            pending.extend(item.values())
        elif kind in (list, tuple, set, frozenset):
            pending.extend(item)
        else:
            raise _UnsafeLegacyValue(f"Cannot safely isolate legacy model value of type {kind.__name__}")
    return deepcopy(value, memo)


class _GuardedValue:
    def __init__(self, coordinator, value):
        self._coordinator = coordinator
        self._value = value

    def __deepcopy__(self, memo):
        with self._coordinator.read():
            return deepcopy(self._value, memo)

    def _snapshot(self):
        with self._coordinator.read():
            return deepcopy(self._value)

    def __repr__(self):
        return repr(self._snapshot())

    def __eq__(self, other):
        if isinstance(other, _GuardedValue):
            other = other._snapshot()
        return self._snapshot() == other


def _expose(coordinator, value):
    kind = type(value)
    if kind is dict:
        return _GuardedMapping(coordinator, value)
    if kind is list:
        return _GuardedList(coordinator, value)
    if kind is set:
        return _GuardedSet(coordinator, value)
    if kind is bytearray:
        return _GuardedByteArray(coordinator, value)
    if kind is tuple:
        return tuple(_expose(coordinator, item) for item in value)
    return value


class _GuardedMapping(_GuardedValue, MutableMapping):
    def __getitem__(self, key):
        with self._coordinator.read():
            return _expose(self._coordinator, self._value[key])

    def __setitem__(self, key, value):
        with self._coordinator.write():
            key = _copy_value(key)
            if (
                isinstance(value, _GuardedValue)
                and value._coordinator is self._coordinator
                and key in self._value
                and self._value[key] is value._value
            ):
                return
            self._value[key] = _copy_value(value)

    def __delitem__(self, key):
        with self._coordinator.write():
            del self._value[key]

    def __iter__(self):
        with self._coordinator.read():
            return iter(tuple(self._value))

    def __len__(self):
        with self._coordinator.read():
            return len(self._value)

    def copy(self):
        return self._snapshot()

    def setdefault(self, key, default=None):
        with self._coordinator.write():
            key = _copy_value(key)
            if key not in self._value:
                self._value[key] = _copy_value(default)
            return _expose(self._coordinator, self._value[key])

    def update(self, *args, **kwargs):
        with self._coordinator.write():
            self._value.update(_copy_value(dict(*args, **kwargs)))

    def clear(self):
        with self._coordinator.write():
            self._value.clear()

    def pop(self, key, *default):
        with self._coordinator.write():
            return _expose(self._coordinator, self._value.pop(key, *default))

    def popitem(self):
        with self._coordinator.write():
            key, value = self._value.popitem()
            return key, _expose(self._coordinator, value)

    def __ior__(self, other):
        self.update(other)
        return self


def _validate_namespace_keys(values):
    if any(
        not isinstance(name, str)
        or name in {"_guard_coordinator", "_guard_values", "__dict__"}
        or hasattr(Namespace, name)
        for name in values
    ):
        raise _UnsafeLegacyValue("Cannot safely represent Target argument names")


class _GuardedNamespaceMapping(_GuardedMapping):
    def __setitem__(self, key, value):
        with self._coordinator.write():
            key = _copy_value(key)
            _validate_namespace_keys((key,))
            super().__setitem__(key, value)

    def setdefault(self, key, default=None):
        with self._coordinator.write():
            key = _copy_value(key)
            _validate_namespace_keys((key,))
            return super().setdefault(key, default)

    def update(self, *args, **kwargs):
        with self._coordinator.write():
            values = _copy_value(dict(*args, **kwargs))
            _validate_namespace_keys(values)
            self._value.update(values)


class GuardedNamespace(Namespace):
    """A legacy argparse namespace whose public attributes remain coordinated."""

    def __init__(self, coordinator, values):
        object.__setattr__(self, "_guard_coordinator", coordinator)
        object.__setattr__(self, "_guard_values", values)

    @property
    def __dict__(self):
        return _GuardedNamespaceMapping(self._guard_coordinator, self._guard_values)

    def __getattr__(self, name):
        try:
            return self.__dict__[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self.__dict__[name] = value

    def __delattr__(self, name):
        try:
            del self.__dict__[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __copy__(self):
        with self._guard_coordinator.read():
            return Namespace(
                **{key: _expose(self._guard_coordinator, value) for key, value in self._guard_values.items()}
            )

    def __deepcopy__(self, memo):
        with self._guard_coordinator.read():
            result = Namespace(**deepcopy(self._guard_values, memo))
            memo[id(self)] = result
            return result


class _GuardedList(_GuardedValue, MutableSequence):
    def __getitem__(self, index):
        with self._coordinator.read():
            value = self._value[index]
            return deepcopy(value) if isinstance(index, slice) else _expose(self._coordinator, value)

    def __setitem__(self, index, value):
        with self._coordinator.write():
            if (
                not isinstance(index, slice)
                and isinstance(value, _GuardedValue)
                and value._coordinator is self._coordinator
                and self._value[index] is value._value
            ):
                return
            if isinstance(index, slice):
                value = list(value)
            self._value[index] = _copy_value(value)

    def __delitem__(self, index):
        with self._coordinator.write():
            del self._value[index]

    def __len__(self):
        with self._coordinator.read():
            return len(self._value)

    def insert(self, index, value):
        with self._coordinator.write():
            self._value.insert(index, _copy_value(value))

    def append(self, value):
        with self._coordinator.write():
            self._value.append(_copy_value(value))

    def extend(self, values):
        with self._coordinator.write():
            self._value.extend(_copy_value(list(values)))

    def reverse(self):
        with self._coordinator.write():
            self._value.reverse()

    def clear(self):
        with self._coordinator.write():
            self._value.clear()

    def __imul__(self, count):
        with self._coordinator.write():
            self._value *= count
        return self

    def sort(self, *, key=None, reverse=False):
        with self._coordinator.write():
            guarded_key = None if key is None else lambda item: key(_expose(self._coordinator, item))
            self._value.sort(key=guarded_key, reverse=reverse)

    def copy(self):
        return self._snapshot()


class _GuardedByteArray(_GuardedList):
    def __bytes__(self):
        with self._coordinator.read():
            return bytes(self._value)

    def decode(self, *args, **kwargs):
        with self._coordinator.read():
            return self._value.decode(*args, **kwargs)


class _GuardedSet(_GuardedValue, MutableSet):
    def __contains__(self, value):
        with self._coordinator.read():
            return value in self._value

    def __iter__(self):
        with self._coordinator.read():
            return iter(tuple(self._value))

    def __len__(self):
        with self._coordinator.read():
            return len(self._value)

    def add(self, value):
        with self._coordinator.write():
            self._value.add(_copy_value(value))

    def discard(self, value):
        with self._coordinator.write():
            self._value.discard(value)

    def copy(self):
        return self._snapshot()

    def update(self, *others):
        with self._coordinator.write():
            copied = [_copy_value(set(other)) for other in others]
            self._value.update(*copied)

    def difference_update(self, *others):
        with self._coordinator.write():
            self._value.difference_update(*(_copy_value(set(other)) for other in others))

    def intersection_update(self, *others):
        with self._coordinator.write():
            self._value.intersection_update(*(_copy_value(set(other)) for other in others))

    def symmetric_difference_update(self, other):
        with self._coordinator.write():
            self._value.symmetric_difference_update(_copy_value(set(other)))

    def clear(self):
        with self._coordinator.write():
            self._value.clear()


class GuardedSettings(_GuardedMapping):
    """A live legacy mapping backed by the run's shared setting values."""

    def __init__(self, coordinator):
        super().__init__(coordinator, {})


class GuardedCell(_GuardedValue):
    """A legacy scalar or container value protected by the same coordinator."""

    def __init__(self, coordinator, value):
        super().__init__(coordinator, _copy_value(value))

    @property
    def value(self):
        with self._coordinator.read():
            return _expose(self._coordinator, self._value)

    @value.setter
    def value(self, value):
        with self._coordinator.write():
            if (
                isinstance(value, _GuardedValue)
                and value._coordinator is self._coordinator
                and self._value is value._value
            ):
                return
            self._value = _copy_value(value)
