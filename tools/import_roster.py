#!/usr/bin/env python3
"""Upload a student roster CSV to the UTSU portal via POST /api/admin/roster.

Replaces the retired SQLite `uoft_data` CLI import workflow.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def import_roster_via_api(
    base_url: str,
    csv_path: Path,
    token: str,
    *,
    replace: bool = True,
    timeout: float = 120.0,
) -> dict:
    if not csv_path.is_file():
        raise FileNotFoundError(f"Roster CSV not found: {csv_path}")
    csv_text = csv_path.read_text(encoding="utf-8-sig")
    if not csv_text.strip():
        raise ValueError(f"Roster CSV is empty: {csv_path}")

    endpoint = f"{base_url.rstrip('/')}/api/admin/roster"
    payload = json.dumps({"csv": csv_text, "replace": replace}).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Portal API returned HTTP {exc.code}: {detail}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import a UofT student roster CSV through the portal admin API."
    )
    parser.add_argument("csv", type=Path, help="Path to the roster CSV file.")
    parser.add_argument(
        "--url",
        default=os.environ.get("PORTAL_BASE_URL", ""),
        help="Portal base URL (or set PORTAL_BASE_URL).",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("PORTAL_ADMIN_TOKEN", ""),
        help="Admin bearer token (or set PORTAL_ADMIN_TOKEN).",
    )
    parser.add_argument(
        "--append",
        action="store_true",
        help="Merge with the existing roster instead of replacing it.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="HTTP request timeout in seconds (default: 120).",
    )
    args = parser.parse_args(argv)

    if not args.url:
        parser.error("--url or PORTAL_BASE_URL is required")
    if not args.token:
        parser.error("--token or PORTAL_ADMIN_TOKEN is required")

    try:
        result = import_roster_via_api(
            args.url,
            args.csv,
            args.token,
            replace=not args.append,
            timeout=args.timeout,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
