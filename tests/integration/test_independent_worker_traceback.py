"""Worker terminal reports preserve pytest's structured failure representations."""

from __future__ import annotations

import json
from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


def test_worker_failure_tracebacks_match_pytest(tmp_path: Path) -> None:
    observations = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write(
            "test_cases.py",
            """import pytest

@pytest.fixture
def broken_setup():
    raise ValueError("setup failed")

@pytest.fixture
def broken_teardown():
    yield
    raise ValueError("teardown failed")

def test_assertion():
    assert 1 == 2

def test_custom_text():
    assert False

def test_chain():
    try:
        raise ValueError("inner")
    except ValueError as error:
        raise RuntimeError("outer") from error

def test_setup(broken_setup): pass

def test_teardown(broken_teardown): pass
""",
        )
        project.write(
            "conftest.py",
            """import json
import os
from pathlib import Path


def pytest_runtest_logreport(report):
    if report.nodeid.endswith('::test_custom_text') and report.when == 'call':
        report.longrepr = 'custom failure text'


def pytest_terminal_summary(terminalreporter):
    if 'VFY_NATIVE_PARALLEL_INDEX' in os.environ:
        return
    rows = []
    for bucket in ('failed', 'error'):
        for report in terminalreporter.stats.get(bucket, []):
            representation = report.longrepr
            crash = getattr(representation, 'reprcrash', None)
            chain = getattr(representation, 'chain', None)
            def location(value):
                return None if value is None else [
                    Path(value.path).name, value.lineno, value.message
                ]
            rows.append({
                'nodeid': report.nodeid,
                'when': report.when,
                'crash': location(crash),
                'chain': None if chain is None else [
                    [location(node[1]), node[2]]
                    for node in chain
                ],
                'text': report.longreprtext.replace(str(Path.cwd()), '<ROOT>'),
            })
    rows.sort(key=lambda row: (row['nodeid'], row['when']))
    Path('tracebacks.json').write_text(json.dumps(rows))
""",
        )
        result = (
            project.run_pytest("-q", load_xdist=False)
            if engine == "stock"
            else project.run_vfy("test", "--engine=native", "--no-cov", "--workers=2", "-q")
        )
        result.expect(1)
        observations.append(json.loads((project.root / "tracebacks.json").read_text()))
    assert len(observations[0]) == 5
    assert observations[1] == observations[0]
