"""Compatibility imports for historical program specifications."""

from .pipeline.specifications import *  # noqa: F403
from .pipeline import specifications as _implementation


def __getattr__(name: str):
    return getattr(_implementation, name)
