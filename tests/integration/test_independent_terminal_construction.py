"""An installed terminal replacement owns its stream and bucket state."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest


@requires_native_pytest
@pytest.mark.parametrize("failure", ["none", "configure", "collection", "custom_sessionstart"])
def test_constructed_terminal_replacement_follows_pytest(tmp_path: Path, failure: str) -> None:
    events = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_case.py", "def test_ok(): pass\n")
        project.write(
            "conftest.py",
            """\
import contextlib
import io
import json
import os
import sys
from pathlib import Path

import pytest
from _pytest.terminal import TerminalReporter

events = []


def record(*values):
    events.append(values)
    Path('reporter.json').write_text(json.dumps(events))


class Replacement(TerminalReporter):
    def pytest_internalerror(self, excrepr):
        record('error', 'reporter error witness' in str(excrepr))
        return super().pytest_internalerror(excrepr)

    def summary_stats(self):
        parts, color = self.build_summary_stats_line()
        record('footer', [text for text, markup in parts], color)
        return super().summary_stats()


class OwnLifecycle(Replacement):
    def pytest_sessionstart(self, session):
        record('custom start')

    def summary_stats(self):
        record('custom footer')


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    manager = config.pluginmanager
    original = manager.getplugin('terminalreporter')
    default_stream = io.StringIO()
    explicit_stream = io.StringIO()
    with contextlib.redirect_stdout(default_stream):
        detached = TerminalReporter(config)
    other = TerminalReporter(config, file=explicit_stream)
    detached.write_line('default stream')
    other.write_line('explicit stream')
    detached.stats['private'] = []
    assert manager.getplugin('terminalreporter') is original
    assert not manager.is_registered(detached) and not manager.is_registered(other)
    assert detached.config is other.config is config
    assert 'private' not in other.stats and 'private' not in original.stats
    record('streams', default_stream.getvalue(), explicit_stream.getvalue())
    reporter = OwnLifecycle if os.environ['FAILURE_PHASE'] == 'custom_sessionstart' else Replacement
    replacement = reporter(config, sys.stdout)
    manager.unregister(original)
    manager.register(replacement, 'terminalreporter')
    record('replaced', manager.getplugin('terminalreporter') is replacement)
    if os.environ['FAILURE_PHASE'] == 'configure':
        raise RuntimeError('reporter error witness')


def pytest_collection_modifyitems():
    record('collect')
    if os.environ['FAILURE_PHASE'] in {'collection', 'custom_sessionstart'}:
        raise RuntimeError('reporter error witness')


def pytest_terminal_summary(terminalreporter):
    record('summary', isinstance(terminalreporter, Replacement))
""",
        )
        env = {"FAILURE_PHASE": failure}
        result = project.run_engine(engine, "-v", independent=("--workers=1",), env=env)
        result.expect(0 if failure == "none" else 3)
        events.append(json.loads((project.root / "reporter.json").read_text()))
        if failure != "none":
            assert "reporter error witness" in result.stdout
            assert "INTERNALERROR>" not in result.stderr
    assert events[0] == events[1]
    assert events[0][:2] == [
        ["streams", "default stream\n", "explicit stream\n"],
        ["replaced", True],
    ]
    expected = {
        "none": [["collect"], ["summary", True], ["footer", ["1 passed"], "green"]],
        "configure": [["error", True]],
        "collection": [["collect"], ["error", True], ["footer", ["no tests ran"], "yellow"]],
        "custom_sessionstart": [["custom start"], ["collect"], ["error", True], ["custom footer"]],
    }
    assert events[0][2:] == expected[failure]
