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


def test_pytester_requires_activation_and_defaults_to_inprocess(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\n")
    project.write(
        "test_outer.py",
        """import os
import pytest
from _pytest.pytester import HookRecorder, Pytester

def test_default(pytester):
    assert Pytester is pytest.Pytester is type(pytester)
    pytester.makepyfile("import os\\n"
                       "def test_ok(): print('inner PID', os.getpid())")
    run = pytester.runpytest('-q', '-s')
    run.assert_outcomes(passed=1)
    run.stdout.fnmatch_lines([f'inner PID {os.getpid()}'])
    assert isinstance(run.reprec, HookRecorder)
    assert run.reprec.getcall('pytest_sessionfinish').exitstatus == pytest.ExitCode.OK
    child = pytester.runpytest_subprocess('-q', '-s')
    child.assert_outcomes(passed=1)
    child.stdout.no_fnmatch_line(f'inner PID {os.getpid()}')
""",
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    stock = project.run_engine("stock", "-q", "-p", "pytester", env=env)
    stock.expect(0)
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


def test_pytester_syspathinsert_restores_paths_after_the_test(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_pytester_path.py",
        """import sys
from pathlib import Path

initial_path = sys.path[:]

def test_path(pytester, testdir):
    pytester.syspathinsert()
    assert Path(sys.path[0]) == pytester.path
    child = pytester.mkdir("nested")
    testdir.syspathinsert(child)
    assert Path(sys.path[0]) == child

def test_restored_path():
    assert sys.path == initial_path
""",
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    for engine in ("stock", "native"):
        project.run_engine(engine, "-q", "-p", "pytester", env=env).expect(0)


@pytest.mark.parametrize("workers", [1, 2])
def test_pytester_inline_collection_returns_live_items_and_restores_outer_session(
    tmp_path: Path,
    workers: int,
) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\n")
    project.write(
        "test_parent.py",
        '''import json
import sys
from pathlib import Path

import pytest

root = Path.cwd()


def test_inline(testdir, pytester, capfd):
    outer_facade = sys.modules["pytest"]
    original_path = sys.path[:]
    original_meta_path = sys.meta_path[:]
    inner = testdir.makepyfile(test_inner="""
        def test_unselected():
            raise AssertionError("collect only")
        def test_selected():
            raise AssertionError("collect only")
    """)
    items, recorder = testdir.inline_genitems(str(inner), "-k", "test_selected")
    assert isinstance(recorder.ret, pytest.ExitCode)
    assert recorder.ret == pytest.ExitCode.OK
    assert all(isinstance(item, pytest.Item) for item in items)
    assert [item.name for item in items] == ["test_unselected", "test_selected"]
    calls = recorder.getcalls("pytest_itemcollected")
    assert all(call.item is item for call, item in zip(calls, items, strict=True))
    assert recorder.getcall("pytest_sessionfinish").exitstatus == pytest.ExitCode.OK
    assert items[1].path == Path.cwd() / "test_inner.py"

    class Plugin:
        def pytest_addoption(self, parser):
            parser.addoption("--inline-message")
        def pytest_configure(self, config):
            self.message = config.getoption("--inline-message")

    plugin = Plugin()
    repeated = pytester.inline_run(
        "--collect-only", "--inline-message=recorded", str(inner), plugins=[plugin]
    )
    assert repeated.ret == pytest.ExitCode.OK
    assert plugin.message == "recorded"
    assert repeated.getcalls("pytest_itemcollected")[0].item is not items[0]
    assert "test_inner" not in sys.modules
    assert sys.modules["pytest"] is outer_facade
    assert sys.path == original_path
    assert sys.meta_path == original_meta_path
    print("outer capture after inline run")
    assert "outer capture after inline run" in capfd.readouterr().out
    (root / "inline-observation.json").write_text(json.dumps({
        "items": [item.nodeid for item in items],
        "status": int(recorder.ret),
    }))


def test_outer_after_inline(tmp_path):
    assert Path.cwd() == root
    assert tmp_path.is_dir()
''',
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    stock = project.run_engine("stock", "-q", "-p", "pytester", env=env)
    stock.expect(0)
    observation = tmp_path / "inline-observation.json"
    expected = json.loads(observation.read_text())
    observation.unlink()
    candidate = project.run_engine(
        "native", "-q", "-p", "pytester", f"--workers={workers}", env=env
    )
    candidate.expect(0)
    assert json.loads(observation.read_text()) == expected


def test_pytester_inline_usage_error_matches_stock_stderr(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\n")
    project.write(
        "test_parent.py",
        '''import pytest

def test_inline_usage_error(pytester):
    pytester.makeconftest("""
        import pytest

        def pytest_configure(config):
            raise pytest.UsageError("invalid inline option")
    """)
    result = pytester.runpytest("-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert result.errlines == ["ERROR: invalid inline option", ""]
''',
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    stock = project.run_engine("stock", "-q", "-p", "pytester", env=env)
    stock.expect(0)
    candidate = project.run_engine("native", "-q", "-p", "pytester", env=env)
    candidate.expect(0)


def test_pytester_inline_collections_limit_garbage_collection_to_the_outer_session(
    tmp_path: Path,
) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\n")
    project.write(
        "test_parent.py",
        '''from _pytest.unraisableexception import gc_collect_iterations_key

def test_cleanup_policy(pytester, pytestconfig):
    original = pytestconfig.stash.get(gc_collect_iterations_key, None)
    pytester.makeconftest("""
        from _pytest.unraisableexception import gc_collect_iterations_key

        def pytest_sessionstart(session):
            assert session.config.stash[gc_collect_iterations_key] == 0
    """)
    pytester.makepyfile("def test_child(): pass")
    pytester.runpytest("-q").assert_outcomes(passed=1)
    assert pytestconfig.stash.get(gc_collect_iterations_key, None) is original
''',
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    stock = project.run_engine("stock", "-q", "-p", "pytester", env=env)
    stock.expect(0)
    native = project.run_engine("native", "-q", "-p", "pytester", env=env)
    native.expect(0)


def test_pytester_parse_configuration_matches_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_outer.py",
        """from pathlib import Path
import pytest

events = []

class Options:
    def pytest_addoption(self, parser):
        parser.addoption("--value", default="unset")

    def pytest_configure(self, config):
        value = config.getoption("value")
        events.append(("configure", value))
        config.add_cleanup(lambda: events.append(("cleanup", value)))

    def pytest_sessionstart(self, session):
        pytest.fail("parseconfigure started a session")

    def pytest_unconfigure(self, config):
        events.append(("unconfigure", config.getoption("value")))

def test_parse(pytester):
    pytester.plugins.append(Options())
    pytester.makeini("[pytest]\\naddopts = --value=ini")
    parsed = pytester.parseconfig()
    assert parsed.getoption("value") == "ini"
    assert parsed.rootpath == pytester.path
    assert Path(parsed.getoption("basetemp")) == pytester.path.parent / "basetemp"
    assert events == []

    configured = pytester.parseconfigure("--value", "cli")
    assert configured.pluginmanager is not parsed.pluginmanager
    assert configured.getoption("value") == "cli"
    assert events == [("configure", "cli")]

def test_cleaned():
    assert events == [("configure", "cli"), ("unconfigure", "cli"), ("cleanup", "cli")]
""",
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    project.run_engine("stock", "-q", "-p", "pytester", env=env).expect(0)
    project.run_engine("native", "-q", "-p", "pytester", env=env).expect(0)
