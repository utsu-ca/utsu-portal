"""Compatibility alias for plug-in runtime adapters."""

import sys
from .plugins import runtime as _implementation

sys.modules[__name__] = _implementation
