"""Compatibility alias for the identity boundary."""

import sys
from .access import identity as _implementation

sys.modules[__name__] = _implementation
