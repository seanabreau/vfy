"""Coverage plug-in loaded when a collector is requested."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

import pytest

from . import pytest_plugin as _plugin

if TYPE_CHECKING:
    from collections.abc import Generator

    from _pytest.terminal import TerminalReporter
    from pluggy import Result
    from xdist.workermanage import WorkerController

    from ._pytest_native import NativeRunResult
    from .api import Coverage
    from .config_types import ResolvedCommand as ResolvedCommand


class VfyCovPlugin:
    """Manage coverage collection across pytest's session and worker hooks."""

    def __init__(self, options: argparse.Namespace, config: pytest.Config) -> None:
        initialization_started = _plugin._profile_begin()
        self.options = options
        self.config = config
        purpose = _plugin.os.environ.get("VFY_MUTATION_BASELINE_COVERAGE")
        self._enforce_thresholds = purpose not in {"implicit", "disabled"}
        self.coverage: Coverage | None = None
        self.report = _plugin.StringIO()
        self.total: float | None = None
        self._started = False
        self._finished = False
        self._native_capability = _plugin._native_pytest_active(config)
        self._native_bridge = _plugin._native_coverage_bridge_enabled(config)
        self._selection_only = (
            bool(options.no_cov) and purpose == "disabled" and self._native_bridge
        )
        if self._native_capability and not self._native_bridge:
            raise _plugin.pytest.UsageError(
                "native pytest vfy coverage requires the validated native test route"
            )
        self._native_accepted = False
        self._native_disabled_call = False
        self._native_finalization_failed = False
        self._is_worker = False
        self._worker_payloads: list[tuple[bytes, str]] = []
        self._worker_data_paths: list[str] = []
        self._worker_test_durations: list[tuple[str, float]] = []
        self._test_durations: dict[str, float] = {}
        # Controller result artifacts own history on the vfy test route.
        # Keep standalone timing and the xdist worker payload unchanged.
        self._record_controller_durations = not bool(_plugin.os.getenv("VFY_TEST_RESULTS"))
        self._failed_workers: list[str] = []
        self._subprocess_scope = None
        self._native_child_data: _plugin.tempfile.TemporaryDirectory[str] | None = None
        self._inherited_child_data: _plugin.tempfile.TemporaryDirectory[str] | None = None
        self._fork_worker = False
        self._native_parallel = False
        self._automatic = False
        self._base_context = ""
        self._topdir = str(_plugin.Path.cwd())
        self._config_file = _plugin._config_argument(options.cov_config)
        configured_options = (
            "cov_decisions",
            "cov_fail_under_decisions",
            "cov_fail_under_conditions",
            "cov_fail_under_mcdc",
            "cov_precision",
            "cov_fail_under",
        )
        arguments = {name: getattr(options, name) for name in configured_options}
        arguments.update(
            command="pytest",
            rcfile=None if self._config_file is True else str(self._config_file),
        )
        # The native resolver validates configuration and preserves pytest's explicit options.
        try:
            resolved_payload = _plugin.resolve_cli_config(_plugin.json.dumps(arguments))
        except ValueError as error:
            raise _plugin.pytest.UsageError(str(error)) from error
        resolved = _plugin.cast("ResolvedCommand", _plugin.json.loads(resolved_payload))
        self._config = resolved["config"]
        if not self._selection_only:
            for name in configured_options:
                setattr(options, name, resolved["arguments"][name])
        if _plugin.os.environ.get("VFY_NATIVE_PARALLEL_DIR"):
            from ._pytest.parallel import (  # noqa: PLC0415 - only native workers load the engine
                prepare_worker_coverage,
            )

            prepare_worker_coverage(options)
        if not self._selection_only:
            _plugin._stage_watch_reports(options, self._config)
        self._source = _plugin._prepare_cov_source(options.cov_source)
        self._reports = dict(options.cov_report)
        if not self._reports:
            self._reports = {"term": None}
        elif set(self._reports) == {""}:
            self._reports = {}
        # Private selection owns this collector; public fixtures and reports stay disabled.
        self._disabled = bool(options.no_cov) and not self._selection_only

        self._is_distributed = bool(
            getattr(options, "numprocesses", False)
            or getattr(options, "distload", False)
            or getattr(options, "dist", "no") != "no"
        )
        # xdist workers may import test modules while their pytest
        # configuration is being assembled. Start before any worker
        # configuration hooks so import discovery sees those modules too.
        self._is_worker = hasattr(config, "workerinput")
        if self._is_worker and not self._disabled:
            self._start()
        if not self._disabled and not self._is_distributed:
            self._start()
        _plugin._profile_end("plugin_initialization", initialization_started)

    def _start(self) -> None:
        started = _plugin._profile_begin()
        if self._started:
            return
        automatic = _plugin.active_coverage()
        if automatic is not None and self._is_worker and not self._native_bridge:
            # Pytest-cov replaces the worker's automatic startup collector; its
            # explicit collector measures later calls into startup modules.
            _plugin.finish(save=False)
            automatic = None
        if automatic is not None and self._native_bridge:
            worker_input = getattr(self.config, "workerinput", {})
            inherited_data = worker_input.get("vfy_native_child_data_file")
            if (
                self._is_worker
                and _plugin.is_native_xdist(self.config)
                and isinstance(inherited_data, str)
                and automatic.data.base_filename() == inherited_data
            ):
                # Execnet inherited this controller's staged subprocess collector.
                # Flush its bootstrap imports before the worker owns native phases.
                _plugin.finish()
                automatic = None
            else:
                raise _plugin.pytest.UsageError(
                    "native vfy coverage does not support an enclosing active Coverage session"
                )
        if automatic is not None:
            self.coverage = automatic
            self._automatic = True
            self._base_context = self.coverage.context
            self._started = True
            return
        from .api import Coverage  # noqa: PLC0415 - execution-only runs do not load coverage

        if Coverage.current() is not None:
            raise _plugin.pytest.UsageError(
                "native vfy coverage does not support an enclosing active Coverage session"
            )
        worker_data_file = self._native_xdist_worker_data_file()
        data_file_options = {"data_file": worker_data_file} if worker_data_file is not None else {}
        self.coverage = Coverage(
            **data_file_options,
            source=self._source,
            branch=self.options.cov_branch,
            decisions=self.options.cov_decisions,
            data_suffix=self._is_worker
            or (self._is_distributed and not _plugin.is_native_xdist(self.config)),
            config_file=self._config_file,
        )
        # pytest-cov silences these warnings where the measured modules are expected
        # to be absent: a worker sees part of the suite and the controller runs none.
        controller = _plugin.is_xdist_controller(self.config)
        self.coverage._warn_unimported_source = not (
            controller or _plugin.is_xdist_worker(self.config)
        )
        self.coverage._warn_no_data = not controller
        if self._native_bridge:
            data_path = _plugin.Path(self.coverage.get_data().data_filename())
            if not data_path.parent.is_dir():
                raise _plugin.pytest.UsageError(
                    "native pytest vfy coverage requires an existing data-file parent "
                    "directory: "
                    f"{data_path.parent}"
                )
        # Global LINE/PY_START events cover pytest's imports. A second loader
        # hook can leave assertion-rewritten tests uninstrumented on CPython 3.12+.
        self._base_context = self.coverage.context
        if self._native_bridge and self.options.cov_append and not self._is_worker:
            # Keep existing data out of the collector, including the alias-aware
            # start path. Publication reads the append base inside its transaction.
            self.coverage.data._use_suffix(True)
        if not self._native_bridge and not self._is_worker:
            if not self.options.cov_append:
                self.coverage.erase()
            elif self._is_distributed:
                self.coverage.load()
            if not self._is_distributed:
                # Keep prior append data out of the incoming parent shard:
                # publication preserves it as the unremapped combine base.
                self.coverage.data._use_suffix(True)
        self.coverage.start()
        try:
            self._install_subprocess_environment()
        except BaseException:
            self.coverage.stop()
            self._cleanup_native_child_data()
            raise
        self._started = True
        _plugin._profile_end("collector_startup", started)

    def _native_xdist_worker_data_file(self) -> str | None:
        """Keep collocated workers' shards inside the controller-owned directory."""
        worker_input = getattr(self.config, "workerinput", {})
        if (
            self._native_bridge
            and self._is_worker
            and _plugin.is_native_xdist(self.config)
            and worker_input.get("vfy_master_host") == _plugin.socket.gethostname()
            and worker_input.get("vfy_master_topdir") == self._topdir
        ):
            worker_data_file = worker_input.get("vfy_native_worker_data_file")
            if not isinstance(worker_data_file, str):
                raise RuntimeError("native pytest-xdist worker lost its staged coverage path")
            return worker_data_file
        return None

    def _native_accept(self) -> None:
        """Allow the native runner to publish coverage after suite preflight."""
        if not self._native_bridge:
            raise RuntimeError("native pytest coverage bridge is not active")
        self._native_accepted = True

    def _native_parallel_base(self) -> str | None:
        """Reserve worker shards inside this coverage session's staging directory."""
        if self._disabled:
            return None
        if not self._native_bridge or self.coverage is None or self._native_child_data is None:
            raise RuntimeError("native parallel coverage requires an active staging directory")
        self._native_parallel = True
        return str(
            _plugin.Path(self._native_child_data.name)
            / _plugin.Path(self.coverage.data.base_filename()).name
        )

    def _adopt_fork_worker(self, shard: str) -> None:
        """Make this forked child write its own shard and leave the controller's files alone.

        The controller's staging directory also holds every sibling's shard and
        the subprocess shards of all workers. Keep the inherited
        ``TemporaryDirectory`` referenced until the child exits with ``os._exit``:
        collecting it would run its finalizer and delete that directory.
        """
        if self.coverage is None or self._native_child_data is None:
            raise RuntimeError("a forked coverage worker requires an active staging directory")
        self.coverage._adopt_forked_data_file(shard)
        self._inherited_child_data, self._native_child_data = self._native_child_data, None
        self._fork_worker = True

    def _finish_fork_worker(self) -> None:
        """Publish the shard of a forked child; the controller combines and reports."""
        assert self.coverage is not None
        try:
            self.coverage.stop()
            self.coverage._prepare_save()
            self.coverage.data.write()
        finally:
            self._started = False

    def _native_phase(self, nodeid: str, phase: str, no_cover: bool) -> None:
        """Apply vfy's test context at the native runner's phase boundary."""
        if not self._native_bridge:
            raise RuntimeError("native pytest coverage bridge is not active")
        if self.coverage is None:
            return
        if phase not in {"setup", "run", "teardown"}:
            raise ValueError(f"invalid native pytest phase: {phase!r}")
        if self.coverage._started and (self._selection_only or self.options.cov_context == "test"):
            context = f"{nodeid}|{phase}"
            if self._base_context:
                context = f"{self._base_context}|{context}"
            self.coverage.switch_context(context)
        if phase == "run" and no_cover:
            self.coverage.stop()
            self._native_disabled_call = True

    def _native_phase_complete(self, phase: str) -> None:
        """Resume collection after a call excluded by ``no_cover``."""
        if phase != "run":
            raise ValueError(f"invalid native pytest phase completion: {phase!r}")
        if self._native_disabled_call:
            if self.coverage is None:
                raise RuntimeError("native pytest coverage ended during a no_cover call")
            self.coverage.start()
            self._native_disabled_call = False

    def _native_partial_result(self, result: NativeRunResult) -> None:
        """Forward completed native phases to vfy's registered result observer."""
        if not self._native_bridge:
            raise RuntimeError("native pytest coverage bridge is not active")
        observer = self.config.pluginmanager.getplugin("_vfy_run_observer")
        if not isinstance(observer, _plugin._VfyRunObserver) or not observer._native_bridge:
            raise RuntimeError("native pytest result observer is not registered")
        observer._native_partial_result(result)

    def pytest_unconfigure(self, config: pytest.Config) -> None:
        if self._native_bridge and not self._finished and not self._disabled:
            self._abort_native_collection()

    def _install_subprocess_environment(self) -> None:
        assert self.coverage is not None
        child_data_file = None
        if self._native_bridge:
            # Collection can spawn children before native preflight accepts the suite.
            # Stage their shards so a rejection leaves the public data file intact.
            base = _plugin.Path(self.coverage.data.base_filename())
            staging_parent = base.parent
            worker_input = getattr(self.config, "workerinput", {})
            if (
                self._is_worker
                and _plugin.is_native_xdist(self.config)
                and worker_input.get("vfy_master_host") == _plugin.socket.gethostname()
                and worker_input.get("vfy_master_topdir") == self._topdir
            ):
                controller_data = worker_input.get("vfy_native_child_data_file")
                if not isinstance(controller_data, str):
                    raise RuntimeError(
                        "native pytest-xdist worker lost its controller coverage staging directory"
                    )
                # A crashed worker cannot clean up its subprocess shards. The
                # collocated controller owns their enclosing staging directory.
                staging_parent = _plugin.Path(controller_data).parent
            self._native_child_data = _plugin.tempfile.TemporaryDirectory(
                prefix=".vfy-native-child-", dir=staging_parent
            )
            child_data_file = str(_plugin.Path(self._native_child_data.name) / base.name)
        self._subprocess_scope = _plugin.subprocess_environment(
            self.coverage, data_file=child_data_file
        )
        self._subprocess_scope.__enter__()

    def _restore_subprocess_environment(self) -> None:
        if self._subprocess_scope is not None:
            self._subprocess_scope.__exit__(None, None, None)
            self._subprocess_scope = None

    def _cleanup_native_child_data(self) -> None:
        if self._native_child_data is not None:
            self._native_child_data.cleanup()
            self._native_child_data = None

    @_plugin.pytest.hookimpl(tryfirst=True)
    def pytest_configure(self, config: pytest.Config) -> None:
        self.config = config
        self._is_worker = hasattr(config, "workerinput")
        # Start before xdist workers import conftests and test modules during
        # configuration. The controller waits for sessionstart and does not trace tests.
        if (
            not self._disabled
            and not self._started
            and (self._is_worker or not self._is_distributed)
        ):
            self._start()

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        self.config = session.config
        self._is_worker = hasattr(session.config, "workerinput")
        if not self._disabled and not self._started:
            self._start()

    @_plugin.pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: WorkerController) -> None:
        node.workerinput.update(
            {
                "vfy_master_host": _plugin.socket.gethostname(),
                "vfy_master_topdir": self._topdir,
            }
        )
        if self._native_bridge and not self._disabled and _plugin.is_xdist_controller(self.config):
            assert self.coverage is not None
            assert self._native_child_data is not None
            node.workerinput["vfy_native_child_data_file"] = str(
                _plugin.Path(self._native_child_data.name)
                / _plugin.Path(self.coverage.data.base_filename()).name
            )
            worker_dir = _plugin.tempfile.mkdtemp(
                prefix="worker-", dir=self._native_child_data.name
            )
            node.workerinput["vfy_native_worker_data_file"] = str(
                _plugin.Path(worker_dir) / _plugin.Path(self.coverage.data.base_filename()).name
            )

    @_plugin.pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: WorkerController, error: object) -> None:
        output = getattr(node, "workeroutput", {})
        worker_id = str(getattr(node.gateway, "id", "unknown"))
        if "vfy_worker_id" not in output:
            self._failed_workers.append(worker_id)
            return
        payload = output.get("vfy_worker_data")
        if payload is not None:
            self._worker_payloads.append((payload, output["vfy_worker_topdir"]))
        elif self._native_bridge and _plugin.is_native_xdist(self.config):
            self._worker_data_paths.append(output["vfy_worker_data_file"])
        if self._record_controller_durations:
            self._worker_test_durations.extend(output.get("vfy_test_durations", []))

    def _phase_context(self, item: pytest.Item, phase: str) -> None:
        if (
            self.coverage is not None
            and self.coverage._started
            and (self._selection_only or self.options.cov_context == "test")
        ):
            context = f"{item.nodeid}|{phase}"
            if self._base_context:
                context = f"{self._base_context}|{context}"
            self.coverage.switch_context(context)

    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        self._phase_context(item, "setup")

    @_plugin.pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None, Result[None], None]:
        self._phase_context(item, "run")
        # Custom ``pytest.Item`` subclasses have no fixture names.
        disabled = bool(
            item.get_closest_marker("no_cover") or "no_cover" in getattr(item, "fixturenames", ())
        )
        if disabled and self.coverage is not None:
            self.coverage.stop()
        yield
        if disabled and self.coverage is not None:
            self.coverage.start()

    def pytest_runtest_teardown(self, item: pytest.Item) -> None:
        self._phase_context(item, "teardown")

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """Keep one Rust-history timing per test, including xdist workers."""
        if report.when == "call" and (self._is_worker or self._record_controller_durations):
            self._test_durations[report.nodeid] = max(0.0, float(report.duration) * 1000.0)

    def _combine_local_data(self) -> Coverage:
        assert self.coverage is not None
        base = _plugin.Path(self.coverage.data.base_filename())
        from .api import Coverage  # noqa: PLC0415 - only coverage finalization needs the API

        combining = Coverage(
            data_file=str(base),
            source=self._source,
            branch=self.options.cov_branch,
            decisions=self.options.cov_decisions,
            config_file=self._config_file,
        )
        if base.is_file():
            combining.load()
        paths = []
        if self._is_distributed or not self._native_bridge:
            paths.append(str(base.parent))
        if self._native_child_data is not None:
            paths.append(self._native_child_data.name)
        combining.combine(paths, keep=False)
        return combining

    def _stop_collection(self) -> None:
        if self.coverage is None or not self._started:
            return
        if self._automatic:
            _plugin.finish()
        else:
            self.coverage.stop()
            self.coverage.save()
        self._restore_subprocess_environment()
        self._started = False

    def _finish_worker(self, config: pytest.Config) -> None:
        assert self.coverage is not None
        if self._native_bridge and _plugin.is_native_xdist(config):
            from .data import (  # noqa: PLC0415 - native coverage workers finalize their shards
                discover_parallel_files,
            )

            try:
                self.coverage.stop()
                self.coverage._prepare_save()
                child_data = self._native_child_data
                child_paths = (
                    discover_parallel_files(
                        str(
                            _plugin.Path(child_data.name)
                            / _plugin.Path(self.coverage.data.base_filename()).name
                        )
                    )
                    if child_data is not None
                    else []
                )
                if child_paths:
                    self.coverage.combine(child_paths, strict=True)
                else:
                    self.coverage.data.write()
            finally:
                self._restore_subprocess_environment()
                self._started = False
                self._cleanup_native_child_data()
        else:
            self._stop_collection()
        # xdist attaches these protocol dictionaries only in a worker process.
        worker_input = getattr(config, "workerinput")  # noqa: B009 - xdist attaches this dictionary to worker Config objects
        worker_output = getattr(config, "workeroutput")  # noqa: B009 - xdist attaches this dictionary to worker Config objects
        collocated = (
            worker_input.get("vfy_master_host") == _plugin.socket.gethostname()
            and worker_input.get("vfy_master_topdir") == self._topdir
        )
        worker_output["vfy_worker_id"] = worker_input.get("workerid", "worker")
        worker_output["vfy_test_durations"] = list(self._test_durations.items())
        if self._native_bridge and _plugin.is_native_xdist(config):
            worker_output["vfy_worker_data_file"] = self.coverage.data.data_filename()
        if not collocated:
            if not (self._native_bridge and _plugin.is_native_xdist(config)):
                self.coverage = self._combine_local_data()
            worker_output.update(
                {
                    "vfy_worker_topdir": self._topdir,
                    "vfy_worker_data": self.coverage.get_data().dumps(),
                }
            )

    def _finish_master(self, session: pytest.Session) -> bool:
        from .data import (  # noqa: PLC0415 - only coverage finalization needs storage
            discover_parallel_files,
        )

        started = _plugin._profile_begin()
        assert self.coverage is not None
        try:
            if self._native_bridge:
                self.coverage.stop()
                if (
                    session.exitstatus == _plugin.pytest.ExitCode.INTERNAL_ERROR
                    and _plugin.is_native_xdist(self.config)
                    and _plugin.is_xdist_controller(self.config)
                ):
                    # Suppress partial result and history publication as well as coverage.
                    self._native_finalization_failed = True
                    return False
                if _plugin.is_native_xdist(self.config) and self._failed_workers:
                    raise RuntimeError(
                        "native pytest-xdist workers did not publish coverage: "
                        + ", ".join(self._failed_workers)
                    )
                observer = self.config.pluginmanager.getplugin("_vfy_run_observer")
                if (
                    _plugin.is_native_xdist(self.config)
                    and isinstance(observer, _plugin._VfyRunObserver)
                    and observer.infrastructure_failed
                ):
                    raise RuntimeError("native pytest-xdist failed before coverage publication")
                if self._native_parallel and self._native_child_data is None:
                    raise RuntimeError("native parallel coverage lost its staged worker data")
                self.coverage._prepare_save()
                self._merge_worker_payloads()
                child_data = self._native_child_data
                paths = list(self._worker_data_paths)
                base = self.coverage.data.base_filename()
                if child_data is not None and (
                    self._native_parallel
                    or discover_parallel_files(
                        str(_plugin.Path(child_data.name) / _plugin.Path(base).name)
                    )
                ):
                    paths.append(child_data.name)
                if self.options.cov_append:
                    self.coverage.data._publish(
                        paths,
                        append=True,
                        relative_files=self.coverage.relative_files,
                    )
                elif paths:
                    # Validate parent and child data before replacing the public database.
                    self.coverage.combine(paths, strict=True)
                else:
                    self.coverage.data.write()
            else:
                if not self._is_distributed and not self._automatic:
                    self.coverage.stop()
                    self.coverage._prepare_save()
                    self.coverage.data._publish(
                        [str(_plugin.Path(self.coverage.data.base_filename()).parent)],
                        append=self.options.cov_append,
                        relative_files=self.coverage.relative_files,
                    )
                else:
                    self._stop_collection()
                    if self._is_distributed or discover_parallel_files(
                        self.coverage.data.base_filename()
                    ):
                        self.coverage = self._combine_local_data()
        finally:
            self._restore_subprocess_environment()
            self._started = False
            self._cleanup_native_child_data()
            for path in self._worker_data_paths:
                _plugin.Path(path).unlink(missing_ok=True)
        if not self._native_bridge and self._merge_worker_payloads():
            self.coverage.save()
        history_path = _plugin.os.getenv("VFY_TEST_HISTORY")
        if history_path and not _plugin.os.getenv("VFY_TEST_RESULTS"):
            records = [*self._test_durations.items(), *self._worker_test_durations]
            if records:
                _plugin.update_test_history(history_path, records)
        _plugin._profile_end("persistence", started)
        return True

    def _merge_worker_payloads(self) -> bool:
        from .data import CoverageData  # noqa: PLC0415 - remote coverage payloads need storage

        assert self.coverage is not None
        for payload, worker_topdir in self._worker_payloads:
            data = CoverageData(no_disk=True)
            data.loads(payload)

            aliases = [
                *[list(paths) for paths in self._config.get("paths", {}).values()],
                [self._topdir, worker_topdir],
            ]
            data._store = data._store.remap_paths(aliases)
            self.coverage.get_data().update(data)
        return bool(self._worker_payloads)

    def _precision(self) -> int:
        return int(self.options.cov_precision)

    def _fail_under(self) -> float | None:
        if not self._enforce_thresholds:
            return None
        value = self.options.cov_fail_under
        return None if value is None else float(value)

    def _write_reports(self) -> None:
        started = _plugin._profile_begin()
        from .pytest_reports import (  # noqa: PLC0415 - reporting is optional during pytest startup
            coverage_heading,
            write_pytest_reports,
        )

        assert self.coverage is not None
        if self._reports or self._fail_under():
            self.report.write(coverage_heading())
        self.total, semantic = write_pytest_reports(
            self.coverage,
            self._reports,
            self._config,
            self.report,
            precision=self._precision(),
            decisions=self.options.cov_decisions,
            decision_report=self.options.cov_decision_report,
            source=self._source or [],
            history_path=_plugin.os.getenv("VFY_TEST_HISTORY"),
        )
        if semantic is not None:
            self._semantic = semantic
        _plugin._profile_end("reporting", started)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if self._native_bridge and not self._native_accepted and not self._disabled:
            self._abort_native_collection()
            return
        if self._finished or self._disabled or self.coverage is None:
            return
        self._finished = True
        try:
            if self._is_worker:
                self._finish_worker(session.config)
                return
            if self._fork_worker:
                self._finish_fork_worker()
                return
            if not self._finish_master(session):
                return
        except BaseException:
            if self._native_bridge:
                self._native_finalization_failed = True
            raise
        if self._selection_only:
            return
        self._finish_reports(session)

    def _finish_reports(self, session: pytest.Session) -> None:
        assert self.coverage is not None
        failed = bool(session.testsfailed)
        if not failed:
            from .pytest_reports import (  # noqa: PLC0415 - only selected runs rebuild coverage
                reconstruct_selected_coverage,
            )

            reconstruct_selected_coverage(self.coverage)
        should_report = (
            self._reports or self._fail_under() or self.options.cov_decisions
        ) and not (failed and self.options.no_cov_on_fail)
        if should_report:
            try:
                with self.coverage._report_batch():
                    self._write_reports()
            except (OSError, _plugin.VfyError, ValueError, _plugin.re.error) as exc:
                self.total = 0.0
                self.report.write(f"WARNING: Failed to generate report: {exc}\n")
        threshold = self._fail_under()
        if (
            threshold is not None
            and not self.options.collectonly
            and self.total is not None
            and _plugin._coverage_threshold_failed(self.total, threshold, self._precision())
        ):
            reporter = session.config.pluginmanager.getplugin("terminalreporter")
            if reporter is not None:
                message = _plugin._coverage_failure_message(
                    self.total, threshold, self._precision()
                )
                reporter.write(f"\nERROR: {message}\n", red=True, bold=True)
            session.testsfailed += 1
            session.exitstatus = _plugin.pytest.ExitCode.TESTS_FAILED
        if self.options.cov_decisions and hasattr(self, "_semantic") and self._enforce_thresholds:
            semantic = self._semantic
            thresholds = (
                (self.options.cov_fail_under_decisions, semantic.decision_percent, "decisions"),
                (self.options.cov_fail_under_conditions, semantic.condition_percent, "conditions"),
                (self.options.cov_fail_under_mcdc, semantic.mcdc_percent, "MC/DC"),
            )
            for minimum, actual, label in thresholds:
                if minimum is not None and actual < minimum:
                    session.exitstatus = _plugin.pytest.ExitCode.TESTS_FAILED
                    self.report.write(
                        f"FAIL Required semantic {label} coverage of {minimum:g}% not reached; "
                        f"actual {actual:.2f}%\n"
                    )

    def _abort_native_collection(self) -> None:
        """Release preflight-only collection without replacing existing data."""
        if self.coverage is None or not self._started:
            return
        self.coverage.stop()
        self._restore_subprocess_environment()
        self._cleanup_native_child_data()
        self._started = False
        self._finished = True

    def pytest_terminal_summary(self, terminalreporter: TerminalReporter) -> None:
        if self._disabled or self.total is None:
            return
        terminalreporter.write_sep("=", "tests coverage")
        if self._failed_workers:
            terminalreporter.write(
                "Workers without coverage data: " + ", ".join(self._failed_workers) + "\n"
            )
        terminalreporter.write(self.report.getvalue())
        threshold = self._fail_under()
        if threshold is not None and threshold > 0:
            # pytest-cov labels the line with the unrounded total; the exit status
            # uses the rounded comparison in pytest_sessionfinish.
            failed = self.total < threshold
            prefix = "FAIL " if failed else ""
            reached = "not reached" if failed else "reached"
            terminalreporter.write(
                f"{prefix}Required test coverage of {threshold:g}% {reached}. "
                f"Total coverage: {self.total:.2f}%\n",
                red=failed,
                bold=failed,
                green=not failed,
            )
