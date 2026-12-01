"""Compatibility imports for storage protection declarations."""

import sys
from .security import protection as _implementation

sys.modules[__name__] = _implementation
