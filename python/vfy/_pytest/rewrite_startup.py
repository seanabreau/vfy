"""Preserve pytest's early rewrite registration for native bridge invocations."""

from __future__ import annotations

import builtins
import os
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from types import ModuleType

    from _pytest.assertion.rewrite import AssertionRewritingHook

# Native preparation records the original value before setting pytest's flag.
USER_AUTOLOAD_VARIABLE = "VFY_USER_PYTEST_DISABLE_PLUGIN_AUTOLOAD"
_AUTOLOAD_ENABLED = frozenset({"null", '""'})


def plugin_rewrite_enabled() -> bool:
    """Limit the private startup adapter to verified pytest versions."""
    from _pytest import version_tuple  # noqa: PLC0415 - a worker lets xdist import pytest first

    return os.environ.get(USER_AUTOLOAD_VARIABLE) in _AUTOLOAD_ENABLED and version_tuple[:2] in {
        (9, 1),
        (9, 2),
    }


def _install_plugin_rewrite() -> Callable[[], None] | None:
    if not plugin_rewrite_enabled():
        return None
    from _pytest.config import Config  # noqa: PLC0415 - a worker lets xdist import pytest first

    # Pytest marks distributions before it imports any configured -p plug-ins.
    original = Config._consider_importhook

    def restore() -> None:
        if Config._consider_importhook is consider:
            Config._consider_importhook = original

    def consider(self: Config) -> None:
        restore()
        if getattr(self.known_args_namespace, "disable_plugin_autoload", False) or (
            getattr(self.known_args_namespace, "assertmode", "plain") != "rewrite"
        ):
            original(self)
            return

        original_mark = self._mark_plugins_for_rewrite
        # Keep the override on this Config and restore its original attribute.
        attributes = vars(self)
        name = "_mark_plugins_for_rewrite"
        missing = object()
        previous = attributes.get(name, missing)

        def mark(hook: AssertionRewritingHook, _disable_autoload: bool) -> None:
            original_mark(hook, False)

        attributes[name] = mark
        try:
            original(self)
        finally:
            if attributes.get(name) is mark:
                if previous is missing:
                    del attributes[name]
                else:
                    attributes[name] = previous

    Config._consider_importhook = consider
    return restore


@contextmanager
def plugin_rewrite_scope() -> Iterator[None]:
    """Run pytest's own rewrite scan without enabling plug-in autoload."""
    restore = _install_plugin_rewrite()
    try:
        yield
    finally:
        if restore is not None:
            restore()


if __name__ == "__channelexec__":
    # The stock local xdist bootstrap imports the configuration before it parses
    # arguments. Let that import run while the controller starts its next worker.
    original_import = builtins.__import__
    builtin_namespace = vars(builtins)

    def import_until_pytest_config(
        name: str,
        globals: Mapping[str, object] | None = None,  # noqa: A002 - preserve the import signature
        locals: Mapping[str, object] | None = None,  # noqa: A002 - preserve the import signature
        fromlist: Sequence[str] | None = (),
        level: int = 0,
    ) -> ModuleType:
        if name == "_pytest.config" and level == 0:
            builtin_namespace["__import__"] = original_import
            config = original_import(name, globals, locals, fromlist, level)
            _install_plugin_rewrite()
            return config
        return original_import(name, globals, locals, fromlist, level)

    builtin_namespace["__import__"] = import_until_pytest_config
