"""Reject an unverified xdist module before its lifecycle hooks run."""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


@pytest.mark.parametrize("version_mismatch", [False, True])
@pytest.mark.parametrize("configured_load", [False, True])
def test_untrusted_xdist_module_fails_before_configure(
    tmp_path: Path, version_mismatch: bool, configured_load: bool
) -> None:
    project = VfyProject(tmp_path)
    project.write("xdist/__init__.py", "")
    project.write(
        "xdist/plugin.py",
        "from pathlib import Path\n"
        "def pytest_configure(config):\n    Path('configured.txt').touch()\n",
    )
    project.write("test_app.py", "def test_pass():\n    assert True\n")
    if version_mismatch:
        project.write("pytest_xdist-99.dist-info/METADATA", "Name: pytest-xdist\nVersion: 99\n")
    if configured_load:
        project.write("pytest.ini", "[pytest]\naddopts = -p xdist.plugin\n")
    arguments = () if configured_load else ("-p", "xdist.plugin")
    completed = project.run_vfy("test", "--engine=pytest-native", "--no-cov", *arguments)
    assert completed.returncode != 0
    transcript = completed.stdout + completed.stderr
    assert "requires the installed upstream xdist plugin" in transcript
    assert not (project.root / "configured.txt").exists()


def test_nested_registration_rechecks_xdist_after_a_failed_notification(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py",
        dedent("""\
            from pathlib import Path
            from types import ModuleType
            import pytest

            def pytest_plugin_registered(plugin, plugin_name, manager):
                if plugin_name == 'failing':
                    manager.unregister(plugin)
                    raise RuntimeError('notification failed')
                if plugin_name == 'outer':
                    with pytest.raises(RuntimeError, match='notification failed'):
                        manager.register(ModuleType('failing'), 'failing')
                    fake = ModuleType('xdist.plugin')
                    fake.__file__ = str(Path.cwd() / 'private-xdist.py')
                    with pytest.raises(pytest.UsageError, match='installed upstream xdist plugin'):
                        manager.register(fake, 'xdist')
                    assert manager.get_plugin('xdist') is None
                    manager.register(ModuleType('inner'), 'inner')
                if plugin_name in {'outer', 'inner'}:
                    with Path('registrations').open('a', encoding='utf-8') as output:
                        print(plugin_name, file=output)
            """),
    )
    project.write(
        "test_app.py",
        dedent("""\
            from types import ModuleType

            def test_register(request):
                manager = request.config.pluginmanager
                manager.register(ModuleType('outer'), 'outer')
                assert manager.hasplugin('xdist.plugin')
                assert manager.hasplugin('inner')
            """),
    )

    completed = project.run_vfy(
        "test", "--engine=pytest-native", "--no-cov", "--numprocesses=0", "-q"
    )

    completed.expect(0)
    assert (project.root / "registrations").read_text(encoding="utf-8").splitlines() == [
        "inner",
        "outer",
    ]


def test_registered_xdist_without_an_import_spec_keeps_running(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_app.py",
        dedent("""\
            def test_remove_spec(request):
                plugin = request.config.pluginmanager.get_plugin('xdist.plugin')
                del plugin.__spec__

            def test_worker_fixture(worker_id):
                assert worker_id == 'master'
            """),
    )

    completed = project.run_vfy(
        "test", "--engine=pytest-native", "--no-cov", "--numprocesses=0", "-q"
    )

    completed.expect(0)
    assert "2 passed" in completed.stdout


def test_early_protocol_hook_still_registered_after_removing_module_attribute(
    tmp_path: Path,
) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py",
        dedent("""\
            import sys
            from pathlib import Path
            import pytest

            @pytest.hookimpl(specname='pytest_runtest_protocol')
            def pytest_observe_protocol(item):
                Path('protocol-ran').touch()

            def pytest_plugin_registered(plugin):
                if plugin is sys.modules[__name__]:
                    del plugin.pytest_observe_protocol
            """),
    )
    project.write("test_body.py", "def test_body(): pass\n")

    completed = project.run_vfy(
        "test", "--engine=pytest-native", "--no-cov", "--numprocesses=2", "-q"
    )

    completed.expect(pytest.ExitCode.USAGE_ERROR)
    assert "does not execute project pytest_runtest_protocol hooks" in completed.stderr
    assert not (project.root / "protocol-ran").exists()
