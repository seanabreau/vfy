"""Coverage plug-in registration for the independent test frontend."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Protocol, cast

from vfy.native import _pytest
from vfy.pytest_options import register_coverage_options

from .facade import PytestWarning, fixture, hookimpl

if TYPE_CHECKING:
    from collections.abc import Sequence

    from vfy._pytest_native import NativeIndependentRequest
    from vfy.api import Coverage
    from vfy.pytest_options import CoverageOptionParser

    from .coverage_session import IndependentCoverage
    from .protocol import Config


class CoverageOptions(Protocol):
    """Values constructed by the shared coverage argument declarations."""

    cov_source: list[str | bool]
    cov_config: str
    cov_branch: bool | None
    cov_decisions: bool
    cov_append: bool
    cov_context: str | None
    cov_report: dict[str, str | None]
    cov_precision: int | None
    cov_fail_under: float | None
    cov_fail_under_decisions: float | None
    cov_fail_under_conditions: float | None
    cov_fail_under_mcdc: float | None
    cov_decision_report: str | None
    no_cov: bool
    no_cov_on_fail: bool


class PytestCovWarning(PytestWarning):
    """Base category for independent coverage integration warnings."""


class CovDisabledWarning(PytestCovWarning):
    """Coverage was requested after the option disabling it."""


class CovReportWarning(PytestCovWarning):
    """Measured coverage could not produce the requested reports."""


def pytest_addoption(parser: CoverageOptionParser) -> None:
    """Register the same options as vfy's pytest-cov integration."""
    register_coverage_options(parser)


@hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: Config, args: Sequence[str]) -> None:
    """Start before conftests can import measured product modules."""
    if os.environ.get("VFY_MUTATION_REPLAY") == "1":
        return
    options = cast("CoverageOptions", early_config.known_args_namespace)
    if options.no_cov and os.environ.get("VFY_MUTATION_BASELINE_COVERAGE") == "disabled":
        # Private mutation baselines are measured even when public coverage is off.
        from vfy.process_startup import active_coverage  # noqa: PLC0415

        from .coverage_session import CoverageContexts  # noqa: PLC0415 - mutation baseline only

        coverage = active_coverage()
        if coverage is None:
            raise _pytest.IndependentUsageError(
                "private mutation baseline requires its provisioned selection collector"
            )
        early_config.pluginmanager.register(CoverageContexts(coverage), "_cov_contexts")
    if options.cov_source and not early_config.pluginmanager.hasplugin("_cov"):
        # Keep collector and report imports out of sessions with no coverage request.
        from .coverage_session import CoverageContexts, IndependentCoverage  # noqa: PLC0415

        plugin = IndependentCoverage(options)
        disabled = False
        for argument in args:
            if argument == "--no-cov":
                disabled = True
            elif argument.startswith("--cov") and disabled:
                plugin.warn_disabled = True
                break
        early_config.pluginmanager.register(plugin, "_cov")
        early_config.add_cleanup(plugin.close)
        if options.cov_context == "test" and plugin.coverage is not None:
            early_config.pluginmanager.register(CoverageContexts(plugin.coverage), "_cov_contexts")


def pytest_configure(config: Config) -> None:
    """Keep the no-cover marker available during unmeasured sessions."""
    config.addinivalue_line("markers", "no_cover: disable coverage for this test.")
    plugin = as_coverage_plugin(config.pluginmanager.getplugin("_cov"))
    if plugin is not None and plugin.coverage is not None and not plugin._worker:
        from vfy.watch_reports import stage_coverage_reports  # noqa: PLC0415 - active writer only

        stage_coverage_reports(plugin.options, plugin.config)


def as_coverage_plugin(plugin: object) -> IndependentCoverage | None:
    """Recognize the owned coverage provider when the session registered one."""
    if plugin is None:
        return None
    from .coverage_session import IndependentCoverage  # noqa: PLC0415 - no collector by default

    return plugin if isinstance(plugin, IndependentCoverage) else None


@fixture
def no_cover() -> None:
    """Disable coverage for the test call when this fixture is requested."""


@fixture
def cov(request: NativeIndependentRequest) -> Coverage | None:
    """Return this session's active vfy coverage object."""
    config = cast("Config", request.config)
    plugin = as_coverage_plugin(config.pluginmanager.getplugin("_cov"))
    return plugin.coverage if plugin is not None else None
