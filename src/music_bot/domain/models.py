"""Immutable domain DTOs for tracks, downloads, interactions, and recommendations."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True, frozen=True)
class TrackCandidate:
    """Metadata for a search result returned by a music source."""

    source_id: str
    title: str
    artist: str
    duration_sec: int
    thumbnail_url: str | None
    webpage_url: str


@dataclass(slots=True, frozen=True)
class TrackRecord:
    """Persisted track entity with a cached Telegram file_id."""

    id: int
    source_id: str
    title: str
    artist: str
    normalized_key: str
    duration_sec: int
    telegram_file_id: str
    genre: str | None


@dataclass(slots=True, frozen=True)
class DownloadedAudio:
    """Temporary local audio and thumbnail paths ready for Telegram upload."""

    file_path: Path
    thumbnail_path: Path | None
    title: str
    artist: str
    duration_sec: int


@dataclass(slots=True, frozen=True)
class DailyTrackItem:
    """Single item in a user's daily recommendation list."""

    rank: int
    artist: str
    title: str
    genre: str | None
    reason: str
    track_id: int | None = None
    rec_id: int | None = None


@dataclass(slots=True, frozen=True)
class InteractionRecord:
    """User-track interaction record used by the recommendation engine."""

    user_id: int
    track_id: int
    event_type: str
    weight: float
    artist: str
    title: str
    normalized_key: str
    genre: str | None = None
