"""Keep built-in asyncio support separate from requested plugin warnings."""

from __future__ import annotations

import json
from pathlib import Path
from textwrap import dedent

import pytest

from tests.support.platforms import requires_native_pytest
from tests.support.vfy_project import VfyProject

pytestmark = requires_native_pytest

_SOURCE = "from pathlib import Path\ndef test_sync():\n    Path('ran.txt').touch()\n"


def test_builtin_asyncio_does_not_add_scope_warnings_to_synchronous_tests(tmp_path: Path) -> None:
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\nfilterwarnings = error\n")
        project.write("test_sync.py", _SOURCE)
        result = (
            project.run_pytest("-q", load_xdist=False)
            if engine == "stock"
            else project.run_vfy("test", "--engine=pytest-native", "--workers=1", "--no-cov", "-q")
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert (project.root / "ran.txt").exists()


@pytest.mark.parametrize("activation", ["built-in", "blocked", "upstream", "explicit"])
def test_xdist_sync_workers_only_autouse_policy_for_asyncio_compatibility(
    tmp_path: Path, activation: str
) -> None:
    pytest.importorskip("xdist")
    if activation in {"blocked", "upstream"}:
        pytest.importorskip("pytest_asyncio")
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write(
            "test_sync.py",
            dedent("""\
                from pathlib import Path
                import pytest

                def record(worker, parameter, event):
                    with Path(f'{worker}-{parameter}.log').open('a') as output:
                        print(event, file=output)

                @pytest.fixture(scope='session', params=['one', 'two'])
                def event_loop_policy(worker_id, request):
                    record(worker_id, request.param, 'setup')
                    yield request.param
                    record(worker_id, request.param, 'teardown')

                def test_sync(worker_id, request):
                    parameter = 'unused'
                    if 'event_loop_policy' in request.fixturenames:
                        parameter = request.getfixturevalue('event_loop_policy')
                    record(worker_id, parameter, 'test')
                """),
        )
        arguments = ["-q", "--numprocesses=2", "--dist=each", "-p", "xdist"]
        if activation == "blocked":
            arguments.extend(["-p", "no:asyncio"])
        elif activation == "explicit":
            arguments.extend(["-p", "vfy.asyncio_plugin"])
        environment = (
            {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": None}
            if activation in {"blocked", "upstream"}
            else None
        )
        result = (
            project.run_pytest(*arguments, load_xdist=False, env=environment)
            if engine == "stock"
            else project.run_vfy(
                "test", "--engine=pytest-native", "--no-cov", *arguments, env=environment
            )
        )
        result.expect(0)
        autouse = activation in {"upstream", "explicit"}
        expected = {
            f"{worker}-{parameter}.log": ["setup", "test", "teardown"] if autouse else ["test"]
            for worker in ("gw0", "gw1")
            for parameter in (("one", "two") if autouse else ("unused",))
        }
        assert {
            path.name: path.read_text().splitlines() for path in project.root.glob("gw*.log")
        } == expected


def test_xdist_builtin_asyncio_uses_and_finalizes_the_policy_override(tmp_path: Path) -> None:
    pytest.importorskip("xdist")
    project = VfyProject(tmp_path)
    project.write(
        "test_async.py",
        dedent("""\
            import asyncio
            from pathlib import Path
            import pytest

            loops = []

            @pytest.fixture(scope='session')
            def event_loop_policy(worker_id):
                class Policy(asyncio.DefaultEventLoopPolicy):
                    def new_event_loop(self):
                        loop = super().new_event_loop()
                        loops.append(loop)
                        return loop

                yield Policy()
                assert len(loops) == 1 and loops[0].is_closed()
                Path(f'{worker_id}-closed').touch()

            @pytest.mark.asyncio
            async def test_uses_policy():
                assert asyncio.get_running_loop() is loops[0]
            """),
    )
    result = project.run_vfy(
        "test", "--engine=pytest-native", "--no-cov", "--numprocesses=2", "--dist=each", "-q"
    )
    result.expect(0)
    assert {path.name for path in project.root.glob("gw*-closed")} == {"gw0-closed", "gw1-closed"}


def test_reexported_policy_remains_a_pytest_fixture(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("conftest.py", "from vfy.asyncio_plugin import event_loop_policy\n")
    project.write(
        "test_policy.py",
        dedent("""\
            import pytest

            def test_reexported_policy(request):
                from vfy.asyncio_plugin import event_loop_policy

                assert 'event_loop_policy' in request.fixturenames
                assert request.getfixturevalue('event_loop_policy') is not None
                with pytest.raises(
                    pytest.fail.Exception, match='Fixture "event_loop_policy" called directly'
                ):
                    event_loop_policy()
            """),
    )
    result = project.run_vfy("test", "--engine=pytest-native", "--no-cov", "-q")
    result.expect(0)


@pytest.mark.parametrize("location", ["argument", "environment"])
@pytest.mark.parametrize("warning_policy", ["configured", "interpreter"])
def test_explicit_asyncio_adapter_keeps_its_unset_scope_warning(
    tmp_path: Path, location: str, warning_policy: str
) -> None:
    observations: dict[str, tuple[int, bool, bool]] = {}
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\nfilterwarnings = error\n")
        project.write("test_sync.py", _SOURCE)
        arguments = ["-p", "vfy.asyncio_plugin"] if location == "argument" else []
        environment = {"PYTEST_PLUGINS": "vfy.asyncio_plugin"} if location == "environment" else {}
        if warning_policy == "interpreter":
            environment["PYTHONWARNINGS"] = "error"
        result = (
            project.run_pytest("-q", *arguments, load_xdist=False, env=environment)
            if engine == "stock"
            else project.run_vfy(
                "test",
                "--engine=pytest-native",
                "--workers=1",
                "--no-cov",
                "-q",
                *arguments,
                env=environment,
            )
        )
        assert result.returncode in {0, 3}, result.stdout + result.stderr
        observations[engine] = (
            result.returncode,
            "Set asyncio_default_fixture_loop_scope explicitly" in result.stdout + result.stderr,
            (project.root / "ran.txt").exists(),
        )
    assert observations["pytest-native"] == observations["stock"], observations
    if warning_policy == "interpreter":
        status, warned, ran = observations["stock"]
        assert warned, observations
        assert ran == (status == 0), observations


@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.parametrize("warning_policy", ["configured", "interpreter"])
def test_upstream_asyncio_autoload_keeps_its_configuration_warning(
    tmp_path: Path, blocked: bool, warning_policy: str
) -> None:
    pytest.importorskip("pytest_asyncio", reason="requires the upstream asyncio plugin")
    observations: dict[str, tuple[int, bool, bool]] = {}
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\nfilterwarnings = error\n")
        project.write("test_sync.py", _SOURCE)
        arguments = ["-p", "no:asyncio"] if blocked else []
        environment: dict[str, str | None] = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": None}
        if warning_policy == "interpreter":
            environment["PYTHONWARNINGS"] = "error"
        result = (
            project.run_pytest("-q", *arguments, load_xdist=False, env=environment)
            if engine == "stock"
            else project.run_vfy(
                "test",
                "--engine=pytest-native",
                "--workers=1",
                "--no-cov",
                "-q",
                *arguments,
                env=environment,
            )
        )
        assert result.returncode in {0, 3}, result.stdout + result.stderr
        observations[engine] = (
            result.returncode,
            "asyncio_default_fixture_loop_scope" in result.stdout + result.stderr,
            (project.root / "ran.txt").exists(),
        )
    assert observations["pytest-native"] == observations["stock"], observations
    if blocked:
        assert observations["stock"] == (0, False, True), observations
    elif warning_policy == "interpreter":
        assert observations["stock"] == (3, True, False), observations


def test_native_mutation_baseline_uses_builtin_asyncio_without_configuration_warnings(
    tmp_path: Path,
) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nfilterwarnings = error\n")
    source = "def value():\n    return 1\n"
    project.write("app.py", source)
    project.write(
        "test_sync.py", "from app import value\ndef test_sync():\n    assert value() == 1\n"
    )
    stock = project.run_pytest("-q", load_xdist=False)
    stock.expect(0)
    result = project.run_vfy(
        "mutate",
        "--engine=pytest-native",
        "--all",
        "--source",
        "app.py",
        "--max-mutations",
        "1",
        "--no-cache",
        "--format",
        "json",
    )
    result.expect(0)
    assert json.loads(result.stdout)["summary"] == {"protected": 1}
    assert (project.root / "app.py").read_text() == source
