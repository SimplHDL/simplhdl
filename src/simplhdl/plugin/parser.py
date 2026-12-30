from __future__ import annotations

import logging
import os
import re
from abc import ABCMeta, abstractmethod
from argparse import Namespace
from itertools import groupby
from pathlib import Path

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore

from ..api.v1 import Parser
from ..api.v1._runtime import plugin_config, plugin_errors
from ..project.fileset import Fileset
from ..project.project import Project

__all__ = ["ParserBase", "ParserError"]

logger = logging.getLogger(__name__)


def _load_priority_overrides(section: str, env_name: str) -> dict[str, int]:
    """Load named priority overrides from the TOML configuration and environment."""
    overrides: dict[str, int] = {}

    config_path = os.getenv("SIMPLHDL_CONFIG")
    if config_path:
        tomlfile = Path(config_path)
        if tomlfile.is_file():
            try:
                with tomlfile.open("rb") as f:
                    config = tomllib.load(f)
                parser_cfg = config.get(section, {})
                priority_cfg = parser_cfg.get("priority")
                if isinstance(priority_cfg, str):
                    overrides[priority_cfg.strip()] = 500
                elif isinstance(priority_cfg, list):
                    base = 500 + len(priority_cfg) * 10
                    for idx, name in enumerate(priority_cfg):
                        if isinstance(name, str) and name.strip():
                            overrides[name.strip()] = base - idx * 10
                elif isinstance(priority_cfg, dict):
                    for name, val in priority_cfg.items():
                        if isinstance(name, str) and isinstance(val, int):
                            overrides[name.strip()] = val
            except Exception as exc:
                logger.warning(f"Failed to read [{section}] priority from SIMPLHDL_CONFIG='{tomlfile}': {exc}")

    env_parser = os.getenv(env_name)
    if env_parser:
        names = [n.strip() for n in re.split(r"[,:]", env_parser) if n.strip()]
        base = 1000 + len(names) * 10
        for idx, name in enumerate(names):
            overrides[name] = base - idx * 10

    return overrides


def _load_parser_priority_overrides() -> dict[str, int]:
    return _load_priority_overrides("parser", "SIMPLHDL_PARSER")


class ParserBase(metaclass=ABCMeta):
    priority: int = 50
    format_guide: str | None = None

    def __init__(self):
        pass

    @abstractmethod
    def is_valid_format(self, filename: Path) -> bool:
        pass

    @abstractmethod
    def parse(self, filename: Path, project: Project, args: Namespace) -> Fileset:
        pass


class NoParser(ParserBase):
    """
    This parser always returns an empty fileset
    """

    priority: int = -1

    def is_valid_format(self, filename: Path) -> bool:
        return True

    def parse(self, filename: Path, project: Project, args: Namespace) -> Fileset:
        return Fileset("Empty")


class ParserFactory:
    """
    Factory for creating parsers
    """

    registry: dict = {}

    @classmethod
    def register(cls, name: str, _class: ParserBase) -> None:
        if name in cls.registry:
            raise Exception(f"Parser {name} already exists.")
        cls.registry[name] = _class

    @classmethod
    def get_ordered_parsers(cls, include_wip: bool = True) -> list[tuple[str, type[ParserBase], int]]:
        """
        Return registered parsers as `(name, parser_class, effective_priority)`
        sorted from highest priority to lowest.

        Default priority order:
        1. Explicit overrides (`SIMPLHDL_PARSER` env var, then `SIMPLHDL_CONFIG` `[parser].priority`)
        2. Third-party parser plugins (`priority = 50` default)
        3. `simplhdl_parser` fallback (`priority = 10`)
        4. The unfinished bundled FuseSoC parser (excluded when `include_wip=False`)
        """
        overrides = _load_parser_priority_overrides()
        ordered: list[tuple[str, type[ParserBase], int]] = []
        for name, parser_class in cls.registry.items():
            identity = (parser_class.__module__, parser_class.__name__)
            unfinished = identity == ("simplhdl_fusesocparser.fusesocparser", "FuseSocParser")
            default_prio = (
                0 if unfinished else 10 if identity == ("simplhdl_parser.simplhdlparser", "SimplHdlParser") else 50
            )
            eff_prio = overrides.get(name, default_prio)
            if not include_wip and unfinished:
                continue
            ordered.append((name, parser_class, eff_prio))

        ordered.sort(key=lambda item: item[2], reverse=True)
        return ordered

    @classmethod
    def get_parser(cls, filename: Path) -> ParserBase:
        for _, parser_class, _ in cls.get_ordered_parsers(include_wip=False):
            parser = parser_class()
            if parser.is_valid_format(filename):
                return parser
        if filename is None:
            raise ParserError("Couldn't find any project specification in current directory")
        else:
            raise ParserError(f"Couldn't find Parser for parsing '{filename}'")

    @classmethod
    def select_for_run(cls, filename, context):
        """Select a parser, retaining the recognized v1 path for its parse hook."""
        ordered = cls.get_ordered_parsers(include_wip=False)
        available = {name for name, _, _ in ordered}
        for name in _load_parser_priority_overrides():
            if name not in available:
                logger.warning("Configured parser '%s' is unavailable", name)
        for _, group in groupby(ordered, key=lambda item: item[2]):
            matches = []
            for name, parser_class, _ in group:
                if issubclass(parser_class, Parser):
                    config = plugin_config(context, "parser", name)
                    with plugin_errors(context):
                        parser = parser_class()
                        path = parser.recognize(context, config, filename)
                    context.check_diagnostics()
                    if path is not None:
                        if not isinstance(path, Path) or not path.is_absolute():
                            raise ParserError("A v1 parser must recognize an absolute Path")
                        matches.append((parser, path, name))
                else:
                    parser = parser_class()
                    if hasattr(parser, "recognize_spec"):
                        path = parser.recognize_spec(filename)
                        if path is not None:
                            matches.append((parser, path, name))
                    elif parser.is_valid_format(filename):
                        matches.append((parser, filename, name))
            if len(matches) > 1:
                raise ParserError(
                    f"Ambiguous project specification: matching parsers {', '.join(m[2] for m in matches)}"
                )
            if matches:
                return matches[0]
        if filename is None:
            raise ParserError("Couldn't find any project specification in current directory")
        raise ParserError(f"Couldn't find Parser for parsing '{filename}'")


class ParserError(Exception):
    pass
