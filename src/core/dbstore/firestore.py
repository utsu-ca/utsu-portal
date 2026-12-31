from __future__ import annotations

from typing import Any, Mapping

from ..pagination import PageOrder, firestore_order_field, order_from_json, page_field_value, page_index_spec
from . import Doc, REV, Store


class FirestoreStore(Store):
    """Firestore adapter (requires `google-cloud-firestore`, imported lazily)."""

    def supports_atomic_create(self) -> bool:
        return type(self) is FirestoreStore

    def __init__(self, client=None) -> None:
        if client is None:
            from google.cloud import firestore  # type: ignore

            client = firestore.Client()
        self._db = client

    @staticmethod
    def _public_doc(doc: Doc | None) -> Doc | None:
        if doc is None:
            return None
        return {key: value for key, value in doc.items() if not key.startswith("_page_sort_")}

    def _active_page_orders(self, col: str) -> tuple[PageOrder, ...]:
        orders: dict[tuple[str, type, bool, bool], PageOrder] = {}
        specs = self._db.collection("_portal_page_specs").where("col", "==", col).stream()
        for spec in specs:
            for order in order_from_json(spec.get("order_fields")):
                orders[(order.field, order.value_type, order.descending, order.casefold)] = order
        return tuple(orders.values())

    def _with_page_fields(self, col: str, doc: Doc) -> Doc:
        result = dict(doc)
        for order in self._active_page_orders(col):
            if order.casefold:
                value = page_field_value(doc, order.field)
                if isinstance(value, str):
                    result[firestore_order_field(order)] = value.casefold()
        return result

    def _ensure_casefold_fields(self, col: str, order_by: tuple[PageOrder, ...]) -> None:
        fields = {firestore_order_field(order): order for order in order_by if order.casefold}
        for alias, order in fields.items():
            state_id = f"{col}:{alias}"
            state = self._db.collection("_portal_page_state").document(state_id)
            if state.get().exists:
                continue
            batch = self._db.batch()
            pending = 0
            for snapshot in self._db.collection(col).stream():
                doc = snapshot.to_dict() or {}
                value = page_field_value(doc, order.field)
                if not isinstance(value, str) or doc.get(alias) == value.casefold():
                    continue
                batch.update(snapshot.reference, {alias: value.casefold()})
                pending += 1
                if pending == 450:
                    batch.commit()
                    batch = self._db.batch()
                    pending = 0
            if pending:
                batch.commit()
            state.set({"done": True})

    def get(self, col, id):
        s = self._db.collection(col).document(id).get()
        return self._public_doc(s.to_dict()) if s.exists else None

    def put(self, col, id, doc):
        self._db.collection(col).document(id).set(self._with_page_fields(col, doc))

    def delete(self, col, id):
        self._db.collection(col).document(id).delete()

    def list(self, col, **equals):
        q = self._db.collection(col)
        for k, v in equals.items():
            q = q.where(k, "==", v)
        return [self._public_doc(s.to_dict()) or {} for s in q.stream()]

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
        filters = dict(equals or {})
        spec, filters_json, order_json = page_index_spec(order_by, tuple(sorted(filters)))
        self._db.collection("_portal_page_specs").document(f"{col}:{spec}").set(
            {"col": col, "spec": spec, "filter_fields": filters_json, "order_fields": order_json},
            merge=True,
        )
        self._ensure_casefold_fields(col, order_by)
        query = self._db.collection(col)
        for field, value in filters.items():
            query = query.where(field, "==", value)
        for order in order_by:
            direction = "DESCENDING" if order.descending else "ASCENDING"
            query = query.order_by(firestore_order_field(order), direction=direction)
        if after is not None:
            query = query.start_after({
                firestore_order_field(order): value for order, value in zip(order_by, after)
            })
        return [
            self._public_doc(snapshot.to_dict()) or {}
            for snapshot in query.limit(limit).stream()
        ]

    def create(self, col, id, doc):
        from google.api_core.exceptions import AlreadyExists  # type: ignore

        try:
            self._db.collection(col).document(id).create(self._with_page_fields(col, doc))
            return True
        except AlreadyExists:
            return False

    def replace(self, col, id, doc, expected_rev):
        from google.cloud import firestore  # type: ignore

        ref = self._db.collection(col).document(id)
        updated = self._with_page_fields(col, {**doc, REV: expected_rev + 1})

        @firestore.transactional
        def txn(t) -> bool:
            snap = ref.get(transaction=t)
            if not snap.exists or int((snap.to_dict() or {}).get(REV, 0)) != expected_rev:
                return False
            t.set(ref, updated)
            return True

        return txn(self._db.transaction())
