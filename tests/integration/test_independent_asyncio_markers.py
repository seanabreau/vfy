"""Asyncio marker validation matches the selected pytest-asyncio provider."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


@pytest.mark.parametrize(
    ("marker", "message"),
    [
        (
            '"module"',
            "mark.asyncio accepts only keyword arguments 'loop_scope' and 'loop_factories'.",
        ),
        (
            'wrong="module"',
            "mark.asyncio accepts only keyword arguments 'loop_scope' and 'loop_factories'.",
        ),
        (
            'scope="module", loop_scope="module"',
            'An asyncio pytest marker defines both "scope" and "loop_scope", '
            'but it should only use "loop_scope".',
        ),
        (
            'loop_scope="unknown"',
            "mark.asyncio got an unexpected loop scope value 'unknown'. "
            "Valid scopes are: function, class, module, package, session.",
        ),
        (
            'scope="module"',
            'The "scope" keyword argument to the asyncio marker has been deprecated. '
            'Please use the "loop_scope" argument instead.',
        ),
    ],
)
def test_asyncio_marker_validation_matches_stock(tmp_path: Path, marker: str, message: str) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nasyncio_default_fixture_loop_scope = function\n")
    project.write(
        "test_marker.py",
        f"""import pytest

@pytest.mark.asyncio({marker})
async def test_run():
    pass
""",
    )
    flags = ("-p", "asyncio", "-q", "--assert=plain")
    stock = project.run_engine("stock", *flags)
    candidate = project.run_engine("native", *flags)
    if marker == 'scope="module"':
        for result in (stock, candidate):
            result.expect(0)
            assert message in result.stdout
            assert "1 passed, 1 warning" in result.stdout
    else:
        for result in (stock, candidate):
            result.expect(2)
            assert f"test_marker.py::test_run: {message}" in result.stdout
