"""Compatibility imports for the audit anchoring providers."""

from .audit.anchor import *  # noqa: F403
from .audit import anchor as _implementation


def __getattr__(name: str):
    return getattr(_implementation, name)
