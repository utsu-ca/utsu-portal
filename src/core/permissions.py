"""Compatibility alias for permission definitions."""

import sys
from .access import permissions as _implementation

sys.modules[__name__] = _implementation
