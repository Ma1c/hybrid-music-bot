"""Protocol contracts for infrastructure clients and recommendation services."""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from music_bot.domain.models import DailyTrackItem, InteractionRecord, TrackCandidate


class MusicSourceClient(Protocol):
    """Abstract music search and audio download client."""

    async def search(self, query: str, limit: int = 5) -> list[TrackCandidate]:
        """Search for tracks without downloading audio."""
        ...

    async def download_mp3(self, video_id: str, output_dir: Path) -> Path:
        """Download and convert the track with given video_id to MP3 in output_dir."""
        ...


class CoverClient(Protocol):
    """Abstract cover art downloader and image processor."""

    async def prepare_covers(
        self,
        url: str | None,
        output_dir: Path,
    ) -> tuple[bytes | None, Path | None]:
        """Download cover art and return (id3_square_jpeg_bytes, telegram_thumbnail_path)."""
        ...


class AudioTagger(Protocol):
    """Abstract MP3 ID3 tagger."""

    async def tag_mp3(
        self,
        file_path: Path,
        title: str,
        artist: str,
        cover_bytes: bytes | None = None,
    ) -> None:
        """Embed metadata and optional cover art into an MP3 file."""
        ...


class RecommenderEngine(Protocol):
    """Abstract hybrid recommendation engine."""

    async def train_local_als(self, all_interactions: Sequence[InteractionRecord]) -> bool:
        """Train or refresh the local collaborative filtering model."""
        ...

    async def generate_for_user(
        self,
        user_id: int,
        user_interactions: Sequence[InteractionRecord],
        limit: int = 5,
    ) -> list[DailyTrackItem]:
        """Generate personalized daily track recommendations for a user."""
        ...
