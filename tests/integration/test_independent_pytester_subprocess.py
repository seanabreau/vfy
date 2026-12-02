"""The explicitly enabled pytester subprocess fixture follows pytest's boundary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.isolated_package import isolated_vfy_path
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


def test_pytester_subprocess_matches_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("conftest.py", 'pytest_plugins = ["pytester"]\n')
    project.write("pytest.ini", "[pytest]\naddopts = --runpytest=subprocess\n")
    project.write(
        "test_outer.py",
        '''import json, os
from pathlib import Path
import pytest
from pytest import Testdir

root = Path.cwd()
original_home = os.environ['HOME']

def test_nested(testdir: Testdir):
    assert Path.cwd() == Path(str(testdir.tmpdir))
    assert os.environ['HOME'] == str(testdir.tmpdir)
    testdir.makeconftest("import pytest\\n@pytest.fixture\\ndef value(): return 42")
    made = testdir.makepyfile("""
        def test_ok(value):
            print('first line')
            print('second line')
            assert value == 42
        def test_bad():
            assert False, 'nested failure'
    """)
    assert made.basename == 'test_nested.py'
    result = testdir.runpytest('-s', '-q')
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(['first *', 'second *'], consecutive=True)
    result.stdout.fnmatch_lines(['*nested failure*'])
    result.stdout.re_match_lines(['.*nested failure.*'])
    with pytest.raises(pytest.fail.Exception) as exc:
        result.stdout.fnmatch_lines(['first *', 'absent'], consecutive=True)
    assert "no consecutive match: 'absent'" in str(exc.value)
    assert result.ret == 1
    (root / 'observation.json').write_text(json.dumps({
        'ret': int(result.ret), 'counts': result.parseoutcomes(),
        'file': made.basename, 'cwd': Path.cwd() == Path(str(testdir.tmpdir)),
    }))

def test_environment_restored():
    assert Path.cwd() == root
    assert os.environ['HOME'] == original_home
''',
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    stock = project.run_engine("stock", "-q", env=env)
    stock.expect(0)
    expected = json.loads((tmp_path / "observation.json").read_text())
    (tmp_path / "observation.json").unlink()
    candidate = project.run_engine("native", "-q", env=env)
    candidate.expect(0)
    assert json.loads((tmp_path / "observation.json").read_text()) == expected


def test_pytester_requires_activation_and_does_not_force_subprocess(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\n")
    project.write(
        "test_outer.py",
        """import pytest

def test_default(pytester):
    pytester.makepyfile("def test_ok(): pass")
    with pytest.raises(NotImplementedError, match="inprocess"):
        pytester.runpytest()
    result = pytester.runpytest_subprocess('-q')
    result.assert_outcomes(passed=1)
""",
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    candidate = project.run_engine("native", "-q", "-p", "pytester", env=env)
    candidate.expect(0)
    inactive = project.run_engine("native", "-q", "--runpytest=subprocess", env=env)
    inactive.expect(4)
    assert "unrecognized arguments: --runpytest=subprocess" in inactive.stderr


def test_pytester_run_supports_child_input_output_and_imports(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("conftest.py", 'pytest_plugins = ["pytester"]\n')
    project.write(
        "test_outer.py",
        """import sys
from pathlib import Path

def test_run(pytester):
    pytester.makepyfile(helper='word = "helper"')
    result = pytester.run(
        Path(sys.executable), '-P', '-c',
        'import helper, sys; print(helper.word); print(sys.stdin.read()); '
        'print("err", file=sys.stderr)',
        stdin=b'input',
    )
    assert result.ret == 0
    assert result.stdout.lines == ['helper', 'input']
    assert result.stderr.str() == 'err'
    result.stdout.fnmatch_lines_random(['inp*', 'hel*', 'inp*'])
    result = pytester.run(sys.executable, '-c', 'import sys; print(repr(sys.stdin.read()))')
    assert result.stdout.lines == ["''"]
""",
    )
    for engine in ("stock", "native"):
        project.run_engine(engine, "-q", env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}).expect(0)


def test_pytester_legacy_file_helpers(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("conftest.py", 'pytest_plugins = ["pytester"]\n')
    project.write(
        "test_outer.py",
        """import sys
from pathlib import Path

def test_paths(pytester, testdir):
    assert pytester.makepyprojecttoml('[tool.pytest.ini_options]').name == 'pyproject.toml'
    assert testdir.makepyprojecttoml('[tool.coverage]').basename == 'pyproject.toml'
    assert testdir.makeini('[pytest]').basename == 'tox.ini'
    assert testdir.maketxtfile(notes='line').read() == 'line'
    assert testdir.makefile('.cfg', settings='value').read() == 'value'
    folder = testdir.mkdir(Path('data'))
    assert folder.basename == 'data' and Path(str(folder)).is_dir()
    assert testdir.run(sys.executable, '-c', 'print(42)').stdout.str() == '42'
""",
    )
    for engine in ("stock", "native"):
        project.run_engine(engine, "-q", env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}).expect(0)


def test_subprocess_does_not_succeed_without_installed_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    environment = tmp_path / "bare-python"
    project.run_python("-m", "venv", "--without-pip", str(environment)).expect(0)
    project.write("conftest.py", 'pytest_plugins = ["pytester"]\n')
    project.write(
        "test_nested.py",
        """def test_no_pytest(pytester):
    pytester.makepyfile("def test_inner(): pass")
    result = pytester.runpytest_subprocess('-q')
    assert result.ret != 0
    assert not result.outlines
    assert 'pytest' in str(result.stderr)
""",
    )
    result = project.run(
        str(environment / "bin" / "python"),
        "-m",
        "vfy",
        "test",
        "--engine=native",
        "--no-cov",
        "-q",
        env={"PYTHONPATH": isolated_vfy_path()},
    )
    result.expect(0)


def test_pytester_spawns_a_pytest_child_with_a_terminal(tmp_path: Path) -> None:
    pexpect = pytest.importorskip("pexpect")
    if not hasattr(pexpect, "spawn"):
        pytest.skip("pexpect.spawn not available")

    project = VfyProject(tmp_path)
    project.write(
        "test_outer.py",
        """import pexpect

def test_spawn(pytester):
    pytester.makepyfile('''
        import sys
        def test_terminal():
            assert sys.stdin.isatty()
            print("READY")
            assert input() == "continue"
    ''')
    child = pytester.spawn_pytest("-qs", expect_timeout=10)
    try:
        child.expect(b"READY")
        child.sendline(b"continue")
        child.expect(b"1 passed")
        child.expect(pexpect.EOF)
    finally:
        child.close()
    assert child.exitstatus == 0
    assert b"READY" in (pytester.path / "spawn.out").read_bytes()
""",
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    for engine in ("stock", "native"):
        project.run_engine(engine, "-q", "-p", "pytester", env=env).expect(0)
