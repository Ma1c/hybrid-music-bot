"""Handlers for /start (including inline deep-links) and /help commands."""

import contextlib
import html
import logging
from datetime import date

from aiogram import Bot, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, FSInputFile, Message
from sqlalchemy.ext.asyncio import AsyncSession

from music_bot.bot.callbacks import CheckSubCB
from music_bot.bot.keyboards import build_main_menu_keyboard, build_reaction_keyboard
from music_bot.bot.middlewares import check_user_subscription, normalize_channel_ref
from music_bot.infrastructure.database import InteractionType
from music_bot.infrastructure.repositories import DailyRecRepository
from music_bot.services.music_service import MusicService

logger = logging.getLogger(__name__)

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    music_service: MusicService,
) -> None:
    """Greet the user or handle deep-link MP3 download (?start=dl_<video_id>)."""
    args = (command.args or "").strip()
    if args.startswith("dl_") and message.from_user is not None:
        video_id = args.removeprefix("dl_")
        user_id = message.from_user.id

        cached = await music_service.get_cached_track(session, video_id)
        if cached is not None:
            await message.answer_audio(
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
            results = await music_service.search_tracks(video_id, limit=1)
            candidate = results[0] if results else None

        if candidate is not None:
            status_msg = await message.answer(
                f"⏳ Скачиваю: <b>{html.escape(candidate.artist)} - "
                f"{html.escape(candidate.title)}</b>..."
            )
            try:
                async with music_service.prepare_download(candidate) as downloaded:
                    thumb = (
                        FSInputFile(downloaded.thumbnail_path)
                        if downloaded.thumbnail_path
                        else None
                    )
                    sent_msg = await message.answer_audio(
                        audio=FSInputFile(downloaded.file_path),
                        caption=music_service.bot_tag or None,
                        title=downloaded.title,
                        performer=downloaded.artist,
                        duration=downloaded.duration_sec,
                        thumbnail=thumb,
                    )
                if sent_msg.audio is not None:
                    saved = await music_service.save_downloaded_track(
                        session=session,
                        user_id=user_id,
                        candidate=candidate,
                        telegram_file_id=sent_msg.audio.file_id,
                    )
                    await DailyRecRepository(session).invalidate_for_user_date(
                        user_id,
                        date.today(),
                    )
                    await sent_msg.edit_reply_markup(reply_markup=build_reaction_keyboard(saved.id))
                await status_msg.delete()
                return
            except Exception as exc:
                logger.exception("Deep-link download failed for video_id=%s: %s", video_id, exc)
                await status_msg.edit_text("❌ Не удалось скачать трек.")
                return

    name = html.escape(message.from_user.first_name) if message.from_user else "слушатель"
    await message.answer(
        f"Привет, {name}! 🎵\n\n"
        "Просто напиши название трека или исполнителя — я найду музыку и отправлю MP3 "
        "с обложкой и тегами.\n\n"
        "Также доступен <b>inline-режим</b> в любом чате: набери <code>@имя_бота запрос</code>.\n\n"
        "А еще каждый день я собираю для тебя персональную подборку — нажми "
        "<b>«🎧 Треки дня»</b> или отправь /daily.",
        reply_markup=build_main_menu_keyboard(),
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    """Show available commands and usage instructions."""
    await message.answer(
        "<b>Как пользоваться ботом:</b>\n"
        "1. Отправь любое текстовое сообщение (например, <code>Daft Punk Instant Crush</code>).\n"
        "2. Выбери нужный трек из списка — я скачаю его в MP3 с обложкой.\n"
        "3. Ставь ❤️ или 👎 под треками, чтобы улучшать свои <b>«🎧 Треки дня»</b>.\n\n"
        "<b>Команды:</b>\n"
        "/start — Главное меню\n"
        "/daily — Твои персональные треки дня\n"
        "/help — Эта справка",
        reply_markup=build_main_menu_keyboard(),
    )


@router.callback_query(CheckSubCB.filter())
async def handle_check_subscription(
    callback: CallbackQuery,
    bot: Bot,
    required_channel: str | None = None,
) -> None:
    """Verify channel membership when the user clicks 'Check subscription'."""
    if callback.from_user is None:
        await callback.answer()
        return

    channel_ref, _ = normalize_channel_ref(required_channel)
    if not channel_ref:
        await callback.answer("✅ Подписка подтверждена!")
        return

    subscribed, error_msg = await check_user_subscription(
        bot,
        channel_ref,
        callback.from_user.id,
    )
    if subscribed:
        await callback.answer("✅ Подписка подтверждена!")
        if isinstance(callback.message, Message):
            with contextlib.suppress(TelegramBadRequest):
                await callback.message.delete()
            await callback.message.answer(
                "✅ Отлично, подписка подтверждена!\n"
                "Отправь название трека или нажми <b>«🎧 Треки дня»</b>.",
                reply_markup=build_main_menu_keyboard(),
            )
        return

    if error_msg:
        await callback.answer(
            "⚠️ Бот не может проверить подписку (проверьте права администратора в канале).",
            show_alert=True,
        )
        return

    await callback.answer("❌ Вы еще не подписались на канал!", show_alert=True)
