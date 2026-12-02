"""The ``tmpdir`` fixture's legacy path methods used by real packages match stock pytest."""

from __future__ import annotations

from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_TEST = """\
import os


def test_legacy_path_methods(tmpdir):
    root = tmpdir.ensure_dir("root")
    note = root.join("note.txt")
    note.write("first\\nsecond\\n")
    nested = root.ensure("a", "b", "c.txt")
    results = {}

    previous = root.chdir()
    results["chdir_cwd"] = os.getcwd() == str(root)
    previous.chdir()
    with root.as_cwd() as before:
        results["as_cwd_inside"] = os.getcwd() == str(root)
        results["as_cwd_before"] = before is not None
    results["as_cwd_restored"] = os.getcwd() == str(before)

    results["size"] = note.size()
    note.setmtime(1234567.0)
    results["mtime"] = note.mtime()
    results["atime_float"] = isinstance(note.atime(), float)
    results["readlines"] = note.readlines()
    results["readlines_nocr"] = note.readlines(cr=False)
    results["relto"] = [nested.relto(root), root.relto(nested), nested.relto(str(root) + os.sep)]
    results["parts"] = [str(part) for part in root.parts()][-2:]
    results["parts_reverse"] = [str(part) for part in root.parts(reverse=True)][:1] == [str(root)]
    results["samefile"] = [note.samefile(str(note)), note.samefile(nested)]
    link = root.join("link")
    os.symlink(str(note), str(link))
    results["islink"] = [link.islink(), note.islink()]
    results["realpath"] = str(link.realpath()) == str(note.realpath())

    note.rename(root.join("renamed.txt"))
    results["renamed"] = sorted(path.basename for path in root.listdir())
    root.join("renamed.txt").remove()
    results["removed_file"] = root.join("renamed.txt").check()
    root.join("a").remove()
    results["removed_tree"] = root.join("a").check()
    empty = root.ensure_dir("empty")
    empty.remove(rec=0)
    results["removed_dir"] = empty.check()
    with open(str(root / "results.txt"), "w") as stream:
        stream.write(repr(sorted(results.items())))
"""


_CHMOD_TESTS = """\
import os
from stat import S_IMODE

import pytest


def test_chmod_updates_file_and_symlink_target(tmpdir):
    root = tmpdir.mkdir("bin")
    shim = root.join("node")
    shim.write("#!/bin/sh\\nexit 0\\n")
    assert shim.chmod(0o755) is None
    assert S_IMODE(os.stat(shim).st_mode) == 0o755

    link = root.join("node-alias")
    os.symlink(str(shim), str(link))
    assert link.chmod(0o711, rec=0) is None
    assert link.islink()
    assert S_IMODE(os.stat(shim).st_mode) == 0o711

    assert root.chmod(0o750) is None
    assert S_IMODE(os.stat(root).st_mode) == 0o750
    assert S_IMODE(os.stat(shim).st_mode) == 0o711

    with pytest.raises(TypeError, match="must be an integer"):
        shim.chmod("0755")
    assert S_IMODE(os.stat(shim).st_mode) == 0o711


def test_chmod_limits(tmpdir):
    root = tmpdir.mkdir("bin")
    shim = root.ensure("node")
    os.chmod(root, 0o750)
    os.chmod(shim, 0o640)

    with pytest.raises(NotImplementedError, match="recursive"):
        root.chmod(0o700, rec=1)
    assert S_IMODE(os.stat(root).st_mode) == 0o750
    assert S_IMODE(os.stat(shim).st_mode) == 0o640

    with pytest.raises(FileNotFoundError):
        root.join("missing").chmod(0o755)
    assert not root.join("missing").check()
"""


_VISIT_TEST = """\
import json
import os


def test_visit(tmpdir):
    root = tmpdir.mkdir('tree')
    for name in ('alpha/root.txt', 'alpha/nested/deep.txt', 'beta/other.py', 'top.txt'):
        root.ensure(*name.split('/'))

    def names(paths):
        return [os.path.relpath(str(path), str(root)) for path in paths]

    results = {
        'depth': names(root.visit(sort=True)),
        'breadth': names(root.visit(bf=True, sort=True)),
        'glob': names(root.visit('**/*.txt', sort=True)),
        'basename': names(root.visit('*.txt', sort=True)),
        'callable': names(root.visit(lambda path: path.basename.endswith('.py'), sort=True)),
        'recurse': names(root.visit(rec=lambda path: path.basename != 'alpha', sort=True)),
        'recurse_glob': names(root.visit(rec='a*', sort=True)),
        'ordered': names(sorted([root.join('top.txt'), root.join('alpha')])),
        'ignored_missing': names(root.join('missing').visit(ignore=OSError)),
        'path_order': root.join('alpha') < str(root.join('beta')),
    }
    try:
        list(root.visit(rec=False))
    except TypeError:
        results['false_rec_type_error'] = True
    else:
        results['false_rec_type_error'] = False
    with open('results.json', 'w') as stream:
        json.dump(results, stream, sort_keys=True)
"""


def test_legacy_path_visit_matches_stock(tmp_path: Path) -> None:
    observed = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("test_visit.py", _VISIT_TEST)
        result = project.run_engine(engine, "-q", "test_visit.py")
        result.expect(0)
        observed.append((project.root / "results.json").read_text())
    assert observed[1] == observed[0]


def test_legacy_path_chmod_matches_stock_success(tmp_path: Path) -> None:
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("test_permissions.py", _CHMOD_TESTS)
        result = project.run_engine(
            engine, "-q", "test_permissions.py::test_chmod_updates_file_and_symlink_target"
        )
        result.expect(0)
        assert "1 passed" in result.stdout


def test_legacy_path_chmod_reports_native_limits(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_permissions.py", _CHMOD_TESTS)
    result = project.run_engine("native", "-q", "test_permissions.py::test_chmod_limits")
    result.expect(0)
    assert "1 passed" in result.stdout


def test_legacy_path_methods_match_stock(tmp_path: Path) -> None:
    observed = []
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("test_paths.py", _TEST)
        project.write("conftest.py", "")
        result = project.run_engine(
            engine, "-q", "-p", "no:cacheprovider", "--basetemp=base", "-W", "ignore"
        )
        result.expect(0)
        report = project.root / "base" / "test_legacy_path_methods0" / "root" / "results.txt"
        observed.append(report.read_text().replace(str(project.root), "<root>"))
    assert observed[1] == observed[0]
