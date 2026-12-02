"""Coverage's public collector is loaded only when its lifecycle needs it."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest


@requires_native_pytest
@pytest.mark.parametrize("coverage", ["off", "disabled", "active"])
def test_native_xdist_coverage_class_activation(tmp_path: Path, coverage: str) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py",
        f"""
import sys
import pytest

@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    if {coverage == "off"!r}:
        assert 'vfy._pytest_cov' not in sys.modules
""",
    )
    project.write(
        "test_coverage.py",
        f"""
import argparse
import inspect
import pickle
import sys
import typing
import pytest

@pytest.mark.parametrize('value', [0, 1])
def test_collector(value, cov, no_cover, pytestconfig):
    plugin = pytestconfig.pluginmanager.getplugin('_cov')
    if {coverage == "off"!r}:
        assert plugin is None
        assert cov is None
        assert 'vfy._pytest_cov' not in sys.modules
    else:
        from vfy.pytest_plugin import VfyCovPlugin
        from vfy._pytest_cov import VfyCovPlugin as implementation
        assert type(plugin) is VfyCovPlugin is implementation
        assert 'class VfyCovPlugin' in inspect.getsource(VfyCovPlugin)
        assert typing.get_type_hints(VfyCovPlugin.__init__)['options'] is argparse.Namespace
        assert pickle.loads(pickle.dumps(VfyCovPlugin)) is VfyCovPlugin
        assert (cov is None) is {coverage == "disabled"!r}
""",
    )
    options = {
        "off": ["--no-cov"],
        "disabled": ["--cov=.", "--no-cov"],
        "active": ["--cov=.", "--cov-report="],
    }
    result = project.run_vfy(
        "test",
        "--engine=pytest-native",
        "--numprocesses=2",
        "--dist=load",
        "--no-replay",
        "-q",
        *options[coverage],
    )
    result.expect(0)
    assert "2 passed" in result.stdout
