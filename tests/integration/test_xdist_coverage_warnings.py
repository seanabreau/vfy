"""Match pytest-cov's warning policy for real xdist processes."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest


@pytest.mark.parametrize("workers", ["0", "2"])
@pytest.mark.parametrize("measured", [False, True])
@pytest.mark.parametrize("route", ["plugin", pytest.param("native", marks=requires_native_pytest)])
def test_xdist_coverage_warnings_match_pytest_cov(
    tmp_path: Path, workers: str, measured: bool, route: str
) -> None:
    projects = {name: VfyProject(tmp_path / name) for name in ("stock", "vfy")}
    for project in projects.values():
        project.write(".coveragerc", "[run]\nsource_pkgs = pkg\n")
        project.write("pkg/__init__.py", "VALUE = 1\n")
        project.write(
            "test_app.py",
            ("import pkg\n" if measured else "")
            + "def test_value(pytestconfig):\n"
            + ("    assert hasattr(pytestconfig, 'workerinput')\n" if workers == "2" else "")
            + ("    assert pkg.VALUE == 1\n" if measured else "    assert True\n"),
        )
    arguments = (f"--numprocesses={workers}", "--cov", "--cov-report=", "-q")
    if measured and workers == "2":
        arguments += (
            "-W",
            "error:Module pkg was never imported",
            "-W",
            "error:No data was collected",
        )
    stock = (
        projects["stock"]
        .run_python("-m", "pytest", "-p", "pytest_cov.plugin", "-p", "xdist.plugin", *arguments)
        .expect(0)
    )
    candidate = (
        projects["vfy"].run_pytest(*arguments)
        if route == "plugin"
        else projects["vfy"].run_vfy(
            "test", "--engine=pytest-native", "--no-replay", "-p", "xdist.plugin", *arguments
        )
    ).expect(0)
    for warning in ("module-not-imported", "no-data-collected"):
        reference_count = (stock.stdout + stock.stderr).count(f"({warning})")
        candidate_count = (candidate.stdout + candidate.stderr).count(f"({warning})")
        assert bool(candidate_count) == bool(reference_count), candidate.stdout + candidate.stderr
    if measured:
        assert projects["vfy"].lines("pkg/__init__.py") == [1]
