"""Tests for MutagenAudioTagger ID3v2.3 metadata and APIC cover embedding."""

import io
from pathlib import Path

from mutagen.id3 import ID3
from PIL import Image

from music_bot.infrastructure.audio_tagger import MutagenAudioTagger


def _make_jpeg_bytes(size: int = 128) -> bytes:
    img = Image.new("RGB", (size, size), color=(24, 120, 220))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


async def test_tag_mp3_writes_id3v23_with_bot_tag_and_cover(tmp_path: Path) -> None:
    mp3_path = tmp_path / "sample.mp3"
    # Minimal silent MPEG1 Layer3 frame header + padding so file exists without ID3 header
    mp3_path.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 413)

    bot_tag = "@TestMusicBot"
    tagger = MutagenAudioTagger(bot_tag=bot_tag)
    cover = _make_jpeg_bytes()

    await tagger.tag_mp3(
        file_path=mp3_path,
        title="Midnight City",
        artist="M83",
        cover_bytes=cover,
    )

    tags = ID3(mp3_path)
    assert tags.version == (2, 3, 0)
    assert str(tags["TIT2"]) == f"Midnight City | {bot_tag}"
    assert str(tags["TPE1"]) == "M83"
    assert str(tags["TALB"]) == bot_tag

    apic_frames = tags.getall("APIC")
    assert len(apic_frames) == 1
    assert apic_frames[0].mime == "image/jpeg"
    assert apic_frames[0].data == cover
