"""Compatibility imports for audit maintenance."""

from .audit.maintenance import *  # noqa: F403
from .audit import maintenance as _implementation


def __getattr__(name: str):
    return getattr(_implementation, name)
