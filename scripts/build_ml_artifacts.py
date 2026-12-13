"""Offline ML pipeline: build Spotify content matrix and Last.fm 360K artist ALS priors."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from datasets import load_dataset
from implicit.als import AlternatingLeastSquares
from implicit.datasets.lastfm import get_lastfm
from implicit.nearest_neighbours import bm25_weight
from scipy import sparse
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import StandardScaler, normalize

from music_bot.config import Settings
from music_bot.utils.text import make_normalized_key, normalize_text

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("build_ml_artifacts")

AUDIO_FEATURES = [
    "danceability",
    "energy",
    "valence",
    "tempo",
    "acousticness",
    "instrumentalness",
    "speechiness",
]


def build_spotify_artifacts(artifacts_dir: Path) -> pd.DataFrame:
    """Download Spotify dataset, deduplicate, and build L2-normalized content matrix."""
    t0 = time.perf_counter()
    logger.info("Loading 'maharshipandya/spotify-tracks-dataset' from Hugging Face...")
    dataset = load_dataset("maharshipandya/spotify-tracks-dataset", split="train")
    df = dataset.to_pandas()

    df = df.dropna(subset=["artists", "track_name", "track_genre"]).copy()
    for col in AUDIO_FEATURES:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    df["popularity"] = pd.to_numeric(df["popularity"], errors="coerce").fillna(0).astype(int)

    df["primary_artist"] = (
        df["artists"].astype(str).str.split(";").str[0].str.strip()
    )
    df["display_artists"] = df["artists"].astype(str).str.replace(";", ", ", regex=False)
    df["norm_artist"] = df["primary_artist"].map(normalize_text)
    df["norm_title"] = df["track_name"].astype(str).map(normalize_text)
    df["normalized_key"] = [
        make_normalized_key(a, t)
        for a, t in zip(df["primary_artist"], df["track_name"], strict=False)
    ]

    df = df[(df["norm_artist"] != "") & (df["norm_title"] != "")].copy()
    df = (
        df.sort_values("popularity", ascending=False)
        .drop_duplicates(subset=["normalized_key"], keep="first")
        .reset_index(drop=True)
    )
    logger.info("Spotify catalog cleaned: %d unique tracks", len(df))

    text_corpus = (
        df["display_artists"].astype(str) + " " + df["track_genre"].astype(str)
    ).tolist()
    tfidf = TfidfVectorizer(max_features=15000, ngram_range=(1, 2), dtype=np.float32)
    tfidf_matrix = tfidf.fit_transform(text_corpus)

    scaler = StandardScaler()
    audio_scaled = scaler.fit_transform(df[AUDIO_FEATURES].to_numpy(dtype=np.float32))
    audio_weighted = (audio_scaled * np.float32(0.6)).astype(np.float32)
    audio_sparse = sparse.csr_matrix(audio_weighted, dtype=np.float32)

    combined = sparse.hstack([tfidf_matrix, audio_sparse], format="csr", dtype=np.float32)
    content_matrix = normalize(combined, norm="l2", copy=False).astype(np.float32)

    catalog_cols = [
        "display_artists",
        "primary_artist",
        "track_name",
        "track_genre",
        "popularity",
        "norm_artist",
        "norm_title",
        "normalized_key",
    ]
    catalog_df = df[catalog_cols].rename(columns={"display_artists": "artists"})
    catalog_df.to_parquet(artifacts_dir / "spotify_catalog.parquet", index=False)
    sparse.save_npz(artifacts_dir / "content_matrix.npz", content_matrix)
    joblib.dump(
        {"tfidf": tfidf, "scaler": scaler, "audio_features": AUDIO_FEATURES},
        artifacts_dir / "tfidf_scaler.joblib",
        compress=3,
    )

    key_to_idx: dict[str, int] = {
        key: idx for idx, key in enumerate(catalog_df["normalized_key"].tolist())
    }
    artist_to_indices: dict[str, list[int]] = {}
    for idx, norm_artist in enumerate(catalog_df["norm_artist"].tolist()):
        artist_to_indices.setdefault(norm_artist, []).append(idx)

    joblib.dump(
        {"key_to_idx": key_to_idx, "artist_to_indices": artist_to_indices},
        artifacts_dir / "meta_indexes.joblib",
        compress=3,
    )

    elapsed = time.perf_counter() - t0
    logger.info(
        "Built Spotify artifacts in %.2fs (matrix shape=%s, nnz=%d)",
        elapsed,
        content_matrix.shape,
        content_matrix.nnz,
    )
    return catalog_df


def build_lastfm_artifacts(artifacts_dir: Path, catalog_artists: set[str]) -> None:
    """Download Last.fm 360K, train BM25-weighted ALS, and save top-30 artist neighbors."""
    t0 = time.perf_counter()
    logger.info("Loading Last.fm 360K dataset via implicit...")
    artists, _users, artist_user_plays = get_lastfm()

    # implicit ALS expects (n_users, n_items)
    user_artist = artist_user_plays.T.tocsr()
    weighted = bm25_weight(user_artist, K1=100, B=0.8).tocsr().astype(np.float32)

    model = AlternatingLeastSquares(
        factors=64,
        regularization=0.05,
        iterations=15,
        random_state=42,
    )
    model.fit(weighted)

    norm_artist_names = [normalize_text(str(name)) for name in artists]
    similar_artists: dict[str, list[tuple[str, float]]] = {}

    # Precompute top-30 neighbors for artists present in our Spotify catalog
    for item_id, norm_name in enumerate(norm_artist_names):
        if not norm_name or norm_name not in catalog_artists:
            continue
        if norm_name in similar_artists:
            continue
        neighbor_ids, scores = model.similar_items(item_id, N=31)
        neighbors: list[tuple[str, float]] = []
        for nid, score in zip(neighbor_ids, scores, strict=False):
            if int(nid) == item_id:
                continue
            target_norm = norm_artist_names[int(nid)]
            if target_norm and target_norm != norm_name:
                neighbors.append((target_norm, float(score)))
            if len(neighbors) >= 30:
                break
        if neighbors:
            similar_artists[norm_name] = neighbors

    joblib.dump(
        {"similar_artists": similar_artists, "factors": 64},
        artifacts_dir / "lastfm_als.joblib",
        compress=3,
    )
    elapsed = time.perf_counter() - t0
    logger.info(
        "Built Last.fm ALS artist neighbor table in %.2fs (%d matched catalog artists)",
        elapsed,
        len(similar_artists),
    )


def run_sanity_check(artifacts_dir: Path, catalog_df: pd.DataFrame) -> None:
    """Log artifact sizes and top-5 content neighbors for two sample tracks."""
    for path in sorted(artifacts_dir.iterdir()):
        if path.is_file():
            size_mb = path.stat().st_size / (1024 * 1024)
            logger.info("Artifact: %s (%.2f MB)", path.name, size_mb)

    content_matrix = sparse.load_npz(artifacts_dir / "content_matrix.npz")
    sample_indices = [0, min(100, len(catalog_df) - 1)]
    for idx in sample_indices:
        row = catalog_df.iloc[idx]
        scores = content_matrix.dot(content_matrix[idx].T).toarray().ravel()
        top_ids = np.argsort(-scores)[1:6]
        logger.info(
            "Sanity check for '%s - %s' (%s):",
            row["primary_artist"],
            row["track_name"],
            row["track_genre"],
        )
        for rank, tid in enumerate(top_ids, start=1):
            t = catalog_df.iloc[int(tid)]
            logger.info(
                "  %d. %s - %s [%s] (score=%.3f)",
                rank,
                t["primary_artist"],
                t["track_name"],
                t["track_genre"],
                float(scores[int(tid)]),
            )


def main() -> None:
    """Entry point for building all ML artifacts."""
    try:
        settings = Settings()  # type: ignore[call-arg]
        artifacts_dir = settings.artifacts_dir
    except Exception:
        artifacts_dir = Path("./artifacts")

    artifacts_dir.mkdir(parents=True, exist_ok=True)
    catalog_df = build_spotify_artifacts(artifacts_dir)
    catalog_artists = set(catalog_df["norm_artist"].tolist())
    build_lastfm_artifacts(artifacts_dir, catalog_artists)
    run_sanity_check(artifacts_dir, catalog_df)


if __name__ == "__main__":
    main()
