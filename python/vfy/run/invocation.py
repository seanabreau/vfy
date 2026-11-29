"""Prepare one test invocation for the controller."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from vfy.errors import VfyError
from vfy.invocation_preparation import finish, start
from vfy.source_roots import source_graph_roots
from vfy.workers import requested_worker_collection

from .engine import (
    TestEngine,
    _conflicting_asyncio_plugin,
    _resolve_pytest_configuration,
    _xdist_requested,
)
from .pytest_controller import _controller_for_engine
from .reports import _replay_cache

if TYPE_CHECKING:
    import argparse

    from vfy.independent.configuration import PytestConfiguration as _PytestConfiguration
    from vfy.invocation_preparation import PreparedInvocation

    from .pytest_controller import TestController


@dataclass(frozen=True)
class _TestInvocation:
    controller: TestController
    pytest_args: list[str]
    configuration: _PytestConfiguration
    baseline_pytest_args: tuple[str, ...]
    location: str | None
    source_roots: list[str]
    distribution: str
    native_scheduling: str | None
    replay_enabled: bool
    history_path: str
    cache_path: Path
    targets: list[str]
    worker_collection: bool = False
    worker_start: str | None = None
    startup_grace: str | None = None
    # Directories and files behind source roots, for the selection import graph.
    graph_roots: list[str] = field(default_factory=list)


def _requested_startup_grace(native_engine: bool) -> str | None:
    value = os.environ.get("VFY_NATIVE_STARTUP_GRACE_MS") if native_engine else None
    return None if value == "0" else value


def _prepare_test_invocation(
    args: argparse.Namespace,
    *,
    force_full: bool,
    configuration: _PytestConfiguration | None = None,
    prepared: PreparedInvocation | None = None,
) -> _TestInvocation:
    if force_full:
        args.mode = "full"
        args.fresh = False
    owner = start(args) if prepared is None else prepared.owner
    targets = owner.targets
    location = owner.location
    pytest_args = owner.pytest_args
    baseline_pytest_args = tuple(owner.baseline_pytest_args)
    engine = TestEngine(getattr(args, "engine", TestEngine.INDEPENDENT.value))
    independent = engine is TestEngine.INDEPENDENT
    if prepared is not None:
        configuration = prepared.configuration
    if configuration is None:
        configuration = _resolve_pytest_configuration(pytest_args, engine=engine)
    conflicting_asyncio_plugin = None if independent else _conflicting_asyncio_plugin(pytest_args)
    if conflicting_asyncio_plugin is not None:
        raise VfyError(
            "vfy test includes built-in asyncio support; remove the explicit "
            f"pytest-asyncio plug-in load ({conflicting_asyncio_plugin!r}) and remove "
            "pytest-asyncio from the project's test dependencies"
        )
    native_engine = engine is TestEngine.NATIVE
    source_roots = list(args.source or [])
    plan = (
        finish(
            args,
            owner,
            configuration,
            force_full=force_full,
            native_xdist_requested=native_engine and _xdist_requested(configuration),
        )
        if prepared is None
        else prepared.plan
    )
    controller = _controller_for_engine(plan["controller_workers"], engine)
    native_scheduling = str(plan["scheduling"]) if plan["scheduling"] is not None else None
    distribution = plan["distribution"]
    replay_enabled = plan["replay_enabled"]
    history_path = str(Path(args.history).resolve())
    cache_path = _replay_cache(args.history)
    worker_start = os.environ.get("VFY_WORKER_START") if native_engine else None
    if worker_start == "exec":
        worker_start = None
    startup_grace = _requested_startup_grace(native_engine)
    return _TestInvocation(
        controller,
        pytest_args,
        configuration,
        baseline_pytest_args,
        location,
        source_roots,
        distribution,
        native_scheduling,
        replay_enabled,
        history_path,
        cache_path,
        targets,
        # Fingerprint the requested worker policy even if configure hooks reject it.
        worker_collection=(
            native_engine
            and requested_worker_collection(
                args.workers,
                policy=os.environ.get("VFY_WORKER_COLLECTION"),
                worker_start=worker_start,
                mutation_isolation=os.environ.get("VFY_MUTATION_TEST_ISOLATION"),
            )
        ),
        worker_start=worker_start,
        startup_grace=startup_grace,
        graph_roots=source_graph_roots(source_roots),
    )


def _can_publish_green_baseline(args: argparse.Namespace, invocation: _TestInvocation) -> bool:
    return bool(
        invocation.configuration.coverage_enabled
        and (
            invocation.replay_enabled
            or (
                (
                    args.mode == "full"
                    or getattr(args, "_test_engine", None) == TestEngine.INDEPENDENT
                )
                and not invocation.configuration.projection["filtered_scope"]
                and "--cov-append" not in invocation.configuration.effective_args
            )
        )
    )
