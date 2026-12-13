"""MP3 ID3v2.3 metadata tagger powered by mutagen."""

import asyncio
from pathlib import Path

from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, ID3NoHeaderError


class MutagenAudioTagger:
    """Embeds bot-branded ID3v2.3 tags and square cover art into MP3 files."""

    def __init__(self, bot_tag: str) -> None:
        self._bot_tag = bot_tag

    async def tag_mp3(
        self,
        file_path: Path,
        title: str,
        artist: str,
        cover_bytes: bytes | None = None,
    ) -> None:
        """Write ID3v2.3 tags (TIT2, TPE1, TALB, APIC) in a worker thread."""
        await asyncio.to_thread(self._tag_sync, file_path, title, artist, cover_bytes)

    def _tag_sync(
        self,
        file_path: Path,
        title: str,
        artist: str,
        cover_bytes: bytes | None,
    ) -> None:
        try:
            tags = ID3(file_path)
        except ID3NoHeaderError:
            tags = ID3()

        tags.delall("TIT2")
        tags.delall("TPE1")
        tags.delall("TALB")
        tags.add(TIT2(encoding=3, text=f"{title} | {self._bot_tag}"))
        tags.add(TPE1(encoding=3, text=artist))
        tags.add(TALB(encoding=3, text=self._bot_tag))

        if cover_bytes:
            tags.delall("APIC")
            tags.add(
                APIC(
                    encoding=3,
                    mime="image/jpeg",
                    type=3,
                    desc="Cover",
                    data=cover_bytes,
                )
            )

        tags.save(file_path, v2_version=3)
