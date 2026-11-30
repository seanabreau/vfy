"""Dispatch `vfy test` to CI, watch, or a single run."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vfy.config_types import Config


def _run_test_selection(args: argparse.Namespace, config: Config) -> int:
    if getattr(args, "watch", False):
        from .watch import _run_test_selection_watch  # noqa: PLC0415 - watch mode only

        return _run_test_selection_watch(args, config)
    if any(
        getattr(args, name, None)
        for name in ("baseline", "export_baseline", "plan_only", "plan_output", "audit_selection")
    ):
        from .ci_run import _run_ci_test_once  # noqa: PLC0415 - CI mode only

        return _run_ci_test_once(args, config)
    from .selected_run import _run_test_selection_once  # noqa: PLC0415 - single run

    return _run_test_selection_once(args, config)
