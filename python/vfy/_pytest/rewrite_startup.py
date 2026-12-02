"""Preserve pytest's early rewrite registration for native bridge invocations."""

from __future__ import annotations

import builtins
import os
from contextlib import contextmanager
from types import CodeType, FunctionType, MethodType
from typing import TYPE_CHECKING, cast, override

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from pathlib import Path
    from types import ModuleType

    from _pytest.assertion.rewrite import AssertionRewritingHook

# Native preparation records the original value before setting pytest's flag.
USER_AUTOLOAD_VARIABLE = "VFY_USER_PYTEST_DISABLE_PLUGIN_AUTOLOAD"
_AUTOLOAD_ENABLED = frozenset({"null", '""'})
_XDIST_REWRITTEN_PROVENANCE = frozenset({"xdist.dsession", "xdist.workermanage"})


def plugin_rewrite_enabled() -> bool:
    """Limit the private startup adapter to verified pytest versions."""
    from _pytest import version_tuple  # noqa: PLC0415 - a worker lets xdist import pytest first

    return os.environ.get(USER_AUTOLOAD_VARIABLE) in _AUTOLOAD_ENABLED and version_tuple[:2] in {
        (9, 1),
        (9, 2),
    }


def _refresh_relocated_xdist_bytecode(hook: AssertionRewritingHook) -> None:
    """Keep xdist's source identity current when pytest reuses a moved cache."""
    attributes = vars(hook)
    if "exec_module" in attributes:
        return
    execute = hook.exec_module
    if not isinstance(execute, MethodType):
        return
    implementation = execute.__func__
    if (
        not isinstance(implementation, FunctionType)
        or implementation.__module__ != "_pytest.assertion.rewrite"
        or implementation.__closure__ is not None
        or "_read_pyc" not in implementation.__code__.co_names
    ):
        return

    original_globals = implementation.__globals__

    def read_current_pyc(source: Path, pyc: Path, trace: Callable[[str], None]) -> CodeType | None:
        code = cast("CodeType | None", original_globals["_read_pyc"](source, pyc, trace))
        # pytest validates source freshness but retains the compilation filename.
        # Let its own loader refresh a moved cache before evaluating the module.
        return None if code is not None and _compiled_at_other_path(code, str(source)) else code

    class RewriteGlobals(dict[str, object]):
        @override
        def __getitem__(self, name: str) -> object:
            return read_current_pyc if name == "_read_pyc" else original_globals[name]

    refresh_module = FunctionType(
        implementation.__code__, RewriteGlobals({"__builtins__": implementation.__builtins__})
    )

    def execute_module(module: ModuleType) -> None:
        if module.__name__ in _XDIST_REWRITTEN_PROVENANCE:
            refresh_module(hook, module)
        else:
            execute(module)

    def restore() -> None:
        if attributes.get("exec_module") is execute_module:
            del attributes["exec_module"]

    attributes["exec_module"] = execute_module
    hook.config.add_cleanup(restore)


def _compiled_at_other_path(code: CodeType, filename: str) -> bool:
    return code.co_filename != filename or any(
        _compiled_at_other_path(nested, filename)
        for nested in code.co_consts
        if isinstance(nested, CodeType)
    )


def _install_plugin_rewrite() -> Callable[[], None] | None:
    if not plugin_rewrite_enabled():
        return None
    from _pytest import version_tuple  # noqa: PLC0415 - a worker lets xdist import pytest first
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
            # Pytest 9.2 corrects cached code filenames in its own loader.
            if version_tuple[:2] == (9, 1):
                _refresh_relocated_xdist_bytecode(hook)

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
