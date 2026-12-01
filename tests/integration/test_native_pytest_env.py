"""The reviewed pytest-env provider runs before project conftests."""

from __future__ import annotations

from importlib.metadata import Distribution, EntryPoint
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace
from typing import cast

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest
from vfy._pytest.plugin_support import native_compatible_entry_points
from vfy.native import native_pytest_plugin_module_supported

pytestmark = requires_native_pytest


@pytest.mark.parametrize("route", ["stock", "native"])
@pytest.mark.parametrize("workers", [False, True])
def test_installed_env_runs_before_conftest(tmp_path: Path, route: str, workers: bool) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "pytest.ini",
        "[pytest]\nrequired_plugins = pytest-env==1.8.8\nenv =\n    VFY_ENV_EARLY=ready\n",
    )
    project.write("conftest.py", "import os\nassert os.environ['VFY_ENV_EARLY'] == 'ready'\n")
    project.write(
        "test_env.py",
        dedent("""\
        import os
        from pathlib import Path
        import pytest

        @pytest.mark.parametrize('case', range(4))
        def test_env(case):
            assert os.environ['VFY_ENV_EARLY'] == 'ready'
            Path('worker-' + os.environ.get('PYTEST_XDIST_WORKER', 'main')).touch()
        """),
    )
    args = ("-p", "env", *(("-p", "xdist", "--numprocesses=2") if workers else ()), "-q")
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "VFY_ENV_EARLY": None}
    result = (
        project.run_python("-m", "pytest", *args, env=env)
        if route == "stock"
        else project.run_vfy("test", "--engine=pytest-native", "--no-cov", *args, env=env)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "4 passed" in result.stdout
    if workers:
        assert {p.name for p in project.root.glob("worker-*")} == {"worker-gw0", "worker-gw1"}


@pytest.mark.parametrize("route", ["stock", "native"])
def test_toml_env_autoload(tmp_path: Path, route: str) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "pyproject.toml",
        '[tool.pytest_env]\nVFY_ENV_A = "ready"\n'
        'VFY_ENV_B = { value = "{VFY_ENV_A}/next", transform = true }\n',
    )
    project.write("conftest.py", "import os\nassert os.environ['VFY_ENV_B'] == 'ready/next'\n")
    project.write("test_env.py", "def test_pass(): pass\n")
    env = {"VFY_ENV_A": None, "VFY_ENV_B": None, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": None}
    result = (
        project.run_python("-m", "pytest", "-q", env=env)
        if route == "stock"
        else project.run_vfy("test", "--engine=pytest-native", "--no-cov", "-q", env=env)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_shadowed_provider_is_rejected_before_early_hook(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest_env/__init__.py", "")
    project.write(
        "pytest_env/plugin.py",
        "from pathlib import Path\ndef pytest_load_initial_conftests():\n"
        "    Path('called').touch()\n",
    )
    project.write("test_body.py", "from pathlib import Path\nPath('collected').touch()\n")
    result = project.run_vfy(
        "test",
        "--engine=pytest-native",
        "--no-cov",
        "-p",
        "env",
        env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert "installed upstream pytest-env==1.8.8" in result.stdout + result.stderr
    assert not (project.root / "called").exists()
    assert not (project.root / "collected").exists()


def test_explicit_module_with_autoload_disabled(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\nenv =\n    VFY_ENV_MODULE=ready\n")
    project.write("conftest.py", "import os\nassert os.environ['VFY_ENV_MODULE'] == 'ready'\n")
    project.write("test_body.py", "def test_pass(): pass\n")
    result = project.run_vfy(
        "test",
        "--engine=pytest-native",
        "--no-cov",
        "-p",
        "pytest_env.plugin",
        "-q",
        env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "VFY_ENV_MODULE": None},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


@pytest.mark.parametrize("route", ["stock", "native"])
def test_envfile_is_applied_before_conftest(tmp_path: Path, route: str) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\n")
    project.write("settings.env", "VFY_ENV_FILE=from_file\n")
    project.write("conftest.py", "import os\nassert os.environ['VFY_ENV_FILE'] == 'from_file'\n")
    project.write("test_body.py", "def test_pass(): pass\n")
    args = ("-p", "env", "--envfile=settings.env", "-q")
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "VFY_ENV_FILE": None}
    result = (
        project.run_python("-m", "pytest", *args, env=env)
        if route == "stock"
        else project.run_vfy("test", "--engine=pytest-native", "--no-cov", *args, env=env)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


@pytest.mark.parametrize("mode", ["blocked", "disabled"])
def test_env_autoload_opt_out(tmp_path: Path, mode: str) -> None:
    project = VfyProject(tmp_path)
    project.write("pyproject.toml", '[tool.pytest_env]\nVFY_ENV_DISABLED = "unexpected"\n')
    project.write(
        "test_env.py", "import os\ndef test_absent(): assert 'VFY_ENV_DISABLED' not in os.environ\n"
    )
    args = ("-p", "no:env") if mode == "blocked" else ()
    env = {
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1" if mode == "disabled" else None,
        "VFY_ENV_DISABLED": None,
    }
    result = project.run_vfy("test", "--engine=pytest-native", "--no-cov", *args, "-q", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_env_admission_requires_exact_reviewed_distribution(tmp_path: Path) -> None:
    entry = EntryPoint(name="env", value="pytest_env.plugin", group="pytest11")
    for distribution_name, version in (("pytest-env", "1.8.7"), ("other", "1.8.8")):
        distribution = cast(
            "Distribution",
            SimpleNamespace(
                metadata={"Name": distribution_name},
                version=version,
                entry_points=[entry],
                files=None,
            ),
        )
        assert not native_compatible_entry_points([(distribution, [entry])])
    source = tmp_path / "plugin.py"
    source.write_text("def pytest_load_initial_conftests(): pass\n")
    assert not native_pytest_plugin_module_supported(str(source))


def test_unrelated_env_entrypoint_retains_structural_admission(tmp_path: Path) -> None:
    source = tmp_path / "other.py"
    source.write_text("def pytest_report_header(config): return 'other'\n")
    entry = EntryPoint(name="env", value="other", group="pytest11")
    distribution = cast(
        "Distribution",
        SimpleNamespace(
            metadata={"Name": "other"}, files=[Path("other.py")], locate_file=lambda _: source
        ),
    )
    assert native_compatible_entry_points([(distribution, [entry])]) == {("env", "other")}
