"""Compatibility imports for historical roster verification."""

from .pipeline.verification import *  # noqa: F403
from .pipeline import verification as _implementation


def __getattr__(name: str):
    return getattr(_implementation, name)
