"""Bounded thread-safe in-memory LRU cache for decrypted thumbnails & evidence crops."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import threading
from typing import Any


class ThumbCache:
    """Thread-safe LRU cache holding serialized JPEG thumbnails + ETags up to a byte cap."""

    def __init__(self, max_bytes: int = 64 * 1024 * 1024) -> None:
        self._lock = threading.Lock()
        self._max_bytes = max(0, int(max_bytes))
        self._used_bytes = 0
        # key -> (person_id, detection_id, jpeg_bytes, etag)
        self._entries: OrderedDict[tuple[Any, ...], tuple[int | None, int | None, bytes, str]] = OrderedDict()

    @property
    def used_bytes(self) -> int:
        with self._lock:
            return self._used_bytes

    def entry_count(self) -> int:
        with self._lock:
            return len(self._entries)

    def configure_mb(self, max_mb: int | float) -> None:
        limit = max(0, int(float(max_mb) * 1024 * 1024))
        with self._lock:
            self._max_bytes = limit
            while self._used_bytes > self._max_bytes and self._entries:
                _, (_, _, blob, _) = self._entries.popitem(last=False)
                self._used_bytes -= len(blob)

    def get(self, key: tuple[Any, ...]) -> tuple[bytes, str] | None:
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                return None
            self._entries.move_to_end(key, last=True)
            _, _, blob, etag = item
            return blob, etag

    def put(
        self,
        key: tuple[Any, ...],
        jpeg_bytes: bytes,
        *,
        person_id: int | None = None,
        detection_id: int | None = None,
        max_mb: int | float | None = None,
    ) -> str:
        etag = f'"{hashlib.sha256(jpeg_bytes).hexdigest()[:16]}"'
        size = len(jpeg_bytes)
        with self._lock:
            if max_mb is not None:
                self._max_bytes = max(0, int(float(max_mb) * 1024 * 1024))
            if self._max_bytes <= 0 or size > self._max_bytes:
                return etag
            prev = self._entries.pop(key, None)
            if prev is not None:
                self._used_bytes -= len(prev[2])
            while self._used_bytes + size > self._max_bytes and self._entries:
                _, (_, _, old_blob, _) = self._entries.popitem(last=False)
                self._used_bytes -= len(old_blob)
            self._entries[key] = (
                int(person_id) if person_id is not None else None,
                int(detection_id) if detection_id is not None else None,
                jpeg_bytes,
                etag,
            )
            self._used_bytes += size
        return etag

    def evict_person(self, person_id: int) -> int:
        pid = int(person_id)
        removed = 0
        with self._lock:
            for k in [k for k, v in self._entries.items() if v[0] == pid]:
                item = self._entries.pop(k, None)
                if item is not None:
                    self._used_bytes -= len(item[2])
                    removed += 1
        return removed

    def evict_detection(self, detection_id: int) -> int:
        did = int(detection_id)
        removed = 0
        with self._lock:
            for k in [k for k, v in self._entries.items() if v[1] == did]:
                item = self._entries.pop(k, None)
                if item is not None:
                    self._used_bytes -= len(item[2])
                    removed += 1
        return removed

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._used_bytes = 0


_global_thumb_cache = ThumbCache()


def get_thumb_cache() -> ThumbCache:
    return _global_thumb_cache


def etag_matches(if_none_match: str | None, current_etag: str) -> bool:
    if not if_none_match:
        return False
    raw = if_none_match.strip()
    if raw == "*":
        return True
    norm_target = current_etag.removeprefix("W/").strip()
    for part in raw.split(","):
        candidate = part.strip().removeprefix("W/").strip()
        if candidate == norm_target:
            return True
    return False
