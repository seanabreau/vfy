"""Coverage combines the data of a test's own coverage subprocess, like pytest-cov."""

from __future__ import annotations

import json
from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest


@requires_native_pytest
def test_combines_data_of_a_tests_own_coverage_subprocess(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(".coveragerc", "[run]\nparallel = true\n")
    project.write("child.py", "def value():\n    return 1\n\nprint(value())\n")
    project.write(
        "tests/test_child.py",
        "import subprocess, sys\n\n"
        "def test_child():\n"
        "    subprocess.run([sys.executable, '-m', 'coverage', 'run', 'child.py'], check=True)\n",
    )

    measured = {}
    for name in ("stock", "vfy"):
        if name == "stock":
            result = project.run_pytest(
                "-q",
                "-p",
                "pytest_cov.plugin",
                "--cov=.",
                "--cov-report=json:stock.json",
                load_xdist=False,
            )
        else:
            result = project.run_vfy(
                "test",
                "--engine=native",
                "--all",
                "-q",
                "--cov=.",
                "--cov-report=json:vfy.json",
            )
        result.expect(0)
        files = json.loads((tmp_path / f"{name}.json").read_text())["files"]
        measured[name] = {Path(path).as_posix(): files[path]["executed_lines"] for path in files}
        assert sorted(path.name for path in tmp_path.glob(".coverage.*")) == []

    assert measured["stock"]["child.py"] == [1, 2, 4]
    assert measured["vfy"] == measured["stock"]
