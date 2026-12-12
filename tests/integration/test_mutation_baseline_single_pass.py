"""Public mutation baseline collection behavior."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tests.support.platforms import requires_native_pytest
from tests.support.vfy_project import VfyProject


@pytest.mark.parametrize(
    "engine",
    [
        pytest.param(
            "native",
            marks=pytest.mark.skipif(
                sys.platform != "linux", reason="independent mutations require Linux"
            ),
        ),
        pytest.param("pytest-native", marks=requires_native_pytest),
    ],
)
def test_fresh_baseline_without_source_contexts_runs_once(tmp_path: Path, engine: str) -> None:
    project = VfyProject(tmp_path)
    project.write("app.py", "def value():\n    return 1\n")
    project.write(
        "tests/test_unrelated.py",
        "from pathlib import Path\n\n"
        "def test_unrelated():\n"
        "    with Path('runs').open('a') as output:\n"
        "        output.write('run\\n')\n",
    )
    result = project.run_vfy(
        "mutate",
        f"--engine={engine}",
        "--all",
        "--source",
        "app.py",
        "--format",
        "json",
    )
    assert result.returncode == 0, result
    assert json.loads(result.stdout)["summary"] == {"unreached": 1}
    assert (tmp_path / "runs").read_text().splitlines() == ["run"]


@requires_native_pytest
def test_failed_refresh_never_tests_mutations_using_stale_coverage(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    source = "def accepted(value):\n    return value >= 0\n"
    project.write("app.py", source)
    project.write(
        "test_app.py",
        "from app import accepted\n\n"
        "def test_above_boundary():\n"
        "    assert accepted(1)\n\n"
        "def test_boundary():\n"
        "    assert True\n",
    )
    project.run_vfy(
        "test",
        "--engine=pytest-native",
        "--all",
        "--source=app.py",
        "--cov-context=test",
        "--cov-report=",
        "--tb=native",
    ).expect(0)
    project.write(
        "test_app.py",
        "import os\nfrom pathlib import Path\nfrom app import accepted\n\n"
        "def test_above_boundary():\n"
        "    with Path('runs').open('a') as output:\n"
        "        output.write('run\\n')\n"
        "    assert accepted(1)\n\n"
        "def test_boundary():\n"
        "    assert 'VFY_MUTATION_BASELINE_COVERAGE' not in os.environ\n"
        "    assert accepted(0)\n",
    )

    project.run_python("-m", "pytest", "-q").expect(0)
    project.write("app.py", source.replace(">=", ">"))
    mutant = project.run_python("-m", "pytest", "-q").expect(1)
    assert "FAILED test_app.py::test_boundary" in mutant.stdout
    project.write("app.py", source)
    (tmp_path / "runs").unlink()

    completed = project.run_vfy(
        "mutate",
        "--engine=pytest-native",
        "--all",
        "--source=app.py",
        "--operator=comparison_boundary",
        "--test-isolation=serial",
        "--format=json",
    ).expect(1)
    report = json.loads(completed.stdout)
    assert report["summary"] == {"unstable": 1}
    assert report["mutations"][0]["killer"] == "test_app.py::test_boundary"
    assert report["metrics"]["executed"] == 0
    assert (tmp_path / "runs").read_text().splitlines() == ["run"]


@requires_native_pytest
def test_abrupt_refresh_exit_cannot_use_earlier_result(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("app.py", "def value():\n    return 1\n")
    project.write(
        "test_app.py", "from app import value\ndef test_value():\n    assert value() == 1\n"
    )
    arguments = (
        "mutate",
        "--engine=pytest-native",
        "--all",
        "--source=app.py",
        "--operator=integer_plus_one",
        "--test-isolation=serial",
        "--format=json",
        "--output=mutations.json",
    )
    project.run_vfy(*arguments).expect(0)
    previous_result = tmp_path / "previous.json"
    environment = {"PYTEST_NATIVE_RESULT": str(previous_result)}
    project.write("test_previous.py", "def test_old_failure():\n    assert False\n")
    project.run_vfy(
        "test", "--engine=pytest-native", "--no-cov", "test_previous.py", env=environment
    ).expect(1)
    (tmp_path / "test_previous.py").unlink()
    project.write(
        "test_app.py",
        "import os\nfrom app import value\ndef test_value():\n"
        "    if 'VFY_MUTATION_BASELINE_COVERAGE' in os.environ:\n"
        "        os._exit(1)\n"
        "    assert value() == 1\n",
    )
    paths = (
        previous_result,
        tmp_path / "mutations.json",
        tmp_path / ".vfy" / "mutations.json",
        tmp_path / ".vfy" / "mutation-baseline.json",
    )
    previous = [path.read_bytes() for path in paths]

    completed = project.run_vfy(*arguments, env=environment).expect(1)

    assert "automatic mutation baseline collection failed" in completed.stderr
    assert completed.stdout == ""
    assert [path.read_bytes() for path in paths] == previous
