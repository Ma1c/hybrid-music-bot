"""Async cover art downloader and Pillow square-crop / thumbnail processor."""

import asyncio
import io
import logging
from pathlib import Path

import aiohttp
from PIL import Image

logger = logging.getLogger(__name__)

_MAX_THUMB_BYTES = 200 * 1024


class CoverArtClient:
    """Downloads album/video cover art and produces square JPEG assets."""

    def __init__(self, session: aiohttp.ClientSession, timeout_sec: float = 10.0) -> None:
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=timeout_sec)

    async def prepare_covers(
        self,
        url: str | None,
        output_dir: Path,
    ) -> tuple[bytes | None, Path | None]:
        """Download cover art and return (600x600 JPEG bytes for ID3, <=320px thumbnail Path)."""
        if not url:
            return None, None

        try:
            async with self._session.get(url, timeout=self._timeout) as resp:
                if resp.status != 200:
                    logger.warning("Cover download returned HTTP %s for %s", resp.status, url)
                    return None, None
                raw_bytes = await resp.read()
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("Failed to download cover art from %s: %s", url, exc)
            return None, None

        return await asyncio.to_thread(self._process_cover_sync, raw_bytes, output_dir)

    def _process_cover_sync(
        self,
        raw_bytes: bytes,
        output_dir: Path,
    ) -> tuple[bytes | None, Path | None]:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                rgb_img = img.convert("RGB")
                width, height = rgb_img.size
                side = min(width, height)
                left = (width - side) // 2
                top = (height - side) // 2
                cropped = rgb_img.crop((left, top, left + side, top + side))

                # 600x600 square JPEG for ID3 APIC frame
                apic_img = cropped.resize((600, 600), Image.Resampling.LANCZOS)
                apic_buf = io.BytesIO()
                apic_img.save(apic_buf, format="JPEG", quality=90)
                apic_bytes = apic_buf.getvalue()

                # <= 320x320 JPEG (< 200 KB) for Telegram send_audio thumbnail
                thumb_img = cropped.resize((320, 320), Image.Resampling.LANCZOS)
                thumb_path = output_dir / "thumb.jpg"
                quality = 85
                while quality >= 50:
                    thumb_buf = io.BytesIO()
                    thumb_img.save(thumb_buf, format="JPEG", quality=quality)
                    if thumb_buf.tell() <= _MAX_THUMB_BYTES:
                        thumb_path.write_bytes(thumb_buf.getvalue())
                        break
                    quality -= 15
                else:
                    thumb_img.save(thumb_path, format="JPEG", quality=50)

                return apic_bytes, thumb_path
        except Exception as exc:
            logger.warning("Failed to process cover image: %s", exc)
            return None, None
