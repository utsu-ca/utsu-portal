from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any, Mapping

from ..pagination import PageOrder, encode_filter_key, encode_sort_key, order_from_json, page_index_spec
from . import Doc, REV, Store, _match, _page_index_record


class SQLiteStore(Store):
    def __init__(self, path: str = ":memory:") -> None:
        self._c = sqlite3.connect(path, check_same_thread=False)
        self._c.execute("CREATE TABLE IF NOT EXISTS docs (col TEXT, id TEXT, body TEXT, PRIMARY KEY (col, id))")
        self._c.execute(
            "CREATE TABLE IF NOT EXISTS portal_page_specs "
            "(col TEXT NOT NULL, spec TEXT NOT NULL, filter_fields TEXT NOT NULL, order_fields TEXT NOT NULL, "
            "PRIMARY KEY (col, spec))"
        )
        self._c.execute(
            "CREATE TABLE IF NOT EXISTS portal_page_keys "
            "(col TEXT NOT NULL, id TEXT NOT NULL, spec TEXT NOT NULL, filter_key BLOB NOT NULL, "
            "sort_key BLOB NOT NULL, PRIMARY KEY (col, spec, id))"
        )
        self._c.execute(
            "CREATE INDEX IF NOT EXISTS idx_portal_page_keys_lookup "
            "ON portal_page_keys (col, spec, filter_key, sort_key)"
        )
        self._lock = threading.RLock()

    def _sync_page_keys(self, col: str, id: str, doc: Doc | None) -> None:
        specs = self._c.execute(
            "SELECT spec, filter_fields, order_fields FROM portal_page_specs WHERE col=?", (col,)
        ).fetchall()
        for spec, raw_filters, raw_order in specs:
            if doc is None:
                self._c.execute(
                    "DELETE FROM portal_page_keys WHERE col=? AND spec=? AND id=?", (col, spec, id)
                )
                continue
            filters = tuple(json.loads(raw_filters))
            order_by = order_from_json(raw_order)
            filter_key, sort_key = _page_index_record(doc, filters, order_by)
            self._c.execute(
                "INSERT OR REPLACE INTO portal_page_keys VALUES (?,?,?,?,?)",
                (col, id, spec, filter_key, sort_key),
            )

    def _ensure_page_index(
        self,
        col: str,
        spec: str,
        filter_fields: str,
        order_fields: str,
        order_by: tuple[PageOrder, ...],
    ) -> None:
        with self._lock, self._c:
            inserted = self._c.execute(
                "INSERT OR IGNORE INTO portal_page_specs VALUES (?,?,?,?)",
                (col, spec, filter_fields, order_fields),
            ).rowcount
            if not inserted:
                return
            rows = self._c.execute("SELECT id, body FROM docs WHERE col=?", (col,)).fetchall()
            values = []
            filters = tuple(json.loads(filter_fields))
            for id, body in rows:
                filter_key, sort_key = _page_index_record(json.loads(body), filters, order_by)
                values.append((col, id, spec, filter_key, sort_key))
            self._c.executemany("INSERT INTO portal_page_keys VALUES (?,?,?,?,?)", values)

    def get(self, col, id):
        with self._lock:
            r = self._c.execute("SELECT body FROM docs WHERE col=? AND id=?", (col, id)).fetchone()
        return json.loads(r[0]) if r else None

    def put(self, col, id, doc):
        with self._lock, self._c:
            self._c.execute("INSERT OR REPLACE INTO docs VALUES (?,?,?)", (col, id, json.dumps(doc)))
            self._sync_page_keys(col, id, doc)

    def delete(self, col, id):
        with self._lock, self._c:
            self._c.execute("DELETE FROM docs WHERE col=? AND id=?", (col, id))
            self._sync_page_keys(col, id, None)

    def list(self, col, **equals):
        with self._lock:
            rows = self._c.execute("SELECT body FROM docs WHERE col=?", (col,)).fetchall()
        return [d for d in (json.loads(r[0]) for r in rows) if _match(d, equals)]

    def create(self, col, id, doc):
        with self._lock, self._c:
            cur = self._c.execute("INSERT OR IGNORE INTO docs VALUES (?,?,?)", (col, id, json.dumps(doc)))
            if cur.rowcount == 1:
                self._sync_page_keys(col, id, doc)
            return cur.rowcount == 1

    def supports_atomic_create(self) -> bool:
        return type(self) is SQLiteStore

    def replace(self, col, id, doc, expected_rev):
        with self._lock, self._c:  # the lock serialises threads; the body-equality guard protects against other processes
            r = self._c.execute("SELECT body FROM docs WHERE col=? AND id=?", (col, id)).fetchone()
            if not r or int(json.loads(r[0]).get(REV, 0)) != expected_rev:
                return False
            cur = self._c.execute("UPDATE docs SET body=? WHERE col=? AND id=? AND body=?",
                                  (json.dumps({**doc, REV: expected_rev + 1}), col, id, r[0]))
            if cur.rowcount == 1:
                self._sync_page_keys(col, id, {**doc, REV: expected_rev + 1})
            return cur.rowcount == 1

    def page(
        self,
        col: str,
        *,
        order_by: tuple[PageOrder, ...],
        after: tuple[Any, ...] | None,
        limit: int,
        equals: Mapping[str, Any] | None = None,
    ) -> list[Doc]:
        if not 1 <= limit <= 500:
            raise ValueError("page limit must be between 1 and 500")
        if not order_by:
            raise ValueError("page ordering must not be empty")
        filters = equals or {}
        filter_fields = tuple(sorted(filters))
        spec, filters_json, order_json = page_index_spec(order_by, filter_fields)
        self._ensure_page_index(col, spec, filters_json, order_json, order_by)
        filter_key = encode_filter_key(filter_fields, dict(filters))
        query = (
            "SELECT d.body FROM docs d JOIN portal_page_keys p "
            "ON d.col=p.col AND d.id=p.id "
            "WHERE p.col=? AND p.spec=? AND p.filter_key=?"
        )
        params: list[Any] = [col, spec, filter_key]
        if after is not None:
            query += " AND p.sort_key>?"
            params.append(encode_sort_key(after, order_by))
        query += " ORDER BY p.sort_key LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._c.execute(query, params).fetchall()
        return [json.loads(row[0]) for row in rows]
