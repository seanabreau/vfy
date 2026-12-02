"""Compare live fixture argument mutation with pytest's setup and cache semantics."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


@pytest.mark.parametrize("workers", [0, 2], ids=["serial", "xdist"])
def test_live_fixture_arguments_preserve_setup_and_teardown(tmp_path: Path, workers: int) -> None:
    if workers and importlib.util.find_spec("xdist") is None:
        pytest.skip("pytest-xdist is required")
    source = """\
from pathlib import Path
import pytest
import os

def record(request, event):
    with Path(request.node.name + '.events').open('a') as stream:
        stream.write(event + '\\n')

@pytest.fixture
def late(request):
    record(request, 'late setup')
    definition = request.node._fixtureinfo.name2fixturedefs['service'][-1]
    def final(late, request):
        assert request.fixturename == 'service'
        record(request, 'final call')
        yield late
        record(request, 'service teardown')
    definition.func = final
    yield 'late'
    record(request, 'late teardown')

@pytest.fixture
def change(request):
    Path(request.node.name + '.worker').write_text(os.environ.get('PYTEST_XDIST_WORKER', 'serial'))
    record(request, 'change setup')
    definition = request.node._fixtureinfo.name2fixturedefs['service'][-1]
    original_func, original_argnames = definition.func, definition.argnames
    def replacement(late, request):
        raise AssertionError('late dependency must replace this callable')
    definition.func = replacement
    definition.argnames = ('late', 'request')
    yield
    record(request, 'change teardown')
    definition.func, definition.argnames = original_func, original_argnames

@pytest.fixture
def service(change):
    raise AssertionError('original callable must not run')

@pytest.mark.parametrize('case', range(4))
def test_case(service, case):
    assert service == 'late'
"""
    observed: dict[str, dict[str, list[str]]] = {}
    for route in ("stock", "native"):
        project = VfyProject(tmp_path / route)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_case.py", source)
        options = (f"--numprocesses={workers}", "--dist=load", "-q")
        result = (
            project.run_pytest("-p", "xdist.plugin", *options, load_xdist=False)
            if route == "stock"
            else project.run_vfy("test", "--engine=pytest-native", "--no-cov", *options)
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "4 passed" in result.stdout, result.stdout + result.stderr
        workers_seen = {path.read_text() for path in project.root.glob("*.worker")}
        assert workers_seen == ({"gw0", "gw1"} if workers else {"serial"})
        observed[route] = {
            path.name: path.read_text().splitlines() for path in project.root.glob("*.events")
        }
    assert observed["native"] == observed["stock"]
    assert len(observed["stock"]) == 4
    assert all(
        events
        == [
            "change setup",
            "late setup",
            "final call",
            "service teardown",
            "late teardown",
            "change teardown",
        ]
        for events in observed["stock"].values()
    )


def test_live_fixture_arguments_on_cached_leaf_and_scoped_request(tmp_path: Path) -> None:
    source = """\
from pathlib import Path
import pytest

def record(event):
    with Path('events').open('a') as stream:
        stream.write(event + '\\n')

@pytest.fixture(scope='module')
def late():
    record('late setup')
    yield 7
    record('late teardown')

@pytest.fixture(scope='module')
def shared():
    record('shared setup')
    yield 42
    record('shared teardown')

def test_first(shared, request):
    assert shared == 42
    definition = request.node._fixtureinfo.name2fixturedefs['shared'][-1]
    definition.argnames = ('late', 'request')
    def forbidden(late, request):
        raise AssertionError('cached body must not execute')
    definition.func = forbidden
    record('first')

def test_second(shared):
    assert shared == 42
    record('second')
"""
    observed: dict[str, list[str]] = {}
    for route in ("stock", "native"):
        project = VfyProject(tmp_path / route)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_case.py", source)
        result = (
            project.run_pytest("-q", load_xdist=False)
            if route == "stock"
            else project.run_vfy("test", "--engine=pytest-native", "--no-cov", "-q")
        )
        assert result.returncode == 0, result.stdout + result.stderr
        observed[route] = (project.root / "events").read_text().splitlines()
    assert (
        observed["native"]
        == observed["stock"]
        == ["shared setup", "first", "late setup", "second", "late teardown", "shared teardown"]
    )


def test_mutation_before_setup_and_new_scoped_request(tmp_path: Path) -> None:
    source = """\
from pathlib import Path
import pytest

def record(event):
    with Path('events').open('a') as stream:
        stream.write(event + '\\n')

@pytest.fixture(scope='module')
def old():
    raise AssertionError('removed dependency must not run')

@pytest.fixture(scope='module')
def late():
    record('late setup')
    yield 7
    record('late teardown')

@pytest.fixture(scope='module')
def shared(old):
    raise AssertionError('original body must not run')

@pytest.fixture(scope='module')
def change(request):
    definition = request.node.session._fixturemanager.getfixturedefs('shared', request.node)[-1]
    def replacement(late, request):
        assert request.fixturename == 'shared'
        record('shared setup')
        yield late
        assert request.getfixturevalue('late') == 7
        record('shared teardown')
    definition.func = replacement
    definition.argnames = ('late', 'request')
    record('change setup')
    yield
    record('change teardown')

def test_first(change, request):
    assert request.getfixturevalue('shared') == 7
    record('first')

def test_second(request):
    assert request.getfixturevalue('shared') == 7
    record('second')
"""
    observed: dict[str, list[str]] = {}
    for route in ("stock", "native"):
        project = VfyProject(tmp_path / route)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_case.py", source)
        result = (
            project.run_pytest("-q", load_xdist=False)
            if route == "stock"
            else project.run_vfy("test", "--engine=pytest-native", "--no-cov", "-q")
        )
        assert result.returncode == 0, result.stdout + result.stderr
        observed[route] = (project.root / "events").read_text().splitlines()
    assert (
        observed["native"]
        == observed["stock"]
        == [
            "change setup",
            "late setup",
            "shared setup",
            "first",
            "second",
            "shared teardown",
            "late teardown",
            "change teardown",
        ]
    )


def test_original_dependency_keeps_invalidation_after_argument_mutation(tmp_path: Path) -> None:
    source = """\
from pathlib import Path
import pytest

def record(event):
    with Path('events').open('a') as stream:
        stream.write(event + '\\n')

@pytest.fixture(scope='module')
def late():
    record('late setup')
    yield 8
    record('late teardown')

@pytest.fixture(scope='module', params=[1, 2])
def change(request):
    definition = request.node.session._fixturemanager.getfixturedefs('shared', request.node)[-1]
    def replacement(late, request):
        record('shared setup')
        yield late
        record('shared teardown')
    definition.func = replacement
    definition.argnames = ('late', 'request')
    record(f'change setup {request.param}')
    yield request.param
    record(f'change teardown {request.param}')

@pytest.fixture(scope='module')
def shared(change):
    raise AssertionError('original body must not run')

def test_case(shared, change):
    assert shared == 8
    record(f'call {change}')
"""
    observed: dict[str, list[str]] = {}
    for route in ("stock", "native"):
        project = VfyProject(tmp_path / route)
        project.write("pytest.ini", "[pytest]\n")
        project.write("test_case.py", source)
        result = (
            project.run_pytest("-q", load_xdist=False)
            if route == "stock"
            else project.run_vfy("test", "--engine=pytest-native", "--no-cov", "-q")
        )
        assert result.returncode == 0, result.stdout + result.stderr
        observed[route] = (project.root / "events").read_text().splitlines()
    assert observed["native"] == observed["stock"]
    assert observed["stock"].count("shared setup") == 1
    assert observed["stock"].index("shared teardown") < observed["stock"].index("change teardown 1")
