"""Compatibility imports for live mail delivery."""

import sys
from .mail import live as _implementation

sys.modules[__name__] = _implementation
