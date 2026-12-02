"""The independent asyncio provider reports incompatible marker and fixture use."""

from __future__ import annotations

from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


def test_pytest_asyncio_warnings_follow_stock(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nasyncio_default_fixture_loop_scope = function\n")
    project.write(
        "test_sync.py",
        """import pytest

@pytest.mark.asyncio
def test_sync_mark():
    pass
""",
    )
    project.write(
        "test_policy.py",
        """import pytest

@pytest.fixture
def event_loop_policy():
    return "test-policy"

def test_policy_override(event_loop_policy):
    assert event_loop_policy == "test-policy"
""",
    )
    stock = project.run_engine("stock", "-q", "-p", "pytest_asyncio.plugin")
    candidate = project.run_engine("native", "-q")
    for result in (stock, candidate):
        result.expect(0)
        assert "2 passed, 2 warnings" in result.stdout
        assert (
            "is marked with '@pytest.mark.asyncio' but it is not an async function" in result.stdout
        )
        assert 'Overriding the "event_loop_policy" fixture is deprecated' in result.stdout
