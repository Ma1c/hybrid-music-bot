# Hybrid Music Recommender & Zero-Disk Telegram Bot

An asynchronous Telegram music search, tagging, and recommendation bot built with **Python 3.13+** and **aiogram 3.x**, featuring **Zero Disk Audio Storage** and a **hybrid ML recommendation engine** combining **Spotify Tracks** + **Last.fm 360K** + **online-updated local ALS**.

---

## Architecture & Key Highlights

- **Zero Disk Audio Storage:** Tracks are transcoded in a `TemporaryDirectory` (`yt-dlp` + `ffmpeg` at 192 kbps MP3) and deleted immediately after Telegram delivery. Subsequent requests are served instantaneously via cached `telegram_file_id` stored in **SQLite (WAL mode)**.
- **Automated ID3v2.3 & Cover Art Tagging:** Center-crops album artwork to 1:1 via `Pillow` (`600×600` `APIC` frame + `≤320×320` Telegram thumbnail) and embeds `TIT2`, `TPE1`, and `TALB` metadata using `mutagen`.
- **Hybrid "Tracks of the Day" (`/daily`) Recommender:**
  - **Content-Based (`0.50`):** `TF-IDF` over artists/genres + standardized audio features from `maharshipandya/spotify-tracks-dataset`.
  - **Last.fm Collab Priors (`0.30`):** Pretrained `implicit` Alternating Least Squares (ALS) model over the `Last.fm 360K` interaction graph.
  - **Local Bot ALS (`0.20`):** Incremental collaborative filtering trained on bot user interactions (likes, dislikes, downloads) with nightly retraining via `APScheduler`.
- **Two-Step & Inline Search:** Supports both interactive chat search (top 5 results with `[MM:SS]` duration) and Telegram inline mode (`@bot query`).
- **Graceful Fallback:** Starts cleanly and serves local/starter recommendations even if offline ML artifacts have not been built yet.

---

## Tech Stack

- **Bot & Async I/O:** Python 3.13+, `aiogram 3.15+`, `aiohttp`, `pydantic-settings`
- **Database:** `SQLAlchemy 2.0 (async)`, `aiosqlite` (WAL mode)
- **ML & Data:** `implicit` (ALS), `scikit-learn` (TF-IDF), `numpy`, `pandas`, `scipy`, `h5py`, `pyarrow`, `datasets`, `joblib`, `APScheduler`
- **Media:** `yt-dlp`, `ytmusicapi`, `ffmpeg`, `mutagen`, `Pillow`
- **Quality:** `pytest`, `pytest-asyncio`, `ruff`

---

## Quick Start

### 1. Prerequisites
Ensure `ffmpeg` is installed and available on `PATH`:
```powershell
# Windows (winget)
winget install Gyan.FFmpeg
```

### 2. Install Dependencies
Using `uv` (recommended):
```powershell
uv venv --python 3.13
.venv\Scripts\activate
uv pip install -e ".[dev]"
```

### 3. Configure Environment
```powershell
Copy-Item .env.example .env
```
Set `BOT_TOKEN` (from `@BotFather`) and `BOT_TAG` in `.env`.

### 4. Build Offline ML Artifacts (Optional)
Downloads the Spotify & Last.fm 360K datasets, trains the hybrid models, and saves them to `./artifacts`:
```bash
python scripts/build_ml_artifacts.py
```

### 5. Run Tests, Linter & Bot
```bash
ruff check .
pytest -v
python -m music_bot.main
```
