"""Reply and Inline keyboards for search results, daily tracks, and reactions."""

from collections.abc import Sequence
from datetime import date

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from music_bot.bot.callbacks import (
    CheckSubCB,
    DailyAllCB,
    DailyTrackCB,
    ReactionCB,
    TrackSelectCB,
)
from music_bot.domain.models import DailyTrackItem, TrackCandidate
from music_bot.utils.text import format_track_button

MAIN_DAILY_BTN = "🎧 Треки дня"


def build_main_menu_keyboard() -> ReplyKeyboardMarkup:
    """Build persistent reply keyboard with the 'Tracks of the Day' button."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=MAIN_DAILY_BTN)]],
        resize_keyboard=True,
    )


def build_search_keyboard(candidates: Sequence[TrackCandidate]) -> InlineKeyboardMarkup:
    """Build inline keyboard with up to 10 search candidates showing [MM:SS]."""
    rows = [
        [
            InlineKeyboardButton(
                text=format_track_button(c.artist, c.title, c.duration_sec, max_len=58),
                callback_data=TrackSelectCB(video_id=c.source_id).pack(),
            )
        ]
        for c in candidates[:10]
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_reaction_keyboard(track_id: int) -> InlineKeyboardMarkup:
    """Build inline Like / Dislike keyboard attached under each sent audio."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❤️ Нравится",
                    callback_data=ReactionCB(track_id=track_id, action="like").pack(),
                ),
                InlineKeyboardButton(
                    text="👎 Не мое",
                    callback_data=ReactionCB(track_id=track_id, action="dislike").pack(),
                ),
            ]
        ]
    )


def build_daily_keyboard(
    recs: Sequence[DailyTrackItem],
    rec_date: date,
) -> InlineKeyboardMarkup:
    """Build inline keyboard for each daily track plus 'Download all'."""
    rows: list[list[InlineKeyboardButton]] = []
    for item in recs:
        if item.rec_id is None:
            continue
        label = f"{item.rank}. {item.artist} - {item.title}"
        if len(label) > 56:
            label = label[:55].rstrip() + "…"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=DailyTrackCB(rec_id=item.rec_id).pack(),
                )
            ]
        )

    if recs:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"⬇️ Скачать все {len(recs)}",
                    callback_data=DailyAllCB(date_str=rec_date.isoformat()).pack(),
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_subscribe_keyboard(channel_url: str) -> InlineKeyboardMarkup:
    """Build inline keyboard prompting the user to subscribe to the required channel."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📢 Подписаться на канал", url=channel_url)],
            [
                InlineKeyboardButton(
                    text="✅ Проверить подписку",
                    callback_data=CheckSubCB().pack(),
                )
            ],
        ]
    )
