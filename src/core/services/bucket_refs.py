"""Versioned, size-carrying references; never a bearer authorization."""
from __future__ import annotations

from uuid import UUID

PREFIX = "bucket:v1:"


def parse_reference(value: str) -> tuple[str, int] | None:
    if not value.startswith(PREFIX):
        return None
    try:
        identifier, encoded_size = value[len(PREFIX):].split(":")
        upload_id, size = str(UUID(identifier)), int(encoded_size)
    except ValueError as exc:
        raise ValueError("invalid bucket file reference") from exc
    if identifier != upload_id or size <= 0 or str(size) != encoded_size:
        raise ValueError("invalid bucket file reference")
    return upload_id, size


def references(value: object) -> set[str]:
    if isinstance(value, str):
        return {value} if value.startswith(PREFIX) else set()
    if isinstance(value, dict):
        return {ref for child in value.values() for ref in references(child)}
    if isinstance(value, list):
        return {ref for child in value for ref in references(child)}
    return set()
