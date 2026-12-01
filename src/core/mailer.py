"""Compatibility imports for live mail delivery."""

from .mail.live import *  # noqa: F403
from .mail import live as _implementation


def __getattr__(name: str):
    return getattr(_implementation, name)
