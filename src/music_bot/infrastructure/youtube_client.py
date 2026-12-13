"""Non-blocking music search (ytmusicapi/SoundCloud) and MP3 download client (yt-dlp)."""

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

import requests
import yt_dlp
from ytmusicapi import YTMusic

from music_bot.domain.models import TrackCandidate
from music_bot.utils.text import clean_track_metadata

logger = logging.getLogger(__name__)


def _split_artist_title(raw_title: str, fallback_artist: str | None) -> tuple[str, str]:
    """Extract (artist, title) from a video/track title if needed."""
    for sep in (" - ", " — ", " – "):
        if sep in raw_title:
            left, right = raw_title.split(sep, 1)
            artist = clean_track_metadata(left)
            title = clean_track_metadata(right)
            if artist and title:
                return artist, title
    artist_clean = clean_track_metadata(fallback_artist or "") or "Unknown Artist"
    title_clean = clean_track_metadata(raw_title) or raw_title.strip()
    return artist_clean, title_clean


class YouTubeMusicClient:
    """Fast music search via ytmusicapi/SoundCloud with yt-dlp fallback and MP3 download."""

    def __init__(
        self,
        max_track_duration_sec: int = 900,
        audio_bitrate: int = 192,
        cookies_file: Path | None = None,
        music_source: str = "youtube",
    ) -> None:
        self._max_duration_sec = max_track_duration_sec
        self._audio_bitrate = audio_bitrate
        self._cookies_file = cookies_file
        self._music_source = music_source.lower().strip()
        self._ytmusic: YTMusic | None = None
        self._http_session: requests.Session | None = None
        self._url_cache: dict[str, str] = {}

    def _get_ytmusic(self) -> YTMusic:
        if self._ytmusic is None:
            session = requests.Session()
            self._http_session = session
            self._ytmusic = YTMusic(requests_session=session)
        return self._ytmusic

    async def search(self, query: str, limit: int = 5) -> list[TrackCandidate]:
        """Search for tracks without downloading audio."""
        return await asyncio.to_thread(self._search_sync, query, limit)

    async def download_mp3(self, video_id: str, output_dir: Path) -> Path:
        """Download audio for video_id/track_url and convert to MP3 in output_dir."""
        return await asyncio.to_thread(self._download_sync, video_id, output_dir)

    def _search_sync(self, query: str, limit: int) -> list[TrackCandidate]:
        t0 = time.perf_counter()
        if self._music_source == "soundcloud":
            results = self._search_ytdlp_sync(query, limit, prefix="scsearch")
            logger.info(
                "SoundCloud search for %r -> %d tracks in %.2fs",
                query,
                len(results),
                time.perf_counter() - t0,
            )
            return results

        candidates = self._search_ytmusic_sync(query, limit)
        if candidates:
            logger.info(
                "ytmusicapi search for %r -> %d tracks in %.2fs",
                query,
                len(candidates),
                time.perf_counter() - t0,
            )
            return candidates

        candidates = self._search_ytdlp_sync(query, limit, prefix="ytsearch")
        logger.info(
            "yt-dlp fallback search for %r -> %d tracks in %.2fs",
            query,
            len(candidates),
            time.perf_counter() - t0,
        )
        return candidates

    def _search_ytmusic_sync(self, query: str, limit: int) -> list[TrackCandidate]:
        try:
            ytm = self._get_ytmusic()
            if self._http_session is not None:
                # Enforce short timeout on requests so throttled endpoints fail fast
                original_request = self._http_session.request

                def _timed_request(method: str, url: str, **kwargs: Any) -> requests.Response:
                    kwargs.setdefault("timeout", 4.0)
                    return original_request(method, url, **kwargs)

                self._http_session.request = _timed_request  # type: ignore[method-assign]
                try:
                    items = ytm.search(query, filter="songs", limit=limit + 5)
                finally:
                    self._http_session.request = original_request  # type: ignore[method-assign]
            else:
                items = ytm.search(query, filter="songs", limit=limit + 5)
        except Exception as exc:
            logger.warning("ytmusicapi search failed, falling back to yt-dlp: %s", exc)
            return []

        candidates: list[TrackCandidate] = []
        seen_ids: set[str] = set()
        for item in items:
            video_id = item.get("videoId")
            duration_sec = item.get("duration_seconds")
            if not video_id or video_id in seen_ids or duration_sec is None:
                continue

            duration_int = int(duration_sec)
            if duration_int <= 0 or duration_int > self._max_duration_sec:
                continue

            raw_title = str(item.get("title") or "").strip()
            if not raw_title:
                continue

            artists_list = item.get("artists") or []
            artist_names = [
                str(a.get("name")).strip()
                for a in artists_list
                if isinstance(a, dict) and a.get("name")
            ]
            artist = clean_track_metadata(", ".join(artist_names)) or "Unknown Artist"
            title = clean_track_metadata(raw_title) or raw_title

            thumbs = item.get("thumbnails") or []
            thumb_url = thumbs[-1].get("url") if thumbs and isinstance(thumbs[-1], dict) else None
            if not thumb_url:
                thumb_url = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

            seen_ids.add(str(video_id))
            candidates.append(
                TrackCandidate(
                    source_id=str(video_id),
                    title=title,
                    artist=artist,
                    duration_sec=duration_int,
                    thumbnail_url=str(thumb_url),
                    webpage_url=f"https://music.youtube.com/watch?v={video_id}",
                )
            )
            if len(candidates) >= limit:
                break

        return candidates

    def _search_ytdlp_sync(
        self,
        query: str,
        limit: int,
        prefix: str = "ytsearch",
    ) -> list[TrackCandidate]:
        fetch_count = limit + 3
        ydl_opts: dict[str, Any] = {
            "extract_flat": True,
            "skip_download": True,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "ignoreerrors": True,
            "socket_timeout": 8,
            "source_address": "0.0.0.0",
        }
        if self._cookies_file and self._cookies_file.exists():
            ydl_opts["cookiefile"] = str(self._cookies_file)

        search_expr = f"{prefix}{fetch_count}:{query}"
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(search_expr, download=False)

        if not info or "entries" not in info:
            return []

        candidates: list[TrackCandidate] = []
        for entry in info["entries"]:
            if not entry or entry.get("is_live"):
                continue

            raw_id = entry.get("id")
            duration = entry.get("duration")
            if not raw_id or duration is None:
                continue

            duration_int = int(duration)
            if duration_int <= 0 or duration_int > self._max_duration_sec:
                continue

            raw_title = str(entry.get("title") or "").strip()
            if not raw_title:
                continue

            explicit_artist = entry.get("artist") or entry.get("creator")
            if explicit_artist:
                artist = clean_track_metadata(str(explicit_artist))
                title = clean_track_metadata(raw_title)
            else:
                fallback = entry.get("uploader") or entry.get("channel")
                artist, title = _split_artist_title(raw_title, str(fallback) if fallback else None)

            thumb = entry.get("thumbnail")
            if not thumb and isinstance(entry.get("thumbnails"), list) and entry["thumbnails"]:
                thumb = entry["thumbnails"][-1].get("url")
            if not thumb and prefix == "ytsearch":
                thumb = f"https://i.ytimg.com/vi/{raw_id}/hqdefault.jpg"

            webpage_url = str(
                entry.get("webpage_url")
                or entry.get("url")
                or f"https://www.youtube.com/watch?v={raw_id}"
            )
            sc_id_str = f"sc_{raw_id}"
            source_id = sc_id_str if prefix == "scsearch" and len(sc_id_str) <= 32 else str(raw_id)
            self._url_cache[source_id] = webpage_url

            candidates.append(
                TrackCandidate(
                    source_id=source_id,
                    title=title,
                    artist=artist,
                    duration_sec=duration_int,
                    thumbnail_url=str(thumb) if thumb else None,
                    webpage_url=webpage_url,
                )
            )
            if len(candidates) >= limit:
                break

        return candidates

    def _download_sync(self, video_id: str, output_dir: Path) -> Path:
        t0 = time.perf_counter()
        if video_id.startswith("sc_"):
            sc_id = video_id.removeprefix("sc_")
            url = self._url_cache.get(video_id, f"https://api.soundcloud.com/tracks/{sc_id}")
        else:
            url = f"https://www.youtube.com/watch?v={video_id}"

        outtmpl = str(output_dir / "%(id)s.%(ext)s")
        ydl_opts: dict[str, Any] = {
            "format": "bestaudio[ext=m4a][abr<=192]/bestaudio[abr<=192]/bestaudio/best",
            "outtmpl": outtmpl,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "concurrent_fragment_downloads": 4,
            "socket_timeout": 10,
            "retries": 2,
            "fragment_retries": 2,
            "source_address": "0.0.0.0",
            "postprocessor_args": {"ffmpeg": ["-threads", "0"]},
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": str(self._audio_bitrate),
                }
            ],
        }
        if self._cookies_file and self._cookies_file.exists():
            ydl_opts["cookiefile"] = str(self._cookies_file)

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])

        logger.info("Downloaded & converted %s in %.2fs", video_id, time.perf_counter() - t0)

        clean_id = video_id.removeprefix("sc_")
        expected = output_dir / f"{clean_id}.mp3"
        if expected.exists():
            return expected

        mp3_files = list(output_dir.glob("*.mp3"))
        if mp3_files:
            return mp3_files[0]

        msg = f"Expected MP3 file for video_id={video_id} was not produced in {output_dir}"
        raise FileNotFoundError(msg)
