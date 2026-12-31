from __future__ import annotations

import json
import threading

from . import Doc, REV, Store, _match


class MemoryStore(Store):
    def __init__(self) -> None:
        self._d: dict[str, dict[str, Doc]] = {}
        self._lock = threading.RLock()

    def get(self, col, id):
        with self._lock:
            d = self._d.get(col, {}).get(id)
            return json.loads(json.dumps(d)) if d is not None else None

    def put(self, col, id, doc):
        with self._lock:
            self._d.setdefault(col, {})[id] = json.loads(json.dumps(doc))

    def delete(self, col, id):
        with self._lock:
            self._d.get(col, {}).pop(id, None)

    def list(self, col, **equals):
        with self._lock:
            return [json.loads(json.dumps(d)) for d in self._d.get(col, {}).values() if _match(d, equals)]

    def create(self, col, id, doc):
        with self._lock:
            if id in self._d.get(col, {}):
                return False
            self.put(col, id, doc)
            return True

    def supports_atomic_create(self) -> bool:
        return type(self) is MemoryStore

    def replace(self, col, id, doc, expected_rev):
        with self._lock:
            cur = self._d.get(col, {}).get(id)
            if cur is None or int(cur.get(REV, 0)) != expected_rev:
                return False
            self.put(col, id, {**doc, REV: expected_rev + 1})
            return True
