"""Identify the reviewed upstream pytest-trio entry point."""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from vfy.native import pytest_plugin_version_supported

from .plugin_support import installed_plugin_distribution

if TYPE_CHECKING:
    from importlib.metadata import Distribution

PYTEST_TRIO_PLUGIN_NAMES = frozenset({"trio", "pytest_trio.plugin"})


def _reviewed_pytest_trio_distribution() -> Distribution | None:
    installed = installed_plugin_distribution("pytest-trio")
    if (
        installed is not None
        and installed.metadata["Name"].lower() == "pytest-trio"
        and pytest_plugin_version_supported("trio", installed.version)
        and any(str(file) == "pytest_trio/plugin.py" for file in installed.files or ())
        and any(
            entry.group == "pytest11"
            and entry.name == "trio"
            and entry.value == "pytest_trio.plugin"
            for entry in installed.entry_points
        )
    ):
        return installed
    return None


def pytest_trio_entrypoint_installed() -> bool:
    return _reviewed_pytest_trio_distribution() is not None


def trusted_pytest_trio_plugin(plugin: object, plugin_name: str) -> bool:
    if (
        plugin_name not in PYTEST_TRIO_PLUGIN_NAMES
        or not isinstance(plugin, ModuleType)
        or plugin.__name__ != "pytest_trio.plugin"
        or sys.modules.get("pytest_trio.plugin") is not plugin
    ):
        return False
    installed = _reviewed_pytest_trio_distribution()
    origin = getattr(plugin, "__file__", None)
    spec_origin = getattr(getattr(plugin, "__spec__", None), "origin", None)
    return (
        installed is not None
        and isinstance(origin, str)
        and isinstance(spec_origin, str)
        and Path(origin).resolve()
        == Path(spec_origin).resolve()
        == Path(str(installed.locate_file("pytest_trio/plugin.py"))).resolve()
    )
