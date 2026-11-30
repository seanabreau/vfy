"""Public differentials for installed pytest's asyncio fixture hook."""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import pytest

from tests.support.vfy_project import VfyProject

_CASES = {
    "strict": ("strict", "@pytest.fixture\ndef value():\n    return 'value'", "value"),
    "strict_scope": ("strict", "@pytest.fixture\ndef value():\n    return 'value'", "value"),
    "auto_sync": ("auto", "@pytest.fixture\ndef value():\n    return 'value'", "value"),
    "auto_async": ("auto", "@pytest.fixture\nasync def value():\n    return 'value'", "value"),
    "explicit": ("strict", "@fixture\ndef value():\n    return 'value'", "replacement"),
    "proxy": ("strict", "@fixture\ndef value():\n    return 'value'", "value"),
}

_ADMISSION_HOOK = dedent("""\
    import inspect

    import pytest

    nested_probe = None

    class FixtureProxy:
        def __init__(self, function):
            self.__func__ = function

        def __call__(self):
            return self.__func__()

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_fixture_setup(fixturedef, request):
        global nested_probe
        if fixturedef.argname != "value":
            if nested_probe is not None:
                nested_probe()
            return (yield)

        function = fixturedef.func
        original_coroutine = inspect.iscoroutinefunction
        original_asyncgen = inspect.isasyncgenfunction
        original_getini = request.config.getini
        checked_coroutine = checked_asyncgen = acquired_dependency = False

        def iscoroutinefunction(candidate):
            nonlocal checked_coroutine
            if candidate is function:
                if scenario == "strict" and not checked_asyncgen:
                    raise RuntimeError("strict fixture was inspected before pytest setup")
                if scenario == "explicit":
                    raise RuntimeError("explicit fixture was inspected before runner acquisition")
                checked_coroutine = True
            return original_coroutine(candidate)

        def isasyncgenfunction(candidate):
            nonlocal checked_asyncgen
            if candidate is function:
                checked_asyncgen = True
            return original_asyncgen(candidate)

        def getini(name):
            if name == "asyncio_default_fixture_loop_scope":
                if scenario in {"strict_scope", "auto_sync"}:
                    raise RuntimeError("ordinary sync fixture read the asyncio loop scope")
                if scenario == "auto_async" and not checked_coroutine:
                    raise RuntimeError("loop scope was read before auto fixture admission")
            return original_getini(name)

        async def replacement():
            return "replacement"

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(inspect, "iscoroutinefunction", iscoroutinefunction)
            patch.setattr(inspect, "isasyncgenfunction", isasyncgenfunction)
            patch.setattr(request.config, "getini", getini)
            if scenario == "proxy":
                patch.setattr(fixturedef, "func", FixtureProxy(function))

            def dependency_started():
                nonlocal acquired_dependency
                if acquired_dependency:
                    return
                acquired_dependency = True
                if scenario == "explicit":
                    patch.setattr(fixturedef, "func", replacement)

            # The test fixture has no declared dependencies. A nested setup here
            # comes from the asyncio provider acquiring its scoped runner.
            if scenario in {"explicit", "proxy"}:
                nested_probe = dependency_started
            try:
                result = yield
            finally:
                nested_probe = None
            if scenario in {"explicit", "proxy"}:
                assert acquired_dependency, "explicit fixture did not acquire its runner"
            return result
    """)


@pytest.mark.parametrize("scenario", tuple(_CASES))
@pytest.mark.parametrize("workers", [0, 2], ids=["local", "xdist"])
def test_asyncio_fixture_admission_matches_upstream(
    tmp_path: Path, scenario: str, workers: int
) -> None:
    mode, fixture, expected = _CASES[scenario]
    for provider, fixture_import in (
        ("pytest_asyncio.plugin", "from pytest_asyncio import fixture"),
        ("vfy.asyncio_plugin", "from vfy import async_fixture as fixture"),
    ):
        project = VfyProject(tmp_path / provider)
        project.write(
            "pytest.ini",
            f"[pytest]\nasyncio_mode = {mode}\nasyncio_default_fixture_loop_scope = function\n",
        )
        project.write("conftest.py", f"scenario = {scenario!r}\n" + _ADMISSION_HOOK)
        project.write(
            "test_admission.py",
            f"import os\nfrom pathlib import Path\nimport pytest\n{fixture_import}\n\n"
            f"{fixture}\n\n"
            "@pytest.mark.parametrize('case', range(8))\n"
            "def test_value(value, case, worker_id):\n"
            f"    assert value == {expected!r}\n"
            "    Path(f'{worker_id}.pid').write_text(str(os.getpid()), encoding='utf-8')\n",
        )
        result = project.run_pytest(
            "-p", provider, "-p", "xdist.plugin", "-n", str(workers), "-q", load_xdist=False
        )
        result.expect(0)
        assert "8 passed" in result.stdout
        receipts = {path.name: path.read_text() for path in project.root.glob("*.pid")}
        assert set(receipts) == ({"gw0.pid", "gw1.pid"} if workers else {"master.pid"})
        assert len(set(receipts.values())) == (workers or 1)
