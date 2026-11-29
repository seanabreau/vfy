"""Native xdist result publication preserves upstream pytest report outcomes."""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from html import unescape
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.history import read_history

pytestmark = [
    pytest.mark.skipif(os.name != "posix", reason="native execution requires Unix"),
    pytest.mark.skipif(int(pytest.version_tuple[0]) < 9, reason="pytest 9 provides subtests"),
]


@pytest.mark.parametrize("workers", ["0", "2"])
def test_failed_builtin_subtest_retains_history_and_html_outcome(
    tmp_path: Path, workers: str
) -> None:
    projects = {name: VfyProject(tmp_path / name) for name in ("reference", "native")}
    for project in projects.values():
        project.write(
            "test_subtests.py",
            "def test_values(subtests):\n"
            "    with subtests.test(value='broken'):\n"
            "        assert False, 'subtest failure sentinel'\n",
        )
    arguments = (f"--numprocesses={workers}", "--html=results.html", "-q")
    reference = projects["reference"].run_pytest(
        "-p",
        "vfy.pytest_reporting",
        *arguments,
        env={"VFY_TEST_RESULTS": str(projects["reference"].root / "results.json")},
    )
    native = projects["native"].run_vfy(
        "test", "--engine=pytest-native", "--no-replay", "--no-cov", *arguments
    )
    assert reference.returncode == pytest.ExitCode.TESTS_FAILED, reference.stdout + reference.stderr
    assert native.returncode == reference.returncode, native.stdout + native.stderr
    assert "subtest failure sentinel" in native.stdout
    reference_summary = re.findall(r"^(.+) in [\d.]+s$", reference.stdout, re.MULTILINE)
    native_summary = re.findall(r"^(.+) in [\d.]+s$", native.stdout, re.MULTILINE)
    assert reference_summary == ["2 failed"], reference.stdout
    assert native_summary == reference_summary, native.stdout
    reference_result = json.loads(
        (projects["reference"].root / "results.json").read_text(encoding="utf-8")
    )
    assert not reference_result["infrastructure_failed"]
    assert [(test["nodeid"], test["outcome"]) for test in reference_result["tests"]] == [
        ("test_subtests.py::test_values", "failed")
    ]
    history = read_history(projects["native"].root / ".vfy/test-history.sqlite3")
    assert (
        history["tests"]["test_subtests.py::test_values"]["observations"][-1]["outcome"] == "failed"
    )
    outcomes: dict[str, list[tuple[str, str]]] = {}
    for route, project in projects.items():
        document = (project.root / "results.html").read_text(encoding="utf-8")
        outcomes[route] = [
            (outcome, unescape(nodeid))
            for outcome, nodeid in re.findall(
                r'<tr><td class="(\w+)">\w+</td><td>(.*?)</td>', document
            )
        ]
    assert outcomes["reference"] == [("Failed", "test_subtests.py::test_values")]
    assert outcomes["native"] == outcomes["reference"]


def test_xdist_controller_publishes_results_without_loading_worker_execution(
    tmp_path: Path,
) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py",
        "import sys\n"
        "from pathlib import Path\n"
        "def pytest_sessionfinish(session):\n"
        "    worker = getattr(session.config, 'workerinput', {}).get('workerid', 'controller')\n"
        "    loaded = 'vfy._pytest.native_xdist' in sys.modules\n"
        "    Path(f'worker-execution-{worker}').write_text(str(loaded), encoding='utf-8')\n",
    )
    project.write(
        "test_cases.py", "def test_case(worker_id):\n    assert worker_id in {'gw0', 'gw1'}\n"
    )
    completed = project.run_vfy(
        "test",
        "--engine=pytest-native",
        "--no-cov",
        "--no-replay",
        "--numprocesses=2",
        "--dist=load",
        "--junitxml=results.xml",
        "-q",
    )
    completed.expect(0)
    assert "1 passed" in completed.stdout
    assert {
        path.name: path.read_text(encoding="utf-8")
        for path in project.root.glob("worker-execution-*")
    } == {
        "worker-execution-controller": "False",
        "worker-execution-gw0": "True",
        "worker-execution-gw1": "True",
    }
    cases = list(ET.parse(project.root / "results.xml").iter("testcase"))
    assert [(case.get("name"), len(case)) for case in cases] == [("test_case", 0)]
    history = read_history(project.root / ".vfy/test-history.sqlite3")
    assert history["tests"]["test_cases.py::test_case"]["observations"][-1]["outcome"] == "passed"
