"""Observe the built-in pytest fixture's completed subtest reports."""

from __future__ import annotations

from collections.abc import Generator
from typing import Protocol

import pytest
from _pytest.reports import TestReport
from _pytest.subtests import SubtestReport


class _FixtureSubtestObserver(Protocol):
    def record(self, report: SubtestReport) -> None: ...


class FixtureSubtestHook:
    """Give the execution record the same child report pytest's hooks receive."""

    def __init__(self, observer: _FixtureSubtestObserver) -> None:
        self.observer = observer

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_logreport(self, report: TestReport) -> Generator[None, object, object]:
        result = yield
        if isinstance(report, SubtestReport):
            self.observer.record(report)
        return result


def install_fixture_subtest_hook(
    config: pytest.Config, name: str, observer: _FixtureSubtestObserver
) -> None:
    """Keep the report wrapper registered through this pytest configuration."""
    manager = config.pluginmanager
    hook = FixtureSubtestHook(observer)

    def cleanup() -> None:
        if manager.get_plugin(name) is hook:
            manager.unregister(hook)

    config.add_cleanup(cleanup)
    manager.register(hook, name)
