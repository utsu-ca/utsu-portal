"""Compatibility imports for historical roster imports."""

import sys
from .pipeline import importing_data as _implementation

sys.modules[__name__] = _implementation
