"""Preserve pytest's early rewrite registration for native bridge invocations."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from _pytest import version_tuple
from _pytest.config import Config

if TYPE_CHECKING:
    from _pytest.assertion.rewrite import AssertionRewritingHook

# Native preparation records the original value before setting pytest's flag.
USER_AUTOLOAD_VARIABLE = "VFY_USER_PYTEST_DISABLE_PLUGIN_AUTOLOAD"
_AUTOLOAD_ENABLED = frozenset({"null", '""'})


def plugin_rewrite_enabled() -> bool:
    """Limit the private startup adapter to verified pytest versions."""
    return os.environ.get(USER_AUTOLOAD_VARIABLE) in _AUTOLOAD_ENABLED and version_tuple[:2] in {
        (9, 1),
        (9, 2),
    }


def _install_plugin_rewrite() -> Callable[[], None] | None:
    if not plugin_rewrite_enabled():
        return None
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
    # Execnet runs this module in a local worker just before xdist's bootstrap.
    _install_plugin_rewrite()
