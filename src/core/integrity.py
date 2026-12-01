"""Compatibility imports for historical processing integrity checks."""

import sys
from .pipeline import integrity as _implementation

sys.modules[__name__] = _implementation
