"""Database-agnostic document store. Implement `Store` to add a backend."""
from __future__ import annotations

import contextlib
import contextvars
import json
import random
import threading
import time
from abc import ABC, abstractmethod
from functools import cmp_to_key
from typing import Any, Callable, Iterator, Mapping

from ..pagination import (
    PageOrder,
    compare_page_keys,
    encode_filter_key,
    encode_sort_key,
    page_field_value,
    page_index_spec,
    page_key,
    firestore_order_field,
    order_from_json,
)

Doc = dict[str, Any]
REV = "_rev"  # optimistic-lock revision carried by every document written through create()/replace()/update()
_MAX_PAGE_INDEX_COMPONENT_BYTES = 700  # Bounds composite keys for SQL Server's 1,700-byte limit.


class Conflict(Exception):
    """Another writer changed the document since it was read (optimistic lock failed)."""


class _MissingChunk(Conflict):
    """A document generation was replaced while its chunk data was being read."""


class Store(ABC):
    @abstractmethod
    def get(self, col: str, id: str) -> Doc | None: ...

    @abstractmethod
    def put(self, col: str, id: str, doc: Doc) -> None: ...

    @abstractmethod
    def delete(self, col: str, id: str) -> None: ...

    @abstractmethod
    def list(self, col: str, **equals: Any) -> list[Doc]:
        """All documents in `col` whose top-level fields equal the given values."""

    def page(
        self,
        col: str,
        *,
        order_by: tuple[PageOrder, ...],
        after: tuple[Any, ...] | None,
        limit: int,
        equals: Mapping[str, Any] | None = None,
    ) -> list[Doc]:
        """Return a keyset page; equality filters may use dotted paths into nested values."""
        if not 1 <= limit <= 500:
            raise ValueError("page limit must be between 1 and 500")
        filters = dict(equals or {})
        if any("." in field for field in filters):
            records = [
                doc for doc in self.list(col)
                if all(page_field_value(doc, field) == value for field, value in filters.items())
            ]
        else:
            records = self.list(col, **filters)
        if after is not None:
            records = [
                doc for doc in records
                if compare_page_keys(page_key(doc, order_by), after, order_by) > 0
            ]
        records.sort(key=cmp_to_key(
            lambda left, right: compare_page_keys(page_key(left, order_by), page_key(right, order_by), order_by)
        ))
        return records[:limit]

    def create(self, col: str, id: str, doc: Doc) -> bool:
        """Insert only if absent. Backends should override with an atomic version."""
        if self.get(col, id) is not None:
            return False
        self.put(col, id, doc)
        return True

    def supports_atomic_create(self) -> bool:
        """Whether create is guaranteed atomic for this concrete store and its wrappers."""
        return False


    @abstractmethod
    def replace(self, col: str, id: str, doc: Doc, expected_rev: int) -> bool:
        """Compare-and-swap: write `doc` (with `_rev` = expected_rev + 1) only if the stored `_rev` is still
        `expected_rev` (a missing `_rev` counts as 0). Must be atomic; returns False on conflict or if the document is gone."""

    def update(self, col: str, id: str, fn: Callable[[Doc | None], Doc | None], retries: int = 10) -> Doc | None:
        """Optimistic read-modify-write. `fn` gets the current document (None if absent) and returns the new one, or None
        to leave it unchanged; it may raise to abort. It is re-run on a fresh read when another writer got in first, so it
        must be free of side effects. Raises `Conflict` if the retries are exhausted."""
        for attempt in range(retries):
            cur = self.get(col, id)
            new = fn(json.loads(json.dumps(cur)) if cur is not None else None)
            if new is None:
                return cur
            if cur is None:
                new = {**new, REV: 1}
                if self.create(col, id, new):
                    return new
            else:
                rev = int(cur.get(REV, 0))
                new = {**new, REV: rev + 1}
                if self.replace(col, id, new, rev):
                    return new
            time.sleep(min(0.002 * 2 ** attempt, 0.05) * random.random())
        raise Conflict(f"{col}/{id}: too much contention")


def _match(doc: Doc, equals: dict) -> bool:
    return all(doc.get(k) == v for k, v in equals.items())


def _page_index_record(
    doc: Doc, filter_fields: tuple[str, ...], order_by: tuple[PageOrder, ...]
) -> tuple[bytes, bytes]:
    filters = {field: page_field_value(doc, field) for field in filter_fields}
    filter_key = encode_filter_key(filter_fields, filters)
    sort_key = encode_sort_key(page_key(doc, order_by), order_by)
    if len(filter_key) > _MAX_PAGE_INDEX_COMPONENT_BYTES:
        raise ValueError("page equality key exceeds the relational index size limit")
    if len(sort_key) > _MAX_PAGE_INDEX_COMPONENT_BYTES:
        raise ValueError("page sort key exceeds the relational index size limit")
    return filter_key, sort_key


from .memory import MemoryStore
from .sqlite import SQLiteStore
from .firestore import FirestoreStore
from .chunking import ChunkingStore
from .sql import SQLStore


def open_store(spec: str) -> Store:
    """`memory` | `sqlite:<path>` | `sql:<sqlalchemy url>` (or `sql` + DATABASE_URL) | `firestore` | `pkg.module:factory`."""
    from ..settings import env_secret

    if spec == "memory":
        return MemoryStore()
    if spec.startswith("sqlite:"):
        return SQLiteStore(spec[7:] or ":memory:")
    if spec == "sql" or spec.startswith("sql:"):
        url = spec[4:] or env_secret("DATABASE_URL", "")
        if not url:
            raise ValueError("sql dbstore needs a SQLAlchemy URL (sql:<url> or DATABASE_URL)")
        return SQLStore(url)
    if spec == "firestore":
        return ChunkingStore(FirestoreStore())
    if ":" in spec and "/" not in spec:  # custom backend: "my_pkg.module:factory" returning a Store
        import importlib

        mod, _, fn = spec.partition(":")
        store = getattr(importlib.import_module(mod), fn)()
        if not isinstance(store, Store):
            raise TypeError(f"{spec} did not return a Store")
        return store
    raise ValueError(f"unknown dbstore {spec!r}")


class AccessLog:
    """Per-request record of dbstore operations; `AuditedStore` appends, the HTTP middleware flushes it as ONE audit entry."""

    def __init__(self, requester: str) -> None:
        self.requester, self.ops, self._lock = requester, {}, threading.Lock()

    def add(self, op: str, col: str, ident: str | None) -> None:
        with self._lock:
            e = self.ops.setdefault(f"{op}:{col}", {"n": 0, "ids": []})
            e["n"] += 1
            if ident and len(e["ids"]) < 20 and ident not in e["ids"]:
                e["ids"].append(ident)


ACCESS: contextvars.ContextVar[AccessLog | None] = contextvars.ContextVar("portal_access", default=None)
_UNLINKED: contextvars.ContextVar[bool] = contextvars.ContextVar("portal_unlinked", default=False)


@contextlib.contextmanager
def unlinked_access() -> Iterator[None]:
    """Store calls inside are counted in the access log without document ids (e.g. secret ballots)."""
    token = _UNLINKED.set(True)
    try:
        yield
    finally:
        _UNLINKED.reset(token)


class AuditedStore(Store):
    """Records which identity read or wrote which collection/ids (never values). Ops are batched per request into a single
    audit entry, which keeps full traceability ("who touched what") without a log row per query. Audit tables are exempt."""

    def __init__(self, inner: Store) -> None:
        self.inner = inner

    def _note(self, op: str, col: str, ident: str | None = None) -> None:
        a = ACCESS.get()
        if a is not None and not col.startswith("audit"):
            a.add(op, col, None if _UNLINKED.get() else ident)

    def get(self, col, id):
        self._note("read", col, id)
        return self.inner.get(col, id)

    def put(self, col, id, doc):
        self._note("write", col, id)
        self.inner.put(col, id, doc)

    def delete(self, col, id):
        self._note("delete", col, id)
        self.inner.delete(col, id)

    def create(self, col, id, doc):
        self._note("write", col, id)
        return self.inner.create(col, id, doc)

    def supports_atomic_create(self) -> bool:
        return type(self) is AuditedStore and self.inner.supports_atomic_create()

    def replace(self, col, id, doc, expected_rev):
        self._note("write", col, id)
        return self.inner.replace(col, id, doc, expected_rev)

    def list(self, col, **equals):
        self._note("query", col)
        return self.inner.list(col, **equals)

    def page(self, col, *, order_by, after, limit, equals=None):
        self._note("query", col)
        return self.inner.page(
            col, order_by=order_by, after=after, limit=limit, equals=equals
        )
