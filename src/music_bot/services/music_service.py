"""Music search, concurrency-limited download, tagging, and DB caching service."""

import asyncio
import logging
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from music_bot.domain.interfaces import AudioTagger, CoverClient, MusicSourceClient
from music_bot.domain.models import DownloadedAudio, TrackCandidate, TrackRecord
from music_bot.infrastructure.database import InteractionType
from music_bot.infrastructure.repositories import InteractionRepository, TrackRepository
from music_bot.services.search_cache import SearchCache
from music_bot.utils.text import make_normalized_key

logger = logging.getLogger(__name__)


class MusicService:
    """Orchestrates track search, zero-disk-storage downloads, ID3 tagging, and file_id cache."""

    def __init__(
        self,
        youtube_client: MusicSourceClient,
        cover_client: CoverClient,
        audio_tagger: AudioTagger,
        search_cache: SearchCache,
        max_concurrent_downloads: int = 3,
        bot_tag: str = "",
    ) -> None:
        self._youtube = youtube_client
        self._cover = cover_client
        self._tagger = audio_tagger
        self._search_cache = search_cache
        self._semaphore = asyncio.Semaphore(max_concurrent_downloads)
        self._bot_tag = bot_tag

    @property
    def bot_tag(self) -> str:
        """Return configured bot tag for audio metadata and captions."""
        return self._bot_tag

    async def search_tracks(self, query: str, limit: int = 5) -> list[TrackCandidate]:
        """Search YouTube Music and store results in the in-memory TTL cache."""
        candidates = await self._youtube.search(query, limit=limit)
        if candidates:
            self._search_cache.put_many(candidates)
        return candidates

    def get_cached_candidate(self, source_id: str) -> TrackCandidate | None:
        """Retrieve a search candidate from the TTL cache by video_id."""
        return self._search_cache.get(source_id)

    async def get_cached_track(
        self,
        session: AsyncSession,
        source_id: str,
    ) -> TrackRecord | None:
        """Look up a previously uploaded track by YouTube video_id."""
        return await TrackRepository(session).get_by_source_id(source_id)

    async def get_track_by_id(
        self,
        session: AsyncSession,
        track_id: int,
    ) -> TrackRecord | None:
        """Look up a cached track by internal primary key."""
        return await TrackRepository(session).get_by_id(track_id)

    @asynccontextmanager
    async def prepare_download(self, candidate: TrackCandidate) -> AsyncIterator[DownloadedAudio]:
        """Download, cover-crop, and ID3-tag an MP3 inside a guaranteed-cleaned temp dir."""
        async with self._semaphore:
            tmp_dir = tempfile.TemporaryDirectory(prefix="music_bot_")
            try:
                tmp_path = Path(tmp_dir.name)
                mp3_path, (cover_bytes, thumb_path) = await asyncio.gather(
                    self._youtube.download_mp3(candidate.source_id, tmp_path),
                    self._cover.prepare_covers(candidate.thumbnail_url, tmp_path),
                )
                await self._tagger.tag_mp3(
                    file_path=mp3_path,
                    title=candidate.title,
                    artist=candidate.artist,
                    cover_bytes=cover_bytes,
                )
                telegram_title = (
                    f"{candidate.title} | {self._bot_tag}" if self._bot_tag else candidate.title
                )
                yield DownloadedAudio(
                    file_path=mp3_path,
                    thumbnail_path=thumb_path,
                    title=telegram_title,
                    artist=candidate.artist,
                    duration_sec=candidate.duration_sec,
                )
            finally:
                await asyncio.to_thread(tmp_dir.cleanup)

    async def save_downloaded_track(
        self,
        session: AsyncSession,
        user_id: int,
        candidate: TrackCandidate,
        telegram_file_id: str,
        genre: str | None = None,
    ) -> TrackRecord:
        """Persist a newly sent track's file_id and log a download interaction."""
        normalized_key = make_normalized_key(candidate.artist, candidate.title)
        track = await TrackRepository(session).create(
            source_id=candidate.source_id,
            title=candidate.title,
            artist=candidate.artist,
            normalized_key=normalized_key,
            duration_sec=candidate.duration_sec,
            telegram_file_id=telegram_file_id,
            genre=genre,
        )
        await InteractionRepository(session).add_interaction(
            user_id=user_id,
            track_id=track.id,
            event_type=InteractionType.DOWNLOAD,
        )
        return track

    async def record_interaction(
        self,
        session: AsyncSession,
        user_id: int,
        track_id: int,
        event_type: InteractionType,
    ) -> None:
        """Record a download, like, or dislike interaction."""
        await InteractionRepository(session).add_interaction(
            user_id=user_id,
            track_id=track_id,
            event_type=event_type,
        )

    async def resolve_daily_candidate(self, artist: str, title: str) -> TrackCandidate | None:
        """Find the best YouTube Music match for a recommended (artist, title) pair."""
        query = f"{artist} - {title}".strip(" -")
        results = await self._youtube.search(query, limit=1)
        if not results:
            return None
        self._search_cache.put_many(results)
        return results[0]
