"""The native reporter keeps pytest's totals with detailed summaries disabled."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest
_ENV = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}


@pytest.mark.parametrize("route", ["stock", "native", "native_parallel", "xdist"])
@pytest.mark.parametrize("case", ["pass", "fail", "empty"])
def test_no_summary_keeps_totals(tmp_path: Path, route: str, case: str) -> None:
    project = VfyProject(tmp_path)
    if case != "empty":
        project.write("test_case.py", f"def test_case():\n    assert {case == 'pass'}\n")
    args = ("--no-summary", "-q")
    if route == "stock":
        result = project.run_python("-m", "pytest", *args, env=_ENV)
    else:
        extra = ("--workers=2",) if route == "native_parallel" else ()
        xdist = ("-p", "xdist", "--numprocesses=2") if route == "xdist" else ()
        result = project.run_vfy(
            "test", "--engine=pytest-native", "--no-cov", *extra, *xdist, *args, env=_ENV
        )
    expected = {"pass": (0, "1 passed"), "fail": (1, "1 failed"), "empty": (5, "no tests ran")}
    status, text = expected[case]
    assert result.returncode == status, result.stdout + result.stderr
    assert text in result.stdout
    assert "FAILURES" not in result.stdout
    assert "short test summary info" not in result.stdout


def test_no_summary_does_not_revive_disabled_terminal(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_case.py", "def test_case(): pass\n")
    project.write(
        "conftest.py",
        "def pytest_collection_modifyitems(config):\n"
        "    reporter = config.pluginmanager.getplugin('terminalreporter')\n"
        "    config.pluginmanager.unregister(reporter)\n",
    )
    result = project.run_vfy(
        "test",
        "--engine=pytest-native",
        "--no-cov",
        "--no-summary",
        "--durations=1",
        "-q",
        env=_ENV,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" not in result.stdout
    assert "slowest" not in result.stdout


def test_no_terminal_plugin_without_terminal_options(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_case.py", "def test_case(): pass\n")
    result = project.run_vfy(
        "test", "--engine=pytest-native", "--no-cov", "-p", "no:terminal", env=_ENV
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" not in result.stdout


@pytest.mark.parametrize("route", ["stock", "native"])
def test_no_summary_preserves_junit_and_suppresses_details(tmp_path: Path, route: str) -> None:
    project = VfyProject(tmp_path)
    project.write("test_case.py", "def test_case(): print('captured output')\n")
    args = ("--no-summary", "-q", "-rP", "--durations=1", "--junitxml=report.xml")
    result = (
        project.run_python("-m", "pytest", *args, env=_ENV)
        if route == "stock"
        else project.run_vfy("test", "--engine=pytest-native", "--no-cov", *args, env=_ENV)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert "captured output" not in result.stdout
    assert ("slowest" in result.stdout) == (tuple(map(int, pytest.version_tuple[:2])) >= (9, 2))
    assert (project.root / "report.xml").is_file()


@pytest.mark.parametrize("route", ["serial", "native_parallel", "xdist"])
@pytest.mark.parametrize(
    "duration_options",
    [("--durations=1", "--durations-min=0"), ("--durations=0", "--durations-min=60")],
)
def test_no_summary_duration_sections_match_pytest(
    tmp_path: Path, route: str, duration_options: tuple[str, str]
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_slow.py", "import time\ndef test_slow(): time.sleep(0.1)\n")
    project.write("test_fast.py", "def test_fast(): assert False, 'detailed failure'\n")
    args = ("--no-summary", "-q", *duration_options)
    xdist = ("-p", "xdist", "--numprocesses=2") if route == "xdist" else ()
    workers = ("--workers=2",) if route == "native_parallel" else ()
    stock = project.run_python("-m", "pytest", *xdist, *args, env=_ENV)
    native = project.run_vfy(
        "test", "--engine=pytest-native", "--no-cov", *xdist, *workers, *args, env=_ENV
    )

    def duration_section(stdout: str) -> list[str]:
        return [
            re.sub(r"^\d+\.\d+s\s+", "", line).strip("= ")
            for line in stdout.splitlines()
            if "slowest" in line or "durations <" in line or re.match(r"^\d+\.\d+s\s+", line)
        ]

    for result in (stock, native):
        result.expect(1)
        assert "1 failed, 1 passed" in result.stdout
        assert "detailed failure" not in result.stdout
        assert "short test summary info" not in result.stdout
    expected = duration_section(stock.stdout)
    if tuple(map(int, pytest.version_tuple[:2])) >= (9, 2):
        assert sum(line.startswith("slowest") for line in expected) == 1
    assert duration_section(native.stdout) == expected


@pytest.mark.parametrize("route", ["stock", "native"])
def test_no_summary_reports_junit_path_like_pytest(tmp_path: Path, route: str) -> None:
    project = VfyProject(tmp_path)
    project.write("test_case.py", "def test_case(): pass\n")
    args = ("--no-summary", "--durations=1", "--durations-min=0", "--junitxml=report.xml")
    result = (
        project.run_python("-m", "pytest", *args, env=_ENV)
        if route == "stock"
        else project.run_vfy("test", "--engine=pytest-native", "--no-cov", *args, env=_ENV)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    junit = [i for i, line in enumerate(lines) if "generated xml file" in line]
    durations = [i for i, line in enumerate(lines) if "slowest" in line]
    if tuple(map(int, pytest.version_tuple[:2])) >= (9, 2):
        assert len(junit) == len(durations) == 1
        assert junit[0] < durations[0]
    else:
        assert not junit
        assert not durations


@pytest.mark.parametrize("route", ["stock", "native"])
def test_no_summary_preserves_pytest_version_hook_semantics(tmp_path: Path, route: str) -> None:
    project = VfyProject(tmp_path)
    project.write("test_case.py", "def test_case(): pass\n")
    project.write(
        "conftest.py",
        "from pathlib import Path\n"
        "def pytest_configure(config):\n"
        "    for impl in config.hook.pytest_terminal_summary.get_hookimpls():\n"
        "        if impl.plugin_name == 'benchmark':\n"
        "            original = impl.function\n"
        "            def observed(terminalreporter):\n"
        "                Path('benchmark-summary-called').touch()\n"
        "                return original(terminalreporter)\n"
        "            impl.function = observed\n",
    )
    args = ("-p", "benchmark", "--no-summary", "-q")
    result = (
        project.run_python("-m", "pytest", *args, env=_ENV)
        if route == "stock"
        else project.run_vfy("test", "--engine=pytest-native", "--no-cov", *args, env=_ENV)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert (project.root / "benchmark-summary-called").exists() == (
        tuple(map(int, pytest.version_tuple[:2])) >= (9, 2)
    )


@pytest.mark.parametrize("route", ["stock", "native"])
def test_no_summary_includes_sessionfinish_warnings(tmp_path: Path, route: str) -> None:
    project = VfyProject(tmp_path)
    project.write("test_case.py", "def test_case(): pass\n")
    project.write(
        "conftest.py",
        "import warnings\ndef pytest_sessionfinish(): warnings.warn('late warning')\n",
    )
    args = ("--no-summary", "-q")
    result = (
        project.run_python("-m", "pytest", *args, env=_ENV)
        if route == "stock"
        else project.run_vfy("test", "--engine=pytest-native", "--no-cov", *args, env=_ENV)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed, 1 warning" in result.stdout
