# PLAN.md — Пошаговый план сборки Music Bot

Работа ведется строго по фазам в соответствии с правилами из `agents.md`. После каждой фазы выполняй указанные команды проверки (Checkpoints).

---

## Phase 1: Project Scaffold & Configuration
**Цель:** создать структуру проекта, зависимости, конфиг `.env` и утилиты нормализации текста.

### Задачи
1. Создать `pyproject.toml` (PEP 621, `requires-python = ">=3.13"`):
   - Основные зависимости: `aiogram>=3.15`, `pydantic-settings>=2.6`, `sqlalchemy>=2.0`, `aiosqlite>=0.20`, `yt-dlp>=2025.1`, `mutagen>=1.47`, `Pillow>=11.0`, `aiohttp>=3.11`, `apscheduler>=3.10`, `implicit>=0.7.3`, `scikit-learn>=1.6`, `scipy>=1.14`, `numpy>=2.0`, `pandas>=2.2`, `pyarrow>=18.0`, `datasets>=3.0`, `joblib>=1.4`.
   - Dev-зависимости: `pytest>=8.3`, `pytest-asyncio>=0.24`, `ruff>=0.8`.
   - Настройки `[tool.ruff]`, `[tool.ruff.lint]`, `[tool.pytest.ini_options]`.
2. Создать `.gitignore` (игнорировать `.env`, `.venv/`, `data/`, `artifacts/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`).
3. Создать `.env.example` со всеми параметрами:
   `BOT_TOKEN`, `BOT_TAG`, `DATABASE_URL`, `ARTIFACTS_DIR`, `MAX_CONCURRENT_DOWNLOADS=3`, `MAX_TRACK_DURATION_SEC=900`, `AUDIO_BITRATE=192`, `SEARCH_CACHE_TTL_SEC=900`, `DAILY_RECS_HOUR=4`, `DAILY_RECS_COUNT=5`, `LOG_LEVEL=INFO`.
4. Реализовать `src/music_bot/config.py` (`Settings(BaseSettings)` с валидацией типов, `Path` для `artifacts_dir` и автоматическим созданием директории для SQLite-файла).
5. Реализовать `src/music_bot/utils/text.py`:
   - `normalize_text(value: str) -> str` (lowercase, удаление `(Official Video)`, `[Lyrics]`, `(feat. ...)`, пунктуации и лишних пробелов).
   - `make_normalized_key(artist: str, title: str) -> str`.
   - `format_duration(seconds: int) -> str` (формат `MM:SS` или `H:MM:SS`).
   - `format_track_button(artist: str, title: str, duration_sec: int, max_len: int = 60) -> str` (обрезает название, гарантируя видимость `[MM:SS]` в конце).
6. Написать `tests/test_text_normalizer.py`.

### Checkpoint 1
- [ ] `ruff check src/ tests/` — 0 ошибок.
- [ ] `pytest tests/test_text_normalizer.py` — все тесты проходят.
- [ ] `python -c "from music_bot.config import Settings; s = Settings(BOT_TOKEN='1:test'); print(s.bot_tag)"` — отрабатывает без ошибок.

---

## Phase 2: Domain Contracts & Async Database Layer
**Цель:** описать DTO, протоколы, ORM-модели SQLAlchemy 2.0 (SQLite WAL) и репозитории.

### Задачи
1. Реализовать `src/music_bot/domain/models.py` (`@dataclass(slots=True, frozen=True)`):
   - `TrackCandidate` (`source_id`, `title`, `artist`, `duration_sec`, `thumbnail_url`, `webpage_url`)
   - `TrackRecord` (`id`, `source_id`, `title`, `artist`, `normalized_key`, `duration_sec`, `telegram_file_id`, `genre`)
   - `DownloadedAudio` (`file_path`, `thumbnail_path`, `title`, `artist`, `duration_sec`)
   - `DailyTrackItem` (`rank`, `artist`, `title`, `genre`, `reason`, `track_id`)
2. Реализовать `src/music_bot/domain/interfaces.py` (`Protocol` для `MusicSourceClient`, `CoverClient`, `AudioTagger`, `RecommenderEngine`).
3. Реализовать `src/music_bot/infrastructure/database.py`:
   - `AsyncEngine` + `async_sessionmaker(expire_on_commit=False)`.
   - Event listener `connect` для SQLite WAL PRAGMA (`journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`).
   - ORM-модели:
     - `UserModel` (`id` BigInt PK, `username`, `first_name`, `created_at`, `last_active_at`)
     - `TrackModel` (`id`, `source_id` unique indexed, `title`, `artist`, `normalized_key` indexed, `duration_sec`, `telegram_file_id`, `genre`, `created_at`)
     - `InteractionModel` (`id`, `user_id` FK, `track_id` FK, `event_type` Enum `download|like|dislike`, `weight` float, `created_at`, индекс `(user_id, track_id)`)
     - `DailyRecommendationModel` (`id`, `user_id` FK, `rec_date` Date indexed, `rank`, `artist`, `title`, `genre`, `reason`, `track_id` FK nullable)
   - Функция `init_db(engine)` для создания таблиц.
4. Реализовать `src/music_bot/infrastructure/repositories.py`:
   - `UserRepository` (upsert пользователя, список активных пользователей)
   - `TrackRepository` (get by `source_id`, get by `id`, get by `normalized_key`, create, list all)
   - `InteractionRepository` (add interaction, get user interactions, get all interactions for ALS, count stats)
   - `DailyRecRepository` (get for user by date, replace daily recs for user/date, bind `track_id` after lazy download)

### Checkpoint 2
- [ ] `ruff check src/` — 0 ошибок.
- [ ] Smoke-тест создания in-memory SQLite БД (`sqlite+aiosqlite:///:memory:`), записи `UserModel` + `TrackModel` + `InteractionModel` и чтения через репозитории выполняется без ошибок.

---

## Phase 3: Audio Pipeline (`yt-dlp`, CoverArt & Mutagen ID3v2.3)
**Цель:** реализовать неблокирующий поиск, скачивание во временную папку, кроп обложки и прошивку ID3-тегов с тегом бота.

### Задачи
1. Реализовать `src/music_bot/infrastructure/youtube_client.py` (`YouTubeMusicClient`):
   - `async def search(self, query: str, limit: int = 5) -> list[TrackCandidate]` — через `asyncio.to_thread`, `ytsearch{limit}:{query}`, фильтрация стримов и треков длиннее `max_track_duration_sec`, извлечение `artist` и `title` (с парсингом `Artist - Title`, если поле `artist` пустое).
   - `async def download_mp3(self, video_id: str, output_dir: Path) -> Path` — скачивание и конвертация `FFmpegExtractAudio` (`audio_bitrate`) через `asyncio.to_thread`.
2. Реализовать `src/music_bot/infrastructure/cover_client.py` (`CoverArtClient`):
   - Скачивание обложки через `aiohttp.ClientSession` с таймаутом.
   - Обработка в `asyncio.to_thread` через `Pillow`: центральный квадратный кроп 1:1 (600x600 JPEG для ID3 `APIC`) и миниатюра `<= 320x320` (< 200 КБ JPEG для `thumbnail` Telegram).
3. Реализовать `src/music_bot/infrastructure/audio_tagger.py` (`MutagenAudioTagger`):
   - Вшивание `TIT2` (`f"{title} | {bot_tag}"`), `TPE1` (`artist`), `TALB` (`bot_tag`), `APIC` (JPEG) с обработкой `ID3NoHeaderError` и сохранением в `v2_version=3` через `asyncio.to_thread`.
4. Реализовать `src/music_bot/services/search_cache.py` (`SearchCache` с TTL).
5. Написать `tests/test_audio_tagger.py` (создание минимального валидного MP3/буфера во временной директории, прошивка тегов, чтение обратно через `mutagen` и проверка наличия `BOT_TAG` в `TIT2` и `TALB`).

### Checkpoint 3
- [ ] `ruff check src/ tests/` — 0 ошибок.
- [ ] `pytest tests/test_audio_tagger.py` — проходит успешно.
- [ ] Проверить, что в `youtube_client.py`, `cover_client.py` и `audio_tagger.py` все вызовы `yt-dlp`, `Pillow` и `mutagen` обернуты в `asyncio.to_thread`.

---

## Phase 4: Offline ML Pipeline (`Spotify Tracks` + `Last.fm 360K`)
**Цель:** создать воспроизводимый скрипт предобучения артефактов для рекомендательной системы.

### Задачи
1. Реализовать `scripts/build_ml_artifacts.py`:
   - Загрузка `load_dataset("maharshipandya/spotify-tracks-dataset", split="train")` в DataFrame.
   - Очистка пропусков, нормализация `artists` и `track_name`, дедупликация с приоритетом максимальной `popularity`.
   - Построение `TfidfVectorizer(max_features=15000, ngram_range=(1, 2))` по `artists + track_genre` и `StandardScaler` по аудио-фичам (`danceability`, `energy`, `valence`, `tempo`, `acousticness`, `instrumentalness`, `speechiness`, вес `0.6`).
   - Объединение в `scipy.sparse.csr_matrix` (`float32`) и L2-нормализация (`sklearn.preprocessing.normalize`).
   - Загрузка `Last.fm 360K` (`implicit.datasets.lastfm.get_lastfm()`), применение `bm25_weight`, обучение `AlternatingLeastSquares(factors=64, regularization=0.05, iterations=15, random_state=42)`.
   - Построение компактного словаря нормализованных имен артистов к их индексам в ALS модели (или предрасчитанной таблицы топ-30 похожих артистов для минимального расхода RAM).
   - Сохранение в `artifacts/`: `spotify_catalog.parquet`, `content_matrix.npz`, `lastfm_als.joblib`, `meta_indexes.joblib`.
   - Вывод в лог статистики (размер каталога, время, размер артефактов) и sanity check: топ-5 похожих треков для 2 тестовых песен.

### Checkpoint 4
- [ ] `ruff check scripts/` — 0 ошибок.
- [ ] Сухой прогон импортов и синтаксиса `python -m py_compile scripts/build_ml_artifacts.py`.
- [ ] При наличии интернета: тестовый запуск `python scripts/build_ml_artifacts.py` создает непустые файлы в `artifacts/` и печатает осмысленные похожие треки.

---

## Phase 5: Core Services (`MusicService` & `HybridRecommenderService`)
**Цель:** связать кеш `file_id`, загрузку и гибридный рекомендательный движок.

### Задачи
1. Реализовать `src/music_bot/services/music_service.py` (`MusicService`):
   - `search_tracks(query: str)` -> поиск через `YouTubeMusicClient` + сохранение кандидатов в `SearchCache`.
   - `get_cached_track(source_id: str)` -> проверка БД.
   - `prepare_download(candidate: TrackCandidate)` -> контекстный менеджер / метод под `asyncio.Semaphore(max_concurrent_downloads)`: создает `TemporaryDirectory`, скачивает MP3, готовит обложку и thumbnail, прошивает ID3-теги с `BOT_TAG`, отдает пути хендлеру для отправки, а после выхода гарантированно удаляет `TemporaryDirectory`.
   - `save_downloaded_track(...)` -> сохраняет `telegram_file_id` в `TrackRepository` и записывает `Interaction(download, +1.0)`.
   - `resolve_daily_track(artist: str, title: str)` -> если трека еще нет в БД, ищет лучший матч в YouTube Music (`limit=1`) и подготавливает к скачиванию.
2. Реализовать `src/music_bot/services/recommender.py` (`HybridRecommenderService`):
   - Загрузка артефактов из `artifacts/` при инициализации (с graceful fallback, если файлов нет).
   - Метод `train_local_als(interactions)` — обучает легкий `implicit.als.AlternatingLeastSquares` по локальным взаимодействиям бота при `>= 50` записях и `>= 5` пользователях (в `asyncio.to_thread`).
   - Метод `generate_for_user(user_id, user_interactions, limit=5) -> list[DailyTrackItem]`:
     - **Cold Start (0 взаимодействий):** 5 разнообразных популярных треков из разных жанров.
     - **Hybrid Mode:** комбинация `0.50 * ContentScore` (взвешенный профиль в `content_matrix`: like `+2.0`, download `+1.0`, dislike `-1.5`) + `0.30 * LastFmArtistScore` + `0.20 * LocalBotALSScore` (нормализованные через `MinMaxScaler`).
     - Исключение уже скачанных/дизлайкнутых треков; не более 1 трека одного артиста в дневной подборке.
   - Метод `refresh_all_daily_recommendations()` для ночного запуска через `APScheduler`.
3. Написать `tests/test_recommender.py` (тест Cold Start, тест гибридного ранжирования на синтетических матрицах, проверка исключения дизлайкнутых треков и лимита 1 трек на артиста).

### Checkpoint 5
- [ ] `ruff check src/ tests/` — 0 ошибок.
- [ ] `pytest tests/test_recommender.py` — все тесты проходят.

---

## Phase 6: Telegram Bot Layer (`aiogram` v3.x)
**Цель:** реализовать пользовательский интерфейс, клавиатуры, middleware и обработчики команд.

### Задачи
1. Реализовать `src/music_bot/bot/callbacks.py`:
   - `TrackSelectCB(CallbackData, prefix="trk")`: `video_id: str`
   - `DailyTrackCB(CallbackData, prefix="dly")`: `rec_id: int`
   - `DailyAllCB(CallbackData, prefix="dlyall")`: `date_str: str`
   - `ReactionCB(CallbackData, prefix="rct")`: `track_id: int`, `action: Literal["like", "dislike"]`
2. Реализовать `src/music_bot/bot/keyboards.py`:
   - Главное `ReplyKeyboardMarkup` с кнопкой `🎧 Треки дня`.
   - `build_search_keyboard(candidates)` — до 5 inline-кнопок формата `{artist} - {title} [{MM:SS}]`.
   - `build_reaction_keyboard(track_id)` — `❤️ Нравится` / `👎 Не мое`.
   - `build_daily_keyboard(recs, rec_date)` — кнопки по каждому треку дня + кнопка `⬇️ Скачать все 5`.
3. Реализовать `src/music_bot/bot/middlewares.py`:
   - `DbSessionMiddleware` (передача `AsyncSession` в data)
   - `UserRegistrationMiddleware` (upsert юзера при каждом сообщении/колбэке)
   - `ThrottlingMiddleware` (защита от спама запросами, 1 сек между поисками на юзера)
4. Реализовать хендлеры:
   - `handlers/start.py`: `/start`, `/help`, приветствие и главное меню.
   - `handlers/search.py`: прием текстового запроса -> поиск -> список кнопок с длительностью -> обработка `TrackSelectCB` (кеш `file_id` или скачивание с индикацией статуса + прикрепление кнопок `❤️ / 👎`).
   - `handlers/recommendations.py`: команда `/daily` и кнопка `🎧 Треки дня` -> получение подборки на сегодня (или генерация на лету) -> ленивое скачивание по нажатию на трек / «Скачать все 5» -> обработка `ReactionCB` с обновлением `interactions` и уведомлением в `callback.answer(...)`.

### Checkpoint 6
- [ ] `ruff check src/` — 0 ошибок.
- [ ] Проверка лимита 64 байта для всех `CallbackData` с максимальными значениями полей (`len(cb.pack().encode("utf-8")) <= 64`).

---

## Phase 7: Composition Root, Scheduler, Docs & Final Audit
**Цель:** собрать приложение в `main.py`, подключить ночной пересчет и оформить документацию.

### Задачи
1. Реализовать `src/music_bot/main.py`:
   - Настройка `logging` по `settings.log_level`.
   - Инициализация БД (`init_db`), `aiohttp.ClientSession`, всех клиентов, сервисов и `HybridRecommenderService`.
   - Настройка `AsyncIOScheduler` (`CronTrigger(hour=settings.daily_recs_hour, minute=0)`) для ночного обновления `daily_recommendations`.
   - Регистрация middlewares и роутеров в `Dispatcher`, запуск `dp.start_polling(bot)` с корректным `shutdown` (закрытие `session`, `engine`, `scheduler`).
2. Написать подробный `README.md`:
   - Требования: Python 3.13+, `ffmpeg` (команды установки через `winget`/`choco` для Windows и `apt` для Linux).
   - Установка зависимостей (`uv venv --python 3.13` и `uv pip install -e ".[dev]"` или стандартный `venv`).
   - Настройка `.env` из `.env.example`.
   - Запуск `python scripts/build_ml_artifacts.py`.
   - Запуск проверок (`ruff check .`, `pytest`) и старт бота (`python -m music_bot.main`).
3. Финальный аудит всех файлов по разделу 4 `agents.md`.

### Final Verification Checkpoint
- [ ] `ruff check .` — 0 замечаний.
- [ ] `pytest -v` — 100% тестов зеленые.
- [ ] `python -c "import music_bot.main"` — импортируется чисто без циклических зависимостей.
- [ ] В коде отсутствуют `TODO`, `pass`-заглушки, `NotImplementedError` и `lightfm`.