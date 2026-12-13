"""Handlers for 'Tracks of the Day' (/daily), lazy downloads, and ❤️ / 👎 reactions."""

import contextlib
import html
import logging
from datetime import date

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, Message
from sqlalchemy.ext.asyncio import AsyncSession

from music_bot.bot.callbacks import DailyAllCB, DailyTrackCB, ReactionCB
from music_bot.bot.keyboards import (
    MAIN_DAILY_BTN,
    build_daily_keyboard,
    build_reaction_keyboard,
)
from music_bot.domain.models import DailyTrackItem
from music_bot.infrastructure.database import InteractionType
from music_bot.infrastructure.repositories import (
    DailyRecRepository,
    InteractionRepository,
    TrackRepository,
)
from music_bot.services.music_service import MusicService
from music_bot.services.recommender import HybridRecommenderService
from music_bot.utils.text import make_normalized_key

logger = logging.getLogger(__name__)

router = Router(name="recommendations")


async def _deliver_daily_item(
    message: Message,
    user_id: int,
    item: DailyTrackItem,
    session: AsyncSession,
    music_service: MusicService,
) -> bool:
    """Deliver a single daily recommendation via cache or lazy YouTube download."""
    track_repo = TrackRepository(session)
    daily_repo = DailyRecRepository(session)

    track = None
    if item.track_id is not None:
        track = await track_repo.get_by_id(item.track_id)

    if track is None:
        norm_key = make_normalized_key(item.artist, item.title)
        track = await track_repo.get_by_normalized_key(norm_key)
        if track is not None and item.rec_id is not None:
            await daily_repo.bind_track_id(item.rec_id, track.id)

    if track is not None:
        await message.answer_audio(
            audio=track.telegram_file_id,
            caption=music_service.bot_tag or None,
            reply_markup=build_reaction_keyboard(track.id),
        )
        await music_service.record_interaction(
            session=session,
            user_id=user_id,
            track_id=track.id,
            event_type=InteractionType.DOWNLOAD,
        )
        return True

    candidate = await music_service.resolve_daily_candidate(item.artist, item.title)
    if candidate is None:
        return False

    existing_by_source = await music_service.get_cached_track(session, candidate.source_id)
    if existing_by_source is not None:
        if item.rec_id is not None:
            await daily_repo.bind_track_id(item.rec_id, existing_by_source.id)
        await message.answer_audio(
            audio=existing_by_source.telegram_file_id,
            caption=music_service.bot_tag or None,
            reply_markup=build_reaction_keyboard(existing_by_source.id),
        )
        await music_service.record_interaction(
            session=session,
            user_id=user_id,
            track_id=existing_by_source.id,
            event_type=InteractionType.DOWNLOAD,
        )
        return True

    async with music_service.prepare_download(candidate) as downloaded:
        thumb = FSInputFile(downloaded.thumbnail_path) if downloaded.thumbnail_path else None
        sent_msg = await message.answer_audio(
            audio=FSInputFile(downloaded.file_path),
            caption=music_service.bot_tag or None,
            title=downloaded.title,
            performer=downloaded.artist,
            duration=downloaded.duration_sec,
            thumbnail=thumb,
        )

    if sent_msg.audio is None:
        return False

    saved = await music_service.save_downloaded_track(
        session=session,
        user_id=user_id,
        candidate=candidate,
        telegram_file_id=sent_msg.audio.file_id,
        genre=item.genre,
    )
    if item.rec_id is not None:
        await daily_repo.bind_track_id(item.rec_id, saved.id)
    await sent_msg.edit_reply_markup(reply_markup=build_reaction_keyboard(saved.id))
    return True


@router.message(Command("daily"))
@router.message(F.text == MAIN_DAILY_BTN)
async def handle_daily_recommendations(
    message: Message,
    session: AsyncSession,
    recommender: HybridRecommenderService,
) -> None:
    """Show today's personalized 'Tracks of the Day', generating on the fly if missing."""
    if message.from_user is None:
        return

    user_id = message.from_user.id
    today = date.today()
    daily_repo = DailyRecRepository(session)
    recs = await daily_repo.get_for_user_by_date(user_id, today)

    if not recs:
        user_inters = await InteractionRepository(session).get_user_interactions(user_id)
        fallback_tracks = await TrackRepository(session).list_all(limit=100)
        generated = await recommender.generate_for_user(
            user_id=user_id,
            user_interactions=user_inters,
            fallback_tracks=fallback_tracks,
        )
        recs = await daily_repo.replace_daily_recs(user_id, today, generated)

    if not recs:
        await message.answer(
            "Пока не удалось подобрать треки дня. Попробуй сначала найти пару песен!"
        )
        return

    lines = ["🎧 <b>Твои треки дня</b>\n"]
    for item in recs:
        genre_part = f" [{html.escape(item.genre)}]" if item.genre else ""
        lines.append(
            f"{item.rank}. <b>{html.escape(item.artist)}</b> — {html.escape(item.title)}"
            f"{genre_part}\n   <i>{html.escape(item.reason)}</i>"
        )

    await message.answer(
        "\n".join(lines),
        reply_markup=build_daily_keyboard(recs, today),
    )


@router.callback_query(DailyTrackCB.filter())
async def handle_daily_track_click(
    callback: CallbackQuery,
    callback_data: DailyTrackCB,
    session: AsyncSession,
    music_service: MusicService,
) -> None:
    """Download and send a single track from 'Tracks of the Day'."""
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    item = await DailyRecRepository(session).get_by_id(callback_data.rec_id)
    if item is None:
        await callback.answer("Рекомендация не найдена.", show_alert=True)
        return

    await callback.answer("⏳ Загружаю трек...")
    try:
        ok = await _deliver_daily_item(
            message=callback.message,
            user_id=callback.from_user.id,
            item=item,
            session=session,
            music_service=music_service,
        )
        if not ok:
            title_html = f"{html.escape(item.artist)} - {html.escape(item.title)}"
            await callback.message.answer(f"❌ Не удалось найти трек <b>{title_html}</b>.")
    except Exception as exc:
        logger.exception("Failed to deliver daily rec_id=%s: %s", callback_data.rec_id, exc)
        await callback.message.answer("❌ Ошибка при загрузке трека дня.")


@router.callback_query(DailyAllCB.filter())
async def handle_daily_all_click(
    callback: CallbackQuery,
    callback_data: DailyAllCB,
    session: AsyncSession,
    music_service: MusicService,
) -> None:
    """Download and send all tracks from the selected daily recommendation date."""
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    try:
        rec_date = date.fromisoformat(callback_data.date_str)
    except ValueError:
        await callback.answer("Некорректная дата подборки.", show_alert=True)
        return

    recs = await DailyRecRepository(session).get_for_user_by_date(callback.from_user.id, rec_date)
    if not recs:
        await callback.answer("Подборка не найдена.", show_alert=True)
        return

    await callback.answer("⏳ Загружаю подборку дня...")
    status_msg = await callback.message.answer(f"⏳ Загружаю {len(recs)} треков дня...")

    delivered = 0
    for item in recs:
        try:
            if await _deliver_daily_item(
                message=callback.message,
                user_id=callback.from_user.id,
                item=item,
                session=session,
                music_service=music_service,
            ):
                delivered += 1
        except Exception as exc:
            logger.warning(
                "Failed to deliver daily item '%s - %s': %s",
                item.artist,
                item.title,
                exc,
            )

    await status_msg.edit_text(f"✅ Готово! Отправлено треков: {delivered}/{len(recs)}")


@router.callback_query(ReactionCB.filter())
async def handle_reaction(
    callback: CallbackQuery,
    callback_data: ReactionCB,
    session: AsyncSession,
    music_service: MusicService,
) -> None:
    """Record a Like or Dislike interaction for a track."""
    if callback.from_user is None:
        await callback.answer()
        return

    event_type = (
        InteractionType.LIKE if callback_data.action == "like" else InteractionType.DISLIKE
    )
    await music_service.record_interaction(
        session=session,
        user_id=callback.from_user.id,
        track_id=callback_data.track_id,
        event_type=event_type,
    )
    if event_type is InteractionType.LIKE:
        await DailyRecRepository(session).invalidate_for_user_date(
            callback.from_user.id,
            date.today(),
        )
        with contextlib.suppress(TelegramBadRequest):
            await callback.answer("❤️ Добавлено в понравившиеся!")
    else:
        await DailyRecRepository(session).invalidate_for_user_date(
            callback.from_user.id,
            date.today(),
        )
        with contextlib.suppress(TelegramBadRequest):
            await callback.answer("👎 Учтем! Подберем что-то другое.")
