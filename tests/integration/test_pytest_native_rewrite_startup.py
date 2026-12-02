"""Compare strict rewrite registration in the controller and fresh native workers."""

from __future__ import annotations

import json
from importlib.util import find_spec
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = [
    requires_native_pytest,
    pytest.mark.skipif(
        find_spec("pytest_examples") is None, reason="requires pytest-examples group"
    ),
]

_SOURCE = """\
import os
from pathlib import Path

import pytest


@pytest.mark.parametrize("case", range(4))
def test_both_plugins(case, eval_example, platformdirs_isolated):
    assert eval_example is not None
    assert platformdirs_isolated is not None
    Path(f"pid-{os.getpid()}").touch()
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker:
        Path(f"worker-{worker}").touch()
"""

_ARGS = ("-p", "examples", "-p", "platformdirs")

_ROUTES = {
    "in-process": ((), {}),
    "forced-process": ((), {"VFY_FORCE_PYTEST_SUBPROCESS": "1"}),
    "default-process": ((), {}),
    "xdist": (("-p", "xdist", "--numprocesses=2"), {}),
    "fresh-execution": (
        ("--workers=2",),
        {"VFY_WORKER_START": "exec", "VFY_WORKER_COLLECTION": "0"},
    ),
    "fresh-collection": (
        ("--workers=2",),
        {"VFY_WORKER_START": "exec", "VFY_WORKER_COLLECTION": "1"},
    ),
}


@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize("origin", ["cli", "config", "environment"])
def test_rewrite_registration_across_launchers(tmp_path: Path, route: str, origin: str) -> None:
    native_arguments, native_environment = _ROUTES[route]
    results = []
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        ini = "[pytest]\n"
        if origin == "config":
            ini += "addopts = " + " ".join(_ARGS) + "\n"
        project.write("pytest.ini", ini)
        project.write("test_first.py", _SOURCE)
        project.write("test_second.py", _SOURCE)
        arguments = [
            "-q",
            "-W",
            "error::pytest.PytestAssertRewriteWarning",
            "--junitxml=result.xml",
        ]
        if origin == "cli":
            arguments.extend(_ARGS)
        env = {
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": None,
            "PYTEST_ADDOPTS": " ".join(_ARGS) if origin == "environment" else None,
        }
        if engine == "stock":
            if route == "xdist":
                arguments.extend(native_arguments)
            run = project.run_python("-m", "pytest", *arguments, env=env)
        elif route == "default-process":
            argv = [
                "test",
                "--engine=pytest-native",
                "--all",
                "--no-cov",
                *native_arguments,
                *arguments,
            ]
            run = project.run_python(
                "-c", f"from vfy.cli import main; raise SystemExit(main({argv!r}))", env=env
            )
        else:
            run = project.run_vfy(
                "test",
                "--engine=pytest-native",
                "--all",
                "--no-cov",
                *native_arguments,
                *arguments,
                env={**env, **native_environment},
            )
        (project.root / "stdout.log").write_text(run.stdout)
        (project.root / "stderr.log").write_text(run.stderr)
        (project.root / "exit.json").write_text(json.dumps({"returncode": run.returncode}))
        run.expect(0)
        pids = sorted(p.name.removeprefix("pid-") for p in project.root.glob("pid-*"))
        expected_pids = (
            2
            if route == "xdist" or (engine == "pytest-native" and route.startswith("fresh-"))
            else 1
        )
        assert len(pids) == expected_pids, (route, pids, run.stdout, run.stderr)
        if route == "xdist":
            assert {p.name for p in project.root.glob("worker-*")} == {"worker-gw0", "worker-gw1"}
        cases = ET.parse(project.root / "result.xml").getroot().iter("testcase")
        results.append(
            sorted((case.get("name"), tuple(child.tag for child in case)) for case in cases)
        )
    assert len(results[0]) == 8
    assert all(not child_tags for _, child_tags in results[0])
    assert results[0] == results[1]


@pytest.mark.parametrize("opt_out", ["cli", "environment"])
@pytest.mark.parametrize("route", ["in-process", "forced-process"])
def test_explicit_opt_out_matches_pytest(tmp_path: Path, route: str, opt_out: str) -> None:
    _, native_environment = _ROUTES[route]
    exit_codes = []
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_examples.py", _SOURCE)
        args = ["-W", "error::pytest.PytestAssertRewriteWarning", *_ARGS]
        if opt_out == "cli":
            args.insert(0, "--disable-plugin-autoload")
        env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1" if opt_out == "environment" else None}
        if engine == "stock":
            run = project.run_python("-m", "pytest", *args, env=env)
        else:
            run = project.run_vfy(
                "test",
                "--engine=pytest-native",
                "--all",
                "--no-cov",
                *args,
                env={**env, **native_environment},
            )
        (project.root / "stdout.log").write_text(run.stdout)
        (project.root / "stderr.log").write_text(run.stderr)
        exit_codes.append(run.returncode)
    assert exit_codes == [1, 1]


@pytest.mark.parametrize("flags", [("--assert=plain",), ("-p", "no:assertion")])
def test_plain_assertions_restore_before_loading_conftests(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write(
            "conftest.py",
            "from _pytest.config import Config\n"
            "assert Config._consider_importhook.__module__ == '_pytest.config'\n",
        )
        project.write("test_first.py", _SOURCE)
        project.write("test_second.py", _SOURCE)
        args = (
            "-q",
            "-W",
            "error::pytest.PytestAssertRewriteWarning",
            *_ARGS,
            "-p",
            "xdist",
            "--numprocesses=2",
            *flags,
        )
        env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": None}
        if engine == "stock":
            run = project.run_python("-m", "pytest", *args, env=env)
        else:
            run = project.run_vfy(
                "test", "--engine=pytest-native", "--all", "--no-cov", *args, env=env
            )
        (project.root / "stdout.log").write_text(run.stdout)
        (project.root / "stderr.log").write_text(run.stderr)
        run.expect(0)
        assert {p.name for p in project.root.glob("worker-*")} == {"worker-gw0", "worker-gw1"}


@pytest.mark.parametrize("mode", ["rewrite", "plain"])
@pytest.mark.parametrize("route", ["in-process", "forced-process", "default-process", "xdist"])
def test_examples_assertion_rendering_matches_pytest(tmp_path: Path, mode: str, route: str) -> None:
    native_arguments, native_environment = _ROUTES[route]
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\n")
        project.write(
            "test_rendering.py",
            "from pathlib import Path\n"
            "import pytest\n"
            "from pytest_examples.run_code import InsertPrintStatements\n"
            "def test_rendering():\n"
            "    instance = InsertPrintStatements(Path('example.py'), None, False, None, None)\n"
            "    with pytest.raises(AssertionError) as exc:\n"
            "        instance._insert_print_statements(None)\n"
            "    text = str(exc.value)\n"
            "    assert 'print statements not being inserted' in text\n"
            f"    assert ('assert None is not None' in text) is {mode == 'rewrite'}\n",
        )
        args = ("-q", "-p", "examples", "-p", "platformdirs", f"--assert={mode}")
        env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": None}
        if engine == "stock":
            run = project.run_python(
                "-m", "pytest", *(native_arguments if route == "xdist" else ()), *args, env=env
            )
        elif route == "default-process":
            argv = ["test", "--engine=pytest-native", "--all", "--no-cov", *native_arguments, *args]
            run = project.run_python(
                "-c", f"from vfy.cli import main; raise SystemExit(main({argv!r}))", env=env
            )
        else:
            run = project.run_vfy(
                "test",
                "--engine=pytest-native",
                "--all",
                "--no-cov",
                *native_arguments,
                *args,
                env={**env, **native_environment},
            )
        run.expect(0)
