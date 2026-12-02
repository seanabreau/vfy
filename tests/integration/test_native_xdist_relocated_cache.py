"""Exercise xdist after pytest's rewritten bytecode cache is relocated."""

from __future__ import annotations

import importlib.metadata
import json
import shutil
import subprocess
import sys
import sysconfig
from importlib.util import find_spec
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = pytest.mark.skipif(find_spec("xdist") is None, reason="requires pytest-xdist")


@requires_native_pytest
@pytest.mark.skipif(
    not pytest.__version__.startswith("9.1."), reason="pytest 9.1 retains relocated cache filenames"
)
def test_xdist_relocated_rewrite_cache_matches_pytest(tmp_path: Path) -> None:
    distribution = importlib.metadata.distribution("pytest-xdist")
    files = distribution.files
    assert files is not None
    metadata = next(
        part
        for part in files
        if part.name == "METADATA" and part.parent.name.endswith(".dist-info")
    )
    donor = tmp_path / "donor"
    venv = tmp_path / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", "--system-site-packages", str(venv)],
        check=True,
        timeout=30,
    )
    interpreter = venv / "bin/python"
    relocated = Path(
        subprocess.check_output(
            [str(interpreter), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
            text=True,
            timeout=30,
        ).strip()
    )
    (relocated / "parent-site.pth").write_text(
        sysconfig.get_path("purelib") + "\n", encoding="utf-8"
    )
    shutil.copytree(
        str(distribution.locate_file("xdist")),
        donor / "xdist",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copytree(str(distribution.locate_file(metadata.parent)), donor / metadata.parent)
    disabled = tuple(
        item
        for entry in importlib.metadata.entry_points(group="pytest11")
        if entry.value != "xdist.plugin"
        for item in ("-p", f"no:{entry.name}")
    )

    # Generate the cache through pytest, then copy it with the source timestamps.
    preparation = VfyProject(tmp_path / "prepare")
    preparation.write("test_prepare.py", "def test_prepare(): pass\n")
    preparation.run_python(
        "-m",
        "pytest",
        *disabled,
        "-n2",
        "-q",
        env={
            "PYTHONPATH": str(donor),
            "PYTHONPYCACHEPREFIX": None,
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": None,
        },
    ).expect(0)
    for name in ("dsession", "workermanage"):
        assert list((donor / "xdist" / "__pycache__").glob(f"{name}.*-pytest-*.pyc"))
    shutil.copytree(donor, relocated, copy_function=shutil.copy2, dirs_exist_ok=True)

    observations = []
    for route in ("stock", "native"):
        project = VfyProject(tmp_path / route, interpreter=interpreter)
        project.write(
            "conftest.py",
            "import importlib.metadata\n"
            "import json\n"
            "from pathlib import Path\n"
            "import xdist.dsession, xdist.workermanage\n"
            "def pytest_configure(config):\n"
            "    if not hasattr(config, 'workerinput'):\n"
            "        Path('origins.json').write_text(json.dumps([\n"
            "            xdist.dsession.__file__,\n"
            "            xdist.dsession.DSession.__init__.__code__.co_filename,\n"
            "            xdist.workermanage.WorkerController.RemoteHook."
            "pytest_xdist_getremotemodule.__code__.co_filename,\n"
            "            str(importlib.metadata.distribution('pytest-xdist')."
            "locate_file('xdist/dsession.py')),\n"
            "            type(xdist.dsession.__loader__).__name__,\n"
            "        ]))\n",
        )
        for index in range(2):
            project.write(
                f"test_worker_{index}.py",
                "from pathlib import Path\n"
                "def test_worker(worker_id):\n"
                "    Path(worker_id).touch()\n",
            )
        arguments = (*disabled, "--numprocesses=2", "--dist=loadfile", "-q")
        env = {"PYTHONPYCACHEPREFIX": None, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": None}
        if route == "stock":
            result = project.run_python("-m", "pytest", *arguments, env=env)
        else:
            result = project.run_vfy(
                "test",
                "--engine=pytest-native",
                "--no-replay",
                "--no-cov",
                "-p",
                "xdist.plugin",
                *arguments,
                env=env,
            )
        result.expect(0)
        assert "2 passed" in result.stdout
        assert all((project.root / name).is_file() for name in ("gw0", "gw1"))
        observations.append(json.loads((project.root / "origins.json").read_text()))
    assert observations[0] == [
        str(relocated / "xdist" / "dsession.py"),
        str(donor / "xdist" / "dsession.py"),
        str(donor / "xdist" / "workermanage.py"),
        str(relocated / "xdist" / "dsession.py"),
        "AssertionRewritingHook",
    ]
    assert observations[1] == [
        str(relocated / "xdist" / "dsession.py"),
        str(relocated / "xdist" / "dsession.py"),
        str(relocated / "xdist" / "workermanage.py"),
        str(relocated / "xdist" / "dsession.py"),
        "AssertionRewritingHook",
    ]


@requires_native_pytest
def test_xdist_rejects_project_replacement_of_reporter(tmp_path: Path) -> None:
    for route in ("stock", "native"):
        project = VfyProject(tmp_path / route)
        project.write(
            "conftest.py",
            "import pytest\n"
            "import xdist.dsession\n"
            "from pathlib import Path\n"
            "@pytest.hookimpl(tryfirst=True)\n"
            "def pytest_configure(config):\n"
            "    cls = xdist.dsession.TerminalDistReporter\n"
            "    original = cls.__init__\n"
            "    def replacement(self, *args, **kwargs):\n"
            "        return original(self, *args, **kwargs)\n"
            "    cls.__init__ = replacement\n"
            "    Path('replaced').touch()\n",
        )
        project.write("test_body.py", "def test_body(): pass\n")
        arguments = ("-p", "xdist.plugin", "--numprocesses=2", "-q")
        if route == "stock":
            result = project.run_python("-m", "pytest", *arguments).expect(0)
            assert "1 passed" in result.stdout
        else:
            result = project.run_vfy(
                "test", "--engine=pytest-native", "--no-replay", "--no-cov", *arguments
            )
            assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout + result.stderr
            assert "does not execute hooks from plugin 'terminaldistreporter'" in result.stderr
        assert (project.root / "replaced").exists()
