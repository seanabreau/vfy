"""Legacy symlink creation through the public independent runner."""

from __future__ import annotations

from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_TEST = """\
import os
from pathlib import Path

import pytest


def test_literal_targets(tmpdir):
    source = tmpdir.join('source')
    source.write('contents')
    link = tmpdir.join('link')
    assert link.mksymlinkto(source) is None
    assert os.readlink(link) == str(source)
    assert link.islink()
    assert Path(link).read_text() == 'contents'

    missing = tmpdir.join('missing')
    dangling = tmpdir.join('dangling')
    assert dangling.mksymlinkto(missing) is None
    assert os.readlink(dangling) == str(missing)
    assert dangling.islink()
    assert not dangling.exists()

    tmpdir.mkdir('subdir')
    literal = tmpdir.join('literal')
    target = './subdir/../source'
    assert literal.mksymlinkto(value=target, absolute=2) is None
    assert os.readlink(literal) == target
    assert Path(literal).read_text() == 'contents'


def test_computed_targets(tmpdir):
    source = tmpdir.join('source')
    source.write('contents')
    sibling = tmpdir.join('sibling')
    assert sibling.mksymlinkto(source, 0) is None
    assert os.readlink(sibling) == 'source'
    assert Path(sibling).read_text() == 'contents'

    subdir = tmpdir.mkdir('subdir')
    nested = subdir.join('nested')
    assert nested.mksymlinkto(source, absolute=0) is None
    assert os.readlink(nested) == '../source'
    assert Path(nested).read_text() == 'contents'

    ancestor = subdir.join('ancestor')
    assert ancestor.mksymlinkto(tmpdir, absolute=False) is None
    assert os.readlink(ancestor) == '../'
    assert os.path.samefile(ancestor, tmpdir)


def test_failed_links_preserve_paths(tmpdir):
    if os.environ['SYMLINK_REFERENCE'] == 'stock':
        from py import error

        exists_error = error.EEXIST
        missing_error = error.ENOENT
        relative_type_error = AttributeError
    else:
        exists_error = FileExistsError
        missing_error = FileNotFoundError
        relative_type_error = TypeError

    source = tmpdir.join('source').ensure()
    existing = tmpdir.join('existing')
    existing.write('keep me')
    with pytest.raises(exists_error):
        existing.mksymlinkto(source)
    assert not existing.islink()
    assert Path(existing).read_text() == 'keep me'

    parent = tmpdir.join('missing-parent')
    dest = parent.join('dest')
    with pytest.raises(missing_error):
        dest.mksymlinkto(source)
    assert not parent.exists()
    assert not os.path.lexists(dest)

    invalid = tmpdir.join('invalid')
    with pytest.raises(relative_type_error):
        invalid.mksymlinkto('source', absolute=0)
    assert not os.path.lexists(invalid)

    with pytest.raises(TypeError):
        invalid.mksymlinkto(Path(source), absolute=0)
    assert not os.path.lexists(invalid)
"""


def test_legacy_symlinks_match_stock(tmp_path: Path) -> None:
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("test_symlinks.py", _TEST)
        result = project.run_engine(engine, "-q", env={"SYMLINK_REFERENCE": engine})
        result.expect(0)
        assert "3 passed" in result.stdout
