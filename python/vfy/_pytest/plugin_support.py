"""Installed distribution identities for supported third-party pytest adapters."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import site
import sys
import sysconfig
from collections.abc import MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Literal, cast

from vfy.native import native_pytest_plugin_module_supported, pytest_plugin_version_supported

if TYPE_CHECKING:
    from importlib.metadata import Distribution, EntryPoint, PackagePath

    from _pytest.config import Config as PytestConfig

    from vfy.independent.protocol import Config as IndependentConfig

# pytest's own pytester plug-ins, which native execution runs unchanged.
PYTESTER_PLUGIN_NAMES = frozenset({"pytester", "pytester_assertions"})
PYTEST_RANDOMLY_PHASE_HOOKS = frozenset(
    {"pytest_runtest_setup", "pytest_runtest_call", "pytest_runtest_teardown"}
)
_WORKER_SEEDS_ENVIRONMENT = "VFY_NATIVE_WORKER_SEEDS"

# The PYTEST_DISABLE_PLUGIN_AUTOLOAD value of the environment vfy started in,
# as JSON (``null`` when unset), recorded when vfy disables autoloading.
_USER_AUTOLOAD_VARIABLE = "VFY_USER_PYTEST_DISABLE_PLUGIN_AUTOLOAD"


def worker_seed_options(config: PytestConfig | IndependentConfig) -> dict[str, object]:
    """Retain the configured seed values of the supported ordering plugins."""
    return {
        name: value
        for name in ("randomly_seed", "random_order_seed")
        if (value := config.getoption(name, default=None)) is not None
    }


def worker_seed_environment(
    config: PytestConfig | IndependentConfig, environment: MutableMapping[str, str]
) -> None:
    """Pass configured ordering plugin seeds to fresh vfy workers."""
    seeds = worker_seed_options(config)
    environment.pop(_WORKER_SEEDS_ENVIRONMENT, None)
    if seeds:
        environment[_WORKER_SEEDS_ENVIRONMENT] = json.dumps(seeds)


def worker_seeds() -> dict[str, object]:
    """Read the seed options provisioned by this worker's configured controller."""
    encoded = os.environ.get(_WORKER_SEEDS_ENVIRONMENT)
    return {} if encoded is None else cast("dict[str, object]", json.loads(encoded))


def disable_plugin_autoload(environment: MutableMapping[str, str]) -> None:
    """Disable pytest plug-in autoloading for a native run.

    Native runs load an explicit adapter set. The user's own setting is kept so
    the process that runs test bodies can restore it.
    """
    environment.setdefault(
        _USER_AUTOLOAD_VARIABLE, json.dumps(environment.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD"))
    )
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"


def restore_user_plugin_autoload() -> None:
    """Give test bodies the autoload setting of the environment vfy started in.

    A test that starts its own pytest process, as plug-in and tool test suites
    do, must not inherit vfy's disabled autoloading. Call this only in a process
    that runs tests and starts no further native workers.
    """
    recorded = os.environ.pop(_USER_AUTOLOAD_VARIABLE, None)
    if recorded is None:
        return
    value = json.loads(recorded)
    if value is None:
        os.environ.pop("PYTEST_DISABLE_PLUGIN_AUTOLOAD", None)
    else:
        os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = value


def _installed_distribution_roots() -> list[str]:
    scheme = sysconfig.get_paths()
    locations = {scheme["purelib"], scheme["platlib"], *site.getsitepackages()}
    if site.ENABLE_USER_SITE:
        locations.add(site.getusersitepackages())
    configured = {str(Path(location).resolve()) for location in locations}
    if len(configured) == 1:
        (root,) = configured
        if root in sys.path:
            # Aliases cannot change the order of a single active installation.
            return [root]
    return list(
        dict.fromkeys(
            root
            for entry in sys.path
            if entry and (root := str(Path(entry).resolve())) in configured
        )
    )


def installed_plugin_distribution(name: str) -> Distribution | None:
    """Find an adapter distribution in the interpreter's active installation roots.

    Project and PYTHONPATH metadata cannot establish an upstream plugin identity.
    Installation roots follow the interpreter's configured scheme and enabled sites.
    """
    # Only installed plug-in inspection needs distribution metadata.
    from importlib.metadata import Distribution  # noqa: PLC0415

    return next(iter(Distribution.discover(name=name, path=_installed_distribution_roots())), None)


def installed_pytest_plugins() -> list[tuple[Distribution, list[EntryPoint]]]:
    """Read pytest11 declarations once from the active installation roots."""
    from importlib.metadata import Distribution  # noqa: PLC0415 - plug-in discovery

    return [
        (distribution, entries)
        for distribution in Distribution.discover(path=_installed_distribution_roots())
        if (entries := [entry for entry in distribution.entry_points if entry.group == "pytest11"])
    ]


def installed_pytest_entry_points(
    plugins: Sequence[tuple[Distribution, list[EntryPoint]]],
) -> list[tuple[str, str, str, str]]:
    """Describe the distributions used for this invocation's admission decisions."""
    records = set()
    for distribution, entries in plugins:
        metadata = distribution.metadata
        name, version = metadata["Name"], metadata["Version"]
        records.update((entry.name, entry.value, name, version) for entry in entries)
    return sorted(records)


# Entry points handled by native adapters, reporting, or coverage conflict policy.
_NATIVE_POLICY_ENTRY_POINTS = frozenset(
    {
        "asyncio",
        "html",
        "html_fixtures",
        "metadata",
        "platformdirs",
        "pytest_cov",
        "pytest_mock",
        "slipcover",
        "timeout",
        "trio",
        "xdist",
        "xdist.looponfail",
    }
)


def _module_source(name: str) -> str | None:
    """Locate a module's source file without executing its packages.

    Editable installs record no package files, so the import system locates
    them. Only the top-level lookup uses ``find_spec``, which imports nothing
    for an undotted name; submodules resolve along the parent's search path.
    """
    top, _, rest = name.partition(".")
    try:
        spec = importlib.util.find_spec(top)
        for part in rest.split(".") if rest else ():
            if spec is None or spec.submodule_search_locations is None:
                return None
            spec = importlib.machinery.PathFinder.find_spec(
                f"{spec.name}.{part}", list(spec.submodule_search_locations)
            )
    except (ImportError, ValueError):
        # A broken finder or module entry leaves the plug-in unadmitted.
        return None
    if spec is None or not spec.has_location or spec.origin is None:
        return None
    return spec.origin if spec.origin.endswith(".py") else None


@dataclass(frozen=True)
class ReviewedPlugin:
    entry: Literal["env", "examples", "randomly"]
    module: str
    distribution: str
    source: str
    diagnostic: str


_PYTEST_ENV = ReviewedPlugin(
    "env",
    "pytest_env.plugin",
    "pytest-env",
    "pytest_env/plugin.py",
    "native pytest requires the installed upstream pytest-env==1.8.8 plugin",
)
PYTEST_EXAMPLES = ReviewedPlugin(
    "examples",
    "pytest_examples",
    "pytest-examples",
    "pytest_examples/__init__.py",
    "native pytest requires the installed upstream pytest-examples>=0.0.18,<0.1 plugin",
)
PYTEST_RANDOMLY = ReviewedPlugin(
    "randomly",
    "pytest_randomly",
    "pytest-randomly",
    "pytest_randomly/__init__.py",
    "--engine=pytest-native requires the installed upstream pytest-randomly plugin "
    "from a final 5.x release. Use --engine=pytest for other versions or project-local plug-ins",
)
_REVIEWED_PLUGINS = (_PYTEST_ENV, PYTEST_EXAMPLES, PYTEST_RANDOMLY)
_REVIEWED_BY_ENTRY: dict[str, ReviewedPlugin] = {
    review.entry: review for review in _REVIEWED_PLUGINS
}
_REVIEWED_BY_MODULE = {review.module: review for review in _REVIEWED_PLUGINS}


def _reviewed_distribution(review: ReviewedPlugin, installed: Distribution) -> bool:
    metadata = installed.metadata
    version = metadata.get("Version")
    return (
        metadata["Name"].lower() == review.distribution
        and isinstance(version, str)
        and pytest_plugin_version_supported(review.entry, version)
        and [
            (entry.name, entry.value)
            for entry in installed.entry_points
            if entry.group == "pytest11"
        ]
        == [(review.entry, review.module)]
    )


def _trusted_reviewed_plugin(
    review: ReviewedPlugin, plugin: object, plugin_name: str, installed: Distribution | None
) -> bool:
    if (
        plugin_name not in (review.entry, review.module)
        or not isinstance(plugin, ModuleType)
        or plugin.__name__ != review.module
        or sys.modules.get(review.module) is not plugin
    ):
        return False
    origin = getattr(plugin, "__file__", None)
    return (
        isinstance(origin, str)
        and installed is not None
        and _reviewed_distribution(review, installed)
        and Path(origin).resolve() == Path(str(installed.locate_file(review.source))).resolve()
    )


def reviewed_native_plugin(plugin: object, plugin_name: str) -> ReviewedPlugin | None:
    """Validate reserved providers before their extra hooks can register."""
    by_module = _REVIEWED_BY_MODULE.get(plugin.__name__) if isinstance(plugin, ModuleType) else None
    review = (
        by_module or _REVIEWED_BY_ENTRY.get(plugin_name) or _REVIEWED_BY_MODULE.get(plugin_name)
    )
    if review is None:
        return None
    installed = installed_plugin_distribution(review.distribution)
    if by_module is None and installed is None and review is not PYTEST_RANDOMLY:
        # An unrelated distribution may use an otherwise unclaimed entry point.
        return None
    if not _trusted_reviewed_plugin(review, plugin, plugin_name, installed):
        from .native_state import UnsupportedExtensionError  # noqa: PLC0415 - requires pytest

        raise UnsupportedExtensionError(review.diagnostic)
    return review


def trusted_native_seed_xdist_plugin(plugin: object) -> bool:
    """Recognize the installed ordering plugins' worker-input publishers."""
    plugin_type = type(plugin)
    if plugin_type.__name__ != "XdistHooks":
        return False
    module = sys.modules.get(plugin_type.__module__)
    if not isinstance(module, ModuleType) or vars(module).get("XdistHooks") is not plugin_type:
        return False
    if plugin_type.__module__ == "pytest_randomly":
        return _trusted_reviewed_plugin(
            PYTEST_RANDOMLY,
            module,
            PYTEST_RANDOMLY.module,
            installed_plugin_distribution(PYTEST_RANDOMLY.distribution),
        )
    if plugin_type.__module__ != "random_order.xdist":
        return False
    origin = getattr(module, "__file__", None)
    installed = installed_plugin_distribution("pytest-random-order")
    return (
        isinstance(origin, str)
        and installed is not None
        and pytest_plugin_version_supported("random-order", installed.version)
        and Path(origin).resolve()
        == Path(str(installed.locate_file("random_order/xdist.py"))).resolve()
    )


def native_compatible_entry_points(
    plugins: Sequence[tuple[Distribution, list[EntryPoint]]] | None = None,
    *,
    requested_names: set[str] | None = None,
) -> frozenset[tuple[str, str]]:
    """Return installed ``(entry point, module)`` plug-ins that native execution loads.

    Rust inspects ordinary modules without importing them. Reviewed adapters
    verify their installed distribution identities. Every admitted hook
    runs unchanged under native execution.

    Each call scans the installed distributions, so a long-lived watch process
    sees plug-ins installed or removed between runs. Callers scan once per
    operation and pass the result to the helpers below.
    Explicit admission inspects only the providers for the requested names.
    """
    admitted = set()
    discovered = installed_pytest_plugins() if plugins is None else plugins
    reserved_entries = {
        entry.name
        for distribution, declared in discovered
        for entry in declared
        if (review := _REVIEWED_BY_ENTRY.get(entry.name)) is not None
        and distribution.metadata["Name"].lower() == review.distribution
    }
    for distribution, declared in discovered:
<<<<<<< HEAD
        files: dict[str, PackagePath] | None = None
        for entry in declared:
            if entry.name in _NATIVE_POLICY_ENTRY_POINTS or ":" in entry.value:
                continue
            if requested_names is not None and not {entry.name, entry.value} & requested_names:
                continue
            review = _REVIEWED_BY_MODULE.get(entry.value)
            if entry.name in reserved_entries:
                review = _REVIEWED_BY_ENTRY[entry.name]
            if review is not None:
                if (entry.name, entry.value) == (review.entry, review.module) and (
                    _reviewed_distribution(review, distribution)
                ):
=======
        entries = [
            entry
            for entry in declared
            if entry.name not in _NATIVE_POLICY_ENTRY_POINTS
            and ":" not in entry.value
            and (
                requested_names is None
                or entry.name in requested_names
                or entry.value in requested_names
            )
        ]
        if not entries:
            continue
        files = {str(path).replace("\\", "/"): path for path in distribution.files or ()}
        for entry in entries:
            # Reserve both aliases: structural compatibility must not bypass
            # the reviewed early-hook provider and version.
            if entry.value == "pytest_env.plugin" or (entry.name == "env" and has_env_distribution):
                if (entry.name, entry.value) == (
                    "env",
                    "pytest_env.plugin",
                ) and _reviewed_env_distribution(distribution):
>>>>>>> vfy/main
                    admitted.add((entry.name, entry.value))
                continue
            if files is None:
                files = {str(path).replace("\\", "/"): path for path in distribution.files or ()}
            relative = entry.value.replace(".", "/")
            recorded = files.get(f"{relative}.py") or files.get(f"{relative}/__init__.py")
            source = (
                str(distribution.locate_file(recorded))
                if recorded is not None
                else _module_source(entry.value)
            )
            if source is not None and native_pytest_plugin_module_supported(source):
                admitted.add((entry.name, entry.value))
    return frozenset(admitted)


def trusted_native_compatible_plugin(plugin: ModuleType, distribution_name: str) -> bool:
    """Check admission using the loaded plug-in's installed distribution."""
    review = _REVIEWED_BY_MODULE.get(plugin.__name__)
    if review is not None:
        return distribution_name.lower() == review.distribution and _trusted_reviewed_plugin(
            review, plugin, review.module, installed_plugin_distribution(review.distribution)
        )
    installed = installed_plugin_distribution(distribution_name)
    if installed is None:
        return False
    entries = [
        entry
        for entry in installed.entry_points
        if entry.group == "pytest11" and entry.value == plugin.__name__
    ]
    return bool(native_compatible_entry_points([(installed, entries)]))


def native_compatible_plugin_names(admitted: frozenset[tuple[str, str]]) -> frozenset[str]:
    """Return the entry-point and module names of admitted installed plug-ins."""
    return frozenset(name for entry in admitted for name in entry)
