"""In-memory TTL cache for YouTube Music search candidates."""

import threading
import time

from music_bot.domain.models import TrackCandidate


class SearchCache:
    """Thread-safe in-memory TTL cache mapping source_id -> TrackCandidate."""

    def __init__(self, ttl_sec: int = 900) -> None:
        self._ttl_sec = ttl_sec
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, TrackCandidate]] = {}

    def put_many(self, candidates: list[TrackCandidate]) -> None:
        """Store multiple track candidates with a fresh expiration timestamp."""
        expires_at = time.monotonic() + self._ttl_sec
        with self._lock:
            self._prune_expired_locked()
            for candidate in candidates:
                self._items[candidate.source_id] = (expires_at, candidate)

    def get(self, source_id: str) -> TrackCandidate | None:
        """Retrieve a non-expired candidate by source_id, or None."""
        now = time.monotonic()
        with self._lock:
            entry = self._items.get(source_id)
            if entry is None:
                return None
            expires_at, candidate = entry
            if now >= expires_at:
                del self._items[source_id]
                return None
            return candidate

    def _prune_expired_locked(self) -> None:
        now = time.monotonic()
        expired_keys = [k for k, (exp, _) in self._items.items() if now >= exp]
        for key in expired_keys:
            del self._items[key]
