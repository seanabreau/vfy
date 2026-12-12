"""Check that the README workflow chart represents the retained measurements."""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median

from scripts.render_workflow_benchmarks import DARK, LIGHT, comparison_labels, render

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "benchmarks" / "results"
SUMMARY = RESULTS / "workflow-summary.json"
EVIDENCE = RESULTS / "workflow-evidence.json"
ASSETS = ROOT / "docs" / "assets"
MIB = 1024**2


def test_readme_workflow_summary_matches_paired_samples() -> None:
    rows = json.loads(SUMMARY.read_text(encoding="utf-8"))
    evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))["samples"]
    assert rows
    assert len({row["package"] for row in rows}) == len(rows)
    for row in rows:
        package, reference = row["package"], row["reference"]
        samples = evidence[package]["samples"]
        vfy = [sample["vfy"] for sample in samples]
        baseline = [sample[reference] for sample in samples]
        medians = (
            median(sample["seconds"] for sample in vfy),
            median(sample["seconds"] for sample in baseline),
            median(sample["peak_process_tree_pss_bytes"] for sample in vfy) / MIB,
            median(sample["peak_process_tree_pss_bytes"] for sample in baseline) / MIB,
        )
        assert (
            row["vfy_seconds"],
            row["reference_seconds"],
            row["vfy_memory_mib"],
            row["reference_memory_mib"],
        ) == medians, package
        assert row["labels"] == comparison_labels(*medians), package


def test_readme_workflow_svgs_match_summary() -> None:
    rows = json.loads(SUMMARY.read_text(encoding="utf-8"))
    for filename, palette in (
        ("workflow-benchmarks.svg", LIGHT),
        ("workflow-benchmarks-dark.svg", DARK),
    ):
        assert (ASSETS / filename).read_bytes() == render(rows, palette).encode("utf-8")


def test_workflow_chart_labels_describe_slower_execution() -> None:
    assert comparison_labels(2, 1, 150, 100) == ["2.0\u00d7 slower", "50% more memory"]


def test_workflow_chart_labels_round_small_differences_to_similar() -> None:
    assert comparison_labels(10.49, 10, 100.49, 100) == ["Similar time", "Similar memory"]
