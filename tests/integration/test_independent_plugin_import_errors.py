"""The native runner identifies private pytest imports by installed plug-ins."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_PRIVATE_IMPORT = "from _pytest.main import Session\n"
_MISSING_SHIM = "ModuleNotFoundError: No module named '_pytest.main'"
_OPT_OUT = "Add `-p no:sugar` to run without this plug-in."
_NATIVE = ("test", "--engine=native", "--no-cov", "tests", "-q")


def _project(
    tmp_path: Path,
    *,
    source: str = _PRIVATE_IMPORT,
) -> tuple[VfyProject, dict[str, str | None]]:
    project = VfyProject(tmp_path)
    project.write(
        "tests/test_body.py",
        "from pathlib import Path\n"
        "Path('test-imported').touch()\n"
        "def test_body(): Path('test-ran').touch()\n",
    )
    # Use real importlib distribution discovery without fetching a wheel in CI.
    metadata = "installed/pytest_sugar-0.9.7.dist-info"
    project.write(f"{metadata}/METADATA", "Name: pytest-sugar\nVersion: 0.9.7\n")
    project.write(f"{metadata}/entry_points.txt", "[pytest11]\nsugar = pytest_sugar\n")
    project.write(f"{metadata}/RECORD", "pytest_sugar.py,,\n")
    project.write("installed/pytest_sugar.py", source)
    return project, {
        "PYTHONPATH": str(tmp_path / "installed"),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": None,
    }


@pytest.mark.parametrize(
    ("request_location", "expected"),
    [
        ("autoload", "pytest plug-in autoload"),
        ("cli-entry-point", "command-line -p request"),
        ("cli-module", "command-line -p request"),
        ("config", "pytest addopts"),
        ("env-addopts", "PYTEST_ADDOPTS"),
        ("env-plugins", "PYTEST_PLUGINS"),
        ("conftest", "pytest_plugins declaration"),
    ],
)
def test_sugar_private_import_identifies_the_active_request_before_collection(
    tmp_path: Path, request_location: str, expected: str
) -> None:
    project, env = _project(tmp_path)
    if request_location != "autoload":
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    arguments = []
    if request_location == "cli-entry-point":
        arguments = ["-p", "sugar"]
    elif request_location == "cli-module":
        arguments = ["-p", "pytest_sugar"]
    elif request_location == "config":
        project.write("pytest.ini", "[pytest]\naddopts = -p sugar --force-sugar\n")
    elif request_location == "env-addopts":
        project.write("pytest.ini", "[pytest]\naddopts = -q\n")
        env["PYTEST_ADDOPTS"] = "-p sugar"
    elif request_location == "env-plugins":
        env["PYTEST_PLUGINS"] = "pytest_sugar"
    elif request_location == "conftest":
        project.write("conftest.py", "pytest_plugins = ['pytest_sugar']\n")

    result = project.run_vfy(*_NATIVE, *arguments, "--junitxml=results.xml", env=env)
    result.expect(4)
    assert "vfy independent usage error" in result.stderr
    assert "pytest-sugar 0.9.7 (entry point 'sugar', module 'pytest_sugar')" in result.stderr
    assert expected in result.stderr
    assert _MISSING_SHIM in result.stderr
    if request_location == "autoload":
        assert _OPT_OUT in result.stderr
    else:
        assert "Remove the explicit plug-in request and its options" in result.stderr
    assert "Test result evidence could not be recorded" not in result.stderr
    for name in ("test-imported", "test-ran", "results.xml"):
        assert not (tmp_path / name).exists()


def test_sugar_preflight_keeps_the_startup_error_in_blocked_readiness(tmp_path: Path) -> None:
    project, env = _project(tmp_path)
    result = project.run_vfy(
        "diagnostics", "--engine=native", "--collect", "--json", "--", "tests", env=env
    )
    result.expect(0)
    readiness = json.loads(result.stdout)["test_readiness"]
    assert readiness["status"] == "blocked"
    collection = readiness["collection"]
    assert collection["status"] == "failed"
    assert collection["returncode"] == 4
    assert collection["collected_count"] is None
    assert _MISSING_SHIM in collection["diagnostic"]
    assert _OPT_OUT in collection["diagnostic"]
    assert not (tmp_path / "test-imported").exists()


@pytest.mark.parametrize("disable_autoload", [False, True])
def test_disabled_sugar_preserves_stock_collection_and_execution(
    tmp_path: Path, disable_autoload: bool
) -> None:
    project, env = _project(
        tmp_path,
        source="from pathlib import Path\nPath('sugar-imported').touch()\n" + _PRIVATE_IMPORT,
    )
    arguments = []
    if disable_autoload:
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    else:
        arguments = ["-p", "no:sugar"]
    for result in (
        project.run_pytest("tests", "-q", *arguments, env=env, load_xdist=False),
        project.run_vfy(*_NATIVE, *arguments, env=env),
    ):
        result.expect(0)
        assert "1 passed" in result.stdout
        assert not (tmp_path / "sugar-imported").exists()
    assert (tmp_path / "test-ran").is_file()


@pytest.mark.parametrize(
    ("source", "missing"),
    [
        ("import missing_sugar_dependency\n", "missing_sugar_dependency"),
        ("import nested_dependency\n", "_pytest.main"),
    ],
)
def test_other_import_failures_keep_their_original_error(
    tmp_path: Path, source: str, missing: str
) -> None:
    project, env = _project(tmp_path, source=source)
    project.write("installed/nested_dependency.py", _PRIVATE_IMPORT)
    result = project.run_vfy(*_NATIVE, env=env)
    result.expect(1)
    assert f"ModuleNotFoundError: No module named '{missing}'" in result.stderr
    assert "vfy independent usage error" not in result.stderr
    assert not (tmp_path / "test-imported").exists()


def test_project_local_module_does_not_inherit_installed_sugar_identity(tmp_path: Path) -> None:
    project, env = _project(
        tmp_path, source="raise AssertionError('unexpected installed module')\n"
    )
    project.write("pytest_sugar.py", _PRIVATE_IMPORT)
    result = project.run_vfy(*_NATIVE, env=env)
    result.expect(1)
    assert _MISSING_SHIM in result.stderr
    assert "vfy independent usage error" not in result.stderr


@pytest.mark.parametrize("explicit", [False, True])
def test_other_distribution_private_import_identifies_owned_module(
    tmp_path: Path, explicit: bool
) -> None:
    project = VfyProject(tmp_path)
    project.write("tests/test_body.py", "def test_body(): pass\n")
    metadata = "installed/example_plugin-1.2.dist-info"
    project.write(f"{metadata}/METADATA", "Name: example-plugin\nVersion: 1.2\n")
    project.write(f"{metadata}/entry_points.txt", "[pytest11]\nexample = example_plugin.plugin\n")
    project.write(
        f"{metadata}/RECORD",
        "example_plugin/__init__.py,,\nexample_plugin/plugin.py,,\nexample_plugin/internal.py,,\n",
    )
    project.write("installed/example_plugin/__init__.py", "")
    project.write("installed/example_plugin/plugin.py", "from . import internal\n")
    project.write("installed/example_plugin/internal.py", "import _pytest.vfy_missing_private\n")
    env = {
        "PYTHONPATH": str(tmp_path / "installed"),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1" if explicit else None,
    }
    arguments = ["-p", "example_plugin.plugin"] if explicit else []
    result = project.run_vfy(*_NATIVE, *arguments, env=env)
    result.expect(4)
    assert (
        "example-plugin 1.2 (entry point 'example', module 'example_plugin.plugin')"
        in result.stderr
    )
    assert "_pytest.vfy_missing_private" in result.stderr
    assert "-p no:example" in result.stderr
    assert ("command-line -p request" if explicit else "pytest plug-in autoload") in result.stderr
    assert "To use this plug-in, run the suite with pytest." in result.stderr


def test_private_import_through_pytest_py_shim_identifies_the_plug_in(tmp_path: Path) -> None:
    # pytest ships `py.py`, which imports `_pytest._py`; plug-ins reach it via `import py.path`.
    project, env = _project(tmp_path, source="import py.path\n")
    project.write("installed/py.py", "import _pytest._py.vfy_missing_error as error\n")
    result = project.run_vfy(*_NATIVE, env=env)
    result.expect(4)
    assert "pytest-sugar 0.9.7 (entry point 'sugar', module 'pytest_sugar')" in result.stderr
    assert "_pytest._py" in result.stderr
    assert _OPT_OUT in result.stderr
    assert "Test result evidence could not be recorded" not in result.stderr
    assert not (tmp_path / "test-imported").exists()
