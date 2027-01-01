"""Data of the search-engine facing pages: head substitutions and sitemap sols."""

import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import photos as photos_repo
from app.repositories import rovers as rovers_repo
from app.repositories import site_pages as site_repo
from app.services.v2 import ROVER_SLUGS

logger = logging.getLogger(__name__)

ROVER_CACHE_SECONDS = 600.0


@dataclass(frozen=True)
class PageFacts:
    """Values a page text may use; None = unknown (the sentence using it is dropped)."""

    rover: str | None = None
    rover_name: str | None = None
    photos: int | None = None
    photos_total: int | None = None
    max_sol: int | None = None
    landing_date: date | None = None
    sol: int | None = None
    earth_date: date | None = None
    photo_id: int | None = None
    photo_title: str | None = None
    camera_name: str | None = None
    credit: str | None = None

    def as_mapping(self) -> dict[str, object]:
        return {name: value for name, value in asdict(self).items() if value is not None}


@dataclass(frozen=True)
class RoverFacts:
    name: str
    photos: int
    max_sol: int | None
    landing_date: date


class RoverCache:
    """The rover list kept in memory (``ttl``, ``clock``; ``clear()`` for tests)."""

    def __init__(
        self, ttl: float = ROVER_CACHE_SECONDS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.ttl = ttl
        self.clock = clock
        self._loaded: tuple[float, dict[str, RoverFacts]] | None = None

    def clear(self) -> None:
        self._loaded = None

    def last(self) -> dict[str, RoverFacts] | None:
        """The last loaded list, however old; None if there has been none."""
        return None if self._loaded is None else self._loaded[1]

    async def get(self, session: AsyncSession) -> dict[str, RoverFacts]:
        loaded = self._loaded
        if loaded is not None and self.clock() - loaded[0] < self.ttl:
            return loaded[1]
        try:
            found = await rovers_repo.list_rovers(session)
        except Exception as exc:
            if loaded is None:
                raise
            logger.debug("Rover list not refreshed: %s", type(exc).__name__)
            # The failed statement must not break the queries that follow.
            await session.rollback()
            return loaded[1]
        rovers = {
            rover.id: RoverFacts(rover.name, rover.total_photos, rover.max_sol, rover.landing_date)
            for rover in found
        }
        self._loaded = (self.clock(), rovers)
        return rovers


async def get_page_facts(
    session: AsyncSession,
    cache: RoverCache,
    *,
    rover: str | None = None,
    sol: int | None = None,
    photo_id: int | None = None,
) -> PageFacts:
    """Facts of the home page, a rover, one of its sols or a photo (at most two queries
    besides the cached rover list). A missing sol or photo gives no facts about it."""
    rovers = await cache.get(session)
    total = _total(rovers)
    if photo_id is not None:
        return await _photo_facts(session, rovers, photo_id, total)
    if sol is not None and rover is not None and rover in rovers:
        return await _sol_facts(session, rover, rovers[rover], sol, total)
    return _rover_facts(rovers, rover)


def cached_page_facts(cache: RoverCache, rover: str | None) -> PageFacts | None:
    """Facts of the home page or a rover from the last rover list, without the database."""
    rovers = cache.last()
    return None if rovers is None else _rover_facts(rovers, rover)


def _total(rovers: dict[str, RoverFacts]) -> int:
    return sum(item.photos for item in rovers.values())


def _rover_facts(rovers: dict[str, RoverFacts], rover: str | None) -> PageFacts:
    total = _total(rovers)
    found = rovers.get(rover) if rover is not None else None
    if found is None:
        return PageFacts(photos_total=total)
    return PageFacts(
        rover=rover,
        rover_name=found.name,
        photos=found.photos,
        photos_total=total,
        max_sol=found.max_sol,
        landing_date=found.landing_date,
    )


async def _sol_facts(
    session: AsyncSession, rover: str, found: RoverFacts, sol: int, total: int
) -> PageFacts:
    summary = await site_repo.get_sol_summary(session, rover, sol)
    if summary is None or summary.total_photos <= 0:
        return PageFacts(rover=rover, rover_name=found.name, photos_total=total)
    return PageFacts(
        rover=rover,
        rover_name=found.name,
        photos=summary.total_photos,
        photos_total=total,
        sol=sol,
        earth_date=summary.earth_date,
    )


async def _photo_facts(
    session: AsyncSession, rovers: dict[str, RoverFacts], photo_id: int, total: int
) -> PageFacts:
    photo = await photos_repo.get_photo(session, photo_id)
    found = rovers.get(photo.rover_id) if photo is not None else None
    if photo is None or found is None:
        return PageFacts(photos_total=total)
    return PageFacts(
        rover=photo.rover_id,
        rover_name=found.name,
        photos_total=total,
        sol=photo.sol,
        earth_date=photo.earth_date,
        photo_id=photo.id,
        photo_title=photo.title or None,
        camera_name=photo.camera.name,
        credit=photo.credit or None,
    )


@dataclass(frozen=True)
class SitemapSol:
    sol: int
    # Newest photo added by the regular sync; None for sols of backfills and imports only.
    lastmod: datetime | None


async def list_sitemap_sols(session: AsyncSession) -> dict[str, list[SitemapSol]]:
    """Every rover of the database (in ``ROVER_SLUGS`` order) with its sols that have photos."""
    known = {rover.id for rover in await rovers_repo.list_rovers(session)}
    result: dict[str, list[SitemapSol]] = {}
    for rover in (slug for slug in ROVER_SLUGS if slug in known):
        feed = await site_repo.latest_feed_at_by_sol(session, rover)
        sols = await site_repo.list_sols_with_photos(session, rover)
        result[rover] = [SitemapSol(sol, feed.get(sol)) for sol in sols]
    return result
