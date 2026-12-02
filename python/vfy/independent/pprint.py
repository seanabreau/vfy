"""Pytest's plug-in-visible pretty printer module."""

from __future__ import annotations

import pprint
from collections.abc import Callable
from typing import ClassVar


class PrettyPrinter(pprint.PrettyPrinter):
    """Accept the representation handlers plug-ins register with pytest's printer.

    Plug-ins such as inline-snapshot add entries to ``_dispatch`` at configuration
    time. The native assertion diffs do not consult this table.
    """

    __module__ = "_pytest._io.pprint"
    _dispatch: ClassVar[dict[Callable[..., str], Callable[..., None]]] = dict(
        vars(pprint.PrettyPrinter)["_dispatch"]
    )

    def __init__(self, indent: int = 4, width: int = 80, depth: int | None = None) -> None:
        super().__init__(indent=indent, width=width, depth=depth, sort_dicts=False)
