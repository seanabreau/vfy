"""Reporter plug-ins can replace the independent engine's terminal reporter."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

# The replacement pattern pytest-pretty 1.3.0 uses: construct a reporter
# subclass the way pytest does, swap it in, and print the summary itself.
_CONFTEST = """import sys
import pytest
from _pytest.terminal import TerminalReporter

class Replacement(TerminalReporter):
    def summary_stats(self):
        parts, color = self.build_summary_stats_line()
        print('RESULTS:', '; '.join(text for text, _ in parts), color)

@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    manager = config.pluginmanager
    original = manager.getplugin('terminalreporter')
    replacement = Replacement(config, sys.stdout)
    manager.unregister(original)
    manager.register(replacement, 'terminalreporter')
"""


@requires_native_pytest
@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("collect_only", [False, True])
def test_constructed_replacement_reporter_runs(
    tmp_path: Path, workers: int, *, collect_only: bool
) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\n")
    project.write("conftest.py", _CONFTEST)
    project.write("test_case.py", "def test_ok(): pass\ndef test_fail(): assert False\n")
    args = ("--collect-only",) if collect_only else ()
    stock = project.run_pytest(*args, load_xdist=False)

    result = project.run_vfy("test", "--engine=native", "--no-cov", f"--workers={workers}", *args)

    transcript = result.stdout + result.stderr
    assert result.returncode == stock.returncode, transcript
    assert "INTERNALERROR" not in transcript, transcript
    assert "RESULTS:" in result.stdout, transcript
    if not collect_only:
        line = next(line for line in stock.stdout.splitlines() if line.startswith("RESULTS:"))
        assert line in result.stdout.splitlines(), transcript
