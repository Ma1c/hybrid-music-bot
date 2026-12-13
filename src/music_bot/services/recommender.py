"""Hybrid recommendation service combining Spotify content, Last.fm ALS, and local ALS."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from implicit.als import AlternatingLeastSquares
from scipy import sparse
from sklearn.preprocessing import MinMaxScaler
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from music_bot.domain.models import DailyTrackItem, InteractionRecord, TrackRecord
from music_bot.infrastructure.repositories import (
    DailyRecRepository,
    InteractionRepository,
    TrackRepository,
    UserRepository,
)
from music_bot.utils.text import normalize_text

logger = logging.getLogger(__name__)

_MIN_LOCAL_INTERACTIONS = 50
_MIN_LOCAL_USERS = 5

_FALLBACK_COLD_START: list[tuple[str, str, str]] = [
    ("Daft Punk", "Instant Crush", "electronic"),
    ("The Weeknd", "Blinding Lights", "synthpop"),
    ("Linkin Park", "Numb", "rock"),
    ("Arctic Monkeys", "Do I Wanna Know?", "indie rock"),
    ("Billie Eilish", "bad guy", "pop"),
]


def _minmax_scale(scores: np.ndarray) -> np.ndarray:
    """Scale a 1D score array to [0, 1] safely even if constant."""
    if scores.size == 0:
        return scores
    min_val = float(np.min(scores))
    max_val = float(np.max(scores))
    if max_val - min_val < 1e-9:
        return np.zeros_like(scores, dtype=np.float32)
    scaled = MinMaxScaler().fit_transform(scores.reshape(-1, 1)).ravel()
    return scaled.astype(np.float32)


class HybridRecommenderService:
    """Generates personalized 'Tracks of the Day' using content + Last.fm + local ALS."""

    def __init__(self, artifacts_dir: Path, daily_recs_count: int = 5) -> None:
        self._artifacts_dir = artifacts_dir
        self._daily_recs_count = daily_recs_count

        self._artifacts_loaded = False
        self._catalog: pd.DataFrame | None = None
        self._content_matrix: sparse.csr_matrix | None = None
        self._key_to_idx: dict[str, int] = {}
        self._artist_to_indices: dict[str, list[int]] = {}
        self._lastfm_similar: dict[str, list[tuple[str, float]]] = {}

        self._local_als: AlternatingLeastSquares | None = None
        self._local_user_to_idx: dict[int, int] = {}
        self._local_item_keys: list[str] = []
        self._local_key_to_item_idx: dict[str, int] = {}

        self.load_artifacts()

    def load_artifacts(self) -> bool:
        """Load precomputed Spotify & Last.fm artifacts from disk if present."""
        catalog_path = self._artifacts_dir / "spotify_catalog.parquet"
        matrix_path = self._artifacts_dir / "content_matrix.npz"
        indexes_path = self._artifacts_dir / "meta_indexes.joblib"
        lastfm_path = self._artifacts_dir / "lastfm_als.joblib"

        required = [catalog_path, matrix_path, indexes_path, lastfm_path]
        if not all(p.exists() for p in required):
            logger.warning(
                "ML artifacts not found in %s. Recommender running in fallback mode.",
                self._artifacts_dir,
            )
            self._artifacts_loaded = False
            return False

        self._catalog = pd.read_parquet(catalog_path)
        self._content_matrix = sparse.load_npz(matrix_path).tocsr().astype(np.float32)
        indexes = joblib.load(indexes_path)
        self._key_to_idx = indexes["key_to_idx"]
        self._artist_to_indices = indexes["artist_to_indices"]
        lastfm_data = joblib.load(lastfm_path)
        self._lastfm_similar = lastfm_data["similar_artists"]
        self._artifacts_loaded = True
        logger.info("Loaded ML artifacts: %d catalog tracks", len(self._catalog))
        return True

    def load_in_memory_artifacts(
        self,
        catalog: pd.DataFrame,
        content_matrix: sparse.csr_matrix,
        key_to_idx: dict[str, int],
        artist_to_indices: dict[str, list[int]],
        lastfm_similar: dict[str, list[tuple[str, float]]],
    ) -> None:
        """Inject prebuilt in-memory artifacts (used for testing or custom pipelines)."""
        self._catalog = catalog.reset_index(drop=True)
        self._content_matrix = content_matrix.tocsr().astype(np.float32)
        self._key_to_idx = key_to_idx
        self._artist_to_indices = artist_to_indices
        self._lastfm_similar = lastfm_similar
        self._artifacts_loaded = True

    async def train_local_als(self, all_interactions: Sequence[InteractionRecord]) -> bool:
        """Train lightweight local ALS model if enough bot interaction data exists."""
        distinct_users = {item.user_id for item in all_interactions}
        if (
            len(all_interactions) < _MIN_LOCAL_INTERACTIONS
            or len(distinct_users) < _MIN_LOCAL_USERS
        ):
            logger.info(
                "Skipping local ALS training (interactions=%d, users=%d)",
                len(all_interactions),
                len(distinct_users),
            )
            return False

        return await asyncio.to_thread(self._train_local_als_sync, all_interactions)

    def _train_local_als_sync(self, all_interactions: Sequence[InteractionRecord]) -> bool:
        pair_weights: dict[tuple[int, str], float] = {}
        for inter in all_interactions:
            if not inter.normalized_key:
                continue
            key = (inter.user_id, inter.normalized_key)
            pair_weights[key] = pair_weights.get(key, 0.0) + inter.weight

        positive_pairs = [(u, k, w) for (u, k), w in pair_weights.items() if w > 0.0]
        if not positive_pairs:
            return False

        users = sorted({u for u, _, _ in positive_pairs})
        items = sorted({k for _, k, _ in positive_pairs})
        user_to_idx = {u: idx for idx, u in enumerate(users)}
        item_to_idx = {k: idx for idx, k in enumerate(items)}

        rows = [user_to_idx[u] for u, _, _ in positive_pairs]
        cols = [item_to_idx[k] for _, k, _ in positive_pairs]
        vals = [np.float32(w) for _, _, w in positive_pairs]

        matrix = sparse.csr_matrix(
            (vals, (rows, cols)),
            shape=(len(users), len(items)),
            dtype=np.float32,
        )
        model = AlternatingLeastSquares(
            factors=32,
            regularization=0.05,
            iterations=15,
            random_state=42,
        )
        model.fit(matrix)

        self._local_als = model
        self._local_user_to_idx = user_to_idx
        self._local_item_keys = items
        self._local_key_to_item_idx = item_to_idx
        logger.info("Trained local Bot ALS on %d users and %d tracks", len(users), len(items))
        return True

    async def generate_for_user(
        self,
        user_id: int,
        user_interactions: Sequence[InteractionRecord],
        limit: int | None = None,
        fallback_tracks: Sequence[TrackRecord] = (),
    ) -> list[DailyTrackItem]:
        """Generate up to `limit` personalized daily track recommendations."""
        target_limit = limit or self._daily_recs_count
        return await asyncio.to_thread(
            self._generate_sync,
            user_id,
            user_interactions,
            target_limit,
            fallback_tracks,
        )

    def _generate_sync(
        self,
        user_id: int,
        user_interactions: Sequence[InteractionRecord],
        limit: int,
        fallback_tracks: Sequence[TrackRecord],
    ) -> list[DailyTrackItem]:
        excluded_keys = {i.normalized_key for i in user_interactions if i.normalized_key}

        if not self._artifacts_loaded or self._catalog is None or self._content_matrix is None:
            return self._fallback_recommendations(excluded_keys, limit, fallback_tracks)

        if not user_interactions:
            return self._cold_start_recommendations(limit)

        n_tracks = len(self._catalog)
        content_raw = self._compute_content_scores(user_interactions, n_tracks)
        lastfm_raw = self._compute_lastfm_scores(user_interactions, n_tracks)
        local_raw = self._compute_local_als_scores(user_id, n_tracks)

        if (
            float(np.max(np.abs(content_raw))) < 1e-9
            and float(np.max(np.abs(lastfm_raw))) < 1e-9
            and float(np.max(np.abs(local_raw))) < 1e-9
        ):
            return self._cold_start_recommendations(limit, excluded_keys=excluded_keys)

        content_norm = _minmax_scale(content_raw)
        lastfm_norm = _minmax_scale(lastfm_raw)
        local_norm = _minmax_scale(local_raw)

        final_scores = (
            np.float32(0.50) * content_norm
            + np.float32(0.30) * lastfm_norm
            + np.float32(0.20) * local_norm
        )

        ranked_indices = np.argsort(-final_scores)
        results: list[DailyTrackItem] = []
        used_artists: set[str] = set()

        for idx_raw in ranked_indices:
            idx = int(idx_raw)
            row = self._catalog.iloc[idx]
            norm_key = str(row["normalized_key"])
            norm_artist = str(row["norm_artist"])

            if norm_key in excluded_keys or norm_artist in used_artists:
                continue

            c_val = float(content_norm[idx]) * 0.50
            l_val = float(lastfm_norm[idx]) * 0.30
            b_val = float(local_norm[idx]) * 0.20
            if l_val >= c_val and l_val >= b_val and l_val > 0:
                reason = "Похожий исполнитель (Last.fm)"
            elif b_val > c_val and b_val > 0:
                reason = "Популярно у похожих слушателей"
            else:
                reason = "Похоже по звучанию и жанру"

            used_artists.add(norm_artist)
            results.append(
                DailyTrackItem(
                    rank=len(results) + 1,
                    artist=str(row["primary_artist"]),
                    title=str(row["track_name"]),
                    genre=str(row["track_genre"]) if row["track_genre"] else None,
                    reason=reason,
                )
            )
            if len(results) >= limit:
                break

        return results

    def _compute_content_scores(
        self,
        user_interactions: Sequence[InteractionRecord],
        n_tracks: int,
    ) -> np.ndarray:
        assert self._content_matrix is not None
        profile_vec = np.zeros((1, self._content_matrix.shape[1]), dtype=np.float32)
        has_signal = False

        for inter in user_interactions:
            idx = self._key_to_idx.get(inter.normalized_key)
            if idx is not None:
                profile_vec += self._content_matrix[idx].toarray() * np.float32(inter.weight)
                has_signal = True
                continue

            norm_artist = normalize_text(inter.artist)
            artist_indices = self._artist_to_indices.get(norm_artist)
            if artist_indices:
                # Average first few tracks of matching artist if exact track isn't in Spotify
                sample_ids = artist_indices[:3]
                mean_vec = self._content_matrix[sample_ids].mean(axis=0)
                profile_vec += np.asarray(mean_vec, dtype=np.float32) * np.float32(inter.weight)
                has_signal = True

        if not has_signal or float(np.linalg.norm(profile_vec)) < 1e-9:
            return np.zeros(n_tracks, dtype=np.float32)

        profile_sparse = sparse.csr_matrix(profile_vec, dtype=np.float32)
        return self._content_matrix.dot(profile_sparse.T).toarray().ravel().astype(np.float32)

    def _compute_lastfm_scores(
        self,
        user_interactions: Sequence[InteractionRecord],
        n_tracks: int,
    ) -> np.ndarray:
        scores = np.zeros(n_tracks, dtype=np.float32)
        if not self._lastfm_similar:
            return scores

        for inter in user_interactions:
            if inter.weight <= 0:
                continue
            norm_artist = normalize_text(inter.artist)
            neighbors = self._lastfm_similar.get(norm_artist, [])
            for neighbor_artist, sim_score in neighbors:
                for cat_idx in self._artist_to_indices.get(neighbor_artist, ()):
                    scores[cat_idx] += np.float32(sim_score * inter.weight)

        return scores

    def _compute_local_als_scores(self, user_id: int, n_tracks: int) -> np.ndarray:
        scores = np.zeros(n_tracks, dtype=np.float32)
        if self._local_als is None or user_id not in self._local_user_to_idx:
            return scores

        u_idx = self._local_user_to_idx[user_id]
        user_factor = self._local_als.user_factors[u_idx]
        item_scores = self._local_als.item_factors @ user_factor
        for item_idx, item_key in enumerate(self._local_item_keys):
            cat_idx = self._key_to_idx.get(item_key)
            if cat_idx is not None:
                scores[cat_idx] = np.float32(item_scores[item_idx])
        return scores

    def _cold_start_recommendations(
        self,
        limit: int,
        excluded_keys: set[str] | None = None,
    ) -> list[DailyTrackItem]:
        assert self._catalog is not None
        excluded = excluded_keys or set()
        sorted_df = self._catalog.sort_values("popularity", ascending=False)

        results: list[DailyTrackItem] = []
        used_genres: set[str] = set()
        used_artists: set[str] = set()

        # Pass 1: maximize genre diversity
        for _, row in sorted_df.iterrows():
            norm_key = str(row["normalized_key"])
            norm_artist = str(row["norm_artist"])
            genre = str(row["track_genre"] or "")
            if norm_key in excluded or norm_artist in used_artists or genre in used_genres:
                continue
            used_genres.add(genre)
            used_artists.add(norm_artist)
            results.append(
                DailyTrackItem(
                    rank=len(results) + 1,
                    artist=str(row["primary_artist"]),
                    title=str(row["track_name"]),
                    genre=genre or None,
                    reason=f"Популярно в жанре {genre}" if genre else "Популярный трек",
                )
            )
            if len(results) >= limit:
                return results

        # Pass 2: fill remaining slots if fewer distinct genres than limit
        for _, row in sorted_df.iterrows():
            norm_key = str(row["normalized_key"])
            norm_artist = str(row["norm_artist"])
            genre = str(row["track_genre"] or "")
            if norm_key in excluded or norm_artist in used_artists:
                continue
            used_artists.add(norm_artist)
            results.append(
                DailyTrackItem(
                    rank=len(results) + 1,
                    artist=str(row["primary_artist"]),
                    title=str(row["track_name"]),
                    genre=genre or None,
                    reason="Популярный трек",
                )
            )
            if len(results) >= limit:
                break

        return results

    def _fallback_recommendations(
        self,
        excluded_keys: set[str],
        limit: int,
        fallback_tracks: Sequence[TrackRecord],
    ) -> list[DailyTrackItem]:
        results: list[DailyTrackItem] = []
        used_artists: set[str] = set()

        for track in fallback_tracks:
            norm_artist = normalize_text(track.artist)
            if track.normalized_key in excluded_keys or norm_artist in used_artists:
                continue
            used_artists.add(norm_artist)
            results.append(
                DailyTrackItem(
                    rank=len(results) + 1,
                    artist=track.artist,
                    title=track.title,
                    genre=track.genre,
                    reason="Популярно среди пользователей бота",
                    track_id=track.id,
                )
            )
            if len(results) >= limit:
                return results

        for artist, title, genre in _FALLBACK_COLD_START:
            norm_artist = normalize_text(artist)
            if norm_artist in used_artists:
                continue
            used_artists.add(norm_artist)
            results.append(
                DailyTrackItem(
                    rank=len(results) + 1,
                    artist=artist,
                    title=title,
                    genre=genre,
                    reason="Стартовая подборка редакции",
                )
            )
            if len(results) >= limit:
                break

        return results

    async def refresh_all_daily_recommendations(
        self,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> int:
        """Nightly job: retrain local ALS and refresh daily recommendations for all users."""
        today = date.today()
        async with session_factory() as session:
            inter_repo = InteractionRepository(session)
            all_interactions = await inter_repo.get_all_interactions()
            await self.train_local_als(all_interactions)

            user_ids = await UserRepository(session).get_active_user_ids()
            fallback_tracks = await TrackRepository(session).list_all(limit=200)
            daily_repo = DailyRecRepository(session)

            updated_users = 0
            for user_id in user_ids:
                user_inters = await inter_repo.get_user_interactions(user_id)
                recs = await self.generate_for_user(
                    user_id=user_id,
                    user_interactions=user_inters,
                    limit=self._daily_recs_count,
                    fallback_tracks=fallback_tracks,
                )
                await daily_repo.replace_daily_recs(user_id, today, recs)
                updated_users += 1

            await session.commit()
            logger.info("Refreshed daily recommendations for %d users", updated_users)
            return updated_users
