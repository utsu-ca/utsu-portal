"""Compatibility alias for encrypted storage."""

import sys
from .store import crypto as _implementation

sys.modules[__name__] = _implementation
