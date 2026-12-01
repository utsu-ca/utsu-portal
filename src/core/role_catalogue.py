"""Compatibility alias for role metadata."""

import sys
from .access import role_catalogue as _implementation

sys.modules[__name__] = _implementation
