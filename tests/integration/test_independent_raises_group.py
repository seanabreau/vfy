"""Differential contracts for the independent exception-group matcher."""

from __future__ import annotations

import json
from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_EXERCISE = r"""import importlib
import json
import sys

api = importlib.import_module(sys.argv[1])
rows = []

class Check:
    def __init__(self, label, result):
        self.label = label
        self.result = result
        self.calls = []
    def __call__(self, exception):
        self.calls.append(type(exception).__name__)
        return self.result(exception)
    def __repr__(self):
        return f"Check({self.label!r})"

def capture(label, operation):
    try:
        rows.append([label, "ok", operation()])
    except BaseException as error:
        rows.append([label, type(error).__name__, str(error),
                     type(error.__context__).__name__ if error.__context__ else None,
                     type(error.__cause__).__name__ if error.__cause__ else None,
                     error.__suppress_context__])

def match(expected, actual, **kwargs):
    matcher = api.RaisesGroup(*expected, **kwargs)
    result = matcher.matches(actual)
    return [result, matcher.fail_reason]

for label, expected, actual in [
    ("one", [ValueError], ExceptionGroup("outer", [ValueError("bad")])),
    ("base", [SystemExit], BaseExceptionGroup("outer", [SystemExit()])),
    ("wrong", [ValueError], ExceptionGroup("outer", [TypeError("bad")])),
    ("missing", [ValueError], None),
    ("unwrapped", [ValueError], ValueError("bad")),
    ("extra", [ValueError], ExceptionGroup("outer", [ValueError(), TypeError()])),
    ("nested", [api.RaisesGroup(ValueError)],
     ExceptionGroup("outer", [ExceptionGroup("inner", [ValueError()])])),
    ("greedy_failure", [Exception, ValueError],
     ExceptionGroup("outer", [ValueError("v"), TypeError("t")])),
    ("greedy_success", [Exception, ValueError],
     ExceptionGroup("outer", [TypeError("t"), ValueError("v")])),
    ("three_way", [Exception, LookupError, IndexError],
     ExceptionGroup("outer", [IndexError(), KeyError(), TypeError()])),
]:
    capture(label, lambda expected=expected, actual=actual: match(expected, actual))

capture("flatten", lambda: match(
    [ValueError], ExceptionGroup("x", [ExceptionGroup("y", [ValueError()])]),
    flatten_subgroups=True))
capture("allow_unwrapped", lambda: match([ValueError], ValueError(), allow_unwrapped=True))
capture("pattern", lambda: match(
    [ValueError], ExceptionGroup("outer", [ValueError()]), match="outer"))

for label, args, kwargs in [
    ("empty", [], {}),
    ("tuple", [(ValueError, TypeError)], {}),
    ("unwrap_multiple", [ValueError, TypeError], {"allow_unwrapped": True}),
    ("unwrap_match", [ValueError], {"allow_unwrapped": True, "match": "a"}),
    ("nested_flatten", [api.RaisesGroup(ValueError)], {"flatten_subgroups": True}),
]:
    capture(label, lambda args=args, kwargs=kwargs: repr(api.RaisesGroup(*args, **kwargs)))

def callback_order():
    broad = Check("broad", lambda _: True)
    narrow = Check("narrow", lambda error: isinstance(error, ValueError))
    calls = []
    def traced(check):
        def call(error):
            calls.append([check.label, type(error).__name__])
            return check(error)
        return call
    matcher = api.RaisesGroup(api.RaisesExc(Exception, check=traced(broad)),
                              api.RaisesExc(Exception, check=traced(narrow)))
    result = matcher.matches(ExceptionGroup("outer", [ValueError("v"), TypeError("t")]))
    return [result, calls, "possible match" in matcher.fail_reason]
capture("callback_order", callback_order)

capture("nested_check_failure", lambda: match(
    [api.RaisesExc(ValueError, check=Check("leaf", lambda _: False))],
    ExceptionGroup("x", [ValueError()]),
))
capture("group_check_failure", lambda: match(
    [ValueError], ExceptionGroup("x", [ValueError()]),
    check=Check("group", lambda _: False),
))

def check_error(error):
    raise RuntimeError("check raised")

capture("group_check_raises", lambda: match(
    [ValueError], ExceptionGroup("x", [ValueError()]), check=check_error,
))
capture("child_check_raises", lambda: match(
    [api.RaisesExc(ValueError, check=check_error)], ExceptionGroup("x", [ValueError()]),
))

def noted_group():
    error = ExceptionGroup("outer", [ValueError()])
    error.add_note("specific note")
    return match([ValueError], error, match="specific note")
capture("notes", noted_group)

def recursive():
    events = []
    matcher = None
    def check(error):
        events.append([matcher.matches(None), matcher.fail_reason])
        return True
    matcher = api.RaisesGroup(api.RaisesExc(ValueError, check=check))
    result = matcher.matches(ExceptionGroup("x", [ValueError()]))
    return [result, matcher.fail_reason, events]
capture("recursive", recursive)

def context(error):
    with api.RaisesGroup(ValueError) as info:
        if error is not None:
            raise error
    return [info.type.__name__, str(info.value)]
for label, error in [("context_ok", ExceptionGroup("x", [ValueError()])),
                     ("context_none", None), ("context_leaf", TypeError("bad")),
                     ("context_wrong", ExceptionGroup("x", [TypeError("bad")]))]:
    capture(label, lambda error=error: context(error))
capture("group_match_failure", lambda: match(
    [ValueError], ExceptionGroup("outer", [ValueError()]), match="nomatch"))
capture("group_match_hint", lambda: match(
    [ValueError], ExceptionGroup("outer", [ValueError("nomatch")]), match="nomatch"))
capture("rawmatch", lambda: match(
    [ValueError], ExceptionGroup("outerx", [ValueError()]), match="^outer$"))
capture("flatten_hint", lambda: match(
    [ValueError], ExceptionGroup("x", [ExceptionGroup("y", [ValueError()])])))
capture("too_few", lambda: match(
    [ValueError, TypeError], ExceptionGroup("x", [ValueError()])))
capture("too_few_unexpected", lambda: match(
    [ValueError, TypeError], ExceptionGroup("x", [ValueError(), KeyError()])))
capture("group_check_matched", lambda: match(
    [ValueError], ExceptionGroup("x", [ValueError()]),
    check=Check("never", lambda _: False)))
capture("bad_instance", lambda: repr(api.RaisesGroup(ValueError())))
capture("bad_class", lambda: repr(api.RaisesGroup(int)))
capture("bad_regex", lambda: repr(api.RaisesGroup(ValueError, match="(")))
capture("bad_generic", lambda: repr(api.RaisesGroup(ExceptionGroup[ValueError, TypeError])))
print(json.dumps(rows))
"""


def test_group_matcher_agrees_with_pinned_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("exercise.py", _EXERCISE)
    stock = project.run_python("exercise.py", "pytest")
    candidate = project.run_python("exercise.py", "vfy.independent.raises")
    stock.expect(0)
    candidate.expect(0)
    assert json.loads(candidate.stdout) == json.loads(stock.stdout)


def test_group_context_with_async_task_group(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_group.py",
        """import asyncio
import pytest

def test_task_group_exception():
    async def failure():
        raise ValueError("from task")
    async def run():
        with pytest.RaisesGroup(pytest.RaisesExc(ValueError, match="from task")) as info:
            async with asyncio.TaskGroup() as group:
                group.create_task(failure())
        assert isinstance(info.value, ExceptionGroup)
    asyncio.run(run())

@pytest.mark.xfail(raises=pytest.RaisesGroup(ValueError), strict=True)
def test_xfail_group():
    raise ExceptionGroup("group", [ValueError("expected")])
""",
    )
    stock = project.run_pytest("-q", env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}, load_xdist=False)
    candidate = project.run_vfy(
        "test", "--engine=native", "--no-cov", "-q", env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    )
    assert stock.returncode == candidate.returncode == 0, (
        stock.stdout + candidate.stdout + candidate.stderr
    )
