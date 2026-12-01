"""Compatibility imports for historical roster verification."""

import sys
from .pipeline import verification as _implementation

sys.modules[__name__] = _implementation
