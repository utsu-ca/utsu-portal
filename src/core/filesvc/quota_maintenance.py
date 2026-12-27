"""Reconcile retained upload quota accounting."""
from __future__ import annotations

import argparse
import json
import logging

from .. import create_app
from ..observability import flush_telemetry, operation, setup_observability


def main(argv: list[str] | None = None) -> int:
    setup_observability("utsu-receipt-maintenance")
    try:
        with operation("worker.receipts") as result:
            code = _run(argv)
            result.failed = code != 0
            return code
    finally:
        flush_telemetry()


def _run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reconcile-owner", required=True, help="rebuild a user:UUID or club:ID quota; stop writers first")
    parser.add_argument("--quota-scope", choices=("auth", "portal", "all"), default="all")
    parser.add_argument("--auth-service", action="store_true", help="reconcile the standalone auth dbstore")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if args.auth_service:
        if args.quota_scope != "auth":
            parser.error("--auth-service requires --reconcile-owner and --quota-scope auth")
        from ..authsvc import create_auth_app

        ctx = create_auth_app().state.ctx
    else:
        ctx = create_app().state.ctx
    if not args.reconcile_owner.startswith(("user:", "club:")):
        parser.error("--reconcile-owner must be user:UUID or club:ID")
    print(json.dumps(ctx.upload_quotas.reconcile(args.reconcile_owner, args.quota_scope)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())