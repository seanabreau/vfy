"""Names that installed plug-ins import resolve on the independent engine as in pytest."""

from __future__ import annotations

from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_PROBE = """
import importlib
import typing
import pytest

CODE_NAMES = (
    "ExceptionChainRepr", "ExceptionInfo", "ExceptionRepr", "ReprEntry", "ReprExceptionInfo",
    "ReprFileLocation", "ReprFuncArgs", "ReprLocals", "ReprTraceback", "TerminalRepr",
    "Traceback", "TracebackEntry",
)

def test_names(pytestconfig):
    from _pytest._code import ExceptionInfo as package_info
    code = importlib.import_module("_pytest._code.code")
    present = {name: hasattr(code, name) for name in CODE_NAMES}
    assert all(present.values()), present
    assert package_info is code.ExceptionInfo is pytest.ExceptionInfo
    parameterized = code.ExceptionInfo[BaseException]
    assert typing.get_origin(parameterized) is pytest.ExceptionInfo
    assert typing.get_args(parameterized) == (BaseException,)
    assert isinstance(pytestconfig.pluginmanager, pytest.PytestPluginManager)
    assert hasattr(pytest.PytestPluginManager, "add_hookspecs")
    assert issubclass(code.ExceptionChainRepr, code.ExceptionRepr)
    assert issubclass(code.ExceptionRepr, code.TerminalRepr)
"""


def test_plugin_visible_private_names_exist_in_stock_and_independent_runs(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_names.py", _PROBE)

    stock = project.run_engine("stock", "test_names.py", "-q")
    candidate = project.run_engine("native", "test_names.py", "-q")

    stock.expect(0)
    candidate.expect(0)


def test_private_temporary_factory_alias_matches_public_class(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_tmpdir_alias.py",
        """import inspect
import pytest
from _pytest.tmpdir import TempPathFactory


def test_factory_alias(tmp_path_factory: TempPathFactory):
    assert TempPathFactory is pytest.TempPathFactory
    assert isinstance(tmp_path_factory, TempPathFactory)
    assert str(inspect.signature(TempPathFactory.mktemp)) == (
        "(self, basename: 'str', numbered: 'bool' = True) -> 'Path'"
    )
    assert str(inspect.signature(TempPathFactory.getbasetemp)) == "(self) -> 'Path'"
    assert tmp_path_factory.mktemp("plugin").is_dir()
""",
    )
    for engine in ("stock", "native"):
        project.run_engine(engine, "test_tmpdir_alias.py", "-q").expect(0)
