from __future__ import annotations

from importlib.metadata import metadata

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet


def test_default_installation_requires_python_310_and_includes_mcp():
    package = metadata("simplhdl")
    python_versions = SpecifierSet(package["Requires-Python"])
    assert "3.9" not in python_versions
    assert "3.10" in python_versions

    requirements = [Requirement(value) for value in package.get_all("Requires-Dist", [])]
    mcp = [requirement for requirement in requirements if requirement.name.lower() == "mcp"]
    assert any(
        (requirement.marker is None or requirement.marker.evaluate({"python_version": "3.10", "extra": ""}))
        and "2.3.0" in requirement.specifier
        and "3.0.0" not in requirement.specifier
        for requirement in mcp
    )
    assert "mcp" not in package.get_all("Provides-Extra", [])
