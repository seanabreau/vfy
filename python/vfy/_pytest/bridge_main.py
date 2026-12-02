"""Launch installed pytest with the native bridge startup adapter."""

from __future__ import annotations

import runpy

from .rewrite_startup import plugin_rewrite_scope


def main() -> None:
    """Run pytest's module entry point with the rewrite adapter installed."""
    with plugin_rewrite_scope():
        runpy.run_module("pytest", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
