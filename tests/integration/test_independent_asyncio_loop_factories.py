"""pytest-asyncio loop factory selection and scoped runners match the reference."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


def test_selected_factories_use_scoped_loops_and_skip_missing(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nasyncio_default_fixture_loop_scope = function\n")
    project.write(
        "conftest.py",
        """import asyncio, json
from pathlib import Path

events = []
loops = []

def make_factory(name):
    def create():
        loop = asyncio.new_event_loop()
        loop.factory_name = name
        loops.append(loop)
        events.append(['create', name])
        return loop
    return create

factories = {'red': make_factory('red'), 'blue': make_factory('blue')}

def pytest_asyncio_loop_factories(config, item):
    requested = item.get_closest_marker('asyncio').kwargs.get('loop_factories')
    events.append(['hook', item.name, requested])
    return factories

def pytest_runtest_logreport(report):
    if report.when in ('call', 'setup') and (report.when == 'call' or report.skipped):
        events.append(['outcome', report.nodeid, report.outcome])
        if report.skipped:
            events.append(['skip_reason', report.longrepr[2]])

def pytest_sessionfinish():
    events.append(['closed', [loop.is_closed() for loop in loops]])
    Path('events.json').write_text(json.dumps(events))
""",
    )
    project.write(
        "test_async.py",
        """import asyncio, pytest, pytest_asyncio
from conftest import events

@pytest_asyncio.fixture(scope='module', loop_scope='module')
async def resource():
    loop = asyncio.get_running_loop()
    events.append(['fixture_setup', loop.factory_name])
    yield loop
    events.append(['fixture_teardown', loop.factory_name])

@pytest.mark.asyncio(loop_scope='module', loop_factories=('blue', 'red', 'absent'))
async def test_first(resource):
    loop = asyncio.get_running_loop()
    assert resource is loop
    events.append(['first', loop.factory_name, id(loop)])

@pytest.mark.asyncio(loop_scope='module', loop_factories=('blue', 'red', 'absent'))
async def test_second(resource):
    loop = asyncio.get_running_loop()
    assert resource is loop
    events.append(['second', loop.factory_name, id(loop)])
""",
    )
    expected = None
    for route in ("stock", "independent"):
        result = project.run_engine(route, "-q", "-p", "pytest_asyncio.plugin")
        result.expect(0)
        events = json.loads((tmp_path / "events.json").read_text())
        identities: dict[int, int] = {}
        for event in events:
            if event[0] in {"first", "second"}:
                raw_id = event[2]
                event[2] = identities.setdefault(raw_id, len(identities))
        if route == "stock":
            expected = events
            assert [event[1] for event in events if event[0] == "create"] == ["blue", "red"]
            assert events[-1] == ["closed", [True, True]]
            assert sum(event[0] == "outcome" and event[2] == "skipped" for event in events) == 2
        else:
            assert events == expected


def test_default_catalog_and_single_factory_ids_match_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nasyncio_default_fixture_loop_scope = function\n")
    project.write(
        "conftest.py",
        """import asyncio, json
from pathlib import Path

events = []

def make_factory(name):
    def create():
        loop = asyncio.new_event_loop()
        loop.factory_name = name
        return loop
    return create

factories = {'red': make_factory('red'), 'blue': make_factory('blue')}

def pytest_asyncio_loop_factories(config, item):
    return factories

def pytest_collection_modifyitems(items):
    events.append(['collected', [item.nodeid for item in items]])

def pytest_sessionfinish():
    Path('events.json').write_text(json.dumps(events))
""",
    )
    project.write(
        "test_async.py",
        """import asyncio, pytest
from conftest import events

@pytest.mark.asyncio
async def test_all():
    events.append(['all', asyncio.get_running_loop().factory_name])

@pytest.mark.parametrize('value', [1, 2])
@pytest.mark.asyncio(loop_factories=['blue'])
async def test_one(value):
    events.append(['one', value, asyncio.get_running_loop().factory_name])
""",
    )
    expected = None
    for route in ("stock", "independent"):
        result = project.run_engine(route, "-q", "-p", "pytest_asyncio.plugin")
        result.expect(0)
        actual = json.loads((tmp_path / "events.json").read_text())
        if route == "stock":
            expected = actual
            assert actual[0] == [
                "collected",
                [
                    "test_async.py::test_all[red]",
                    "test_async.py::test_all[blue]",
                    "test_async.py::test_one[1]",
                    "test_async.py::test_one[2]",
                ],
            ]
        else:
            assert actual == expected


def test_marker_factory_requires_hook(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_async.py",
        "import pytest\n@pytest.mark.asyncio(loop_factories=['missing'])\n"
        "async def test_async():\n    pass\n",
    )
    for route in ("stock", "independent"):
        result = project.run_engine(route, "-q", "-p", "pytest_asyncio.plugin")
        result.expect(2)
        assert "requires at least one pytest_asyncio_loop_factories hook" in result.stdout


def test_directory_hook_and_auto_mode_see_the_definition_marker(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "pytest.ini",
        "[pytest]\nasyncio_mode = auto\nasyncio_default_fixture_loop_scope = function\n",
    )
    project.write(
        "conftest.py",
        """import asyncio

def pytest_asyncio_loop_factories(config, item):
    assert item.get_closest_marker('asyncio') is not None
    return {'root': asyncio.new_event_loop}
""",
    )
    project.write(
        "nested/conftest.py",
        """import asyncio

def create():
    loop = asyncio.new_event_loop()
    loop.factory_name = 'nested'
    return loop

def pytest_asyncio_loop_factories(config, item):
    assert item.get_closest_marker('asyncio') is not None
    return {'nested': create}
""",
    )
    project.write(
        "nested/test_async.py",
        "import asyncio\nasync def test_async():\n"
        "    assert asyncio.get_running_loop().factory_name == 'nested'\n",
    )
    for route in ("stock", "independent"):
        result = project.run_engine(route, "-q", "-p", "pytest_asyncio.plugin")
        result.expect(0)
        assert "1 passed" in result.stdout


@pytest.mark.parametrize("result", ["None", "{}", "{'bad': 3}"])
def test_invalid_factory_catalog_fails_like_pytest(tmp_path: Path, result: str) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py", f"def pytest_asyncio_loop_factories(config, item):\n    return {result}\n"
    )
    project.write(
        "test_async.py", "import pytest\n@pytest.mark.asyncio\nasync def test_a(): pass\n"
    )
    for route in ("stock", "independent"):
        observed = project.run_engine(route, "-q", "-p", "pytest_asyncio.plugin")
        observed.expect(2)
        assert "must return a non-empty mapping of factory names to callables" in observed.stdout


@pytest.mark.parametrize("value", ["'name'", "[]", "['']", "[1]"])
def test_invalid_marker_factory_selection_fails_like_pytest(tmp_path: Path, value: str) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_async.py",
        f"import pytest\n@pytest.mark.asyncio(loop_factories={value})\nasync def test_a(): pass\n",
    )
    for route in ("stock", "independent"):
        result = project.run_engine(route, "-q", "-p", "pytest_asyncio.plugin")
        result.expect(2)
        message = "mark.asyncio 'loop_factories' must be a non-empty sequence of strings"
        assert message in result.stdout
