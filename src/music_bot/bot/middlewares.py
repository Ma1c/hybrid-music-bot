"""Aiogram middlewares for DB session, user upsert, throttling, and channel subscription."""

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware, Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    CallbackQuery,
    ChosenInlineResult,
    InlineQuery,
    Message,
    TelegramObject,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from music_bot.bot.callbacks import CheckSubCB
from music_bot.bot.keyboards import MAIN_DAILY_BTN, build_subscribe_keyboard
from music_bot.infrastructure.repositories import UserRepository

logger = logging.getLogger(__name__)

_SUBSCRIBED_STATUSES = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.CREATOR,
}


def normalize_channel_ref(channel: str | None) -> tuple[str | None, str | None]:
    """Return (chat_id_or_username, https_url) from '@name' or 'https://t.me/name'."""
    if not channel:
        return None, None
    raw = channel.strip()
    if not raw:
        return None, None
    if raw.startswith(("https://t.me/", "http://t.me/")):
        slug = raw.rstrip("/").rsplit("/", 1)[-1].lstrip("@")
        return f"@{slug}", f"https://t.me/{slug}"
    if raw.startswith("@"):
        slug = raw.lstrip("@")
        return f"@{slug}", f"https://t.me/{slug}"
    return raw, f"https://t.me/{raw}"


async def check_user_subscription(
    bot: Bot,
    channel_ref: str,
    user_id: int,
) -> tuple[bool, str | None]:
    """Check whether user_id is a member of channel_ref, returning (is_member, error_msg)."""
    try:
        member = await bot.get_chat_member(chat_id=channel_ref, user_id=user_id)
    except TelegramAPIError as exc:
        logger.error(
            "Failed to check subscription in %s for user_id=%s (ensure bot is channel admin): %s",
            channel_ref,
            user_id,
            exc,
        )
        return False, str(exc)

    logger.info(
        "Subscription check for user_id=%s in %s -> status=%s",
        user_id,
        channel_ref,
        member.status,
    )
    if member.status in _SUBSCRIBED_STATUSES:
        return True, None
    if member.status == ChatMemberStatus.RESTRICTED:
        return bool(getattr(member, "is_member", False)), None
    return False, None


async def is_user_subscribed(bot: Bot, channel_ref: str, user_id: int) -> bool:
    """Check whether user_id is currently a member of channel_ref."""
    ok, _ = await check_user_subscription(bot, channel_ref, user_id)
    return ok


class DbSessionMiddleware(BaseMiddleware):
    """Provide an AsyncSession per update and commit/rollback automatically."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with self._session_factory() as session:
            data["session"] = session
            try:
                result = await handler(event, data)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise


class UserRegistrationMiddleware(BaseMiddleware):
    """Upsert Telegram user profile on every incoming message, callback, or inline query."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = None
        if isinstance(event, (Message, CallbackQuery, InlineQuery, ChosenInlineResult)):
            user = event.from_user

        session: AsyncSession | None = data.get("session")
        if user is not None and session is not None:
            await UserRepository(session).upsert_user(
                user_id=user.id,
                username=user.username,
                first_name=user.first_name or "",
            )
            # Release SQLite write lock immediately before any slow handler I/O (e.g. yt-dlp)
            await session.commit()
        return await handler(event, data)


class SubscriptionMiddleware(BaseMiddleware):
    """Require membership in the configured Telegram channel before using the bot."""

    def __init__(self, required_channel: str | None, cache_ttl_sec: float = 60.0) -> None:
        self._channel_ref, self._channel_url = normalize_channel_ref(required_channel)
        self._cache_ttl_sec = cache_ttl_sec
        self._verified_until: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not self._channel_ref or not self._channel_url:
            return await handler(event, data)

        user = getattr(event, "from_user", None)
        bot: Bot | None = data.get("bot")
        if user is None or bot is None:
            return await handler(event, data)

        # Always let CheckSubCB reach its handler so it can give instant feedback
        if isinstance(event, CallbackQuery) and event.data == CheckSubCB().pack():
            return await handler(event, data)

        now = time.monotonic()
        if self._verified_until.get(user.id, 0.0) > now:
            return await handler(event, data)

        if await is_user_subscribed(bot, self._channel_ref, user.id):
            self._verified_until[user.id] = now + self._cache_ttl_sec
            return await handler(event, data)

        text = (
            "🔒 <b>Доступ к боту открыт только подписчикам канала!</b>\n\n"
            f"Подпишись на {self._channel_ref} и нажми «✅ Проверить подписку»."
        )
        kb = build_subscribe_keyboard(self._channel_url)

        if isinstance(event, Message):
            await event.answer(text, reply_markup=kb)
        elif isinstance(event, CallbackQuery):
            await event.answer("Сначала подпишись на канал!", show_alert=True)
            if event.message is not None:
                await event.message.answer(text, reply_markup=kb)

        return None


class ThrottlingMiddleware(BaseMiddleware):
    """Prevent rapid duplicate text search spam per user."""

    def __init__(self, interval_sec: float = 1.0) -> None:
        self._interval_sec = interval_sec
        self._last_request: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message) and event.from_user and event.text:
            text = event.text.strip()
            if not text.startswith("/") and text != MAIN_DAILY_BTN:
                now = time.monotonic()
                prev = self._last_request.get(event.from_user.id, 0.0)
                if now - prev < self._interval_sec:
                    await event.answer("⏳ Слишком часто! Подожди секунду перед следующим поиском.")
                    return None
                self._last_request[event.from_user.id] = now

        return await handler(event, data)
