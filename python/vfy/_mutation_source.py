"""Read active mutation resources during assertion rewriting."""

from __future__ import annotations

import sys
from abc import ABC, abstractmethod


class MutationSourceFinder(ABC):
    """A meta-path resource that can supply a mutated source file."""

    @abstractmethod
    def read_source(self, path: str) -> bytes | None:
        """Return mutated bytes when this resource owns the path."""


def read_mutation_source(path: str) -> bytes | None:
    """Consult currently installed resources in meta-path order."""
    for finder in sys.meta_path:
        if isinstance(finder, MutationSourceFinder):
            source = finder.read_source(path)
            if source is not None:
                return source
    return None
