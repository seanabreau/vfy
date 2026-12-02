"""Compatibility adapter for pytest's extensible assertion pretty printer."""

from __future__ import annotations

import collections
import pprint
from collections.abc import Callable
from io import StringIO
from types import MappingProxyType, SimpleNamespace
from typing import ClassVar, TextIO

from vfy.native import _pytest


class PrettyPrinter:
    """Format values using pytest's mutable representation dispatch table."""

    __module__ = "_pytest._io.pprint"
    _dispatch: ClassVar[dict[object, Callable[..., object]]] = {}

    def __init__(self, indent: int = 4, width: int = 80, depth: int | None = None) -> None:
        if indent < 0:
            raise ValueError("indent must be >= 0")
        if depth is not None and depth <= 0:
            raise ValueError("depth must be > 0")
        if not width:
            raise ValueError("width must be != 0")
        self._depth = depth
        self._indent_per_level = indent
        self._width = width

    def pformat(self, value: object) -> str:
        stream = StringIO()
        self._format(value, stream, 0, 0, set(), 0)
        return stream.getvalue()

    def _format(
        self,
        value: object,
        stream: TextIO,
        indent: int,
        allowance: int,
        context: set[int],
        level: int,
    ) -> None:
        _pytest.independent_pretty_format(self, value, stream, indent, allowance, context, level)

    def _repr(self, value: object, context: set[int], level: int) -> str:
        return self._safe_repr(value, context.copy(), self._depth, level)

    def _safe_repr(
        self, value: object, context: set[int], maxlevels: int | None, level: int
    ) -> str:
        # CPython owns its safe repr protocol; pytest preserves mapping order.
        printer = pprint.PrettyPrinter(sort_dicts=False)
        result = printer._safe_repr(value, dict.fromkeys(context, 1), maxlevels or 0, level)
        return result[0]


def _formatter(kind: str) -> Callable[..., None]:
    def format_value(
        self: PrettyPrinter,
        value: object,
        stream: TextIO,
        indent: int,
        allowance: int,
        context: set[int],
        level: int,
    ) -> None:
        _pytest.independent_pretty_builtin(
            self, kind, value, stream, indent, allowance, context, level
        )

    return format_value


for _kind, _type in (
    ("dict", dict),
    ("ordered_dict", collections.OrderedDict),
    ("list", list),
    ("tuple", tuple),
    ("set", set),
    ("set", frozenset),
    ("str", str),
    ("bytes", bytes),
    ("bytearray", bytearray),
    ("mappingproxy", MappingProxyType),
    ("simplenamespace", SimpleNamespace),
    ("default_dict", collections.defaultdict),
    ("counter", collections.Counter),
    ("chain_map", collections.ChainMap),
    ("deque", collections.deque),
    ("user_dict", collections.UserDict),
    ("user_list", collections.UserList),
    ("user_string", collections.UserString),
):
    _name = f"_pprint_{_kind}"
    _method = getattr(PrettyPrinter, _name, None)
    if _method is None:
        _method = _formatter(_kind)
        setattr(PrettyPrinter, _name, _method)
    PrettyPrinter._dispatch[_type.__repr__] = _method
