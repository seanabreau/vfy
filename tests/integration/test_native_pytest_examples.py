"""pytest-examples fixtures and update summaries run under pytest-native."""

from __future__ import annotations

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
        ("no-summary", ("--update-examples", "--no-summary"), None),
    ],
)
def test_examples_session_update_and_summary_match_pytest(
    tmp_path: Path, mode: str, options: tuple[str, ...], *, summary: bool | None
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
        if summary is not None:
            assert (summary_line in result.stdout) is summary, transcript
        assert contents == expected, transcript
        if mode != "no-summary":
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
        contents = {name: (project.root / name).read_text() for name in expected}
        assert contents == expected, transcript
        assert "2 passed" in result.stdout, transcript
        assert "pytest-examples:" not in result.stdout, transcript
        observations.append(contents)
    assert observations[0] == observations[1]


@pytest.mark.parametrize("route", ["serial", "xdist"])
def test_examples_and_platformdirs_autoload_with_strict_rewrite_warnings(
    tmp_path: Path, route: str
) -> None:
    observations = []
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write("one.md", _ONE.replace("#> old", "#> one"))
        source = _SOURCE.replace(
            "def test_example(example, eval_example):",
            "def test_example(example, eval_example, platformdirs_isolated, tmp_path):\n"
            "    assert platformdirs_isolated == tmp_path",
        )
        for index in range(2):
            project.write(f"test_examples_{index}.py", source)
        arguments = [
            "-q",
            "-W",
            "error::pytest.PytestAssertRewriteWarning",
            "--junitxml=result.xml",
            *_blocked_except("examples", "platformdirs", "xdist"),
        ]
        if route == "xdist":
            arguments.extend(("--numprocesses=2", "--dist=loadfile"))
        result = _run(project, engine, *arguments)
        result.expect(0)
        transcript = result.stdout + result.stderr
        assert "2 passed" in result.stdout, transcript
        assert "PytestAssertRewriteWarning" not in transcript
        if route == "xdist":
            assert {path.name for path in project.root.glob("worker-gw*")} == {
                "worker-gw0",
                "worker-gw1",
            }, transcript
        cases = ET.parse(project.root / "result.xml").getroot().iter("testcase")
        outcomes = sorted(
            (case.get("classname"), case.get("name"), tuple(child.tag for child in case))
            for case in cases
        )
        assert len(outcomes) == 2, transcript
        assert all(not children for _, _, children in outcomes), transcript
        observations.append(outcomes)
    assert observations[0] == observations[1]


@pytest.mark.parametrize("first", ["platformdirs", "examples"])
@pytest.mark.parametrize("opt_out", ["environment", "option"])
def test_explicit_plugin_order_preserves_pytest_rewrite_behavior(
    tmp_path: Path, first: str, opt_out: str
) -> None:
    second = "examples" if first == "platformdirs" else "platformdirs"
    results = []
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write(
            "test_plugins.py",
            "def test_plugins(eval_example, platformdirs_isolated, tmp_path):\n"
            "    assert platformdirs_isolated == tmp_path\n",
        )
        arguments = [
            "-q",
            "-W",
            "error::pytest.PytestAssertRewriteWarning",
            "-p",
            first,
            "-p",
            second,
        ]
        if opt_out == "option":
            arguments.append("--disable-plugin-autoload")
        environment = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1" if opt_out == "environment" else None}
        result = (
            project.run_python("-m", "pytest", *arguments, env=environment)
            if engine == "stock"
            else project.run_vfy(
                "test", "--engine=pytest-native", "--all", "--no-cov", *arguments, env=environment
            )
        )
        transcript = result.stdout + result.stderr
        if first == "platformdirs":
            result.expect(0)
            assert "1 passed" in result.stdout, transcript
        else:
            assert result.returncode != 0, transcript
            assert "Module already imported so cannot be rewritten; platformdirs" in transcript
        results.append(result.returncode)
    assert results[0] == results[1]
