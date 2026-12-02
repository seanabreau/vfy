"""Static methods use the underlying function's marks and asyncio declaration."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


@pytest.mark.parametrize("mode", ["auto", "strict"])
def test_static_asyncio_generator_and_coroutine_match_stock(tmp_path: Path, mode: str) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "pytest.ini",
        f"[pytest]\nasyncio_mode = {mode}\nasyncio_default_fixture_loop_scope = function\n",
    )
    marker = "    @pytest.mark.asyncio\n" if mode == "strict" else ""
    project.write(
        "test_methods.py",
        f"""import asyncio

import pytest

class TestMethods:
    @staticmethod
{marker}    async def test_generator():
        yield

    @staticmethod
{marker}    @pytest.mark.parametrize("argument", [7])
    async def test_coroutine(argument):
        await asyncio.sleep(0)
        assert argument == 7
""",
    )
    stock = project.run_engine("stock", "-q", "-p", "pytest_asyncio.plugin")
    candidate = project.run_engine("native", "-q")
    for result in (stock, candidate):
        result.expect(0)
        assert "Tests based on asynchronous generators are not supported." in result.stdout
        assert "1 passed, 1 xfailed, 1 warning" in result.stdout
