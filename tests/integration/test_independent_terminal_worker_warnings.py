"""The independent controller exposes completed warning rows to terminal plug-ins."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_TEST_WARNINGS = """\
import warnings

def test_left():
    warnings.warn('worker test warning')

def test_right():
    warnings.warn('worker test warning')
"""


def _footer(output: str) -> str:
    return re.sub(r" in \d+\.\d{2}s$", "", output.strip().splitlines()[-1])


def test_worker_warning_rows_are_mutable_before_terminal_rendering(tmp_path: Path) -> None:
    observations = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("test_worker.py", _TEST_WARNINGS)
        project.write(
            "conftest.py",
            """\
import json
from pathlib import Path

import pytest
from _pytest.terminal import WarningReport


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_terminal_summary(terminalreporter):
    rows = terminalreporter.stats.get('warnings', [])
    reports = terminalreporter.getreports('warnings')
    assert all(isinstance(row, WarningReport) for row in rows)
    assert all(left is right for left, right in zip(rows, reports, strict=True))
    Path('observed.json').write_text(json.dumps(sorted(row.nodeid for row in rows)))
    for row in rows:
        if row.nodeid.endswith('::test_left'):
            row.message = 'edited completed worker warning'
            row.nodeid = ''
            row.fslocation = None
            row.count_towards_summary = False
    yield
""",
        )
        if engine == "stock":
            result = project.run_python("-m", "pytest", "-p", "xdist.plugin", "-n", "2", "-q")
        else:
            result = project.run_vfy(
                "test",
                "--engine=native",
                "--no-cov",
                "--workers=2",
                "--native-result-json=result.json",
                "-q",
            )
        result.expect(0)
        observations.append(
            (
                json.loads((project.root / "observed.json").read_text()),
                _footer(result.stdout),
                "\nedited completed worker warning\n" in result.stdout,
            )
        )
        if engine == "native":
            record = json.loads((project.root / "result.json").read_text())
            assert len(record["warnings"]) == 2
            assert all("worker test warning" in row["message"] for row in record["warnings"])
    assert observations[0] == (
        ["test_worker.py::test_left", "test_worker.py::test_right"],
        "2 passed, 1 warning",
        True,
    )
    assert observations[1] == observations[0]


def test_worker_warnings_follow_a_replacement_terminal_reporter(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_worker.py", _TEST_WARNINGS)
    project.write(
        "conftest.py",
        """\
import json
import os
import warnings
from pathlib import Path

import pytest
from _pytest.terminal import TerminalReporter

worker = os.environ.get('VFY_NATIVE_PARALLEL_INDEX') is not None


class Replacement(TerminalReporter):
    def _add_stats(self, category, rows):
        if category == 'warnings':
            with Path('warning-callbacks.jsonl').open('a') as receipt:
                receipt.write(json.dumps([row.message for row in rows]) + '\\n')
        super()._add_stats(category, rows)
        if category == 'warnings' and any('worker test warning' in row.message for row in rows):
            if getattr(self, 'emitted_callback_warning', False):
                return
            self.emitted_callback_warning = True
            message = warnings.WarningMessage(
                UserWarning('reentrant callback warning'), UserWarning, __file__, 1,
            )
            self.config.hook.pytest_warning_recorded.call_historic(kwargs={
                'warning_message': message, 'nodeid': '', 'when': 'config', 'location': None,
            })


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    if worker:
        return
    manager = session.config.pluginmanager
    original = manager.get_plugin('terminalreporter')
    replacement = Replacement(
        session.config,
        status_index=original._status_index,
        collection_finish=original._collection_finish,
    )
    manager.unregister(original)
    manager.register(replacement, 'terminalreporter')
    replacement.pytest_sessionstart(session)


def pytest_sessionfinish():
    if worker:
        warnings.warn('worker finish warning')
    else:
        warnings.warn('replacement controller warning')
""",
    )
    result = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        "--workers=2",
        "--native-result-json=result.json",
        "-q",
    ).expect(0)
    assert _footer(result.stdout) == "2 passed, 5 warnings"
    callbacks = [
        row
        for line in (project.root / "warning-callbacks.jsonl").read_text().splitlines()
        for row in json.loads(line)
    ]
    assert sum("worker test warning" in row for row in callbacks) == 2
    assert sum("worker finish warning" in row for row in callbacks) == 1
    assert sum("replacement controller warning" in row for row in callbacks) == 1
    assert sum("reentrant callback warning" in row for row in callbacks) == 1
    record = json.loads((project.root / "result.json").read_text())
    assert sorted(callbacks) == sorted(row["message"] for row in record["warnings"])


@pytest.mark.parametrize("summary", ["visible", "cleared", "hidden"])
def test_worker_warning_reconciliation_keeps_occurrences_and_public_edits(
    tmp_path: Path, summary: str
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_worker.py", "def test_left(): pass\ndef test_right(): pass\n")
    project.write(
        "conftest.py",
        f"""\
import json
import os
import warnings
from pathlib import Path

import pytest

worker = os.environ.get('VFY_NATIVE_PARALLEL_INDEX') is not None


def pytest_sessionstart():
    warnings.warn_explicit('collection-shared', UserWarning, __file__, 1)
    if worker:
        warnings.warn_explicit('collection-shared', UserWarning, __file__, 1)


class Finish:
    def pytest_sessionfinish(self):
        warnings.warn_explicit('finish-alpha', UserWarning, __file__, 1)
        if worker:
            warnings.warn_explicit('finish-beta', UserWarning, __file__, 1)


def pytest_configure(config):
    config.pluginmanager.register(Finish(), 'warning_finish_body')


def observe(reporter, label):
    rows = reporter.stats.get('warnings', [])
    Path(label + '.json').write_text(json.dumps([row.message for row in rows]))
    return rows


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(session):
    yield
    if not worker:
        observe(session.config.pluginmanager.get_plugin('terminalreporter'), 'finish')


@pytest.hookimpl(trylast=True)
def pytest_terminal_summary(terminalreporter):
    if not worker:
        rows = observe(terminalreporter, 'summary')
        if {summary!r} == 'cleared':
            terminalreporter.stats['warnings'] = []
            warnings.warn('terminal-new-occurrence')
""",
    )
    options = ("--no-summary",) if summary == "hidden" else ()
    result = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        "--workers=2",
        "--native-result-json=result.json",
        "-q",
        *options,
    ).expect(0)
    expected_live = ["collection-shared", "collection-shared", "finish-alpha", "finish-beta"]
    pattern = r"(collection-shared|finish-alpha|finish-beta|terminal-new-occurrence)"

    def messages(rows: list[str]) -> list[str]:
        return [re.findall(pattern, row)[0] for row in rows]

    receipt = project.root / "summary.json"
    assert receipt.exists() == (summary != "hidden")
    if summary != "hidden":
        assert messages(json.loads(receipt.read_text())) == expected_live
    expected_finish = ["terminal-new-occurrence"] if summary == "cleared" else expected_live
    assert messages(json.loads((project.root / "finish.json").read_text())) == expected_finish
    assert _footer(result.stdout) == (
        "2 passed, 1 warning" if summary == "cleared" else "2 passed, 4 warnings"
    )
    assert ("warnings summary" in result.stdout) == (summary != "hidden")
    record = json.loads((project.root / "result.json").read_text())
    expected_durable = ["collection-shared", "collection-shared", "finish-beta", "finish-alpha"]
    if summary == "cleared":
        expected_durable.append("terminal-new-occurrence")
    assert messages([row["message"] for row in record["warnings"]]) == expected_durable
