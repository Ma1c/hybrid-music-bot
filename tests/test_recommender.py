"""Tests for HybridRecommenderService cold start, hybrid scoring, and fallback mode."""

from pathlib import Path

import numpy as np
import pandas as pd
from scipy import sparse

from music_bot.domain.models import InteractionRecord
from music_bot.services.recommender import HybridRecommenderService


def _build_synthetic_recommender(tmp_path: Path) -> HybridRecommenderService:
    rec = HybridRecommenderService(artifacts_dir=tmp_path, daily_recs_count=5)

    rows = [
        ("Artist A", "Track A1", "electronic", 90, "artist a", "track a1", "artist a - track a1"),
        ("Artist A", "Track A2", "electronic", 85, "artist a", "track a2", "artist a - track a2"),
        ("Artist B", "Track B1", "electronic", 80, "artist b", "track b1", "artist b - track b1"),
        ("Artist C", "Track C1", "rock", 95, "artist c", "track c1", "artist c - track c1"),
        ("Artist D", "Track D1", "jazz", 70, "artist d", "track d1", "artist d - track d1"),
        ("Artist E", "Track E1", "pop", 88, "artist e", "track e1", "artist e - track e1"),
        ("Artist F", "Track F1", "ambient", 60, "artist f", "track f1", "artist f - track f1"),
    ]
    catalog = pd.DataFrame(
        rows,
        columns=[
            "primary_artist",
            "track_name",
            "track_genre",
            "popularity",
            "norm_artist",
            "norm_title",
            "normalized_key",
        ],
    )

    # Feature vectors: A1, A2, B1 share dim 0 (electronic); C1 dim 1; D1 dim 2; E1 dim 3; F1 dim 4
    mat = np.array(
        [
            [1.0, 0.0, 0.0, 0.0, 0.0],
            [0.95, 0.05, 0.0, 0.0, 0.0],
            [0.9, 0.1, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float32,
    )
    content_matrix = sparse.csr_matrix(mat, dtype=np.float32)

    key_to_idx = {key: i for i, key in enumerate(catalog["normalized_key"].tolist())}
    artist_to_indices: dict[str, list[int]] = {}
    for i, a in enumerate(catalog["norm_artist"].tolist()):
        artist_to_indices.setdefault(a, []).append(i)

    lastfm_similar = {
        "artist a": [("artist b", 0.95)],
    }

    rec.load_in_memory_artifacts(
        catalog=catalog,
        content_matrix=content_matrix,
        key_to_idx=key_to_idx,
        artist_to_indices=artist_to_indices,
        lastfm_similar=lastfm_similar,
    )
    return rec


async def test_cold_start_returns_diverse_genres_and_unique_artists(tmp_path: Path) -> None:
    rec = _build_synthetic_recommender(tmp_path)
    items = await rec.generate_for_user(user_id=1, user_interactions=[], limit=5)

    assert len(items) == 5
    artists = [item.artist for item in items]
    genres = [item.genre for item in items]
    assert len(set(artists)) == 5
    assert len(set(genres)) == 5


async def test_hybrid_mode_prioritizes_content_and_lastfm_and_excludes_seen(tmp_path: Path) -> None:
    rec = _build_synthetic_recommender(tmp_path)
    interactions = [
        InteractionRecord(
            user_id=42,
            track_id=1,
            event_type="like",
            weight=2.0,
            artist="Artist A",
            title="Track A1",
            normalized_key="artist a - track a1",
            genre="electronic",
        ),
        InteractionRecord(
            user_id=42,
            track_id=4,
            event_type="dislike",
            weight=-1.5,
            artist="Artist C",
            title="Track C1",
            normalized_key="artist c - track c1",
            genre="rock",
        ),
    ]

    items = await rec.generate_for_user(user_id=42, user_interactions=interactions, limit=4)

    recommended_pairs = {(item.artist, item.title) for item in items}
    assert ("Artist A", "Track A1") not in recommended_pairs
    assert ("Artist C", "Track C1") not in recommended_pairs
    # Artist B (Track B1) should rank #1 due to both content similarity and Last.fm neighbor boost
    assert items[0].artist == "Artist B"
    assert items[0].title == "Track B1"
    # Max 1 track per artist
    assert len({item.artist for item in items}) == len(items)


async def test_graceful_fallback_without_artifacts(tmp_path: Path) -> None:
    rec = HybridRecommenderService(artifacts_dir=tmp_path / "missing", daily_recs_count=5)
    items = await rec.generate_for_user(user_id=1, user_interactions=[], limit=5)

    assert len(items) == 5
    assert all(item.artist and item.title for item in items)
