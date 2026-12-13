"""Composition root: wire config, SQLite WAL DB, services, APScheduler, and aiogram."""

import asyncio
import contextlib
import logging

import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from music_bot.bot.handlers import inline, recommendations, search, start
from music_bot.bot.middlewares import (
    DbSessionMiddleware,
    SubscriptionMiddleware,
    ThrottlingMiddleware,
    UserRegistrationMiddleware,
)
from music_bot.config import Settings
from music_bot.infrastructure.audio_tagger import MutagenAudioTagger
from music_bot.infrastructure.cover_client import CoverArtClient
from music_bot.infrastructure.database import create_engine_and_sessionmaker, init_db
from music_bot.infrastructure.youtube_client import YouTubeMusicClient
from music_bot.services.music_service import MusicService
from music_bot.services.recommender import HybridRecommenderService
from music_bot.services.search_cache import SearchCache


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )


async def run_bot() -> None:
    """Initialize all dependencies and run Telegram Long Polling."""
    settings = Settings()  # type: ignore[call-arg]
    _configure_logging(settings.log_level)
    logger = logging.getLogger("music_bot.main")

    engine, session_factory = create_engine_and_sessionmaker(settings.database_url)
    await init_db(engine)

    http_session = aiohttp.ClientSession()
    youtube_client = YouTubeMusicClient(
        max_track_duration_sec=settings.max_track_duration_sec,
        audio_bitrate=settings.audio_bitrate,
        cookies_file=settings.ytdlp_cookies_file,
        music_source=settings.music_source,
    )
    cover_client = CoverArtClient(session=http_session)
    audio_tagger = MutagenAudioTagger(bot_tag=settings.bot_tag)
    search_cache = SearchCache(ttl_sec=settings.search_cache_ttl_sec)

    music_service = MusicService(
        youtube_client=youtube_client,
        cover_client=cover_client,
        audio_tagger=audio_tagger,
        search_cache=search_cache,
        max_concurrent_downloads=settings.max_concurrent_downloads,
        bot_tag=settings.bot_tag,
    )
    recommender = HybridRecommenderService(
        artifacts_dir=settings.artifacts_dir,
        daily_recs_count=settings.daily_recs_count,
    )

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        recommender.refresh_all_daily_recommendations,
        trigger=CronTrigger(hour=settings.daily_recs_hour, minute=0),
        args=[session_factory],
        id="daily_recs_refresh",
        replace_existing=True,
    )
    scheduler.start()

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()

    db_mw = DbSessionMiddleware(session_factory)
    user_mw = UserRegistrationMiddleware()
    sub_mw = SubscriptionMiddleware(settings.required_channel)
    throttle_mw = ThrottlingMiddleware(interval_sec=1.0)

    dp.message.outer_middleware(db_mw)
    dp.callback_query.outer_middleware(db_mw)
    dp.inline_query.outer_middleware(db_mw)
    dp.chosen_inline_result.outer_middleware(db_mw)
    dp.message.outer_middleware(user_mw)
    dp.callback_query.outer_middleware(user_mw)
    dp.inline_query.outer_middleware(user_mw)
    dp.chosen_inline_result.outer_middleware(user_mw)
    dp.message.middleware(sub_mw)
    dp.callback_query.middleware(sub_mw)
    dp.message.middleware(throttle_mw)

    dp.include_router(start.router)
    dp.include_router(inline.router)
    dp.include_router(recommendations.router)
    dp.include_router(search.router)

    logger.info("Starting Music Bot in Long Polling mode (BOT_TAG=%s)...", settings.bot_tag)
    try:
        await dp.start_polling(
            bot,
            music_service=music_service,
            recommender=recommender,
            required_channel=settings.required_channel,
        )
    finally:
        logger.info("Shutting down Music Bot...")
        scheduler.shutdown(wait=False)
        await http_session.close()
        await bot.session.close()
        await engine.dispose()


def main() -> None:
    """Synchronous CLI entry point."""
    with contextlib.suppress(KeyboardInterrupt, SystemExit):
        asyncio.run(run_bot())


if __name__ == "__main__":
    main()
