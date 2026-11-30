"""Observe the built-in pytest fixture's completed subtest reports."""

from __future__ import annotations

from collections.abc import Callable, Generator

import pytest
from _pytest.reports import TestReport
from _pytest.subtests import SubtestReport


class FixtureSubtestHook:
    """Give the execution record the same child report pytest's hooks receive."""

    def __init__(self, record: Callable[[SubtestReport], None]) -> None:
        self.record = record

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_logreport(self, report: TestReport) -> Generator[None, object, object]:
        result = yield
        if isinstance(report, SubtestReport):
            self.record(report)
        return result
