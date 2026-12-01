"""Compatibility alias for upload references."""

import sys
from .uploads import bucket_refs as _implementation

sys.modules[__name__] = _implementation
