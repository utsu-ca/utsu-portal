"""Trusted scheduled verifier; user-facing completion APIs never fetch file bytes."""
from __future__ import annotations

import argparse
import json


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auth-service", action="store_true", help="verify standalone identity uploads")
    parser.add_argument("--limit", type=int, default=50, help="maximum uploads per kind per invocation")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 1000:
        parser.error("--limit must be between 1 and 1000")
    if args.auth_service:
        from ..authsvc import create_auth_app
        ctx = create_auth_app().state.ctx
    else:
        from .. import create_app
        ctx = create_app().state.ctx
    from ..services.uploads.bucket_files import get_bucket_files

    counts = {}
    generic = get_bucket_files(ctx)
    if generic is not None:
        counts["files"] = generic.verify_requested(args.limit)
    receipts = ctx.services.get("receipt_storage")
    if receipts is not None and receipts.bucket is not None:
        counts["receipts"] = receipts.verify_requested(args.limit)
    if not counts:
        raise RuntimeError("bucket verification requires bucket configuration")
    print(json.dumps(counts))
    return int(any(result["failed"] or result["retrying"] for result in counts.values()))


if __name__ == "__main__":
    raise SystemExit(main())
