from __future__ import annotations

import json
import threading
from typing import Any, Mapping

from ..pagination import PageOrder, encode_filter_key, encode_sort_key, order_from_json, page_index_spec
from . import Doc, REV, Store, _MAX_PAGE_INDEX_COMPONENT_BYTES, _match, _page_index_record


class SQLStore(Store):
    """Portable relational dbstore (SQLAlchemy): PostgreSQL/Supabase, Azure SQL / SQL Server, MySQL, SQLite.

    One table of JSON documents keyed by (col, id), so adding a collection never needs a migration.
    """

    def supports_atomic_create(self) -> bool:
        return type(self) is SQLStore

    def __init__(self, url: str) -> None:
        import sqlalchemy as sa  # imported lazily: only needed for this backend

        self._sa = sa
        self._e = sa.create_engine(url, pool_pre_ping=True)
        m = sa.MetaData()
        self._t = sa.Table("portal_docs", m, sa.Column("col", sa.String(64), primary_key=True),
                           sa.Column("id", sa.String(255), primary_key=True), sa.Column("body", sa.UnicodeText, nullable=False))
        self._page_specs = sa.Table(
            "portal_page_specs",
            m,
            sa.Column("col", sa.String(64), primary_key=True),
            sa.Column("spec", sa.String(64), primary_key=True),
            sa.Column("filter_fields", sa.UnicodeText, nullable=False),
            sa.Column("order_fields", sa.UnicodeText, nullable=False),
        )
        self._page_keys = sa.Table(
            "portal_page_keys",
            m,
            sa.Column("col", sa.String(64), primary_key=True),
            sa.Column("spec", sa.String(64), primary_key=True),
            sa.Column("id", sa.String(255), primary_key=True),
            sa.Column("filter_key", sa.LargeBinary(_MAX_PAGE_INDEX_COMPONENT_BYTES), nullable=False),
            sa.Column("sort_key", sa.LargeBinary(_MAX_PAGE_INDEX_COMPONENT_BYTES), nullable=False),
        )
        sa.Index(
            "idx_portal_page_keys_lookup",
            self._page_keys.c.col,
            self._page_keys.c.spec,
            self._page_keys.c.filter_key,
            self._page_keys.c.sort_key,
        )
        m.create_all(self._e)
        self._page_lock = threading.RLock()

    def _sync_page_keys(self, conn, col: str, id: str, doc: Doc | None) -> None:
        sa, keys, specs = self._sa, self._page_keys, self._page_specs
        rows = conn.execute(
            sa.select(specs.c.spec, specs.c.filter_fields, specs.c.order_fields).where(specs.c.col == col)
        ).all()
        for spec, raw_filters, raw_order in rows:
            conn.execute(sa.delete(keys).where(keys.c.col == col, keys.c.spec == spec, keys.c.id == id))
            if doc is None:
                continue
            filters = tuple(json.loads(raw_filters))
            order_by = order_from_json(raw_order)
            filter_key, sort_key = _page_index_record(doc, filters, order_by)
            conn.execute(keys.insert().values(
                col=col, spec=spec, id=id, filter_key=filter_key, sort_key=sort_key
            ))

    def _ensure_page_index(
        self,
        col: str,
        spec: str,
        filter_fields: str,
        order_fields: str,
        order_by: tuple[PageOrder, ...],
    ) -> None:
        sa, specs, keys = self._sa, self._page_specs, self._page_keys
        with self._page_lock:
            with self._e.connect() as conn:
                if conn.execute(
                    sa.select(specs.c.spec).where(specs.c.col == col, specs.c.spec == spec)
                ).first():
                    return
            try:
                with self._e.begin() as conn:
                    conn.execute(specs.insert().values(
                        col=col, spec=spec, filter_fields=filter_fields, order_fields=order_fields
                    ))
                    rows = conn.execute(
                        sa.select(self._t.c.id, self._t.c.body).where(self._t.c.col == col)
                    ).all()
                    filters = tuple(json.loads(filter_fields))
                    values = []
                    for id, body in rows:
                        filter_key, sort_key = _page_index_record(json.loads(body), filters, order_by)
                        values.append({
                            "col": col, "spec": spec, "id": id,
                            "filter_key": filter_key, "sort_key": sort_key,
                        })
                    if values:
                        conn.execute(keys.insert(), values)
            except sa.exc.IntegrityError:
                with self._e.connect() as conn:
                    if not conn.execute(
                        sa.select(specs.c.spec).where(specs.c.col == col, specs.c.spec == spec)
                    ).first():
                        raise

    def get(self, col, id):
        t = self._t
        with self._e.connect() as c:
            r = c.execute(self._sa.select(t.c.body).where(t.c.col == col, t.c.id == id)).first()
        return json.loads(r[0]) if r else None

    def put(self, col, id, doc):
        t, body = self._t, json.dumps(doc)
        with self._e.begin() as c:
            if c.execute(t.update().where(t.c.col == col, t.c.id == id).values(body=body)).rowcount == 0:
                try:
                    with c.begin_nested():
                        c.execute(t.insert().values(col=col, id=id, body=body))
                except self._sa.exc.IntegrityError:  # lost a race with another writer: update instead
                    c.execute(t.update().where(t.c.col == col, t.c.id == id).values(body=body))
            self._sync_page_keys(c, col, id, doc)

    def create(self, col, id, doc):
        try:
            with self._e.begin() as c:
                c.execute(self._t.insert().values(col=col, id=id, body=json.dumps(doc)))
                self._sync_page_keys(c, col, id, doc)
            return True
        except self._sa.exc.IntegrityError:
            return False

    def replace(self, col, id, doc, expected_rev):
        t = self._t
        with self._e.begin() as c:
            raw = c.execute(self._sa.select(t.c.body).where(t.c.col == col, t.c.id == id)).scalar()
            if raw is None or int(json.loads(raw).get(REV, 0)) != expected_rev:
                return False
            # the WHERE on the exact body we read makes this a compare-and-swap on every SQL dialect, with no extra column
            n = c.execute(t.update().where(t.c.col == col, t.c.id == id, t.c.body == raw)
                          .values(body=json.dumps({**doc, REV: expected_rev + 1}))).rowcount
            if n == 1:
                self._sync_page_keys(c, col, id, {**doc, REV: expected_rev + 1})
            return n == 1

    def delete(self, col, id):
        t = self._t
        with self._e.begin() as c:
            c.execute(t.delete().where(t.c.col == col, t.c.id == id))
            self._sync_page_keys(c, col, id, None)

    def list(self, col, **equals):
        t = self._t
        with self._e.connect() as c:
            rows = c.execute(self._sa.select(t.c.body).where(t.c.col == col)).all()
        return [d for d in (json.loads(r[0]) for r in rows) if _match(d, equals)]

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
        sa, t, keys = self._sa, self._t, self._page_keys
        filters = dict(equals or {})
        filter_fields = tuple(sorted(filters))
        spec, filters_json, order_json = page_index_spec(order_by, filter_fields)
        self._ensure_page_index(col, spec, filters_json, order_json, order_by)
        filter_key = encode_filter_key(filter_fields, filters)
        query = (
            sa.select(t.c.body)
            .select_from(t.join(keys, sa.and_(t.c.col == keys.c.col, t.c.id == keys.c.id)))
            .where(keys.c.col == col, keys.c.spec == spec, keys.c.filter_key == filter_key)
        )
        if after is not None:
            query = query.where(keys.c.sort_key > encode_sort_key(after, order_by))
        query = query.order_by(keys.c.sort_key).limit(limit)
        with self._e.connect() as conn:
            rows = conn.execute(query).all()
        return [json.loads(row[0]) for row in rows]
