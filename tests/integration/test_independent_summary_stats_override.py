"""Final counts use the registered reporter's pytest-compatible summary hook."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize(
    ("options", "expected_status"),
    [
        ((), 1),
        (("--no-summary",), 1),
        (("--collect-only",), 0),
        (("--collect-only", "-k", "no_such_test"), 5),
        (("-q",), 1),
        (("-q", "--no-summary"), 1),
    ],
)
def test_registered_reporter_summary_override_calls_super_once(
    tmp_path: Path, workers: int, options: tuple[str, ...], expected_status: int
) -> None:
    observations = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write(
            "test_case.py",
            "def test_pass(): pass\n"
            "def test_failure(): assert False\n"
            "def test_warning():\n    import warnings\n    warnings.warn('warning witness')\n",
        )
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
    def summary_stats(self):
        events.append('before')
        self.write_line('CUSTOM SUMMARY BEFORE')
        super().summary_stats()
        self.write_line('CUSTOM SUMMARY AFTER')
        events.append('after')

@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    config.pluginmanager.getplugin('terminalreporter').__class__ = CustomReporter

def pytest_unconfigure(config):
    if controller:
        Path('summary-events.json').write_text(json.dumps(events))
""",
        )
        arguments = ("-q", *options)
        result = (
            project.run_pytest(*arguments, load_xdist=False)
            if engine == "stock"
            else project.run_vfy(
                "test", "--engine=native", "--no-cov", f"--workers={workers}", *arguments
            )
        )
        diagnostic = result.stdout + result.stderr
        assert result.returncode == expected_status, diagnostic
        assert json.loads((project.root / "summary-events.json").read_text()) == ["before", "after"]
        lines = result.stdout.splitlines()
        first = lines.index("CUSTOM SUMMARY BEFORE")
        last = lines.index("CUSTOM SUMMARY AFTER")
        observations.append([project.normalize(line) for line in lines[first : last + 1]])
    assert observations[1] == observations[0]


@pytest.mark.parametrize("workers", [1, 2])
def test_collection_error_summary_observes_reentrant_public_stats(
    tmp_path: Path, workers: int
) -> None:
    observations = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_broken.py", "def test_bad(:\n    pass\n")
        project.write(
            "conftest.py",
            """import json
import os
from pathlib import Path
import pytest
from _pytest.terminal import TerminalReporter

events = []
active = False
controller = 'VFY_NATIVE_PARALLEL_INDEX' not in os.environ

class ObservedStats(dict):
    def get(self, key, default=None):
        if active and key == 'error':
            events.append(['error', len(reporter.getreports('passed'))])
        return super().get(key, default)

class CustomReporter(TerminalReporter):
    def summary_stats(self):
        global active
        active = True
        try:
            self.write_line('CUSTOM SUMMARY BEFORE')
            super().summary_stats()
            self.write_line('CUSTOM SUMMARY AFTER')
        finally:
            active = False

@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    global reporter
    reporter = config.pluginmanager.getplugin('terminalreporter')
    reporter.__class__ = CustomReporter

def pytest_terminal_summary(terminalreporter):
    terminalreporter.stats = ObservedStats(terminalreporter.stats)

def pytest_unconfigure(config):
    if controller:
        Path('summary-events.json').write_text(json.dumps(events))
""",
        )
        result = (
            project.run_pytest("-q", "--collect-only", load_xdist=False)
            if engine == "stock"
            else project.run_vfy(
                "test",
                "--engine=native",
                "--no-cov",
                f"--workers={workers}",
                "-q",
                "--collect-only",
            )
        )
        diagnostic = result.stdout + result.stderr
        assert result.returncode == 2, diagnostic
        lines = result.stdout.splitlines()
        first = lines.index("CUSTOM SUMMARY BEFORE")
        last = lines.index("CUSTOM SUMMARY AFTER")
        observations.append(
            (
                json.loads((project.root / "summary-events.json").read_text()),
                [project.normalize(line) for line in lines[first : last + 1]],
            )
        )
    assert observations[1] == observations[0]
    assert observations[0][0] == [["error", 0]]


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("action", ["replace", "raise"])
def test_summary_override_controls_output_and_propagates_errors(
    tmp_path: Path, workers: int, action: str
) -> None:
    observations = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_case.py", "def test_pass(): pass\n")
        project.write(
            "conftest.py",
            f"""import pytest
from _pytest.terminal import TerminalReporter

class CustomReporter(TerminalReporter):
    def summary_stats(self):
        self.write_line('CUSTOM SUMMARY ONLY')
        if {action!r} == 'raise':
            raise RuntimeError('summary override witness')

@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    config.pluginmanager.getplugin('terminalreporter').__class__ = CustomReporter
""",
        )
        result = (
            project.run_pytest("-q", load_xdist=False)
            if engine == "stock"
            else project.run_vfy(
                "test", "--engine=native", "--no-cov", f"--workers={workers}", "-q"
            )
        )
        output = result.stdout + result.stderr
        observations.append(
            (
                result.returncode,
                output.count("CUSTOM SUMMARY ONLY"),
                "summary override witness" in output,
                "1 passed in " in output,
            )
        )
    assert observations[1] == observations[0]
    assert observations[0] == (1 if action == "raise" else 0, 1, action == "raise", False)


@pytest.mark.parametrize("collect_only", [False, True])
@pytest.mark.parametrize("quiet", [False, True])
def test_final_summary_honors_custom_builder_markup(
    tmp_path: Path, collect_only: bool, quiet: bool
) -> None:
    footers = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_case.py", "def test_pass(): pass\n")
        project.write(
            "conftest.py",
            """import os
from pathlib import Path

import pytest

def build_summary():
    with Path('builder-calls.txt').open('a') as calls:
        calls.write('called\\n')
    return [('custom terminal result', {'blue': True, 'bold': True})], 'blue'

@pytest.hookimpl(trylast=True)
def pytest_terminal_summary(terminalreporter):
    if 'PYTEST_XDIST_WORKER' not in os.environ:
        terminalreporter.build_summary_stats_line = build_summary
""",
        )
        options = ["-qq" if quiet else "-q", "--color=yes"]
        if collect_only:
            options.append("--collect-only")
        result = (
            project.run_pytest("-n2", *options)
            if engine == "stock"
            else project.run_engine("native", *options, independent=("--workers=2",))
        ).expect(0)
        calls = project.root / "builder-calls.txt"
        if quiet:
            assert not calls.exists()
            assert "custom terminal result" not in result.stdout
        else:
            assert calls.exists(), result.stdout + result.stderr
            assert calls.read_text() == "called\n"
            line = result.stdout.rstrip().splitlines()[-1]
            assert "\x1b[34m\x1b[1mcustom terminal result" in line
            footers.append(project.normalize(line))
    if not quiet:
        assert footers[0] == footers[1]


def test_early_summary_does_not_fabricate_unbound_totals(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\n")
    project.write("test_case.py", "def test_pass(): pass\n")
    project.write(
        "conftest.py",
        """from pathlib import Path

def pytest_sessionstart(session):
    reporter = session.config.pluginmanager.getplugin('terminalreporter')
    try:
        reporter.summary_stats()
    except RuntimeError as error:
        Path('early-summary.txt').write_text(str(error))
""",
    )
    result = project.run_vfy("test", "--engine=native", "--no-cov", "--workers=1", "-q")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        project.root / "early-summary.txt"
    ).read_text() == "terminal summary result is not bound"
