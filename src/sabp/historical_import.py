"""Validation for the historical SABP application import preview."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import date
from decimal import Decimal
from typing import Any

from core.security import clean_text

from .terms import normalized_terms

REQUIRED_COLUMNS = frozenset({
    "source", "email", "student_number", "terms", "decision", "awarded_amount", "decided_on",
})
MAX_ROWS = 1000
MAX_COLUMNS = 100
MAX_CELL_LENGTH = 10_000
_MONEY = re.compile(r"[0-9]+(?:\.[0-9]{1,2})?\Z")
PAYMENT_COLUMNS = ("payment_status", "payment_date", "payment_amount", "payment_reference")


class HistoricalImportError(ValueError):
    """The input cannot be safely interpreted as a historical import."""


def parse_historical_csv(text: str, today: date) -> list[dict[str, Any]]:
    """Validate a combined export without changing any portal data."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    try:
        headers = reader.fieldnames or []
        if (len(headers) > MAX_COLUMNS or not headers
                or any(not h or h != h.strip() for h in headers)
                or len(headers) != len(set(headers))):
            raise HistoricalImportError("CSV has invalid or duplicate column names")
        if not REQUIRED_COLUMNS.issubset(headers):
            raise HistoricalImportError(
                "CSV is missing required columns: " + ", ".join(sorted(REQUIRED_COLUMNS - set(headers)))
            )
        rows: list[dict[str, Any]] = []
        sources: dict[str, int] = {}
        line = reader.line_num + 1
        for row in reader:
            if len(rows) >= MAX_ROWS:
                raise HistoricalImportError(f"CSV exceeds {MAX_ROWS} rows")
            if None in row or any(value is None for value in row.values()):
                raise HistoricalImportError(f"row {line}: incorrect number of columns")
            if any(len(value) > MAX_CELL_LENGTH for value in row.values()):
                raise HistoricalImportError(f"row {line}: cell exceeds the maximum length")
            errors: list[str] = []
            source = clean_text(row["source"], 201)
            source_key = source.casefold()
            if not source or len(source) > 200 or any(ord(char) < 32 for char in row["source"]):
                errors.append("source must contain 1-200 characters")
            elif source_key in sources:
                errors.append("duplicate source")
                previous_errors = rows[sources[source_key]]["errors"]
                if "duplicate source" not in previous_errors:
                    previous_errors.append("duplicate source")
            else:
                sources[source_key] = len(rows)
            email = row["email"].strip()
            student_number = row["student_number"].strip()
            if not email and not student_number:
                errors.append("email or student number is required")
            if email and (len(email) > 254 or "@" not in email or any(c.isspace() for c in email)):
                errors.append("email is invalid")
            if student_number and not re.fullmatch(r"[0-9]{7,10}", student_number):
                errors.append("student number must contain 7-10 digits")
            terms = [term.strip() for term in row["terms"].split(";")]
            try:
                normalized = normalized_terms({"terms": terms})
                if len(terms) > 10 or any(len(term) > 100 for term in terms) or len(normalized) != len(terms):
                    raise ValueError
            except ValueError:
                errors.append("terms must be distinct, non-empty, and separated by semicolons")
            decision = row["decision"].strip().casefold()
            if decision not in ("approved", "rejected"):
                errors.append("decision must be approved or rejected")
            amount = row["awarded_amount"].strip()
            amount_cents = None
            if not _MONEY.fullmatch(amount) or len(amount) > 10:
                errors.append("awarded amount must be a non-negative amount with at most two decimals")
            else:
                amount_cents = int(Decimal(amount) * 100)
                if amount_cents > 100_000_000 or (decision == "rejected" and amount_cents != 0):
                    errors.append("awarded amount is invalid for the decision")
            try:
                decision_date = date.fromisoformat(row["decided_on"].strip())
                if decision_date > today:
                    raise ValueError
            except ValueError:
                errors.append("decision date must be a valid non-future ISO date")
            payment = None
            payment_fields = {key: row.get(key, "").strip() for key in PAYMENT_COLUMNS}
            if any(payment_fields.values()):
                payment_amount = payment_fields["payment_amount"]
                payment_reference = payment_fields["payment_reference"]
                cents = 0
                payment_date = None
                valid_payment = (
                    payment_fields["payment_status"].casefold() == "paid"
                    and bool(_MONEY.fullmatch(payment_amount)) and len(payment_amount) <= 10
                    and bool(payment_reference) and len(payment_reference) <= 200
                    and not any(ord(char) < 32 for char in payment_reference)
                )
                if valid_payment:
                    cents = int(Decimal(payment_amount) * 100)
                    valid_payment = 0 < cents <= 100_000_000
                try:
                    payment_date = date.fromisoformat(payment_fields["payment_date"])
                    valid_payment = valid_payment and payment_date <= today
                except ValueError:
                    valid_payment = False
                if valid_payment and payment_date is not None:
                    payment = {"amount_cents": cents, "date": payment_date.isoformat(),
                               "reference": payment_reference}
                else:
                    errors.append("historical payment requires paid status, date, amount and reference")
            digest = hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False,
                                               separators=(",", ":")).encode("utf-8")).hexdigest()
            rows.append({
                "line": line, "source": source, "email": email, "student_number": student_number,
                "terms": terms, "decision": decision, "amount_cents": amount_cents,
                "decided_on": row["decided_on"].strip(), "answers": dict(row), "errors": errors,
                "digest": digest, "payment": payment,
            })
            line = reader.line_num + 1
        if not rows:
            raise HistoricalImportError("CSV has no application records")
        return rows
    except csv.Error as exc:
        raise HistoricalImportError("CSV is malformed") from exc
