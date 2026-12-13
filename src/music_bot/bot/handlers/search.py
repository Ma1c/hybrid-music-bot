"""Handlers for text music search and TrackSelectCB inline selection."""

import html
import logging
from datetime import date

from aiogram import F, Router
from aiogram.types import CallbackQuery, FSInputFile, Message
from sqlalchemy.ext.asyncio import AsyncSession

from music_bot.bot.callbacks import TrackSelectCB
from music_bot.bot.keyboards import (
    MAIN_DAILY_BTN,
    build_reaction_keyboard,
    build_search_keyboard,
)
from music_bot.infrastructure.database import InteractionType
from music_bot.infrastructure.repositories import DailyRecRepository
from music_bot.services.music_service import MusicService

logger = logging.getLogger(__name__)

router = Router(name="search")


@router.message(F.text, ~F.text.startswith("/"), F.text != MAIN_DAILY_BTN)
async def handle_text_search(message: Message, music_service: MusicService) -> None:
    """Search YouTube Music for the user's text query and show up to 5 inline results."""
    query = (message.text or "").strip()
    if len(query) < 2:
        await message.answer("Напиши хотя бы 2 символа для поиска трека.")
        return

    status_msg = await message.answer("🔎 Ищу треки...")
    try:
        candidates = await music_service.search_tracks(query, limit=10)
    except Exception as exc:
        logger.exception("Search failed for query=%r: %s", query, exc)
        await status_msg.edit_text("❌ Не удалось выполнить поиск. Попробуй позже.")
        return

    if not candidates:
        await status_msg.edit_text("Ничего не найдено 😔 Попробуй уточнить запрос.")
        return

    await status_msg.edit_text(
        f"🎵 Результаты по запросу <b>{html.escape(query)}</b>:",
        reply_markup=build_search_keyboard(candidates),
    )


@router.callback_query(TrackSelectCB.filter())
async def handle_track_select(
    callback: CallbackQuery,
    callback_data: TrackSelectCB,
    session: AsyncSession,
    music_service: MusicService,
) -> None:
    """Deliver cached audio by file_id or download, tag, send, and cache."""
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    user_id = callback.from_user.id
    video_id = callback_data.video_id

    cached = await music_service.get_cached_track(session, video_id)
    if cached is not None:
        await callback.answer()
        await callback.message.answer_audio(
            audio=cached.telegram_file_id,
            caption=music_service.bot_tag or None,
            reply_markup=build_reaction_keyboard(cached.id),
        )
        await music_service.record_interaction(
            session=session,
            user_id=user_id,
            track_id=cached.id,
            event_type=InteractionType.DOWNLOAD,
        )
        await DailyRecRepository(session).invalidate_for_user_date(user_id, date.today())
        return

    candidate = music_service.get_cached_candidate(video_id)
    if candidate is None:
        await callback.answer(
            "⏱ Результаты поиска устарели. Отправь запрос еще раз.",
            show_alert=True,
        )
        return

    await callback.answer("⏳ Загружаю трек...")
    status_msg = await callback.message.answer(
        f"⏳ Скачиваю: <b>{html.escape(candidate.artist)} - {html.escape(candidate.title)}</b>..."
    )

    try:
        async with music_service.prepare_download(candidate) as downloaded:
            thumb = FSInputFile(downloaded.thumbnail_path) if downloaded.thumbnail_path else None
            sent_msg = await callback.message.answer_audio(
                audio=FSInputFile(downloaded.file_path),
                caption=music_service.bot_tag or None,
                title=downloaded.title,
                performer=downloaded.artist,
                duration=downloaded.duration_sec,
                thumbnail=thumb,
            )

        if sent_msg.audio is None:
            await status_msg.edit_text("❌ Telegram не вернул audio file_id.")
            return

        saved = await music_service.save_downloaded_track(
            session=session,
            user_id=user_id,
            candidate=candidate,
            telegram_file_id=sent_msg.audio.file_id,
        )
        await DailyRecRepository(session).invalidate_for_user_date(user_id, date.today())
        await sent_msg.edit_reply_markup(reply_markup=build_reaction_keyboard(saved.id))
        await status_msg.delete()
    except Exception as exc:
        logger.exception("Failed to download/send video_id=%s: %s", video_id, exc)
        await status_msg.edit_text("❌ Не удалось скачать трек. Попробуй другой вариант.")
