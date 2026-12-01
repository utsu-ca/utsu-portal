"""Compatibility imports for audit maintenance."""

import sys
from .audit import maintenance as _implementation

sys.modules[__name__] = _implementation
