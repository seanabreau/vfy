"""Independent marker inspection preserves the original declaring node."""

from __future__ import annotations

from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


def test_iter_markers_with_node_matches_stock(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nmarkers =\n    sample\n    other\n")
    project.write(
        "test_marked.py",
        """import pytest

pytestmark = pytest.mark.sample("module")

@pytest.mark.sample("class")
class TestMarked:
    @pytest.mark.other("other")
    @pytest.mark.sample("function")
    def test_value(self):
        pass
""",
    )
    project.write(
        "conftest.py",
        """import json
from pathlib import Path

def pytest_collection_modifyitems(items):
    item, = items
    pairs = list(item.iter_markers_with_node("sample"))
    assert pairs[0][0] is item
    assert pairs[1][0] is item.parent
    assert pairs[2][0] is item.parent.parent
    assert all(mark is list(owner.own_markers)[0] for owner, mark in pairs)
    all_pairs = list(item.iter_markers_with_node())
    Path("markers.json").write_text(json.dumps({
        "named": [(owner.nodeid, mark.name, mark.args) for owner, mark in pairs],
        "all": [(owner.nodeid, mark.name, mark.args) for owner, mark in all_pairs],
    }))
""",
    )
    stock = project.run_engine("stock", "-q")
    stock.expect(0)
    observation = tmp_path / "markers.json"
    expected = observation.read_text()
    observation.unlink()
    candidate = project.run_engine("native", "-q")
    candidate.expect(0)
    assert observation.read_text() == expected
