"""Trip storage.

- "memory": a dict in the process. Fine for local dev and tests.
- "firestore": Google Cloud Firestore. Use this on Cloud Run, where requests
  can hit different instances and in-memory data would be lost.

A trip is stored as one JSON document:
  {request, swipes[], saved[], destinations[], candidates[], itinerary, created_at}
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from .config import get_settings


class TripStore(Protocol):
    async def create(self, data: dict) -> str: ...
    async def get(self, trip_id: str) -> dict | None: ...
    async def update(self, trip_id: str, fields: dict) -> None: ...
    async def append(self, trip_id: str, field: str, item: Any) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self._trips: dict[str, dict] = {}

    async def create(self, data: dict) -> str:
        trip_id = uuid.uuid4().hex[:8]
        self._trips[trip_id] = {**data, "created_at": datetime.now(UTC).isoformat()}
        return trip_id

    async def get(self, trip_id: str) -> dict | None:
        return self._trips.get(trip_id)

    async def update(self, trip_id: str, fields: dict) -> None:
        self._trips[trip_id].update(fields)

    async def append(self, trip_id: str, field: str, item: Any) -> None:
        self._trips[trip_id].setdefault(field, []).append(item)


class FirestoreStore:
    def __init__(self) -> None:
        from google.cloud import firestore  # imported lazily: not needed locally

        self.COLLECTION = get_settings().trips_collection
        self._db = firestore.AsyncClient()
        self._array_union = firestore.ArrayUnion

    async def create(self, data: dict) -> str:
        trip_id = uuid.uuid4().hex[:8]
        await (
            self._db.collection(self.COLLECTION)
            .document(trip_id)
            .set({**data, "created_at": datetime.now(UTC).isoformat()})
        )
        return trip_id

    async def get(self, trip_id: str) -> dict | None:
        snap = await self._db.collection(self.COLLECTION).document(trip_id).get()
        return snap.to_dict() if snap.exists else None

    async def update(self, trip_id: str, fields: dict) -> None:
        await self._db.collection(self.COLLECTION).document(trip_id).update(fields)

    async def append(self, trip_id: str, field: str, item: Any) -> None:
        await self._db.collection(self.COLLECTION).document(trip_id).update({field: self._array_union([item])})


_store: TripStore | None = None


def get_store() -> TripStore:
    global _store
    if _store is None:
        _store = FirestoreStore() if get_settings().store_backend == "firestore" else MemoryStore()
    return _store
