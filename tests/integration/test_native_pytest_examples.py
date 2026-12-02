"""pytest-examples fixtures and update summaries run under pytest-native."""

from __future__ import annotations

import json
from importlib.metadata import entry_points
from importlib.util import find_spec
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest
from tests.support.vfy_project import CommandResult

pytestmark = [
    requires_native_pytest,
    pytest.mark.skipif(
        find_spec("pytest_examples") is None, reason="requires pytest-examples group"
    ),
]

_SOURCE = """\
from pathlib import Path
import os
import pytest
from pytest_examples import find_examples

paths = [Path('one.md'), Path('two.md')] if Path('two.md').exists() else [Path('one.md')]
examples = [example for path in paths for example in find_examples(path)]

@pytest.mark.parametrize('example', examples, ids=str)
def test_example(example, eval_example):
    worker = os.environ.get('PYTEST_XDIST_WORKER')
    if worker:
        Path('worker-' + worker).touch()
    if eval_example.update_examples:
        eval_example.run_print_update(example)
    else:
        eval_example.run_print_check(example)
"""

_ONE = 'First\n\n```py\nprint("one")\n#> old\n```\n'
_TWO = 'Second\n\n```py\nprint("two")\n#> old\n```\n'


def _blocked_except(*names: str) -> list[str]:
    return [
        argument
        for entry in entry_points(group="pytest11")
        if entry.name not in names
        for argument in ("-p", f"no:{entry.name}")
    ]


def _run(project: VfyProject, engine: str, *args: str) -> CommandResult:
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": None}
    if engine == "stock":
        return project.run_python("-m", "pytest", *args, env=env)
    return project.run_vfy("test", "--engine=pytest-native", "--all", "--no-cov", *args, env=env)


@pytest.mark.parametrize(
    ("mode", "options", "summary"),
    [
        ("check", (), False),
        ("update", ("--update-examples",), True),
        ("hidden", ("--update-examples", "--update-examples-disable-summary"), False),
    ],
)
def test_examples_session_update_and_summary_match_pytest(
    tmp_path: Path, mode: str, options: tuple[str, ...], *, summary: bool
) -> None:
    expected = (_ONE + "\n" + _TWO).replace("#> old", "#> one", 1).replace("#> old", "#> two", 1)
    observations = []
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_examples.py", _SOURCE)
        project.write("one.md", expected if mode == "check" else _ONE + "\n" + _TWO)
        result = _run(
            project, engine, "-q", *_blocked_except("examples"), "--junitxml=result.xml", *options
        )
        result.expect(0)
        transcript = result.stdout + result.stderr
        contents = (project.root / "one.md").read_text()
        summary_line = "pytest-examples: 2 examples to update in 1 file(s)..."
        assert (summary_line in result.stdout) is summary, transcript
        assert contents == expected, transcript
        assert "2 passed" in result.stdout, transcript
        cases = ET.parse(project.root / "result.xml").getroot().iter("testcase")
        outcomes = sorted((case.get("name"), tuple(child.tag for child in case)) for case in cases)
        assert len(outcomes) == 2, transcript
        assert all(not children for _, children in outcomes), transcript
        observations.append((contents, summary_line in result.stdout, outcomes))
    assert observations[0] == observations[1]


def test_examples_updates_disjoint_files_on_real_xdist_workers(tmp_path: Path) -> None:
    expected = {
        "one.md": _ONE.replace("#> old", "#> one"),
        "two.md": _TWO.replace("#> old", "#> two"),
    }
    observations = []
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_examples.py", _SOURCE)
        project.write(
            "conftest.py",
            """\
import json
from pathlib import Path

def pytest_runtest_logreport(report):
    if report.when == 'call' and hasattr(report, 'worker_id'):
        with Path('reports.jsonl').open('a') as stream:
            stream.write(json.dumps([report.nodeid, report.worker_id, report.outcome]) + '\\n')
""",
        )
        project.write("one.md", _ONE)
        project.write("two.md", _TWO)
        result = _run(
            project,
            engine,
            "-q",
            *_blocked_except("examples", "xdist"),
            "-p",
            "xdist",
            "--numprocesses=2",
            "--dist=load",
            "--update-examples",
        )
        result.expect(0)
        transcript = result.stdout + result.stderr
        workers = {path.name for path in project.root.glob("worker-gw*")}
        assert workers == {"worker-gw0", "worker-gw1"}, transcript
        reports = [
            json.loads(line) for line in (project.root / "reports.jsonl").read_text().splitlines()
        ]
        assert len(reports) == 2, (reports, transcript)
        assert {worker for _, worker, _ in reports} == {"gw0", "gw1"}, (reports, transcript)
        assert {outcome for _, _, outcome in reports} == {"passed"}, (reports, transcript)
        assert {nodeid.split("[")[1].split(":")[0] for nodeid, _, _ in reports} == {
            "one.md",
            "two.md",
        }, (reports, transcript)
        contents = {name: (project.root / name).read_text() for name in expected}
        assert contents == expected, transcript
        assert "2 passed" in result.stdout, transcript
        assert "pytest-examples:" not in result.stdout, transcript
        observations.append(contents)
    assert observations[0] == observations[1]


def test_examples_summary_with_arguments_requires_stock_pytest(tmp_path: Path) -> None:
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("test_example.py", "def test_pass(): pass\n")
        project.write(
            "conftest.py",
            """\
from pathlib import Path

import pytest_examples

def pytest_configure(config):
    def pytest_terminal_summary(terminalreporter):
        Path('summary-called').touch()

    manager = config.pluginmanager
    manager.unregister(name='examples')
    # The parser already owns the options from the first registration.
    del pytest_examples.pytest_addoption
    pytest_examples.pytest_terminal_summary = pytest_terminal_summary
    manager.register(pytest_examples, 'examples')
""",
        )
        result = _run(project, engine, "-q", *_blocked_except("examples"))
        if engine == "stock":
            result.expect(0)
            assert (project.root / "summary-called").exists()
        else:
            assert result.returncode != 0
            message = (
                "native pytest does not execute hooks from plugin 'examples': "
                "pytest_terminal_summary"
            )
            assert message in result.stdout + result.stderr
            assert not (project.root / "summary-called").exists()
