"""Hidden parameter IDs match pytest across parameter sources."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


def test_hidden_parameter_ids_with_stacked_and_fixture_parameters(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_hidden.py",
        """import json
from pathlib import Path
import pytest
from _pytest.python import CallSpec2
from _pytest.scope import Scope

seen = []

def test_callspec():
    spec = CallSpec2().setmulti(argnames=('v',), valset=(1,), id=pytest.HIDDEN_PARAM,
                               marks=(), scope=Scope.Function, param_index=0, nodeid='test')
    assert spec.id == ''
    assert spec.params == {'v': 1}

@pytest.fixture(params=[pytest.param(1, id=pytest.HIDDEN_PARAM), pytest.param(2, id='visible')])
def resource(request):
    return request.param

@pytest.mark.parametrize('a', [pytest.param('a', id=pytest.HIDDEN_PARAM)])
@pytest.mark.parametrize('b', [3, 4], ids=['three', 'four'])
def test_stacked(resource, a, b, request):
    seen.append([request.node.nodeid, resource, a, b])

@pytest.mark.parametrize('value', [5], ids=[pytest.HIDDEN_PARAM])
def test_solo(value, request):
    assert value == 5
    assert request.node.nodeid == 'test_hidden.py::test_solo'

def test_write():
    Path('cases.json').write_text(json.dumps(seen))
""",
    )
    expected = None
    for route in ("stock", "independent"):
        result = project.run_engine(route, "-q")
        result.expect(0)
        actual = json.loads((tmp_path / "cases.json").read_text())
        if route == "stock":
            expected = actual
            assert [row[0] for row in actual] == [
                "test_hidden.py::test_stacked[three]",
                "test_hidden.py::test_stacked[four]",
                "test_hidden.py::test_stacked[visible-three]",
                "test_hidden.py::test_stacked[visible-four]",
            ]
        else:
            assert actual == expected


@pytest.mark.parametrize("source", ["ids", "param"])
def test_duplicate_hidden_ids_fail_collection(tmp_path: Path, source: str) -> None:
    project = VfyProject(tmp_path)
    values = (
        "[1, 2], ids=[pytest.HIDDEN_PARAM, pytest.HIDDEN_PARAM]"
        if source == "ids"
        else "[pytest.param(1, id=pytest.HIDDEN_PARAM), pytest.param(2, id=pytest.HIDDEN_PARAM)]"
    )
    project.write(
        "test_hidden.py",
        f"import pytest\n@pytest.mark.parametrize('value', {values})\n"
        "def test_value(value): pass\n",
    )
    for route in ("stock", "independent"):
        result = project.run_engine(route, "-q")
        result.expect(2)
        assert "multiple instances of HIDDEN_PARAM cannot be used" in result.stdout
