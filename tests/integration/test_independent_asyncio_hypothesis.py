"""Hypothesis still owns examples when the native asyncio runner awaits them."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


@pytest.mark.parametrize("mode", ["auto", "strict"])
def test_async_hypothesis_preserves_runner_and_restores_inner_test(
    tmp_path: Path, mode: str
) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "pytest.ini",
        f"[pytest]\nasyncio_mode = {mode}\nasyncio_default_fixture_loop_scope = function\n",
    )
    marker = "@pytest.mark.asyncio\n" if mode == "strict" else ""
    project.write(
        "test_examples.py",
        f"""import asyncio
import inspect

import pytest
from hypothesis import given, settings, strategies as st

seen = []

{marker}@pytest.mark.parametrize("value", [1, 2])
@settings(max_examples=2, database=None, deadline=None)
@given(example=st.just(7))
async def test_examples(value, example):
    await asyncio.sleep(0)
    seen.append((value, example))
    assert inspect.iscoroutinefunction(test_examples.hypothesis.inner_test) is False

original = test_examples.hypothesis.inner_test

def test_restored():
    assert seen == [(1, 7), (2, 7)]
    assert test_examples.hypothesis.inner_test is original
    assert inspect.iscoroutinefunction(original)
""",
    )
    stock = project.run_engine(
        "stock", "-q", "-p", "hypothesispytest", "-p", "pytest_asyncio.plugin"
    )
    stock.expect(0)
    native = project.run_engine("native", "-q", "-p", "hypothesispytest")
    native.expect(0)
    assert "3 passed" in stock.stdout
    assert "3 passed" in native.stdout
