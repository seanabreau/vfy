"""A source directory skips installed packages beneath it, like Coverage.py."""

from __future__ import annotations

import json
import os
import sysconfig
import venv
from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest


@requires_native_pytest
def test_source_directory_skips_project_virtualenv_like_coverage(tmp_path: Path) -> None:
    environment = tmp_path / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(environment)
    interpreter = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    project = VfyProject(tmp_path, interpreter=interpreter)
    purelib = project.run_python("-c", "import sysconfig; print(sysconfig.get_path('purelib'))")
    purelib.expect(0)
    installed = Path(purelib.stdout.strip())
    # Reach pytest, pytest-cov, and vfy from the paired development environment.
    (installed / "parent.pth").write_text(
        f"import site; site.addsitedir({sysconfig.get_path('purelib')!r})\n"
    )
    (installed / "installed_dependency.py").write_text("def value():\n    return 1\n")
    project.write("app.py", "def value():\n    return 2\n")
    project.write(
        "tests/test_app.py",
        "import app, installed_dependency\n\n"
        "def test_values():\n    assert app.value() + installed_dependency.value() == 3\n",
    )

    measured = {}
    for name, result in (
        (
            "stock",
            project.run_pytest(
                "-q",
                "-p",
                "pytest_cov.plugin",
                "--cov=.",
                "--cov-report=json:stock.json",
                load_xdist=False,
            ),
        ),
        (
            "vfy",
            project.run_vfy(
                "test", "--engine=native", "--all", "-q", "--cov=.", "--cov-report=json:vfy.json"
            ),
        ),
    ):
        result.expect(0)
        files = json.loads((tmp_path / f"{name}.json").read_text())["files"]
        measured[name] = sorted(Path(path).as_posix() for path in files)

    assert measured["stock"] == ["app.py", "tests/test_app.py"]
    assert measured["vfy"] == measured["stock"]
