"""Compatibility imports for historical roster imports."""

from .pipeline.importing_data import *  # noqa: F403
from .pipeline import importing_data as _implementation


def __getattr__(name: str):
    return getattr(_implementation, name)
