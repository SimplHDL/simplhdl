"""Session-owned handles for explicitly identified private Flow logs."""

from __future__ import annotations

import os
import stat
import tempfile
from threading import RLock
from collections import OrderedDict
from pathlib import Path


def _identity(info):
    return info.st_dev, info.st_ino


def _file_state(info):
    return _identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns


class _RunLog:
    def __init__(self, build_dir: Path):
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
            raise ValueError("Private Flow log verification is unavailable on this platform")
        build_dir.mkdir(parents=True, exist_ok=True)
        if build_dir.is_symlink():
            raise ValueError("Flow build directory cannot be a symlink")
        self.build_dir = build_dir
        self.root_fd = os.open(build_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.dir_fd = self.log_fd = self.marker_fd = None
        self.log_state = None
        try:
            created = Path(tempfile.mkdtemp(prefix=".simplhdl-vivado-log-", dir=build_dir))
            # mkdtemp returns an abspath that collapses '..' lexically, which may
            # differ from traversal through a symlink in the selected build root.
            directory = build_dir / created.name
            self.path = directory / "simplhdl.log"
            self.dir_fd = os.open(directory.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.root_fd)
            self.log_fd = os.open(
                self.path.name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.dir_fd
            )
        except BaseException:
            self.close()
            raise

    def close(self):
        for name in ("marker_fd", "log_fd", "dir_fd", "root_fd"):
            fd = getattr(self, name, None)
            if fd is not None:
                os.close(fd)
                setattr(self, name, None)

    def confirm(self, reported):
        if reported != str(self.path):
            raise ValueError("The acquired Flow log does not match the session log_file")
        self.marker_fd = os.open(".simplhdl-log-owner.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.dir_fd)
        self.check(self.build_dir)
        self.log_state = _file_state(os.fstat(self.log_fd))

    def check(self, build_dir):
        try:
            root = os.open(build_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if _identity(os.fstat(root)) != _identity(os.fstat(self.root_fd)):
                    raise ValueError
            finally:
                os.close(root)
            directory = os.open(
                self.path.parent.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.root_fd
            )
            try:
                if _identity(os.fstat(directory)) != _identity(os.fstat(self.dir_fd)):
                    raise ValueError
                for name, fd in (("simplhdl.log", self.log_fd), (".simplhdl-log-owner.json", self.marker_fd)):
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_nlink != 1
                        or _identity(info) != _identity(os.fstat(fd))
                    ):
                        raise ValueError
                if self.log_state is not None and _file_state(os.fstat(self.log_fd)) != self.log_state:
                    raise ValueError
            finally:
                os.close(directory)
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError("The session log_file has changed or is no longer verifiable") from exc

    def read(self, build_dir, tail_lines):
        self.check(build_dir)
        size = os.fstat(self.log_fd).st_size
        data = os.pread(self.log_fd, size, 0).decode(errors="replace").splitlines()
        self.check(build_dir)
        if tail_lines > 0:
            data = data[-tail_lines:]
        return "\n".join(data)


class RunLogSession:
    """Keep a bounded set of live run-log handles, never inferring a latest run."""

    def __init__(self, limit=32):
        self.limit = limit
        self.records = OrderedDict()
        self.lock = RLock()

    def prepare(self, build_dir):
        return _RunLog(build_dir)

    def register(self, pending, reported):
        pending.confirm(reported)
        with self.lock:
            self.records[str(pending.path)] = pending
            while len(self.records) > self.limit:
                _, expired = self.records.popitem(last=False)
                expired.close()

    def read(self, build_dir, log_file, tail_lines):
        with self.lock:
            record = self.records.get(log_file)
            if record is None:
                raise ValueError("This log_file is no longer verifiable in this server session; run the flow again")
            return record.read(build_dir, tail_lines)

    def close(self):
        with self.lock:
            for record in self.records.values():
                record.close()
            self.records.clear()

    def __del__(self):
        self.close()
