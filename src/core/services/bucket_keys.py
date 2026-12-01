"""Compatibility alias for upload key management."""

import sys
from .uploads import bucket_keys as _implementation

sys.modules[__name__] = _implementation
