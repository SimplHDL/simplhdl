from __future__ import annotations

import logging
import os
import sys
from contextlib import contextmanager
from hashlib import md5
from pathlib import Path
from subprocess import PIPE, STDOUT, Popen
from time import sleep
from typing import Generator, Union

import jinja2
from jinja2 import Template

logger = logging.getLogger(__name__)


class CalledShError(Exception):
    pass


def same_path(first: Path, second: Path) -> bool:
    """Compare path identity, including existing hard links and symlinks."""
    if first.resolve() == second.resolve():
        return True
    try:
        return os.path.samefile(first, second)
    except FileNotFoundError:
        return False


def sh(
    command: list[str],
    cwd: Path | None = None,
    output: bool = False,
    shell: bool = False,
    env=None,
    indent: int = 2,
    log: Path | None = None,
):
    if os.name == "nt":
        shell = True

    logger.debug(" ".join(command))
    with Popen(command, stdout=PIPE, stderr=STDOUT, cwd=cwd, shell=shell, env=env) as p:
        if output:
            stdout_text = ""
            assert p.stdout is not None
            for line in p.stdout:
                sys.stdout.buffer.write(b" " * indent + line)
                sys.stdout.buffer.flush()
                stdout_text += line.decode()
            p.wait()
        else:
            stdout_bytes, _ = p.communicate()
            stdout_text = stdout_bytes.decode().strip()

        if log:
            with log.open("a") as f:
                f.write(stdout_text)

    if p.returncode != 0:
        if not output:
            logger.debug(stdout_text)
        raise CalledShError(stdout_text)
    return stdout_text


def generate_from_template(template: Template, output: Path, *args, **kwargs) -> bool:
    templatefile = Path(template.filename)
    if output.is_dir():
        filename = output.joinpath(templatefile.name)
        if filename.suffix == ".j2":
            output = filename.with_suffix("")
        else:
            output = filename
    text = template.render(*args, **kwargs)
    if output.exists():
        with output.open() as f:
            old_text = f.read()
        if old_text == text:
            logger.debug(f"{output.absolute()}: is already up to date")
            return False
    logger.debug(f"{output.absolute()}: create new")
    with output.open("w") as f:
        f.write(text)
    return True


def md5_add_file(filename: Path, hash):
    with filename.open("rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash.update(chunk)
    return hash


def md5_add_dir(directory, hash):
    assert Path(directory).is_dir()
    for path in sorted(Path(directory).iterdir()):
        hash.update(path.name.encode())
        if path.is_file():
            hash = md5_add_file(path, hash)
        elif path.is_dir():
            hash = md5_add_dir(path, hash)
    return hash


def md5sum(*items: Union[str, Path]) -> str:
    hash = md5()
    for item in items:
        if isinstance(item, Path):
            if item.is_file():
                hash = md5_add_file(item, hash)
            elif item.is_dir():
                hash = md5_add_dir(item, hash)
            else:
                raise Exception(f"Unknown Path item: {item}")
        else:
            hash.update(str(item).encode())
    return hash.hexdigest()


def md5check(*items: Path, filename: Path) -> bool:
    with filename.open() as f:
        md5expected = f.read()
    return md5sum(*items) == md5expected


def md5write(*items: Path, filename: Path) -> None:
    with filename.open("w") as f:
        f.write(md5sum(*items))


def append_suffix(path: Path, suffix: str) -> Path:
    return path.with_suffix(path.suffix + suffix)


def dict2str(*dictionaries: dict[str, str]) -> str:
    dictionary = dict()
    for d in dictionaries:
        dictionary.update(d)
    return " ".join([f"{k}={v}" for k, v in dictionary.items()])


def mkdir(name: Path) -> bool:
    try:
        name.mkdir(parents=True)
        return True
    except FileExistsError:
        return False


def escape(a: str) -> str:
    """
    Escape character for command line and add "<str>" around string
    """
    return f'"{a}"'


@contextmanager
def lock(directory: Path) -> Generator[Path, None, None]:
    while not mkdir(directory):
        sleep(1)
    try:
        yield directory
    finally:
        directory.rmdir()


@contextmanager
def chdir(directory: Path) -> Generator[Path, None, None]:
    old = Path.cwd()
    os.chdir(directory)
    try:
        yield directory
    finally:
        os.chdir(old)


def jinja2_copy(src: Path, dest: Path, **kwargs) -> None:
    """
    Copy a file or directory to a destination using Jinja2.
    """
    template_loader = jinja2.FileSystemLoader(searchpath=src.parent)
    template_env = jinja2.Environment(loader=template_loader, undefined=jinja2.StrictUndefined)

    if src.is_file():
        template = template_env.get_template(src.name)
        text = template.render(**kwargs)
        with src.open("r") as f:
            src_text = f.read()
        if text != src_text:
            logger.debug(f"Render {src} to {dest}")
        else:
            logger.debug(f"Copy {src} to {dest}")

        with dest.open("w") as f:
            f.write(text)
    else:
        raise ValueError(f"{src} is not a file")
