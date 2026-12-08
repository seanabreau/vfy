"""A tracked symlink to a directory, or a dangling one, does not stop a coverage run."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.support import VfyProject


@pytest.mark.skipif(os.name == "nt", reason="Git checkouts on Windows may not create symlinks")
def test_tracked_symlinks_without_file_bytes_are_source_inputs(tmp_path: Path) -> None:
    # jsonschema tracks `json/tests/latest -> draft2020-12`.
    project = VfyProject(tmp_path)
    project.write("data/v2/case.json", "{}\n")
    (tmp_path / "data/latest").symlink_to("v2", target_is_directory=True)
    (tmp_path / "data/removed").symlink_to("v1")
    project.write("app.py", "def value():\n    return 1\n")
    project.write(
        "tests/test_app.py", "import app\n\ndef test_value():\n    assert app.value() == 1\n"
    )
    project.git_init()

    result = project.run_vfy("test", "--engine=native", "--all", "-q", "--cov=.")

    result.expect(0)
    assert "1 passed" in result.stdout
