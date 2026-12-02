"""AnyIO fixtures execute through the independent pytest hook boundary."""

from __future__ import annotations

import json
from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest


@requires_native_pytest
def test_anyio_async_fixture_matches_pytest_on_both_backends(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_anyio.py",
        """import json
from pathlib import Path
import anyio
import pytest


def record(event):
    path = Path("events.json")
    events = json.loads(path.read_text()) if path.exists() else []
    events.append(event)
    path.write_text(json.dumps(events))


@pytest.fixture
async def resource():
    await anyio.sleep(0)
    record("setup")
    yield "ready"
    await anyio.sleep(0)
    record("teardown")


@pytest.mark.anyio
async def test_async(resource, anyio_backend_name):
    assert resource == "ready"
    record(anyio_backend_name)
""",
    )
    events = tmp_path / "events.json"
    expected = None
    for route in ("stock", "independent"):
        events.unlink(missing_ok=True)
        result = project.run_engine(route, "-q", "-p", "anyio.pytest_plugin")
        result.expect(0)
        actual = json.loads(events.read_text())
        if route == "stock":
            expected = actual
            assert expected == ["setup", "asyncio", "teardown", "setup", "trio", "teardown"]
        else:
            assert actual == expected
