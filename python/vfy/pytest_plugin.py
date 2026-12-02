"""pytest-cov-compatible integration backed by the vfy engine."""

from __future__ import annotations

import argparse as argparse
import json
import os
import re as re
import socket as socket
import sys
import tempfile as tempfile
from collections.abc import Generator
from io import StringIO as StringIO
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, cast as cast

import pytest

from ._pytest.xdist_support import (
    is_native_xdist,
    is_xdist_controller as is_xdist_controller,
    is_xdist_worker as is_xdist_worker,
)
from .errors import VfyError as VfyError
from .native import (
    TestReportAccumulator,
    ci_plan_source_current,
    finalize_ci_plan,
    pytest_coverage_failure_message as _coverage_failure_message,  # noqa: F401 - live collector global
    pytest_coverage_threshold_failed as _coverage_threshold_failed,  # noqa: F401 - live collector global
    resolve_cli_config as resolve_cli_config,
    update_test_history as update_test_history,
    write_test_collection,
)
from .process_startup import (
    active_coverage,
    finish,
    subprocess_environment as subprocess_environment,
)
from .pytest_options import (
    StoreReport as StoreReport,
    coverage_config_argument as _config_argument,  # noqa: F401 - live collector global
    validate_context as validate_context,
    validate_decision_report as validate_decision_report,
    validate_fail_under as validate_fail_under,
    validate_report as validate_report,
)
from .source_roots import source_root_paths
from .watch_reports import (
    stage_coverage_reports as _stage_watch_reports,  # noqa: F401 - live collector global
    stage_external_pytest_reports as _stage_external_pytest_reports,
)

if TYPE_CHECKING:
    from pluggy import Result
    from xdist.workermanage import WorkerController

    from ._pytest_cov import VfyCovPlugin
    from ._pytest_native import NativeRunResult
    from .api import Coverage
    from .pytest_reporting import _VfyHtmlReporter


pytest.register_assert_rewrite("vfy._pytest_cov")

pytest_plugins = ("vfy.pytest_options",)


_env_coverage: Coverage | None = None
_env_automatic = False
_diagnostic_profile = None
if os.getenv("VFY_PROFILE_DIR"):
    from .diagnostic_profile import DiagnosticProfile

    profile_process = (
        "pytest-in-process" if os.getenv("VFY_IN_PROCESS_PYTEST") == "1" else "pytest-child"
    )
    if profile_worker := os.getenv("PYTEST_XDIST_WORKER"):
        profile_process = f"pytest-worker-{profile_worker}-{os.getpid()}"
    _diagnostic_profile = DiagnosticProfile(profile_process)


def _native_pytest_active(config: pytest.Config) -> bool:
    native_plugin = sys.modules.get("vfy._pytest.native_pytest")
    if (
        native_plugin is None
        or getattr(native_plugin, "_VFY_COVERAGE_BRIDGE", None) != "vfy-serial-coverage-v1"
    ):
        return False
    return config.pluginmanager.get_name(native_plugin) is not None


def _native_coverage_bridge_enabled(config: pytest.Config | None = None) -> bool:
    return (
        os.getenv("VFY_NATIVE_COVERAGE_BRIDGE") == "1"
        and config is not None
        and _native_pytest_active(config)
    )


def pytest_addhooks(pluginmanager: pytest.PytestPluginManager) -> None:
    pluginmanager.unregister(name="_vfy_coverage_replay_fixtures")
    replacements = (
        "pytest_cov",
        "pytest_cov.plugin",
    )
    for name, plugin in pluginmanager.list_name_plugin():
        if plugin is not None and (
            name in replacements
            or (isinstance(plugin, ModuleType) and plugin.__name__ in replacements)
        ):
            raise pytest.UsageError(
                f"vfy replaces the {name!r} plug-in; remove its explicit load "
                "and load -p vfy.pytest_plugin before pytest collects conftests"
            )
    # These replacements register the same options, hooks, and fixtures.
    # Block their autoload before pytest replays registration hooks.
    for name in replacements:
        pluginmanager.set_blocked(name)


def _profile_begin() -> int:
    return _diagnostic_profile.begin() if _diagnostic_profile is not None else 0


def _profile_end(name: str, started: int) -> None:
    if _diagnostic_profile is not None:
        _diagnostic_profile.end(name, started)


@pytest.hookimpl(wrapper=True)
def pytest_collection(session: pytest.Session) -> Generator[None, object, object]:
    started = _profile_begin()
    result = yield
    _profile_end("collection", started)
    return result


@pytest.hookimpl(wrapper=True)
def pytest_runtestloop(session: pytest.Session) -> Generator[None, object, object]:
    started = _profile_begin()
    result = yield
    _profile_end("execution", started)
    return result


class _VfyTestSelection:
    """Apply controller-selected identities to pytest's final collection."""

    def __init__(self, nodeids: list[str]) -> None:
        self.nodeids = frozenset(nodeids)
        self._modules: frozenset[str] | None = None

    @pytest.hookimpl(tryfirst=True)
    def pytest_ignore_collect(self, collection_path: Path, config: pytest.Config) -> bool | None:
        # Importing a test module costs more than its items; a module without
        # selected tests contributes only deselected items, even when a
        # requested directory includes it. Conftest and package modules still
        # load because they can define hooks and fixtures for selected tests.
        if collection_path.suffix != ".py" or collection_path.name in {
            "conftest.py",
            "__init__.py",
        }:
            return None
        if self._modules is None:
            self._modules = frozenset(
                os.path.realpath(config.rootpath / nodeid.split("::", 1)[0])
                for nodeid in self.nodeids
            )
        return True if os.path.realpath(collection_path) not in self._modules else None

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: WorkerController) -> None:
        # Remote workers cannot read the controller's temporary selection file.
        node.workerinput["vfy_selected_tests"] = sorted(self.nodeids)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> Generator[None, object, object]:
        # Resolve identities after project plugins finish rewriting collection.
        result = yield
        selected = [item for item in items if item.nodeid in self.nodeids]
        selected_ids = {item.nodeid for item in selected}
        missing = self.nodeids - selected_ids
        if missing:
            message = "vfy failed to collect selected tests: " + ", ".join(sorted(missing))
            if not hasattr(config, "workerinput"):
                raise pytest.UsageError(message)
            # xdist does not forward worker UsageError diagnostics. Report a
            # collection failure and send an empty collection so no test starts.
            items.clear()
            config.hook.pytest_collectreport(
                report=pytest.CollectReport(
                    nodeid="vfy selection", outcome="failed", longrepr=message, result=[]
                )
            )
            return result
        deselected = [item for item in items if item.nodeid not in selected_ids]
        if deselected:
            config.hook.pytest_deselected(items=deselected)
        items[:] = selected
        return result


class _VfyCiCollection:
    """Finalize selection after project collection hooks."""

    def __init__(
        self,
        request_path: str | None,
        final_path: str,
        collection_path: str,
        audit: bool,
        ignored: list[str],
    ) -> None:
        self.request_path = request_path
        self.final_path = final_path
        self.collection_path = collection_path
        self.audit = audit
        self.ignored = ignored

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: WorkerController) -> None:
        node.workerinput["vfy_ci_collection"] = (
            self.request_path,
            self.final_path,
            self.collection_path,
            self.audit,
            self.ignored,
        )

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> Generator[None, object, object]:
        result = yield
        try:
            collected = [item.nodeid for item in items]
            write_test_collection(self.collection_path, collected)
            if self.request_path is None:
                return result
            if not ci_plan_source_current(self.request_path, self.ignored):
                raise ValueError("source changed after the CI plan was prepared; rerun the command")
            plan = finalize_ci_plan(self.request_path, collected, self.final_path)
        except (OSError, RuntimeError, ValueError) as exc:
            raise pytest.UsageError(f"Failed to finalize vfy CI selection: {exc}") from exc
        if self.audit or config.option.collectonly or plan["fallback_full"]:
            return result
        selected_ids = frozenset(plan["selected"])
        deselected = [item for item in items if item.nodeid not in selected_ids]
        if deselected:
            config.hook.pytest_deselected(items=deselected)
        items[:] = [item for item in items if item.nodeid in selected_ids]
        return result


class _VfyRunObserver:
    """Capture one controller-owned pytest invocation as a structured batch."""

    def __init__(self, result_path: str, config: pytest.Config) -> None:
        self.result_path = result_path
        self.config = config
        self.reports = TestReportAccumulator()
        self._report_owners: list[tuple[str, str, str, float]] = []
        self.infrastructure_failed = False
        self._native_capability = _native_pytest_active(config)
        self._native_bridge = _native_coverage_bridge_enabled(config)
        self._native_rejected = self._native_capability and not self._native_bridge
        self._native_accepted = False
        self._native_completed = False
        self._native_result: NativeRunResult | None = None
        self._native_infrastructure_failed = False

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when in {"setup", "call", "teardown"}:
            outcome = str(report.outcome)
            if outcome not in {"passed", "failed", "skipped"}:
                self.infrastructure_failed = True
                return
            if hasattr(self.config, "workerinput"):
                # The xdist controller owns result persistence; workers only forward reports.
                return
            nodeid = str(report.nodeid)
            phase = str(report.when)
            duration = max(0.0, float(report.duration) * 1000.0)
            if type(nodeid) is not str or type(phase) is not str or type(outcome) is not str:
                # String subclasses can own observable finalizers or reference cycles.
                self._report_owners.append((nodeid, phase, outcome, duration))
            self.reports.append(nodeid, phase, outcome, duration)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.infrastructure_failed = True

    def pytest_internalerror(
        self, excrepr: object, excinfo: pytest.ExceptionInfo[BaseException]
    ) -> None:
        self.infrastructure_failed = True

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: WorkerController, error: object) -> None:
        if error is not None:
            self.infrastructure_failed = True

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_sessionfinish(
        self, session: pytest.Session, exitstatus: int
    ) -> Generator[object, object, object]:
        if hasattr(session.config, "workerinput"):
            # Worker adapters supply the native lifecycle listener; upstream
            # xdist reports are persisted only by the controller observer.
            return (yield)
        try:
            result = yield
        except BaseException:
            if self._native_bridge:
                self._finish_native_result(session, infrastructure_failed=True)
            raise
        if self._native_rejected:
            # Candidate invocations without the explicit vfy bridge opt-in
            # reject before execution and must preserve prior result artifacts.
            return result
        if self._native_bridge:
            self._finish_native_result(session, infrastructure_failed=False)
            return result
        self._finish_stock_result(session, exitstatus)
        return result

    def _finish_stock_result(self, session: pytest.Session, exitstatus: int) -> None:
        if exitstatus in {
            pytest.ExitCode.INTERRUPTED,
            pytest.ExitCode.INTERNAL_ERROR,
            pytest.ExitCode.USAGE_ERROR,
            pytest.ExitCode.NO_TESTS_COLLECTED,
        }:
            self.infrastructure_failed = True

        try:
            self.reports.write(self.result_path, self.infrastructure_failed)
        except (OSError, RuntimeError, ValueError):
            # Result evidence must never replace pytest's authoritative status.
            return

    def _finish_native_result(
        self, session: pytest.Session, *, infrastructure_failed: bool
    ) -> None:
        if self._native_completed:
            return
        if not self._native_accepted:
            # A rejected or incomplete preflight must preserve prior result
            # and history artifacts.
            return
        coverage_plugin = self.config.pluginmanager.getplugin("_cov")
        if (
            coverage_plugin is not None
            and isinstance(coverage_plugin, _coverage_plugin_type())
            and coverage_plugin._native_finalization_failed
        ):
            # The controller records published results in history even when
            # execution was incomplete. A failed coverage commit must publish neither.
            return
        if (
            (directory := os.environ.get("VFY_NATIVE_PARALLEL_DIR")) is not None
            and (index := os.environ.get("VFY_NATIVE_PARALLEL_INDEX")) is not None
            and self.result_path == str(Path(directory) / f"worker{index}.observer.json")
        ):
            # The supervisor consumes the worker transport, and the controller
            # publishes the merged observer result. Keep other destinations live.
            self._native_completed = True
            return
        exitstatus = session.exitstatus
        infrastructure_failed = (
            infrastructure_failed
            or self._native_infrastructure_failed
            or self.infrastructure_failed
            or exitstatus
            in {
                pytest.ExitCode.INTERRUPTED,
                pytest.ExitCode.INTERNAL_ERROR,
                pytest.ExitCode.USAGE_ERROR,
                pytest.ExitCode.NO_TESTS_COLLECTED,
            }
        )
        if self._native_result is not None:
            self._persist_native_result(self._native_result, infrastructure_failed)
            return
        try:
            self.reports.write(
                self.result_path,
                infrastructure_failed if is_native_xdist(self.config) else True,
            )
            self._native_completed = True
        except (OSError, RuntimeError, ValueError):
            return

    def _native_accept(self) -> None:
        """Allow validated native execution to publish vfy results."""
        if not self._native_bridge:
            raise RuntimeError("native pytest result bridge is not active")
        self._native_accepted = True

    def _native_complete(
        self,
        result: NativeRunResult,
        infrastructure_failed: bool,
    ) -> None:
        """Queue native results until Coverage has committed its data."""
        if not self._native_bridge:
            raise RuntimeError("native pytest result bridge is not active")
        self._native_infrastructure_failed = (
            self._native_infrastructure_failed or infrastructure_failed
        )
        if not hasattr(self.config, "workerinput") and is_native_xdist(self.config):
            # Pytest can change the native base outcome when reporting subtests.
            # Its published reports own controller history and HTML, including -n0.
            return
        self._native_result = result
        if reporter := self._native_html_reporter():
            reporter._native_complete(result)

    def _native_html_reporter(self) -> _VfyHtmlReporter | None:
        # Reporting is an optional plug-in and must not be imported before pytest loads it.
        from .pytest_reporting import _VfyHtmlReporter  # noqa: PLC0415

        reporter = self.config.pluginmanager.getplugin("_vfy_html_reporter")
        return reporter if isinstance(reporter, _VfyHtmlReporter) else None

    def _native_retain_success_output(self) -> bool:
        """Retain successful streams only when vfy will render them."""
        return self._native_html_reporter() is not None or (
            hasattr(self.config, "workerinput")
            and bool(getattr(self.config.option, "htmlpath", None))
        )

    def _native_partial_result(self, result: NativeRunResult) -> None:
        """Retain completed native phases after an accepted runtime failure."""
        if not self._native_bridge:
            raise RuntimeError("native pytest result bridge is not active")
        self._native_infrastructure_failed = True
        if not hasattr(self.config, "workerinput") and is_native_xdist(self.config):
            return
        self._native_result = result
        if reporter := self._native_html_reporter():
            reporter._native_complete(result)

    def _persist_native_result(self, result: NativeRunResult, infrastructure_failed: bool) -> None:
        try:
            result.write_vfy_result(self.result_path, infrastructure_failed)
        except (OSError, RuntimeError, ValueError):
            return
        self._native_completed = True


def _prepare_cov_source(values: list[str | bool]) -> list[str] | None:
    if True in values or "" in values:
        return None
    roots: list[str] = []
    for value in values:
        source = str(value)
        path = Path(source)
        if path.exists():
            roots.append(str(path.resolve()))
            continue
        # Resolve importable roots through metadata without importing dotted
        # parents before pytest loads project conftests.
        for resolved in source_root_paths([source]):
            resolved_path = Path(resolved)
            roots.append(str(resolved_path.resolve()) if resolved_path.exists() else resolved)
    return roots


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(
    early_config: pytest.Config, parser: pytest.Parser, args: list[str]
) -> None:
    """Activate requested coverage or private mutation selection."""
    options = early_config.known_args_namespace
    private_selection = (
        bool(options.no_cov)
        and os.environ.get("VFY_MUTATION_BASELINE_COVERAGE") == "disabled"
        and _native_coverage_bridge_enabled(early_config)
    )
    if (options.cov_source or private_selection) and not early_config.pluginmanager.hasplugin(
        "_cov"
    ):
        plugin = _coverage_plugin_type()(options, early_config)
        early_config.pluginmanager.register(plugin, "_cov")


def _coverage_plugin_type() -> type[VfyCovPlugin]:
    """Load the collector only when coverage is requested or inspected."""
    if "VfyCovPlugin" in globals():
        return cast("type[VfyCovPlugin]", globals()["VfyCovPlugin"])
    from ._pytest_cov import VfyCovPlugin  # noqa: PLC0415 - optional collector

    globals()["VfyCovPlugin"] = VfyCovPlugin
    return VfyCovPlugin


def __getattr__(name: str) -> object:
    if name == "VfyCovPlugin":
        return _coverage_plugin_type()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@pytest.fixture
def no_cover() -> None:
    """Disable coverage while the test call is executing."""


@pytest.fixture
def cov(request: pytest.FixtureRequest) -> Coverage | None:
    """Return the active vfy ``Coverage`` object."""
    plugin = request.config.pluginmanager.getplugin("_cov")
    if plugin is not None and isinstance(plugin, _coverage_plugin_type()):
        return None if plugin.options.no_cov else plugin.coverage
    return _env_coverage


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Register the marker and support ``vfy coverage run -m pytest``."""
    global _env_automatic, _env_coverage
    if not config.pluginmanager.hasplugin("vfy.pytest_reporting"):
        _stage_external_pytest_reports(config)
    config.addinivalue_line("markers", "no_cover: disable coverage for this test")
    selection_path = os.getenv("VFY_CONFIRM_FAILURES") or os.getenv("VFY_SELECTED_TESTS")
    if hasattr(config, "workerinput"):
        selected = config.workerinput.get("vfy_selected_tests")
    elif selection_path:
        try:
            selected = json.loads(Path(selection_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise pytest.UsageError(f"Failed to read vfy selected tests: {selection_path}") from exc
        if not isinstance(selected, list) or not all(
            isinstance(nodeid, str) and nodeid for nodeid in selected
        ):
            raise pytest.UsageError(f"Invalid vfy selected tests: {selection_path}")
    else:
        selected = None
    if selected is not None:
        config.pluginmanager.register(_VfyTestSelection(selected), "_vfy_test_selection")
    ci_collection = (
        config.workerinput.get("vfy_ci_collection") if hasattr(config, "workerinput") else None
    )
    if ci_collection is None and os.getenv("VFY_CI_COLLECTION"):
        ci_collection = (
            os.getenv("VFY_CI_REQUEST"),
            os.environ["VFY_CI_FINAL"],
            os.environ["VFY_CI_COLLECTION"],
            os.getenv("VFY_CI_AUDIT") == "1",
            json.loads(os.getenv("VFY_CI_IGNORED", "[]")),
        )
    if ci_collection is not None:
        config.pluginmanager.register(_VfyCiCollection(*ci_collection), "_vfy_ci_collection")
    result_path = os.getenv("VFY_TEST_RESULTS")
    if result_path and (not hasattr(config, "workerinput") or is_native_xdist(config)):
        config.pluginmanager.register(
            _VfyRunObserver(result_path, config),
            "_vfy_run_observer",
        )
    if not os.getenv("VFY_CLI_ACTIVE") or not hasattr(config, "workerinput"):
        return
    if _env_coverage is not None:
        return
    _env_coverage = active_coverage()
    if _env_coverage is not None:
        _env_automatic = True
        return
    from .api import Coverage  # noqa: PLC0415 - environment-configured coverage is opt-in

    _env_coverage = Coverage(
        data_file=os.getenv("VFY_DATA_FILE", ".coverage"),
        data_suffix=True,
        branch=os.getenv("VFY_BRANCH") == "1",
        decisions=os.getenv("VFY_DECISIONS") == "1",
    )
    _env_coverage.start()


def pytest_runtest_setup(item: pytest.Item) -> None:
    if _env_coverage is not None and _env_coverage._started:
        _env_coverage.switch_context(item.nodeid)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, Result[None], None]:
    if _env_coverage is None:
        yield
        return

    # Custom ``pytest.Item`` subclasses have no fixture names.
    disabled = bool(
        item.get_closest_marker("no_cover") or "no_cover" in getattr(item, "fixturenames", ())
    )
    if disabled and _env_coverage is not None:
        _env_coverage.stop()
    yield
    if disabled and _env_coverage is not None:
        _env_coverage.start()


def pytest_runtest_teardown(item: pytest.Item) -> None:
    if _env_coverage is not None and _env_coverage._started:
        _env_coverage.switch_context("")


def pytest_unconfigure(config: pytest.Config) -> None:
    global _env_automatic, _env_coverage
    if _env_coverage is None:
        return
    if _env_automatic:
        finish()
    else:
        _env_coverage.stop()
        _env_coverage.save()
    _env_coverage = None
    _env_automatic = False


__all__ = [name for name in globals() if not name.startswith("_")] + ["VfyCovPlugin"]
