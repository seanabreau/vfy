"""AnyIO remains a stock-pytest workflow, including with vfy coverage."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest


@pytest.fixture
def local_backend_project(tmp_path: Path) -> VfyProject:
    project = VfyProject(tmp_path)
    project.write(
        "pytest.ini",
        "[pytest]\nmarkers = anyio: run using AnyIO\n"
        "asyncio_mode = strict\nasyncio_default_fixture_loop_scope = function\n",
    )
    project.write(
        "test_backend.py",
        "import asyncio\n"
        "from pathlib import Path\n"
        "import pytest\n"
        "@pytest.fixture\n"
        "def anyio_backend():\n"
        "    return 'project fixture'\n"
        "@pytest.fixture\n"
        "def ordinary_backend():\n"
        "    return 'ordinary fixture'\n"
        "@pytest.mark.asyncio\n"
        "async def test_local_backend(anyio_backend):\n"
        "    assert asyncio.get_running_loop().is_running()\n"
        "    assert anyio_backend == 'project fixture'\n"
        "    Path('ran_local_backend').touch()\n"
        "@pytest.mark.asyncio\n"
        "async def test_ordinary_backend(ordinary_backend):\n"
        "    assert asyncio.get_running_loop().is_running()\n"
        "    assert ordinary_backend == 'ordinary fixture'\n"
        "    Path('ran_ordinary_backend').touch()\n"
        "@pytest.mark.asyncio\n"
        "@pytest.mark.anyio\n"
        "async def test_both_markers(anyio_backend):\n"
        "    Path('ran_both_markers').touch()\n"
        "async def test_implicit_backend(anyio_backend):\n"
        "    Path('ran_implicit_backend').touch()\n",
    )
    return project


@requires_native_pytest
@pytest.mark.parametrize(
    ("test_name", "options"),
    [("local_backend", ("-p", "no:anyio")), ("ordinary_backend", ())],
)
def test_strict_asyncio_runs_local_backend_fixture_like_stock(
    local_backend_project: VfyProject, test_name: str, options: tuple[str, ...]
) -> None:
    project = local_backend_project
    arguments = ("-W", "error", "-q", f"test_backend.py::test_{test_name}", *options)
    project.run_pytest("-p", "pytest_asyncio.plugin", *arguments, load_xdist=False).expect(0)
    receipt = project.root / f"ran_{test_name}"
    receipt.unlink()

    result = project.run_vfy("test", "--engine=pytest-native", "--no-cov", *arguments).expect(0)
    assert "1 passed" in result.stdout
    assert receipt.is_file()


@requires_native_pytest
@pytest.mark.parametrize(
    ("test_name", "options"),
    [
        ("both_markers", ("-p", "no:anyio")),
        ("implicit_backend", ("-p", "no:anyio", "--asyncio-mode=auto")),
        ("local_backend", ("-p", "no:anyio.pytest_plugin")),
    ],
)
def test_blocking_anyio_preserves_its_execution_boundary(
    local_backend_project: VfyProject, test_name: str, options: tuple[str, ...]
) -> None:
    project = local_backend_project
    result = project.run_vfy(
        "test",
        "--engine=pytest-native",
        "--no-cov",
        "-q",
        f"test_backend.py::test_{test_name}",
        *options,
    ).expect(1)
    assert "native execution does not support AnyIO tests" in result.stdout
    assert not (project.root / f"ran_{test_name}").exists()


@requires_native_pytest
@pytest.mark.parametrize(
    "options", [("-p", "anyio"), ("-p", "no:anyio", "-p", "anyio.pytest_plugin")]
)
def test_explicit_anyio_plugin_is_rejected_by_pytest_native(
    tmp_path: Path, options: tuple[str, ...]
) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_backend.py",
        "from pathlib import Path\n"
        "import anyio\n"
        "import pytest\n"
        "@pytest.fixture\n"
        "def anyio_backend():\n"
        "    return 'asyncio'\n"
        "@pytest.mark.anyio\n"
        "async def test_real_anyio():\n"
        "    await anyio.sleep(0)\n"
        "    Path('ran').touch()\n",
    )
    project.run_pytest(*options, "-q", load_xdist=False).expect(0)
    receipt = project.root / "ran"
    receipt.unlink()

    result = project.run_vfy("test", "--engine=pytest-native", "--no-cov", *options, "-q").expect(1)
    assert "does not support explicitly requested third-party plug-ins" in result.stderr
    assert not receipt.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="native execution requires Unix")
@pytest.mark.parametrize("mode", ["strict", "auto"])
@pytest.mark.parametrize("activation", ["marker", "backend", "dependency"])
def test_native_anyio_advises_stock_pytest_with_coverage(
    tmp_path: Path, mode: str, activation: str
) -> None:
    project = VfyProject(tmp_path)
    marker = "@pytest.mark.anyio\n" if activation == "marker" else ""
    argument = {"marker": "", "backend": "anyio_backend", "dependency": "backend_label"}[activation]
    project.write(
        "pytest.ini",
        "[pytest]\nmarkers = anyio: run using AnyIO\n"
        f"asyncio_mode = {mode}\nasyncio_default_fixture_loop_scope = function\n",
    )
    project.write("app.py", "def answer():\n    return 42\n")
    project.write(
        "test_app.py",
        "from pathlib import Path\n"
        "import anyio\n"
        "import pytest\n"
        "import sniffio\n"
        "from app import answer\n"
        "@pytest.fixture\n"
        "def anyio_backend():\n    return 'trio'\n"
        "@pytest.fixture\n"
        "def backend_label(anyio_backend):\n    return anyio_backend\n"
        f"{marker}"
        f"async def test_answer({argument}):\n"
        "    assert sniffio.current_async_library() == 'trio'\n"
        "    await anyio.sleep(0)\n"
        "    assert answer() == 42\n"
        "    Path('executed').touch()\n",
    )
    for coverage in (False, True):
        args = ["-q", "-p", "no:asyncio"]
        if coverage:
            args.extend(["-p", "no:pytest_cov", "-p", "vfy.pytest_plugin", "--cov=app"])
        result = project.run_pytest(
            *args, load_xdist=False, env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": None}
        )
        result.expect(0)
        assert (tmp_path / "executed").exists()
        (tmp_path / "executed").unlink()
    assert project.lines("app.py") == [1, 2]
    unhandled = project.run_pytest("-q", load_xdist=False)
    assert not (tmp_path / "executed").exists()
    native = project.run_vfy("test", "--engine=pytest-native", "--all", "--no-cov", "-q", "-rs")
    transcript = native.stdout + native.stderr
    assert native.returncode == unhandled.returncode, transcript
    assert "native execution does not support AnyIO tests" in transcript
    assert "pytest -p no:pytest_cov -p vfy.pytest_plugin --cov" in transcript
    assert "install a suitable plugin" not in transcript
    assert not (tmp_path / "executed").exists()
