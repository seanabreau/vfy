"""Auto mode exposes a single asyncio marker on each recognized coroutine."""

from __future__ import annotations

from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


def test_asyncio_auto_marks_preserve_explicit_and_inherited_marks(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "pytest.ini",
        "[pytest]\nasyncio_mode = auto\nasyncio_default_fixture_loop_scope = function\n"
        "markers =\n    custom\n",
    )
    project.write(
        "test_marked.py",
        """import pytest

@pytest.mark.custom
async def test_auto(request):
    assert [marker.name for marker in request.node.iter_markers()] == ["custom", "asyncio"]
    assert [marker.name for marker in request.node.own_markers] == ["custom", "asyncio"]

@pytest.mark.asyncio
class TestInherited:
    async def test_existing(self, request):
        markers = list(request.node.iter_markers_with_node("asyncio"))
        assert len(markers) == 1
        assert markers[0][0] is request.node.parent
""",
    )
    stock = project.run_engine("stock", "-q", "-p", "pytest_asyncio.plugin")
    candidate = project.run_engine("native", "-q")
    for result in (stock, candidate):
        result.expect(0)
        assert "2 passed" in result.stdout
