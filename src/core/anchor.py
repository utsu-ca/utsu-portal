"""Compatibility imports for the audit anchoring providers."""

import sys
from .audit import anchor as _implementation

sys.modules[__name__] = _implementation
