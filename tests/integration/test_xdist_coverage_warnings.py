"""Match pytest-cov's warning policy for real xdist processes."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest


@pytest.mark.parametrize("route", ["plugin", "cli"])
@pytest.mark.parametrize("append", [False, True])
def test_stock_xdist_reports_initial_controller_conftest(
    tmp_path: Path, route: str, append: bool
) -> None:
    projects = {name: VfyProject(tmp_path / name) for name in ("stock", "vfy")}
    for name, project in projects.items():
        project.write(
            "conftest.py",
            "import os\nif not os.environ.get('PYTEST_XDIST_WORKER'):\n    CONTROLLER_ONLY = 1\n",
        )
        for file in ("first", "second"):
            project.write(
                f"test_{file}.py",
                "from pathlib import Path\n"
                "def test_case(worker_id):\n"
                "    Path(f'worker-{worker_id}').touch()\n",
            )
        if append:
            project.write("prior.py", "PRIOR = 1\n")
            project.run_coverage_py("run", "--branch", "prior.py").expect(0)
        flags = (
            "--numprocesses=2",
            "--dist=loadfile",
            "--cov=.",
            "--cov-branch",
            "--cov-context=test",
            "--cov-report=",
            "-q",
        )
        if append:
            flags += ("--cov-append",)
        if name == "stock":
            result = project.run_python(
                "-m", "pytest", "-p", "pytest_cov.plugin", "-p", "xdist.plugin", *flags
            )
        elif route == "plugin":
            result = project.run_pytest(*flags)
        else:
            result = project.run_vfy("test", "--engine=pytest", "--all", "--no-replay", *flags)
        result.expect(0)
        assert "2 passed" in result.stdout
        assert {path.name for path in project.root.glob("worker-*")} == {"worker-gw0", "worker-gw1"}
    stock, candidate = projects["stock"], projects["vfy"]
    stock_data, candidate_data = stock.data(), candidate.data()
    stock_data.set_query_context("")
    candidate_data.set_query_context("")
    stock_path, candidate_path = stock.root / "conftest.py", candidate.root / "conftest.py"
    assert stock_data.lines(str(stock_path)) == [1, 2, 3]
    assert candidate_data.lines(str(candidate_path)) == stock_data.lines(str(stock_path))
    assert sorted(candidate_data.arcs(str(candidate_path)) or []) == sorted(
        stock_data.arcs(str(stock_path)) or []
    )
    if append:
        assert candidate.lines("prior.py") == stock.lines("prior.py") == [1]


@pytest.mark.parametrize("append", [False, True])
def test_stock_xdist_releases_coverage_after_initial_conftest_error(
    tmp_path: Path, append: bool
) -> None:
    project = VfyProject(tmp_path)
    project.write("conftest.py", "raise RuntimeError('invalid conftest')\n")
    project.write("test_app.py", "def test_example():\n    assert True\n")
    project.write("prior.py", "PRIOR = 1\n")
    project.run_coverage_py("run", "prior.py").expect(0)
    result = project.run_python(
        "-c",
        "from pathlib import Path\n"
        "import sys\n"
        "import pytest\n"
        "from vfy import Coverage\n"
        "data = Path('.coverage')\n"
        "prior = data.read_bytes()\n"
        "args = ['-p', 'vfy.pytest_plugin', '-p', 'xdist.plugin',"
        " '-n', '2', '--cov=.', '--cov-report=', '-q', *sys.argv[1:]]\n"
        "assert pytest.main(args) == pytest.ExitCode.USAGE_ERROR\n"
        "assert Coverage.current() is None\n"
        "if '--cov-append' in args:\n"
        "    assert data.read_bytes() == prior\n"
        "else:\n"
        "    assert not data.exists()\n"
        "assert not list(Path.cwd().glob('.coverage.*'))\n"
        "Path('conftest.py').write_text('VALUE = 1\\n')\n"
        "assert pytest.main(args) == pytest.ExitCode.OK\n"
        "assert Coverage.current() is None\n",
        *(("--cov-append",) if append else ()),
    ).expect(0)
    assert "invalid conftest" in result.stderr
    assert project.lines("conftest.py") == [1]


def test_stock_xdist_preserves_automatic_coverage_after_conftest_error(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("conftest.py", "raise RuntimeError('invalid conftest')\n")
    result = project.run_python(
        "-c",
        "import pytest\n"
        "from vfy import Coverage\n"
        "from vfy.process_startup import start\n"
        "automatic = start(options={'source': ['.']})\n"
        "assert automatic is not None\n"
        "assert pytest.main(['-p', 'vfy.pytest_plugin', '-p', 'xdist.plugin',"
        " '-n', '2', '--cov=.']) == pytest.ExitCode.USAGE_ERROR\n"
        "assert Coverage.current() is automatic\n",
    ).expect(0)
    assert "invalid conftest" in result.stderr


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
