"""The live terminal reporter controls its short test summary."""

from __future__ import annotations

import json
from importlib.metadata import version
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize(
    "no_summary",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(
                version("pytest") != "9.1.1", reason="independent engine targets pytest 9.1.1"
            ),
        ),
    ],
)
def test_short_summary_override_and_super_follow_registered_reporter(
    tmp_path: Path, workers: int, *, no_summary: bool
) -> None:
    observations = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_case.py", "def test_pass(): pass\ndef test_fail(): assert False\n")
        project.write(
            "conftest.py",
            """import json
import os
from pathlib import Path
import pytest
from _pytest.terminal import TerminalReporter

events = []
controller = 'VFY_NATIVE_PARALLEL_INDEX' not in os.environ

class CustomReporter(TerminalReporter):
    def short_test_summary(self):
        events.append(['override', type(self).__name__, len(self.stats.get('failed', []))])
        self.write_line('CUSTOM SUMMARY BEFORE')
        super().short_test_summary()
        self.write_line('CUSTOM SUMMARY AFTER')

@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    reporter = config.pluginmanager.getplugin('terminalreporter')
    reporter.__class__ = CustomReporter

@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_terminal_summary(terminalreporter):
    events.append(['summary-before', type(terminalreporter).__name__])
    result = yield
    events.append(['summary-after', type(terminalreporter).__name__])
    return result

def pytest_unconfigure(config):
    if controller:
        Path('events.json').write_text(json.dumps(events))
""",
        )
        args = ("-q", "--no-summary") if no_summary else ("-q",)
        result = (
            project.run_pytest(*args, load_xdist=False)
            if engine == "stock"
            else project.run_vfy(
                "test", "--engine=native", "--no-cov", f"--workers={workers}", *args
            )
        )
        result.expect(1)
        transcript = result.stdout + result.stderr
        events = json.loads((project.root / "events.json").read_text())
        before = result.stdout.count("CUSTOM SUMMARY BEFORE")
        after = result.stdout.count("CUSTOM SUMMARY AFTER")
        if before:
            assert "short test summary info" in result.stdout, transcript
            assert "FAILED test_case.py::test_fail" in result.stdout, transcript
        observations.append((events, before, after))
    assert observations[1] == observations[0]
    if not no_summary:
        assert observations[0] == (
            [
                ["summary-before", "CustomReporter"],
                ["override", "CustomReporter", 1],
                ["summary-after", "CustomReporter"],
            ],
            1,
            1,
        )
