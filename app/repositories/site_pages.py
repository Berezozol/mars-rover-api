"""Queries of the search-engine facing pages and the sitemap."""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Photo, SolSummary
from app.repositories._common import FRESH


async def get_sol_summary(session: AsyncSession, rover_id: str, sol: int) -> SolSummary | None:
    return await session.get(SolSummary, (rover_id, sol), populate_existing=True)


async def list_sols_with_photos(session: AsyncSession, rover_id: str) -> Sequence[int]:
    stmt = (
        select(SolSummary.sol)
        .where(SolSummary.rover_id == rover_id, SolSummary.total_photos > 0)
        .order_by(SolSummary.sol)
    )
    return (await session.scalars(stmt, execution_options=FRESH)).all()


async def latest_feed_at_by_sol(session: AsyncSession, rover_id: str) -> dict[int, datetime]:
    """Newest ``feed_at`` of each sol the regular sync added photos to (``ix_photos_feed``)."""
    stmt = (
        select(Photo.sol, func.max(Photo.feed_at))
        .where(Photo.rover_id == rover_id, Photo.feed_at.is_not(None))
        .group_by(Photo.sol)
    )
    rows = await session.execute(stmt)
    return {sol: feed_at for sol, feed_at in rows if feed_at is not None}
