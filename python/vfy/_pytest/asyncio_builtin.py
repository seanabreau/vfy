"""Load built-in asyncio support without upstream configuration warnings."""

from __future__ import annotations

import pytest

from .asyncio_state import _BUILTIN_ASYNCIO

pytest_plugins = ("vfy.asyncio_plugin",)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    config.stash[_BUILTIN_ASYNCIO] = True
