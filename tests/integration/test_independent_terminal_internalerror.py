"""Internal errors follow the registered terminal reporter's hook lifetime."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest


@requires_native_pytest
@pytest.mark.parametrize(
    "mode",
    ["original", "replacement", "removed_during_configure", "removed_during_collection", "blocked"],
)
def test_internalerror_tracks_registered_reporter(tmp_path: Path, mode: str) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\n")
    project.write("test_case.py", "def test_ok(): pass\n")
    project.write(
        "conftest.py",
        """import json
import os
from pathlib import Path
import pytest

events = []
original = None
def record(value):
    events.append(value)
    Path('events-' + os.environ['ENGINE'] + '.json').write_text(json.dumps(events))

class Replacement:
    def __getattr__(self, name):
        return getattr(original, name)

    def pytest_internalerror(self, excrepr):
        record('replacement:' + str('internal error witness' in str(excrepr)))
        print('REPLACEMENT INTERNAL ERROR')
        return True

@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    global original
    manager = config.pluginmanager
    original = manager.getplugin('terminalreporter')
    record('original:' + str(original is not None))
    mode = os.environ['MODE']
    if mode in ('replacement', 'removed_during_configure'):
        manager.unregister(original)
    if mode == 'replacement':
        manager.register(Replacement(), 'terminalreporter')

@pytest.hookimpl(tryfirst=True)
def pytest_internalerror(excrepr):
    record('observer:' + str('internal error witness' in str(excrepr)))

def pytest_collection_modifyitems(config):
    if os.environ['MODE'] == 'removed_during_collection':
        config.pluginmanager.unregister(original)
    raise RuntimeError('internal error witness')
""",
    )
    options = ("-p", "no:terminal") if mode == "blocked" else ()
    oracle = project.run_pytest(*options, env={"ENGINE": "stock", "MODE": mode}, load_xdist=False)
    actual = project.run_vfy(
        "test", "--engine=native", "--no-cov", *options, env={"ENGINE": "native", "MODE": mode}
    )
    oracle.expect(3)
    actual.expect(3)
    expected_events = json.loads((tmp_path / "events-stock.json").read_text())
    assert json.loads((tmp_path / "events-native.json").read_text()) == expected_events
    for result in (oracle, actual):
        if mode == "replacement":
            assert expected_events == ["original:True", "observer:True", "replacement:True"]
            assert result.stdout.count("REPLACEMENT INTERNAL ERROR") == 1
            assert "INTERNALERROR>" not in result.stdout + result.stderr
        elif mode == "original":
            assert expected_events == ["original:True", "observer:True"]
            assert result.stdout.count("RuntimeError: internal error witness") == 1
            assert "INTERNALERROR>" not in result.stderr
        else:
            assert expected_events == [f"original:{mode != 'blocked'}", "observer:True"]
            assert "INTERNALERROR>" not in result.stdout
            assert result.stderr.count("RuntimeError: internal error witness") == 1
            if mode != "removed_during_collection":
                assert "test session starts" not in result.stdout
