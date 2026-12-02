"""Worker collection errors obey the requested continuation policy."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


@pytest.mark.parametrize(
    ("continue_errors", "collect_only"), [(False, False), (True, False), (True, True)]
)
@pytest.mark.parametrize("workers", [1, 2])
def test_collection_error_continuation_matches_pytest(
    tmp_path: Path, continue_errors: bool, collect_only: bool, workers: int
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_bad.py", "raise ValueError('actual collection failure')\n")
    for name in ("a", "b"):
        project.write(
            f"test_{name}.py",
            f"from pathlib import Path\ndef test_pass():\n    Path('ran-{name}').touch()\n",
        )
    arguments = ["--continue-on-collection-errors"] if continue_errors else []
    if collect_only:
        arguments.append("--collect-only")
    oracle = project.run_python("-m", "pytest", "-q", *arguments)
    assert oracle.returncode == (1 if continue_errors else 2), oracle.stdout + oracle.stderr
    expected = sorted(path.name for path in tmp_path.glob("ran-*"))
    assert expected == (["ran-a", "ran-b"] if continue_errors and not collect_only else [])
    for path in tmp_path.glob("ran-*"):
        path.unlink()

    result = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        f"--workers={workers}",
        "--native-result-json=result.json",
        *arguments,
    )

    assert result.returncode == oracle.returncode, result.stdout + result.stderr
    assert "actual collection failure" in result.stdout
    assert sorted(path.name for path in tmp_path.glob("ran-*")) == expected
    record = json.loads((tmp_path / "result.json").read_text())
    assert record["exitstatus"] == oracle.returncode
    assert record["counts"]["errors"] == 1
    assert [case["nodeid"] for case in record["cases"]] == (
        ["test_a.py::test_pass", "test_b.py::test_pass"]
        if continue_errors and not collect_only
        else []
    )
    if continue_errors:
        assert record["execution_topology"]["active_workers"] == workers


@pytest.mark.parametrize("continue_errors", [False, True], ids=["abort", "continue"])
@pytest.mark.parametrize(
    ("deselections", "footer"),
    [(0, "2 tests collected"), (3, "-1/2 tests collected (3 deselected)")],
    ids=["silent-removal", "repeated-hook"],
)
def test_worker_collect_only_footer_keeps_counts_on_collection_error(
    tmp_path: Path, continue_errors: bool, deselections: int, footer: str
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_a.py", "def test_keep(): pass\ndef test_removed(): pass\n")
    project.write("test_b.py", "raise ValueError('controlled collection error')\n")
    project.write(
        "conftest.py",
        f"""import os

def pytest_collection_modifyitems(config, items):
    removed = items.pop()
    secondary = os.environ.get('PYTEST_XDIST_WORKER') == 'gw1'
    for _ in range({deselections} + secondary):
        config.hook.pytest_deselected(items=[removed])
""",
    )
    arguments = ["--collect-only", "-q"]
    if continue_errors:
        arguments.append("--continue-on-collection-errors")
    status = 1 if continue_errors else 2

    oracle = project.run_pytest(*arguments, load_xdist=False).expect(status)
    native = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        "--workers=2",
        "--native-result-json=result.json",
        *arguments,
    ).expect(status)

    for output in (oracle.stdout, native.stdout):
        assert "controlled collection error" in output
        footer_line = re.sub(r" in \d+\.\d{2}s$", "", output.rstrip().splitlines()[-1])
        assert footer_line == f"{footer}, 1 error"
    record = json.loads((project.root / "result.json").read_text())
    assert record["exitstatus"] == status
    assert record["counts"]["errors"] == 1
    assert record["deselected_nodeids"] == ["test_a.py::test_removed"]
    assert record["cases"] == []
    assert "collect_only_counts" not in record


@pytest.mark.parametrize(
    ("failure", "repeat", "collect_only"),
    [
        ("all", False, True),
        ("all", True, True),
        ("peer", False, True),
        ("peer", True, True),
        ("peer", True, False),
    ],
)
def test_collection_abort_keeps_canonical_selected_ids(
    tmp_path: Path, failure: str, repeat: bool, collect_only: bool
) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "pytest.ini",
        "[pytest]\nmarkers =\n    chosen: preserve markers on canonical items\n"
        "    late: marks added after collecting\n",
    )
    project.write(
        "test_a.py",
        """from pathlib import Path
import pytest

@pytest.mark.chosen
def test_first():
    Path('body-ran').touch()

def test_second():
    Path('body-ran').touch()
""",
    )
    project.write(
        "test_error.py",
        """import os

if os.environ['COLLECTION_FAILURE'] == 'all' or os.environ.get('PYTEST_XDIST_WORKER') == 'gw1':
    raise ValueError('controlled collection failure')
""",
    )
    project.write(
        "conftest.py",
        """import os

import pytest

def pytest_collection_modifyitems(items):
    secondary = os.environ.get('PYTEST_XDIST_WORKER') == 'gw1'
    if os.environ['COLLECTION_FAILURE'] == 'peer' and secondary:
        items.pop(0)
    elif os.environ['REPEAT_ID'] == '1':
        items.insert(1, items[0])

@pytest.hookimpl(wrapper=True)
def pytest_runtestloop(session):
    if os.environ['COLLECTION_FAILURE'] == 'peer' and getattr(session.config, 'workerinput', None):
        if session.config.workerinput['workerid'] == 'gw0':
            for item in session.items:
                session.config.hook.pytest_runtest_protocol(item=item, nextitem=None)
    return (yield)

def pytest_sessionfinish(session):
    if os.environ.get('PYTEST_XDIST_WORKER') == 'gw0':
        for item in session.items:
            item.add_marker('late')
""",
    )
    env = {"COLLECTION_FAILURE": failure, "REPEAT_ID": "1" if repeat else "0"}
    oracle = project.run_pytest("--collect-only", "-q", load_xdist=False, env=env)
    arguments = ("--collect-only", "-q") if collect_only else ("-q",)
    oracle.expect(2 if failure == "all" else 0)
    native = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        "--workers=2",
        "--native-result-json=result.json",
        *arguments,
        env=env,
    ).expect(2)
    assert "controlled collection failure" in native.stdout

    first = {"nodeid": "test_a.py::test_first", "names": ["chosen"]}
    second = {"nodeid": "test_a.py::test_second", "names": []}
    expected = [first, first, second] if repeat else [first, second]
    nodeids = [item["nodeid"] for item in expected]

    def listed_ids(stdout: str) -> list[str]:
        return [line for line in stdout.splitlines() if line.startswith("test_a.py::")]

    assert listed_ids(oracle.stdout) == nodeids
    assert listed_ids(native.stdout) == (nodeids if collect_only else [])
    if collect_only:
        assert "2 tests collected, 1 error in " in native.stdout
    record = json.loads((project.root / "result.json").read_text())
    assert record["collected"] == len(expected)
    assert record["case_markers"] == expected
    assert record["counts"]["errors"] == 1
    assert record["execution_topology"]["active_workers"] == 2
    assert not (project.root / "body-ran").exists()


def test_continuing_collection_without_valid_tests_completes(tmp_path: Path) -> None:
    project = VfyProject(tmp_path, timeout=15)
    project.write("test_bad.py", "raise ValueError('actual empty collection failure')\n")
    oracle = project.run_python("-m", "pytest", "-q", "--continue-on-collection-errors")
    oracle.expect(1)

    result = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        "--workers=2",
        "--continue-on-collection-errors",
        "--native-result-json=result.json",
    )

    assert result.returncode == oracle.returncode, result.stdout + result.stderr
    assert "actual empty collection failure" in result.stdout
    record = json.loads((tmp_path / "result.json").read_text())
    assert record["exitstatus"] == oracle.returncode
    assert (record["collected"], record["counts"]["errors"], record["cases"]) == (0, 1, [])
    assert record["execution_topology"]["active_workers"] == 1


def test_continuing_workers_reject_different_collection_outcomes(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_bad.py",
        "import os\n"
        "if os.environ.get('VFY_NATIVE_PARALLEL_INDEX') == '1':\n"
        "    raise ValueError('actual second worker collection failure')\n",
    )
    for name in ("a", "b"):
        project.write(
            f"test_{name}.py",
            "from pathlib import Path\ndef test_pass():\n    Path('body-ran').touch()\n",
        )

    result = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        "--workers=2",
        "--continue-on-collection-errors",
        "--native-result-json=result.json",
    )

    result.expect(3)
    assert "different collection outcomes" in result.stdout
    assert not (tmp_path / "body-ran").exists()
    assert not (tmp_path / "result.json").exists()
