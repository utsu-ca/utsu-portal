"""Compatibility alias for encrypted upload services."""

import sys
from .uploads import bucket_files as _implementation

sys.modules[__name__] = _implementation
