"""Scheduled cleanup of expired encrypted receipt bucket uploads."""
from __future__ import annotations

import json

from . import create_app


def main() -> int:
    storage = create_app().state.ctx.services.get("receipt_storage")
    if storage is None or storage.bucket is None:
        raise RuntimeError("bucket cleanup requires the clubs plug-in and receipt bucket configuration")
    counts = storage.bucket.cleanup()
    print(json.dumps(counts))
    return int(bool(counts["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
