"""Compatibility alias for plug-in discovery."""

import sys
from .plugins import host as _implementation

sys.modules[__name__] = _implementation
