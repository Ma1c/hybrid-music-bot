"""Tests for text normalization, duration formatting, and button truncation."""

from music_bot.utils.text import (
    clean_track_metadata,
    format_duration,
    format_track_button,
    make_normalized_key,
    normalize_text,
)


def test_normalize_text_removes_youtube_noise() -> None:
    raw = "Daft Punk - Get Lucky (Official Audio) [Lyrics] (feat. Pharrell Williams)"
    assert normalize_text(raw) == "daft punk get lucky"


def test_normalize_text_handles_inline_feat_and_punctuation() -> None:
    assert normalize_text("The Weeknd ft. Daft Punk!") == "the weeknd"
    assert normalize_text("AC/DC — Back in Black [HQ]") == "ac dc back in black"


def test_clean_track_metadata_preserves_casing() -> None:
    assert clean_track_metadata("Blinding Lights (Official Video)") == "Blinding Lights"


def test_make_normalized_key() -> None:
    key = make_normalized_key("Linkin Park", "Numb (Official Music Video)")
    assert key == "linkin park - numb"


def test_format_duration() -> None:
    assert format_duration(0) == "00:00"
    assert format_duration(65) == "01:05"
    assert format_duration(3661) == "1:01:01"


def test_format_track_button_keeps_duration_visible() -> None:
    btn = format_track_button(
        artist="A Very Long Artist Name Indeed",
        title="An Extremely Long Song Title That Should Be Truncated Cleanly",
        duration_sec=215,
        max_len=50,
    )
    assert btn.endswith("[03:35]")
    assert len(btn) <= 50
    assert "…" in btn
