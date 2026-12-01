"""Compatibility imports for historical submission selection."""

from .pipeline.selection import *  # noqa: F403
from .pipeline import selection as _implementation


def __getattr__(name: str):
    return getattr(_implementation, name)
