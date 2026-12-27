"""Scheduled cleanup of expired encrypted bucket uploads."""
from __future__ import annotations

import json
import argparse

from .. import create_app


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auth-service", action="store_true", help="clean the standalone identity service's dbstore")
    args = parser.parse_args()
    if args.auth_service:
        from ..authsvc import create_auth_app
        ctx = create_auth_app().state.ctx
    else:
        ctx = create_app().state.ctx
    from ..services.uploads.bucket_files import get_bucket_files

    services = {}
    generic = get_bucket_files(ctx)
    if generic is not None:
        services["files"] = generic
    storage = ctx.services.get("receipt_storage")
    if storage is not None and storage.bucket is not None:
        services["receipts"] = storage.bucket
    if not services:
        raise RuntimeError("bucket cleanup requires bucket configuration")
    counts = {name: service.cleanup() for name, service in services.items()}
    print(json.dumps(counts))
    return int(any(result["failed"] for result in counts.values()))


if __name__ == "__main__":
    raise SystemExit(main())
