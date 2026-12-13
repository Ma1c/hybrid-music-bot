"""Async SQLAlchemy 2.0 repositories for users, tracks, interactions, and daily recs."""

from collections.abc import Sequence
from datetime import UTC, date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from music_bot.domain.models import DailyTrackItem, InteractionRecord, TrackRecord
from music_bot.infrastructure.database import (
    INTERACTION_WEIGHTS,
    DailyRecommendationModel,
    InteractionModel,
    InteractionType,
    TrackModel,
    UserModel,
)


def _to_track_record(row: TrackModel) -> TrackRecord:
    return TrackRecord(
        id=row.id,
        source_id=row.source_id,
        title=row.title,
        artist=row.artist,
        normalized_key=row.normalized_key,
        duration_sec=row.duration_sec,
        telegram_file_id=row.telegram_file_id,
        genre=row.genre,
    )


class UserRepository:
    """Data access for Telegram users."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert_user(
        self,
        user_id: int,
        username: str | None,
        first_name: str,
    ) -> UserModel:
        """Insert a new user or update their metadata and last_active_at."""
        now = datetime.now(UTC)
        user = await self._session.get(UserModel, user_id)
        if user is None:
            user = UserModel(
                id=user_id,
                username=username,
                first_name=first_name,
                created_at=now,
                last_active_at=now,
            )
            self._session.add(user)
        else:
            user.username = username
            user.first_name = first_name
            user.last_active_at = now
        await self._session.flush()
        return user

    async def get_active_user_ids(self) -> list[int]:
        """Return all registered user IDs."""
        stmt = select(UserModel.id)
        result = await self._session.execute(stmt)
        return list(result.scalars().all())


class TrackRepository:
    """Data access for cached tracks."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_source_id(self, source_id: str) -> TrackRecord | None:
        """Fetch a cached track by YouTube video_id."""
        stmt = select(TrackModel).where(TrackModel.source_id == source_id)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return _to_track_record(row) if row is not None else None

    async def get_by_id(self, track_id: int) -> TrackRecord | None:
        """Fetch a cached track by internal primary key."""
        row = await self._session.get(TrackModel, track_id)
        return _to_track_record(row) if row is not None else None

    async def get_by_normalized_key(self, normalized_key: str) -> TrackRecord | None:
        """Fetch a cached track by normalized 'artist - title' key."""
        stmt = select(TrackModel).where(TrackModel.normalized_key == normalized_key).limit(1)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return _to_track_record(row) if row is not None else None

    async def create(
        self,
        source_id: str,
        title: str,
        artist: str,
        normalized_key: str,
        duration_sec: int,
        telegram_file_id: str,
        genre: str | None = None,
    ) -> TrackRecord:
        """Persist a newly uploaded track and its Telegram file_id."""
        existing = await self.get_by_source_id(source_id)
        if existing is not None:
            return existing

        row = TrackModel(
            source_id=source_id,
            title=title,
            artist=artist,
            normalized_key=normalized_key,
            duration_sec=duration_sec,
            telegram_file_id=telegram_file_id,
            genre=genre,
        )
        self._session.add(row)
        await self._session.flush()
        return _to_track_record(row)

    async def list_all(self, limit: int = 1000) -> list[TrackRecord]:
        """List cached tracks up to limit."""
        stmt = select(TrackModel).order_by(TrackModel.id.desc()).limit(limit)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_to_track_record(r) for r in rows]

    async def search_by_query(self, norm_query: str, limit: int = 10) -> list[TrackRecord]:
        """Search cached tracks by normalized substring match."""
        if not norm_query:
            return await self.list_all(limit=limit)
        stmt = (
            select(TrackModel)
            .where(TrackModel.normalized_key.contains(norm_query))
            .order_by(TrackModel.id.desc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_to_track_record(r) for r in rows]


class InteractionRepository:
    """Data access for user-track interactions."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_interaction(
        self,
        user_id: int,
        track_id: int,
        event_type: InteractionType,
    ) -> None:
        """Record a user-track interaction with predefined weight."""
        weight = INTERACTION_WEIGHTS[event_type]
        row = InteractionModel(
            user_id=user_id,
            track_id=track_id,
            event_type=event_type,
            weight=weight,
        )
        self._session.add(row)
        await self._session.flush()

    async def get_user_interactions(self, user_id: int) -> list[InteractionRecord]:
        """Fetch all interactions for a specific user joined with track metadata."""
        stmt = (
            select(InteractionModel, TrackModel)
            .join(TrackModel, InteractionModel.track_id == TrackModel.id)
            .where(InteractionModel.user_id == user_id)
            .order_by(InteractionModel.created_at.desc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            InteractionRecord(
                user_id=inter.user_id,
                track_id=inter.track_id,
                event_type=str(inter.event_type),
                weight=inter.weight,
                artist=track.artist,
                title=track.title,
                normalized_key=track.normalized_key,
                genre=track.genre,
            )
            for inter, track in rows
        ]

    async def get_all_interactions(self) -> list[InteractionRecord]:
        """Fetch all user-track interactions for local collaborative filtering."""
        stmt = select(InteractionModel, TrackModel).join(
            TrackModel, InteractionModel.track_id == TrackModel.id
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            InteractionRecord(
                user_id=inter.user_id,
                track_id=inter.track_id,
                event_type=str(inter.event_type),
                weight=inter.weight,
                artist=track.artist,
                title=track.title,
                normalized_key=track.normalized_key,
                genre=track.genre,
            )
            for inter, track in rows
        ]

    async def get_stats(self) -> tuple[int, int]:
        """Return (total_interactions_count, distinct_users_count)."""
        stmt = select(
            func.count(InteractionModel.id),
            func.count(func.distinct(InteractionModel.user_id)),
        )
        row = (await self._session.execute(stmt)).one()
        return int(row[0] or 0), int(row[1] or 0)


class DailyRecRepository:
    """Data access for daily track recommendations."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_for_user_by_date(
        self,
        user_id: int,
        rec_date: date,
    ) -> list[DailyTrackItem]:
        """Fetch daily recommendations for a user on a given date ordered by rank."""
        stmt = (
            select(DailyRecommendationModel)
            .where(
                DailyRecommendationModel.user_id == user_id,
                DailyRecommendationModel.rec_date == rec_date,
            )
            .order_by(DailyRecommendationModel.rank.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            DailyTrackItem(
                rank=row.rank,
                artist=row.artist,
                title=row.title,
                genre=row.genre,
                reason=row.reason,
                track_id=row.track_id,
                rec_id=row.id,
            )
            for row in rows
        ]

    async def get_by_id(self, rec_id: int) -> DailyTrackItem | None:
        """Fetch a single daily recommendation entry by primary key."""
        row = await self._session.get(DailyRecommendationModel, rec_id)
        if row is None:
            return None
        return DailyTrackItem(
            rank=row.rank,
            artist=row.artist,
            title=row.title,
            genre=row.genre,
            reason=row.reason,
            track_id=row.track_id,
            rec_id=row.id,
        )

    async def replace_daily_recs(
        self,
        user_id: int,
        rec_date: date,
        items: Sequence[DailyTrackItem],
    ) -> list[DailyTrackItem]:
        """Replace all recommendations for (user_id, rec_date) and return saved items with IDs."""
        await self._session.execute(
            delete(DailyRecommendationModel).where(
                DailyRecommendationModel.user_id == user_id,
                DailyRecommendationModel.rec_date == rec_date,
            )
        )
        models: list[DailyRecommendationModel] = []
        for item in items:
            model = DailyRecommendationModel(
                user_id=user_id,
                rec_date=rec_date,
                rank=item.rank,
                artist=item.artist,
                title=item.title,
                genre=item.genre,
                reason=item.reason,
                track_id=item.track_id,
            )
            self._session.add(model)
            models.append(model)

        await self._session.flush()
        return [
            DailyTrackItem(
                rank=m.rank,
                artist=m.artist,
                title=m.title,
                genre=m.genre,
                reason=m.reason,
                track_id=m.track_id,
                rec_id=m.id,
            )
            for m in models
        ]

    async def bind_track_id(self, rec_id: int, track_id: int) -> None:
        """Link a daily recommendation row to a cached TrackModel after lazy download."""
        row = await self._session.get(DailyRecommendationModel, rec_id)
        if row is not None:
            row.track_id = track_id
            await self._session.flush()

    async def invalidate_for_user_date(self, user_id: int, rec_date: date) -> None:
        """Delete cached daily recommendations for (user_id, rec_date) so they regenerate."""
        await self._session.execute(
            delete(DailyRecommendationModel).where(
                DailyRecommendationModel.user_id == user_id,
                DailyRecommendationModel.rec_date == rec_date,
            )
        )
        await self._session.flush()
