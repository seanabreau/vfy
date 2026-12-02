"""Preserve skips when the runner has no visible source location."""

from __future__ import annotations

import sys
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from tests.support.platforms import requires_native_pytest
from tests.support.vfy_project import VfyProject

pytestmark = requires_native_pytest


@pytest.mark.parametrize("family", ["xunit1", "xunit2"])
def test_marked_skip_of_c_callable_matches_stock_unknown_source(
    tmp_path: Path, family: str
) -> None:
    roles = ("stock", "serial", "fork") if sys.platform == "linux" else ("stock", "serial")
    projects = {name: VfyProject(tmp_path / name) for name in roles}
    conftest = """
import functools, os
from pathlib import Path
import pytest

def pytest_collection_modifyitems(items):
    for item in items:
        if item.name == 'test_unknown_source':
            item.obj = functools.partial(int, 'skipped C body must not run')
    Path('c-callable-installed').touch()

def pytest_collection_finish(session):
    role = os.getenv('VFY_NATIVE_PARALLEL_INDEX', 'controller')
    Path(f'collected-{role}').touch()
"""
    source = """
import pytest

@pytest.mark.skip(reason='unknown-source-skip-anchor')
def test_unknown_source():
    raise AssertionError('original body must not run')

def test_pass():
    print('passing-sibling')
"""
    for project in projects.values():
        project.write("conftest.py", conftest)
        project.write("test_report.py", source)
    arguments = (
        "-q",
        "--capture=sys",
        "--junitxml=result.xml",
        "-o",
        f"junit_family={family}",
        "-o",
        "junit_logging=all",
        "-o",
        "junit_log_passing_tests=true",
    )
    environment = {"PYTEST_NATIVE_RESULT": None, "VFY_WORKER_COLLECTION": None}
    results = {
        "stock": projects["stock"].run_pytest(*arguments, load_xdist=False, env=environment),
        "serial": projects["serial"].run_vfy(
            "test",
            "--engine=native",
            "--workers=1",
            "--no-replay",
            "--no-cov",
            *arguments,
            env={**environment, "VFY_WORKER_START": None},
        ),
    }
    if "fork" in projects:
        results["fork"] = projects["fork"].run_vfy(
            "test",
            # This route asserts installed-pytest controller-only collection below.
            "--engine=pytest-native",
            "--workers=2",
            "--no-replay",
            "--no-cov",
            *arguments,
            env={
                **environment,
                "VFY_WORKER_START": "fork",
                "VFY_NATIVE_SCHEDULING": "cases",
            },
        )
    records = {}
    for name, result in results.items():
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert "1 passed, 1 skipped" in result.stdout
        assert (projects[name].root / "c-callable-installed").exists()
        normalized = []
        for case in ET.parse(projects[name].root / "result.xml").iter("testcase"):
            case.attrib.pop("time", None)
            if case.attrib["name"] == "test_unknown_source":
                skipped = case.find("skipped")
                assert skipped is not None
                assert skipped.text == ":0: unknown-source-skip-anchor"
                if family == "xunit1":
                    assert case.attrib["file"] == "."
                    assert case.attrib["line"] == "-1"
                else:
                    assert "file" not in case.attrib
                    assert "line" not in case.attrib
            normalized.append(ET.tostring(case, encoding="unicode"))
        records[name] = sorted(normalized)
    assert records["serial"] == records["stock"]
    if "fork" in projects:
        assert records["fork"] == records["stock"]
        assert sorted(path.name for path in projects["fork"].root.glob("collected-*")) == [
            "collected-controller"
        ]


@pytest.mark.parametrize("workers", [1, 2], ids=["serial", "xdist"])
def test_hidden_call_skip_survives_pytest_native_reporting(tmp_path: Path, workers: int) -> None:
    source = """import pytest

def test_hidden_skip():
    __tracebackhide__ = True
    pytest.skip("hidden skip reason")

def test_followup():
    pass
"""
    cases = {}
    for route in ("stock", "native"):
        project = VfyProject(tmp_path / route)
        project.write("test_hidden.py", source)
        args = ("-v", "-rs", "--junitxml=result.xml")
        xdist = ("--numprocesses=2", "--dist=load") if workers == 2 else ()
        result = (
            project.run_pytest(*args, *xdist, load_xdist=workers == 2)
            if route == "stock"
            else project.run_vfy("test", "--engine=pytest-native", "--no-cov", *args, *xdist)
        )
        result.expect(0)
        assert "INTERNALERROR" not in result.stdout + result.stderr
        assert "1 passed, 1 skipped" in result.stdout
        tests = list(ET.parse(project.root / "result.xml").iter("testcase"))
        cases[route] = {
            case.get("name"): tuple((detail.tag, detail.get("message")) for detail in case)
            for case in tests
        }
        if route == "native":
            case = next(case for case in tests if case.get("name") == "test_hidden_skip")
            skip = case.find("skipped")
            assert skip is not None
            assert skip.text is not None
            assert skip.text.endswith("test_hidden.py:3: hidden skip reason")
    expected = {
        "test_hidden_skip": (("skipped", "hidden skip reason"),),
        "test_followup": (),
    }
    assert cases == {"stock": expected, "native": expected}
