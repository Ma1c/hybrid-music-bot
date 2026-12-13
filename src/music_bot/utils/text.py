"""Text normalization and formatting utilities for music metadata."""

import re

_NOISE_BRACKET_RE = re.compile(
    r"[\(\[\{]\s*(?:"
    r"official\s*(?:music\s*)?(?:video|audio|lyric(?:s)?(?:\s*video)?|visualizer|mv)|"
    r"lyric(?:s)?(?:\s*video)?|audio|video|visualizer|mv|"
    r"hd|hq|4k|8k|remaster(?:ed)?(?:\s*\d{4})?|"
    r"(?:feat|ft|featuring)\.?\s*[^\)\]\}]*|"
    r"prod\.?\s*(?:by\s*)?[^\)\]\}]*|"
    r"explicit|clean|live"
    r")\s*[\)\]\}]",
    flags=re.IGNORECASE,
)

_FEAT_INLINE_RE = re.compile(
    r"\s+(?:feat|ft|featuring)\.?\s+.*$",
    flags=re.IGNORECASE,
)

_PUNCTUATION_RE = re.compile(r"[^\w\s]", flags=re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")


def clean_track_metadata(value: str) -> str:
    """Strip common YouTube noise tags while preserving readable casing."""
    cleaned = _NOISE_BRACKET_RE.sub(" ", value)
    cleaned = _FEAT_INLINE_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" -–—\t\n\r")
    return cleaned or value.strip()


def normalize_text(value: str) -> str:
    """Normalize artist or track title for matching against ML catalogs."""
    if not value:
        return ""
    cleaned = _NOISE_BRACKET_RE.sub(" ", value.lower())
    cleaned = _FEAT_INLINE_RE.sub("", cleaned)
    cleaned = _PUNCTUATION_RE.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def make_normalized_key(artist: str, title: str) -> str:
    """Build a canonical normalized lookup key from artist and track title."""
    norm_artist = normalize_text(artist)
    norm_title = normalize_text(title)
    if norm_artist and norm_title:
        return f"{norm_artist} - {norm_title}"
    return norm_artist or norm_title


def format_duration(seconds: int) -> str:
    """Format duration in seconds as MM:SS or H:MM:SS."""
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_track_button(
    artist: str,
    title: str,
    duration_sec: int,
    max_len: int = 60,
) -> str:
    """Format inline button label '{artist} - {title} [{MM:SS}]', keeping duration visible."""
    duration_tag = f"[{format_duration(duration_sec)}]"
    label_body = f"{artist} - {title}" if artist else title
    label_body = _WHITESPACE_RE.sub(" ", label_body).strip()

    available = max_len - len(duration_tag) - 1
    if available <= 3:
        return duration_tag

    if len(label_body) > available:
        label_body = label_body[: available - 1].rstrip() + "…"

    return f"{label_body} {duration_tag}"
