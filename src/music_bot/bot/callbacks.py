"""Typed CallbackData definitions (strictly within Telegram's 64-byte limit)."""

from typing import Literal

from aiogram.filters.callback_data import CallbackData


class TrackSelectCB(CallbackData, prefix="trk"):
    """Select a track from search results by 11-char YouTube video_id."""

    video_id: str


class DailyTrackCB(CallbackData, prefix="dly"):
    """Download/send a single track from daily recommendations by DB row ID."""

    rec_id: int


class DailyAllCB(CallbackData, prefix="dlyall"):
    """Download/send all tracks from a daily recommendation date (YYYY-MM-DD)."""

    date_str: str


class ReactionCB(CallbackData, prefix="rct"):
    """Like or dislike a delivered track by internal track_id."""

    track_id: int
    action: Literal["like", "dislike"]


class CheckSubCB(CallbackData, prefix="sub"):
    """Verify channel subscription status."""

    action: str = "check"
