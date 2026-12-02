"""Pytest's plug-in-visible pretty printer and assertion diffs match upstream."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_PROBE = """\
import dataclasses
import json
import re
from collections import ChainMap, Counter, OrderedDict, UserDict, UserList
from collections import UserString, defaultdict, deque
from types import MappingProxyType, SimpleNamespace
from _pytest._io.pprint import PrettyPrinter

@dataclasses.dataclass
class Data:
    first: object
    second: object

class Wrapped:
    def __init__(self, value): self.value = value
    def __repr__(self): return "WRAPPED"

def wrapped(printer, value, stream, indent, allowance, context, level):
    printer._format(value.value, stream, indent, allowance, context, level)

def test_print():
    assert PrettyPrinter._dispatch[set.__repr__] is PrettyPrinter._pprint_set
    assert PrettyPrinter._dispatch[frozenset.__repr__] is PrettyPrinter._pprint_set
    recursive = []
    recursive.append(recursive)
    values = [
        [], [1, 2], (1,), {"z": 2, "a": [1, 2]},
        recursive, "a very long string with multiple words and spaces", b"abcdefghijklmnop",
        Data(1, [2, 3]), OrderedDict([(\"z\", 1), (\"a\", 2)]),
        defaultdict(list, {\"x\": [1]}), deque([1, 2]),
        MappingProxyType({\"x\": [1]}), SimpleNamespace(x=1, y=[2]),
        Counter({\"x\": 2, \"y\": 1}), ChainMap({}, {}),
        UserDict({\"a\": [1]}), UserList([1]), UserString(\"abc\"),
    ]
    results = []
    for options in ({}, {"width": 12}, {"indent": 2, "depth": 1}):
        printer = PrettyPrinter(**options)
        results.append([re.sub(r"id=\\d+", "id=ID", printer.pformat(v)) for v in values])
    old = PrettyPrinter._dispatch.get(Wrapped.__repr__)
    PrettyPrinter._dispatch[Wrapped.__repr__] = wrapped
    try:
        results.append(PrettyPrinter().pformat([Wrapped({"x": [1, 2]})]))
        original = PrettyPrinter._dispatch[list.__repr__]
        def list_override(self, obj, stream, *args):
            stream.write("LIST")
        PrettyPrinter._dispatch[list.__repr__] = list_override
        try:
            results.append(PrettyPrinter().pformat([[1]]))
        finally:
            PrettyPrinter._dispatch[list.__repr__] = original
        del PrettyPrinter._dispatch[list.__repr__]
        try:
            results.append(PrettyPrinter().pformat([1, 2]))
        finally:
            PrettyPrinter._dispatch[list.__repr__] = original
    finally:
        if old is None:
            del PrettyPrinter._dispatch[Wrapped.__repr__]
        else:
            PrettyPrinter._dispatch[Wrapped.__repr__] = old
    open("printed.json", "w").write(json.dumps(results))

def test_invalid_options():
    for kwargs in ({"indent": -1}, {"width": 0}, {"depth": 0}):
        try:
            PrettyPrinter(**kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(kwargs)
"""


def test_pretty_printer_matches_stock_and_custom_dispatch(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_print.py", _PROBE)
    project.run_engine("stock", "-q").expect(0)
    expected = json.loads((tmp_path / "printed.json").read_text())
    project.run_engine("native", "-q").expect(0)
    assert json.loads((tmp_path / "printed.json").read_text()) == expected


def test_assertion_full_diff_honors_registered_dispatch(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_diff.py",
        """\
from _pytest._io.pprint import PrettyPrinter
class Wrapped:
    def __init__(self, value): self.value = value
    def __repr__(self): return "WRAPPED"
    def __eq__(self, other): return False
    def __ne__(self, other): return False
def wrapped(printer, value, stream, indent, allowance, context, level):
    printer._format(value.value, stream, indent, allowance, context, level)
PrettyPrinter._dispatch[Wrapped.__repr__] = wrapped

def test_difference():
    assert [Wrapped({"key": 1})] == [Wrapped({"key": 2})]
""",
    )
    stock = project.run_engine("stock", "-v", "--tb=short", "--color=no")
    candidate = project.run_engine("native", "-v", "--tb=short", "--color=no")
    stock.expect(1)
    candidate.expect(1)
    assert ("At index" in stock.stdout) == ("At index" in candidate.stdout)
    expected = stock.stdout.split("Full diff:", 1)[1].split("short test summary", 1)[0]
    actual = candidate.stdout.split("Full diff:", 1)[1].split("short test summary", 1)[0]
    assert actual == expected


@pytest.mark.skipif(importlib.util.find_spec("inline_snapshot") is None, reason="optional plug-in")
def test_inline_snapshot_verbose_difference_matches_stock(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_snapshot.py",
        """\
from inline_snapshot._core._is import Is
from inline_snapshot._core._snapshot.snapshot_value import SnapshotValue
from inline_snapshot.fix_pytest_diff import fix_pytest_diff
from _pytest._io.pprint import PrettyPrinter
from pathlib import Path
from types import SimpleNamespace

fix_pytest_diff()
wrapped = object.__new__(Is)
wrapped.value = {"items": [1, 2]}
value = object.__new__(SnapshotValue)
value._data = SimpleNamespace(old_value={"items": [1, 2]})

def test_snapshot_dispatch():
    Path("snapshot-printed.txt").write_text(PrettyPrinter().pformat([value, wrapped]))

def test_difference():
    assert [wrapped] == [{"items": [1, 3]}]
""",
    )
    stock = project.run_engine("stock", "-v", "--tb=short", "--color=no")
    expected_print = (tmp_path / "snapshot-printed.txt").read_text()
    candidate = project.run_engine("native", "-v", "--tb=short", "--color=no")
    stock.expect(1)
    candidate.expect(1)
    assert (tmp_path / "snapshot-printed.txt").read_text() == expected_print
    expected = stock.stdout.split("Full diff:", 1)[1].split("short test summary", 1)[0]
    actual = candidate.stdout.split("Full diff:", 1)[1].split("short test summary", 1)[0]
    assert actual == expected


def test_pytest_iterable_diff_uses_the_supplied_highlighter(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_iterable.py",
        """import json
from pathlib import Path
from _pytest.assertion._compare_sequence import _compare_eq_iterable

def test_iterable(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("BUILD_NUMBER", raising=False)
    observed = []

    def highlight(text, *, lexer):
        observed.append(lexer)
        return text.replace("'before'", "'highlighted'")

    left = ["after"]
    right = ["before"]
    brief = list(_compare_eq_iterable(left, right, highlight))
    full = list(_compare_eq_iterable(left, right, highlight, verbose=1))
    monkeypatch.setenv("CI", "1")
    ci = list(_compare_eq_iterable(left, right, highlight))
    assert brief == ["Use -v to get more diff"]
    assert full == ci
    assert observed == ["diff", "diff"]
    Path("diff.json").write_text(json.dumps(full))
""",
    )
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    expected = tmp_path / "diff.json"
    project.run_engine("stock", "-q", env=env).expect(0)
    stock = expected.read_text()
    expected.unlink()
    project.run_engine("native", "-q", env=env).expect(0)
    assert expected.read_text() == stock
