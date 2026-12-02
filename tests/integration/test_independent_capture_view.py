"""Plug-ins can temporarily restore stdin without disturbing captured output."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_CONFTEST = """\
import json
import sys
from pathlib import Path


def observe(config):
    manager = config.pluginmanager.getplugin("capturemanager")
    view = manager._global_capturing
    if view is None:
        return ["no-view"]
    input_capture = view.in_
    if input_capture is None:
        return [view is manager._global_capturing, None]
    captured = sys.stdin
    events = [view is manager._global_capturing, input_capture._state]
    input_capture.suspend()
    events.extend([input_capture._state, sys.stdin is not captured])
    input_capture.suspend()
    events.append(input_capture._state)
    input_capture.resume()
    events.extend([input_capture._state, sys.stdin is captured])
    input_capture.resume()
    events.append(input_capture._state)
    return events


def pytest_sessionfinish(session):
    Path("finish.json").write_text(json.dumps(observe(session.config)))
"""

_TEST = """\
import json
from pathlib import Path
from conftest import observe


def test_input(pytestconfig, request):
    capture = request.getfixturevalue("CAPTURE_FIXTURE")
    print("before", end="")
    state = observe(pytestconfig)
    print("-after", end="")
    result = capture.readouterr()
    Path("during.json").write_text(json.dumps([state, result.out, result.err]))
"""


@pytest.mark.parametrize("mode", ["fd", "sys", "tee-sys", "no"])
@pytest.mark.parametrize("fixture", ["capsys", "capfd"])
def test_global_input_view_matches_pytest(tmp_path: Path, mode: str, fixture: str) -> None:
    project = VfyProject(tmp_path)
    project.write("conftest.py", _CONFTEST)
    project.write("test_input.py", _TEST.replace("CAPTURE_FIXTURE", fixture))
    results = []
    for engine in ("stock", "native"):
        run = project.run_engine(engine, "-q", f"--capture={mode}")
        run.expect(0)
        results.append(
            [json.loads((tmp_path / name).read_text()) for name in ("during.json", "finish.json")]
        )
    assert results[1] == results[0]


def test_fd_input_view_restores_descriptor_without_losing_fixture_output(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "run_child.py",
        """import subprocess, sys
arguments = (["-m", "pytest"] if sys.argv[1] == "stock" else
             ["-m", "vfy", "test", "--engine=native", "--no-cov"])
result = subprocess.run([sys.executable, *arguments, "-q", "--capture=fd"],
                        input=b"XY", capture_output=True)
sys.stdout.buffer.write(result.stdout)
sys.stderr.buffer.write(result.stderr)
raise SystemExit(result.returncode)
""",
    )
    project.write(
        "test_input.py",
        """import os

def test_descriptor(pytestconfig, capsys):
    capture = pytestconfig.pluginmanager.getplugin('capturemanager')._global_capturing.in_
    print('before', end='')
    capture.suspend()
    assert os.read(0, 1) == b'X'
    capture.resume()
    assert os.read(0, 1) == b''
    print('-after', end='')
    assert capsys.readouterr().out == 'before-after'
""",
    )
    for engine in ("stock", "native"):
        project.run_python("run_child.py", engine).expect(0)
