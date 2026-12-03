"""Compare the explicitly loaded upstream Trio adapter with stock pytest."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


@pytest.mark.parametrize(
    ("alias", "version", "from_environment"),
    [("trio", "0.9.0", False), ("pytest_trio.plugin", "0.8.0+local", True)],
)
def test_unreviewed_trio_versions_fail_preflight_and_diagnostics(
    tmp_path: Path, alias: str, version: str, from_environment: bool
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_example.py", "def test_example():\n    raise AssertionError('ran')\n")
    if not from_environment:
        project.write("pytest.ini", f"[pytest]\naddopts = -p {alias}\n")
    env = {"PYTEST_PLUGINS": alias if from_environment else None}
    shim = textwrap.dedent(f"""\
        import re
        import runpy
        from importlib.metadata import PathDistribution

        original = PathDistribution.read_text

        def read_text(distribution, filename):
            value = original(distribution, filename)
            if (filename == 'METADATA' and value is not None
                    and re.search(r'^Name: pytest[-_]trio$', value, re.M | re.I)):
                return re.sub(r'^Version: .*$', 'Version: {version}', value, flags=re.M)
            return value

        PathDistribution.read_text = read_text
        runpy.run_module('vfy', run_name='__main__')
        """)

    result = project.run_python(
        "-c", shim, "diagnostics", "--engine=pytest-native", "--json", env=env
    )
    diagnostics = json.loads(result.expect(0).stdout)
    trio = next(row for row in diagnostics["pytest_plugin_inventory"] if row["name"] == "trio")
    assert trio["version"] == version
    assert trio["native_status"] == "omitted"
    assert diagnostics["test_readiness"]["status"] == "blocked"
    conflicts = diagnostics["plugin_conflicts"]
    assert any(f"plug-in request {alias!r}" in row["detail"] for row in conflicts)

    result = project.run_python("-c", shim, "test", "--engine=pytest-native", "--no-cov", env=env)
    assert "requires an installed pytest-trio==0.8.0" in result.expect(1).stderr


@pytest.mark.parametrize("use_xdist", [False, True], ids=["serial", "xdist"])
def test_omitted_trio_plugin_reports_how_to_enable_it(tmp_path: Path, use_xdist: bool) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nmarkers = trio: requires pytest-trio\n")
    project.write(
        "test_example.py",
        textwrap.dedent("""\
            from pathlib import Path
            import pytest

            @pytest.mark.trio
            async def test_trio():
                Path('trio-ran').touch()

            def test_sync():
                Path('sync-ran').touch()
            """),
    )
    workers = ("-p", "xdist", "--numprocesses=2") if use_xdist else ()
    plugin = ("-p", "no:vfy.asyncio_plugin") if use_xdist else ()
    stock = project.run_python("-m", "pytest", *workers, "-q")
    (tmp_path / "sync-ran").unlink()
    native = project.run_vfy(
        "test", "--engine=pytest-native", "--no-cov", "-q", "-rs", *workers, *plugin
    )
    output = native.expect(stock.returncode).stdout + native.stderr
    assert "Install pytest-trio==0.8.0" in output
    assert "vfy test --engine=pytest-native -p trio" in output
    assert "asyncio_mode=strict" in output
    assert (tmp_path / "sync-ran").is_file()
    assert not (tmp_path / "trio-ran").exists()


@pytest.mark.parametrize("plugin", ["trio", "pytest_trio.plugin"])
@pytest.mark.parametrize("remove_module", [False, True], ids=["imported", "removed"])
def test_trio_registration_after_collection_is_observed(
    tmp_path: Path, plugin: str, remove_module: bool
) -> None:
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\nmarkers = trio: run with Trio\n")
        project.write(
            "conftest.py",
            textwrap.dedent(f"""\
                import sys

                import pytest_trio.plugin

                def pytest_collection_modifyitems(config, items):
                    config.pluginmanager.register(pytest_trio.plugin, {plugin!r})
                    if {remove_module!r}:
                        del sys.modules["pytest_trio.plugin"]
                """),
        )
        project.write(
            "test_late.py",
            textwrap.dedent("""\
                import pytest
                import trio

                @pytest.fixture
                async def value():
                    await trio.sleep(0)
                    return 7

                @pytest.mark.trio
                async def test_late(value):
                    assert value == 7
                """),
        )
        result = (
            project.run_pytest("-q", load_xdist=False)
            if engine == "stock"
            else project.run_vfy("test", "--engine=pytest-native", "--no-cov", "-q")
        )
        result.expect(0)
        assert "1 passed" in result.stdout


def test_trio_unregistration_after_collection_is_observed(tmp_path: Path) -> None:
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write(
            "conftest.py",
            textwrap.dedent("""\
                def pytest_collection_modifyitems(config, items):
                    plugin = config.pluginmanager.getplugin('trio')
                    config.pluginmanager.unregister(plugin)
                """),
        )
        project.write(
            "test_removed.py",
            "import pytest\n@pytest.mark.trio\nasync def test_removed():\n    pass\n",
        )
        result = (
            project.run_pytest("-p", "trio", "-q", load_xdist=False)
            if engine == "stock"
            else project.run_vfy("test", "--engine=pytest-native", "--no-cov", "-p", "trio", "-q")
        )
        result.expect(1)
        if engine == "stock":
            assert "async def functions are not natively supported" in result.stdout
        else:
            assert "vfy test --engine=pytest-native -p trio" in result.stdout


def test_trio_outcomes_match_stock_on_each_xdist_worker(tmp_path: Path) -> None:
    observations = []
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\ntrio_mode = true\nasyncio_mode = strict\n")
        project.write(
            "conftest.py",
            textwrap.dedent("""\
                import json
                from pathlib import Path

                def pytest_runtest_logreport(report):
                    worker = getattr(getattr(report, 'node', None), 'gateway', None)
                    if worker is not None:
                        record = [worker.id, report.nodeid, report.when, report.outcome,
                                  hasattr(report, 'wasxfail')]
                        with Path('phases.jsonl').open('a') as output:
                            output.write(json.dumps(record) + '\\n')
                """),
        )
        project.write(
            "test_cases.py",
            textwrap.dedent("""\
                import pytest
                import trio
                from pytest_trio import trio_fixture

                @trio_fixture
                async def value():
                    await trio.sleep(0)
                    return 7

                @pytest.fixture
                async def broken_fixture():
                    await trio.sleep(0)
                    raise ValueError('fixture crashed')

                async def test_fixture_crash(broken_fixture):
                    pass

                async def test_nursery_crash(nursery):
                    async def crash():
                        raise ValueError('child crashed')
                    nursery.start_soon(crash)

                async def test_skip():
                    pytest.skip('in Trio')

                async def test_xfail():
                    pytest.xfail('in Trio')

                async def test_autojump_and_decorated_fixture(autojump_clock, value):
                    before = trio.current_time()
                    await trio.sleep(60)
                    assert trio.current_time() - before >= 60
                    assert value == 7
                """),
        )
        arguments = ("-p", "trio", "-p", "xdist", "--numprocesses=2", "--dist=each", "-q")
        result = (
            project.run_pytest(*arguments, load_xdist=False)
            if engine == "stock"
            else project.run_vfy("test", "--engine=pytest-native", "--no-cov", *arguments)
        )
        result.expect(1)
        phases = sorted(
            json.loads(line) for line in (project.root / "phases.jsonl").read_text().splitlines()
        )
        observations.append(phases)

    assert observations[0] == observations[1]
    assert len(observations[0]) == 30
    assert {phase for _, _, phase, _, _ in observations[0]} == {"setup", "call", "teardown"}
    calls = {
        (worker, nodeid, outcome, xfail)
        for worker, nodeid, phase, outcome, xfail in observations[0]
        if phase == "call"
    }
    expected = {
        ("test_fixture_crash", "failed", False),
        ("test_nursery_crash", "failed", False),
        ("test_skip", "skipped", False),
        ("test_xfail", "skipped", True),
        ("test_autojump_and_decorated_fixture", "passed", False),
    }
    assert calls == {
        (worker, f"test_cases.py::{name}", outcome, xfail)
        for worker in ("gw0", "gw1")
        for name, outcome, xfail in expected
    }


@pytest.mark.parametrize(
    ("plugin", "workers"), [("trio", 0), ("pytest_trio.plugin", 0), ("trio", 2)]
)
def test_trio_and_asyncio_fixture_ownership(tmp_path: Path, plugin: str, workers: int) -> None:
    pytest.importorskip("pytest_asyncio")
    distribution = ("-p", "xdist", "--numprocesses=2", "--dist=load") if workers else ()
    arguments = ("-p", plugin, *distribution, "-q")
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", "[pytest]\nasyncio_mode = strict\n")
        project.write(
            "test_backends.py",
            textwrap.dedent("""\
                import asyncio
                from pathlib import Path

                import pytest
                import pytest_asyncio
                import trio

                @pytest.fixture
                async def trio_value(nursery, request):
                    assert request.param_index == 0
                    await trio.sleep(0)
                    yield 5
                    await trio.sleep(0)

                @pytest.fixture
                def derived_value(trio_value):
                    return trio_value + 1

                @pytest_asyncio.fixture
                async def asyncio_value():
                    loop = asyncio.get_running_loop()
                    yield loop
                    assert asyncio.get_running_loop() is loop

                @pytest.mark.trio
                @pytest.mark.parametrize('case', range(6))
                async def test_trio(case, derived_value, asyncio_value, request):
                    assert trio.lowlevel.current_task()
                    assert derived_value == 6
                    assert asyncio_value.is_running() is False
                    if hasattr(request.config, 'workerinput'):
                        worker = request.config.workerinput['workerid']
                        Path(f'worker-{worker}').touch()

                @pytest.mark.asyncio
                async def test_asyncio(asyncio_value):
                    assert asyncio.get_running_loop() is asyncio_value
                """),
        )
        if engine == "stock":
            completed = project.run_python(
                "-m", "pytest", "-p", "pytest_asyncio.plugin", *arguments
            )
        else:
            completed = project.run_vfy("test", "--engine=pytest-native", "--no-cov", *arguments)
        completed.expect(0)
        assert "7 passed" in completed.stdout
        if workers:
            workers_seen = {path.name for path in project.root.glob("worker-*")}
            assert workers_seen == {"worker-gw0", "worker-gw1"}


def test_trio_rejects_effective_asyncio_auto_mode(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nasyncio_mode = auto\n")
    project.write("test_example.py", "def test_example():\n    pass\n")
    arguments = ("test", "--engine=pytest-native", "--no-cov", "-p", "trio", "-q")

    auto = project.run_vfy(*arguments).expect(4)
    assert "cannot combine pytest-trio with asyncio_mode=auto" in auto.stderr

    strict = project.run_vfy(*arguments, "--asyncio-mode=strict").expect(0)
    assert "1 passed" in strict.stdout


@pytest.mark.parametrize("distributed", [False, True], ids=["serial", "xdist"])
def test_trio_runs_with_asyncio_adapter_blocked(tmp_path: Path, distributed: bool) -> None:
    distribution = ("-p", "xdist", "--numprocesses=2", "--dist=load") if distributed else ()
    arguments = ("-p", "trio", *distribution, "-q")
    for engine in ("stock", "pytest-native"):
        project = VfyProject(tmp_path / engine)
        project.write(
            "test_trio_only.py",
            textwrap.dedent("""\
                from pathlib import Path

                import pytest
                import trio

                @pytest.fixture
                async def value(nursery):
                    await trio.sleep(0)
                    yield 5
                    await trio.sleep(0)

                @pytest.mark.trio
                @pytest.mark.parametrize("case", range(4))
                async def test_trio(case, value, pytestconfig):
                    await trio.sleep(0)
                    assert value == 5
                    if hasattr(pytestconfig, "workerinput"):
                        worker = pytestconfig.workerinput["workerid"]
                        Path(f"worker-{worker}").touch()
                """),
        )
        if engine == "stock":
            completed = project.run_pytest("-p", "no:asyncio", *arguments, load_xdist=False)
        else:
            completed = project.run_vfy(
                "test",
                "--engine=pytest-native",
                "--no-cov",
                "-p",
                "no:vfy.asyncio_plugin",
                *arguments,
            )
        completed.expect(0)
        assert "4 passed" in completed.stdout
        if distributed:
            assert {path.name for path in project.root.glob("worker-*")} == {
                "worker-gw0",
                "worker-gw1",
            }


def test_trio_entrypoint_stays_loaded_when_module_alias_is_blocked(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\naddopts = -p trio -p no:pytest_trio.plugin\n")
    project.write(
        "test_trio.py",
        "import pytest\n"
        "import trio\n\n"
        "@pytest.mark.trio\n"
        "async def test_trio():\n"
        "    await trio.sleep(0)\n",
    )

    result = project.run_vfy("diagnostics", "--engine=pytest-native", "--json").expect(0)
    inventory = json.loads(result.stdout)["pytest_plugin_inventory"]
    trio = next(row for row in inventory if row["name"] == "trio")
    assert trio["native_status"] == "loaded"
    completed = project.run_vfy("test", "--engine=pytest-native", "--no-cov", "-q").expect(0)
    assert "1 passed" in completed.stdout


@pytest.mark.parametrize("worker_options", [(), ("--numprocesses=2",)])
def test_trio_rejects_overlapping_async_marks(
    tmp_path: Path, worker_options: tuple[str, ...]
) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\ntrio_mode = true\nasyncio_mode = strict\n")
    project.write(
        "test_marks.py",
        textwrap.dedent("""\
            import pytest
            import trio

            async def test_automatic_trio():
                await trio.sleep(0)

            @pytest.mark.asyncio
            async def test_overlapping_marks():
                pytest.fail('the test body must not run')
            """),
    )
    result = project.run_vfy(
        "test", "--engine=pytest-native", "--no-cov", "-p", "trio", *worker_options, "-q"
    ).expect(1)
    assert "native pytest cannot combine Trio and asyncio marks on one test" in result.stdout
    assert "1 failed, 1 passed" in result.stdout
    assert "INTERNALERROR" not in result.stdout + result.stderr


def test_trio_dependent_asyncio_generator_finishes_after_trio(tmp_path: Path) -> None:
    pytest.importorskip("pytest_asyncio")
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nasyncio_default_fixture_loop_scope = function\n")
    project.write(
        "test_teardown.py",
        textwrap.dedent("""\
            import asyncio

            import pytest
            import pytest_asyncio

            events = []

            @pytest.fixture
            async def trio_value():
                events.append('trio setup')
                yield 2
                events.append('trio teardown')

            @pytest_asyncio.fixture
            async def asyncio_value(trio_value, request):
                assert asyncio.get_running_loop().is_running()
                request.addfinalizer(lambda: events.append('request finalizer'))
                events.append('asyncio setup')
                yield trio_value + 1
                events.append('asyncio teardown')

            @pytest.mark.trio
            async def test_fixture(asyncio_value):
                assert asyncio_value == 3
                events.append('test')

            def test_teardown():
                assert events == [
                    'trio setup', 'asyncio setup', 'test', 'trio teardown',
                    'asyncio teardown', 'request finalizer',
                ]
            """),
    )
    arguments = ("-p", "trio", "-q")
    stock = project.run_python("-m", "pytest", "-p", "pytest_asyncio.plugin", *arguments).expect(0)
    native = project.run_vfy("test", "--engine=pytest-native", "--no-cov", *arguments).expect(0)
    assert "2 passed" in stock.stdout
    assert "2 passed" in native.stdout
