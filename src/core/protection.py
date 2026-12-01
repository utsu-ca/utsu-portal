"""Compatibility imports for storage protection declarations."""

from .security.protection import *  # noqa: F403
from .security import protection as _implementation


def __getattr__(name: str):
    return getattr(_implementation, name)
