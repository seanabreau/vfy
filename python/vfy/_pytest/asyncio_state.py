"""Share asyncio classification and collection state without loading its plug-in."""

from __future__ import annotations

import inspect
from typing import Literal

import pytest

_CallableKind = Literal["coroutine", "asyncgen", "sync"]
_BUILTIN_ASYNCIO: pytest.StashKey[bool] = pytest.StashKey()
_NATIVE_PLAIN_SYNC_FUNCTION: pytest.StashKey[bool] = pytest.StashKey()


def _callable_kind(_config: pytest.Config, obj: object) -> _CallableKind:
    """Classify live callables, including code replacements and coroutine markers."""
    function = getattr(obj, "__func__", obj)
    if inspect.iscoroutinefunction(function):
        return "coroutine"
    return "asyncgen" if inspect.isasyncgenfunction(function) else "sync"
