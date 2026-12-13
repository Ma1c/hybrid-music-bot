"""Handlers for Telegram Inline Mode (@bot query)."""

import asyncio
import html
import logging

from aiogram import Bot, Router
from aiogram.enums import ParseMode
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResult,
    InlineQueryResultArticle,
    InlineQueryResultCachedAudio,
    InlineQueryResultsButton,
    InputTextMessageContent,
)
from sqlalchemy.ext.asyncio import AsyncSession

from music_bot.infrastructure.repositories import TrackRepository
from music_bot.services.music_service import MusicService
from music_bot.utils.text import format_duration, normalize_text

logger = logging.getLogger(__name__)

router = Router(name="inline")


@router.inline_query()
async def handle_inline_query(
    inline_query: InlineQuery,
    bot: Bot,
    session: AsyncSession,
    music_service: MusicService,
) -> None:
    """Return cached audio tracks directly and YouTube candidates as inline articles."""
    raw_query = inline_query.query.strip()
    norm_query = normalize_text(raw_query)

    bot_info = await bot.me()
    bot_username = bot_info.username or ""

    track_repo = TrackRepository(session)
    cached_tracks = await track_repo.search_by_query(norm_query, limit=10)

    results: list[InlineQueryResult] = []
    seen_source_ids: set[str] = set()
    caption = music_service.bot_tag or None

    for track in cached_tracks:
        seen_source_ids.add(track.source_id)
        results.append(
            InlineQueryResultCachedAudio(
                id=f"c:{track.id}",
                audio_file_id=track.telegram_file_id,
                caption=caption,
            )
        )

    if len(results) < 10 and len(raw_query) >= 2:
        try:
            candidates = await asyncio.wait_for(
                music_service.search_tracks(raw_query, limit=10),
                timeout=6.0,
            )
        except TimeoutError:
            logger.warning("Inline YouTube search timed out for %r", raw_query)
            candidates = []
        except Exception as exc:
            logger.warning("Inline YouTube search failed for %r: %s", raw_query, exc)
            candidates = []

        for candidate in candidates:
            if candidate.source_id in seen_source_ids:
                continue
            seen_source_ids.add(candidate.source_id)

            dur = format_duration(candidate.duration_sec)
            deep_link = f"https://t.me/{bot_username}?start=dl_{candidate.source_id}"
            reply_markup = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="⬇️ Скачать MP3 в боте", url=deep_link)]
                ]
            )
            msg_text = (
                f"🎵 <b>{html.escape(candidate.artist)} — {html.escape(candidate.title)}</b> "
                f"[{dur}]\nНажмите кнопку ниже, чтобы скачать MP3:"
            )
            results.append(
                InlineQueryResultArticle(
                    id=f"y:{candidate.source_id}",
                    title=f"{candidate.artist} - {candidate.title}",
                    description=f"⏱ {dur} • Скачать MP3 через {music_service.bot_tag}",
                    thumbnail_url=candidate.thumbnail_url,
                    input_message_content=InputTextMessageContent(
                        message_text=msg_text,
                        parse_mode=ParseMode.HTML,
                    ),
                    reply_markup=reply_markup,
                )
            )
            if len(results) >= 10:
                break

    button = InlineQueryResultsButton(
        text="🎧 Открыть поиск в боте",
        start_parameter="inline",
    )
    await inline_query.answer(
        results=results,
        button=button,
        cache_time=30,
        is_personal=True,
    )
