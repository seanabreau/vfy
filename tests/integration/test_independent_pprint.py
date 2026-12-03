"""Plug-ins that extend pytest's pretty printer load under the native engine."""

from __future__ import annotations

from pathlib import Path

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


def test_plugins_can_register_pretty_printer_handlers(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    # inline-snapshot registers handlers like this from its configure hook.
    project.write(
        "conftest.py",
        "from _pytest._io.pprint import PrettyPrinter\n"
        "class Wrapped:\n"
        "    def __init__(self, value): self.value = value\n"
        "    def __repr__(self): return 'WRAPPED'\n"
        "def wrapped(printer, value, stream, indent, allowance, context, level):\n"
        "    printer._format(value.value, stream, indent, allowance, context, level)\n"
        "def pytest_configure(config):\n"
        "    PrettyPrinter._dispatch[Wrapped.__repr__] = wrapped\n",
    )
    project.write(
        "test_print.py",
        "from conftest import Wrapped\n"
        "from _pytest._io.pprint import PrettyPrinter\n"
        "def test_print():\n"
        "    text = PrettyPrinter(width=5).pformat([Wrapped({'x': 1})])\n"
        "    assert 'WRAPPED' not in text and \"'x': 1\" in text\n",
    )

    stock = project.run_pytest("-q")
    native = project.run_engine("native", "-q")

    stock.expect(0)
    native.expect(0)
