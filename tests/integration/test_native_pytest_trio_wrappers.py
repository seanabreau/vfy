"""Compare Trio's call wrapper with other installed pytest plug-ins."""

from __future__ import annotations

import json
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_TIMEOUT_CASES = """\
    import pytest
    import trio

    @pytest.mark.trio
    @pytest.mark.timeout(0.25, method="signal", func_only=True)
    async def test_timeout():
        await trio.sleep(2)

    @pytest.mark.trio
    async def test_following_case():
        await trio.sleep(0)
    """
_BENCHMARK_CASES = """\
    import pytest
    import trio

    @pytest.mark.trio
    async def test_benchmark(benchmark):
        await trio.sleep(0)
        assert benchmark.pedantic(sum, args=([1, 2],), rounds=2) == 3

    @pytest.mark.trio
    async def test_skipped(benchmark):
        await trio.sleep(0)
        pytest.skip("skip inside trio")
    """


def _outcomes(project: VfyProject) -> dict[str, list[tuple[str, str]]]:
    return {
        case.attrib["name"]: [
            (record.tag, record.attrib["message"])
            for record in case
            if record.tag in {"failure", "error", "skipped"}
        ]
        for case in ET.parse(project.root / "junit.xml").iter("testcase")
    }


@pytest.mark.parametrize("plugins", [("trio", "timeout"), ("timeout", "trio")])
def test_trio_call_timeout_matches_stock(tmp_path: Path, plugins: tuple[str, str]) -> None:
    observed = []
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("test_timeout.py", textwrap.dedent(_TIMEOUT_CASES))
        arguments = (
            "-p",
            plugins[0],
            "-p",
            plugins[1],
            "-p",
            "xdist",
            "--numprocesses=2",
            "--dist=load",
            "--junitxml=junit.xml",
            "-q",
        )
        if engine == "stock":
            result = project.run_python("-m", "pytest", *arguments)
        else:
            result = project.run_vfy("test", "--engine=pytest-native", "--no-cov", *arguments)
        result.expect(1)
        observed.append(_outcomes(project))
    assert observed[0] == observed[1]
    assert observed[1]["test_following_case"] == []
    assert len(observed[1]["test_timeout"]) == 1
    phase, message = observed[1]["test_timeout"][0]
    assert phase == "failure"
    assert "Timeout (>0.25s) from pytest-timeout" in message


def test_trio_benchmark_results_and_skip_match_stock(tmp_path: Path) -> None:
    observed = []
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\nfilterwarnings = error\n")
        project.write("test_benchmark.py", textwrap.dedent(_BENCHMARK_CASES))
        arguments = (
            "-p",
            "trio",
            "-p",
            "benchmark",
            "--junitxml=junit.xml",
            "--benchmark-json=bench.json",
            "-q",
        )
        if engine == "stock":
            result = project.run_python("-m", "pytest", *arguments)
        else:
            result = project.run_vfy(
                "test", "--engine=pytest-native", "--no-cov", "--workers=1", *arguments
            )
        result.expect(0)
        records = json.loads((project.root / "bench.json").read_text(encoding="utf-8"))
        observed.append(
            (_outcomes(project), [record["fullname"] for record in records["benchmarks"]])
        )
    assert (
        observed[0]
        == observed[1]
        == (
            {"test_benchmark": [], "test_skipped": [("skipped", "Skipped")]},
            ["test_benchmark.py::test_benchmark"],
        )
    )
