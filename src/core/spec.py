"""Compatibility imports for historical program specifications."""

import sys
from .pipeline import specifications as _implementation

sys.modules[__name__] = _implementation
