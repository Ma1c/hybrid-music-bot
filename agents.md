# AGENTS.md — Engineering Rules & Coding Skills

Этот файл задает обязательные стандарты архитектуры, безопасности, асинхронности и качества кода для разработки Telegram-бота поиска/скачивания музыки с гибридной рекомендательной системой.

## 1. Role & Environment Constraints
- **Роль:** Principal Python Backend & RecSys Engineer.
- **Целевая среда:** Python 3.13+ (`uv` / `venv`), локальный хостинг на ноутбуке (Ryzen 5, 16 GB RAM, Windows/Linux).
- **Транспорт Telegram:** только **Long Polling** (`aiogram` v3.x). Вебхуки и открытые порты не используются.
- **Zero Disk Audio Storage:** аудиофайлы никогда не хранятся на диске постоянно. После первой отправки бот кеширует `telegram_file_id` в SQLite и гарантированно удаляет временный файл в блоке `finally`.
- **Запрещенные библиотеки:** не использовать `lightfm` (несовместим с Python 3.13+ без ручной сборки Cython), `telebot`, `os.path`, `print()` для логов.

---

## 2. Core Engineering Skills (ОБЯЗАТЕЛЬНО)

### Skill 1: Modern Python 3.13+ & Strict OOP
- Используй `src/`-layout и `pyproject.toml` (PEP 621).
- Настрой `ruff`: `target-version = "py313"`, `line-length = 100`, `select = ["E", "F", "I", "UP", "B", "SIM", "ASYNC"]`.
- Строгая современная типизация: `list[str]`, `dict[str, Any]`, `str | None`, `collections.abc.Sequence`. Никаких `typing.List`, `typing.Optional`, `typing.Dict`.
- Принципы SOLID и Dependency Inversion:
  - Контракты описываются через `typing.Protocol` в `domain/interfaces.py`.
  - DTO оформляются через `@dataclass(slots=True, frozen=True)` в `domain/models.py`.
  - Все зависимости инжектятся через конструктор (`__init__`) и собираются в едином Composition Root (`main.py`).
- Конфигурация читается строго через `pydantic-settings` (`BaseSettings`) из `.env`. Прямой вызов `os.getenv` вне `config.py` запрещен.
- Работа с путями — только через `pathlib.Path`. Логирование — только через стандартный `logging`.

### Skill 2: Non-Blocking Async Concurrency
- **Критическое правило:** `yt-dlp`, `ffmpeg`, `mutagen`, `Pillow`, `implicit` и `scikit-learn` — блокирующие библиотеки. Прямой вызов любой из них внутри `async def` заморозит event loop бота.
- Любой CPU-bound или блокирующий I/O вызов **обязательно** оборачивай в `await asyncio.to_thread(...)`.
- Ограничивай параллельные загрузки и конвертации через `asyncio.Semaphore(settings.max_concurrent_downloads)` (дефолт `3`).
- Временные файлы создавай только внутри `tempfile.TemporaryDirectory(prefix="music_bot_")` с гарантированной очисткой в `try...finally`.

### Skill 3: Aiogram 3.x Production Standards
- Хендлеры разделены по `aiogram.Router` (`start.py`, `search.py`, `recommendations.py`). В хендлерах запрещены SQL-запросы, вызовы `yt-dlp` и ML-логика — только вызовы сервисов.
- Все inline-колбэки типизированы через `aiogram.filters.callback_data.CallbackData`. Ручной парсинг `data.split(":")` запрещен.
- **Лимит Telegram `callback_data` — 64 байта:** никогда не передавай названия треков, артистов или URL в `callback_data`. Используй только `video_id` (11 байт), `track_id` (int) или короткий индекс.
- Всегда вызывай `await callback.answer()` при обработке inline-кнопок.
- При первой отправке MP3 (`FSInputFile`) передавай `title`, `performer`, `duration` и `thumbnail` (JPEG до 320x320 и меньше 200 КБ). При попадании в кеш отправляй напрямую по `telegram_file_id`.

### Skill 4: SQLAlchemy 2.0 Async & SQLite WAL
- Только синтаксис SQLAlchemy 2.0: `DeclarativeBase`, `Mapped[...]`, `mapped_column(...)`, `select(...)`, `async_sessionmaker(expire_on_commit=False)`.
- При подключении к SQLite (`aiosqlite`) обязательно применяй PRAGMA через event listener `connect`:
  - `PRAGMA journal_mode=WAL;`
  - `PRAGMA synchronous=NORMAL;`
  - `PRAGMA foreign_keys=ON;`
  - `PRAGMA busy_timeout=5000;`

### Skill 5: Audio Extraction (`yt-dlp`) & ID3v2.3 Tagging (`mutagen`)
- Поиск через `yt-dlp`: `ytsearch5:{query}`, `extract_flat=True` (или `skip_download=True`), `noplaylist=True`, `quiet=True`.
- Отфильтровывай прямые эфиры (`is_live=True`), ролики без длительности и треки длиннее `settings.max_track_duration_sec` (по умолчанию 900 сек / 15 мин для соблюдения лимита 50 МБ Telegram Bot API).
- Конвертация в MP3 через `FFmpegExtractAudio` с битрейтом `settings.audio_bitrate` (192 kbps).
- Прошивка тегов через `mutagen.id3`:
  - Обрабатывай `ID3NoHeaderError` (создавай новый объект `ID3()`).
  - Сохраняй строго в **ID3v2.3** (`audio.save(file_path, v2_version=3)`).
  - Обязательные фреймы:
    - `TIT2`: `f"{clean_title} | {settings.bot_tag}"`
    - `TPE1`: `clean_artist`
    - `TALB`: `settings.bot_tag`
    - `APIC`: квадратная JPEG-обложка (кроп 1:1 по центру через `Pillow`).

### Skill 6: Hybrid RecSys Engineering (`implicit` + `scikit-learn`)
- Используются два открытых датасета с реальными текстовыми названиями:
  1. `maharshipandya/spotify-tracks-dataset` (Hugging Face, ~114k треков: `artists`, `track_name`, `track_genre`, аудио-фичи `danceability`, `energy`, `valence`, `tempo`, `acousticness`, `instrumentalness`, `speechiness`, `popularity`).
  2. `Last.fm 360K` через `implicit.datasets.lastfm.get_lastfm()` с взвешиванием `bm25_weight` и моделью `AlternatingLeastSquares` для коллаборативной схожести артистов.
- Все матрицы хранятся в `float32` / `scipy.sparse` и сериализуются через `joblib` в `artifacts/`. Потребление RAM при работе бота не должно превышать 800 МБ.
- Нормализация текста обязательна: lowercase, очистка шума YouTube (`(Official Video)`, `[Lyrics]`, `(feat. ...)`, лишние пробелы) для точного сопоставления треков с каталогом.
- Сервис рекомендаций обязан корректно работать в fallback-режиме, если папка `artifacts/` еще пуста.

---

## 3. Target Repository Layout
```text
music-bot/
├── agents.md
├── plan.md
├── pyproject.toml
├── .env.example
├── .gitignore
├── README.md
├── scripts/
│   └── build_ml_artifacts.py
├── artifacts/
├── tests/
│   ├── test_text_normalizer.py
│   ├── test_audio_tagger.py
│   └── test_recommender.py
└── src/
    └── music_bot/
        ├── __init__.py
        ├── main.py
        ├── config.py
        ├── utils/
        │   └── text.py
        ├── domain/
        │   ├── models.py
        │   └── interfaces.py
        ├── infrastructure/
        │   ├── database.py
        │   ├── repositories.py
        │   ├── youtube_client.py
        │   ├── cover_client.py
        │   └── audio_tagger.py
        ├── services/
        │   ├── music_service.py
        │   ├── search_cache.py
        │   └── recommender.py
        └── bot/
            ├── callbacks.py
            ├── keyboards.py
            ├── middlewares.py
            └── handlers/
                ├── start.py
                ├── search.py
                └── recommendations.py
```

---

## 4. Agent Execution Protocol
1. Выполняй задачи строго по этапам из `plan.md` (Phase 1 -> Phase 7). Не переходи к следующему этапу, пока не пройдены все чекпоинты текущего.
2. Запрещены любые заглушки: `TODO`, `pass`, `NotImplementedError`, комментарии «дописать позже». Весь код должен быть полностью рабочим.
3. После каждого этапа прогоняй `ruff check .` и доступные тесты `pytest`. При ошибках исправляй их до перехода дальше.
4. Перед финальной сдачей проверь:
   - все `CallbackData` укладываются в 64 байта;
   - нет синхронных вызовов `yt-dlp`/`mutagen`/`Pillow`/`sklearn`/`implicit` внутри `async def` без `asyncio.to_thread`;
   - временные файлы удаляются даже при исключениях.