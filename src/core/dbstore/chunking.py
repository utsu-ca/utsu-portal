from __future__ import annotations

import secrets

from . import Conflict, Doc, Store, _MissingChunk


class ChunkingStore(Store):
    """Wraps any dbstore whose documents have a size cap (Firestore: 1 MiB) by sharding large top-level strings."""

    MARK = "\x00chunked:"

    def __init__(self, inner: Store, max_value: int = 400_000) -> None:
        self.inner, self.max = inner, max_value

    def supports_atomic_create(self) -> bool:
        return type(self) is ChunkingStore and self.inner.supports_atomic_create()

    def _pack(self, col: str, id: str, doc: Doc) -> Doc:
        out, nonce = dict(doc), secrets.token_hex(4)  # unique chunk names per write: a losing writer can never clobber the winner's chunks
        for k, v in doc.items():
            if isinstance(v, str) and len(v) > self.max:
                owner = f"{id}~{nonce}"
                parts = [v[i:i + self.max] for i in range(0, len(v), self.max)]
                for i, part in enumerate(parts):
                    self.inner.put(f"{col}__chunks", f"{owner}.{k}.{i}", {"d": part})
                out[k] = f"{self.MARK}{len(parts)}:{owner}"
        return out

    def _unpack(self, col: str, id: str, doc: Doc | None) -> Doc | None:
        if doc is None:
            return None
        for k, v in list(doc.items()):
            if isinstance(v, str) and v.startswith(self.MARK):
                n, _, owner = v[len(self.MARK):].partition(":")
                parts = []
                for i in range(int(n)):
                    chunk = self.inner.get(f"{col}__chunks", f"{owner}.{k}.{i}")
                    if chunk is None or "d" not in chunk:
                        raise _MissingChunk(f"{col}/{id}: chunk generation changed during read")
                    parts.append(chunk["d"])
                doc[k] = "".join(parts)
        return doc

    def _drop_doc(self, col: str, old: Doc | None) -> None:
        for k, v in (old or {}).items():
            if isinstance(v, str) and v.startswith(self.MARK):
                n, _, owner = v[len(self.MARK):].partition(":")
                for i in range(int(n)):
                    self.inner.delete(f"{col}__chunks", f"{owner}.{k}.{i}")

    def get(self, col, id):
        for _ in range(3):
            doc = self.inner.get(col, id)
            try:
                return self._unpack(col, id, doc)
            except _MissingChunk as exc:
                latest = self.inner.get(col, id)
                if latest is None:
                    return None
                if latest == doc:
                    raise Conflict(f"{col}/{id}: chunk data is missing") from exc
        raise Conflict(f"{col}/{id}: document changed repeatedly while reading chunks")

    def put(self, col, id, doc):
        old = self.inner.get(col, id)
        self.inner.put(col, id, self._pack(col, id, doc))
        self._drop_doc(col, old)

    def delete(self, col, id):
        old = self.inner.get(col, id)
        self.inner.delete(col, id)
        self._drop_doc(col, old)

    def list(self, col, **equals):
        for _ in range(3):
            docs = self.inner.list(col, **equals)
            try:
                return [self._unpack(col, "", d) for d in docs]
            except _MissingChunk:
                continue
        raise Conflict(f"{col}: documents changed repeatedly while reading chunks")

    def page(self, col, *, order_by, after, limit, equals=None):
        for _ in range(3):
            docs = self.inner.page(
                col, order_by=order_by, after=after, limit=limit, equals=equals
            )
            try:
                return [self._unpack(col, "", doc) for doc in docs]
            except _MissingChunk:
                continue
        raise Conflict(f"{col}: documents changed repeatedly while reading chunks")

    def create(self, col, id, doc):
        if self.inner.get(col, id) is not None:
            return False
        packed = self._pack(col, id, doc)
        if self.inner.create(col, id, packed):
            return True
        self._drop_doc(col, packed)
        return False

    def replace(self, col, id, doc, expected_rev):
        old, packed = self.inner.get(col, id), self._pack(col, id, doc)
        if old is not None and self.inner.replace(col, id, packed, expected_rev):
            self._drop_doc(col, old)
            return True
        self._drop_doc(col, packed)
        return False
