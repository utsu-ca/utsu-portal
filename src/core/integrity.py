"""Compatibility imports for historical processing integrity checks."""

from .pipeline.integrity import *  # noqa: F403
from .pipeline import integrity as _implementation


def __getattr__(name: str):
    return getattr(_implementation, name)
