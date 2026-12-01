"""Compatibility imports for historical submission selection."""

import sys
from .pipeline import selection as _implementation

sys.modules[__name__] = _implementation
