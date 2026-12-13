"""Application configuration loaded from environment variables / .env."""

from pathlib import Path
from typing import Any

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed application settings validated via pydantic-settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    bot_token: str = Field(..., min_length=1)
    bot_tag: str = Field(default="@MyMusicBot", min_length=1)
    database_url: str = Field(default="sqlite+aiosqlite:///./data/music_bot.db")
    artifacts_dir: Path = Field(default=Path("./artifacts"))

    max_concurrent_downloads: int = Field(default=3, ge=1, le=16)
    max_track_duration_sec: int = Field(default=900, ge=60, le=3600)
    audio_bitrate: int = Field(default=192, ge=64, le=320)
    music_source: str = Field(default="youtube")
    ytdlp_cookies_file: Path | None = Field(default=None)
    search_cache_ttl_sec: int = Field(default=900, ge=60, le=86400)

    daily_recs_hour: int = Field(default=4, ge=0, le=23)
    daily_recs_count: int = Field(default=5, ge=1, le=20)
    required_channel: str | None = Field(default="@plastinkamuzic")
    log_level: str = Field(default="INFO")

    @model_validator(mode="before")
    @classmethod
    def _normalize_init_keys(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k.lower() if isinstance(k, str) else k: v for k, v in data.items()}
        return data

    def model_post_init(self, __context: Any) -> None:
        """Ensure local SQLite parent directory exists when using a file-backed DB."""
        prefix = "sqlite+aiosqlite:///"
        if self.database_url.startswith(prefix):
            raw_path = self.database_url.removeprefix(prefix)
            if raw_path and raw_path != ":memory:" and not raw_path.startswith("file::memory:"):
                db_path = Path(raw_path)
                db_path.parent.mkdir(parents=True, exist_ok=True)
