"""Trusted scheduled verifier; user-facing completion APIs never fetch file bytes."""
from __future__ import annotations

import argparse
import json
import sys
import time


def _run_once(generic, receipts, limit: int) -> int:
    counts = {}
    if generic is not None:
        counts["files"] = generic.verify_requested(limit)
    if receipts is not None and receipts.bucket is not None:
        counts["receipts"] = receipts.verify_requested(limit)
    print(json.dumps(counts), flush=True)
    return int(any(result["failed"] or result["retrying"] for result in counts.values()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auth-service", action="store_true", help="verify standalone identity uploads")
    parser.add_argument("--limit", type=int, default=50, help="maximum uploads per kind per invocation")
    parser.add_argument("--interval", type=float, default=0.0,
                        help="repeat in-process every N seconds (0 runs once and exits)")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 1000:
        parser.error("--limit must be between 1 and 1000")
    if args.interval < 0:
        parser.error("--interval must be non-negative")
    if args.auth_service:
        from ..authsvc import create_auth_app
        ctx = create_auth_app().state.ctx
    else:
        from .. import create_app
        ctx = create_app().state.ctx
    from ..services.uploads.bucket_files import get_bucket_files

    generic = get_bucket_files(ctx)
    receipts = ctx.services.get("receipt_storage")
    if generic is None and (receipts is None or receipts.bucket is None):
        raise RuntimeError("bucket verification requires bucket configuration")
    if args.interval == 0:
        return _run_once(generic, receipts, args.limit)
    while True:
        try:
            _run_once(generic, receipts, args.limit)
        except Exception as exc:
            print(f"Bucket verification failed: {exc}", file=sys.stderr, flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
