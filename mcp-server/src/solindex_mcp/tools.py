"""The five read-only tools: argument checks, API requests, short answers."""

import asyncio
from datetime import date
from typing import Annotated, Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from solindex_mcp import output
from solindex_mcp.cameras import expand_cameras, rovers_with
from solindex_mcp.client import ApiError, SolIndexClient, clean_message

Rover = Literal["curiosity", "perseverance", "opportunity", "spirit", "ingenuity"]
_Sol = Annotated[int, Field(ge=0, le=2_147_483_647)]
_Date = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]

Rovers = Annotated[
    list[Rover] | None,
    Field(description="Rovers to include; omit for all. 'ingenuity' is the Mars helicopter."),
]
Cameras = Annotated[
    list[str] | None,
    Field(
        max_length=10,
        description="Camera groups: navcam, mastcam, front_hazcam, rear_hazcam, pancam, "
        "microscope, mahli, mardi, chemcam, supercam, watson, skycam, landing, heli_nav, "
        "heli_color; or exact camera codes from list_rovers.",
    ),
]
SolMin = Annotated[_Sol | None, Field(description="First sol of a range, inclusive.")]
SolMax = Annotated[_Sol | None, Field(description="Last sol of a range, inclusive.")]
DateMin = Annotated[_Date | None, Field(description="First Earth date (YYYY-MM-DD), inclusive.")]
DateMax = Annotated[_Date | None, Field(description="Last Earth date (YYYY-MM-DD), inclusive.")]
_BY_SOL_START = "Counted by the date each sol began, not by when each photo was taken."
StatsDateMin = Annotated[
    _Date | None,
    Field(description=f"First Earth date of a sol start (YYYY-MM-DD), inclusive. {_BY_SOL_START}"),
]
StatsDateMax = Annotated[
    _Date | None,
    Field(description=f"Last Earth date of a sol start (YYYY-MM-DD), inclusive. {_BY_SOL_START}"),
]

_NO_DATA_CODES = {"sol_not_found", "not_found"}
_MAX_WINDOW = 10_000
_BUSY_ADVICE = (
    "Searching several rovers by camera can be too slow for the API: search one rover at a "
    "time, or set a sol or Earth dates."
)


def _check_dates(**dates: str | None) -> None:
    for name, value in dates.items():
        if value is None:
            continue
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ToolError(f"{name} is not a real date; use YYYY-MM-DD.") from None


def _check_range(name: str, low: Any, high: Any) -> None:
    if low is not None and high is not None and low > high:
        raise ToolError(f"{name}_min must not be greater than {name}_max.")


def _check_period(
    sol_min: int | None,
    sol_max: int | None,
    date_min: str | None,
    date_max: str | None,
    sol: int | None = None,
    earth_date: str | None = None,
) -> None:
    has_sol_range = sol_min is not None or sol_max is not None
    has_date_range = date_min is not None or date_max is not None
    uses_sols = sol is not None or has_sol_range
    if uses_sols and (earth_date is not None or has_date_range):
        raise ToolError(
            "Use either sols (sol, sol_min, sol_max) or Earth dates "
            "(earth_date, date_min, date_max), not both."
        )
    if sol is not None and has_sol_range:
        raise ToolError("Use either sol or sol_min/sol_max, not both.")
    if earth_date is not None and has_date_range:
        raise ToolError("Use either earth_date or date_min/date_max, not both.")
    _check_dates(earth_date=earth_date, date_min=date_min, date_max=date_max)
    _check_range("sol", sol_min, sol_max)
    _check_range("date", date_min, date_max)


def _joined(rovers: list[str] | None) -> str | None:
    return ",".join(dict.fromkeys(rovers)) if rovers else None


def _camera_param(cameras: list[str] | None, rovers: list[str] | None) -> str | None:
    if not cameras:
        return None
    try:
        return ",".join(expand_cameras(cameras, rovers))
    except ValueError as exc:
        raise ToolError(clean_message(str(exc))) from None


def _search_order(sort: str, rovers: list[str] | None, by_camera: bool) -> str:
    """API sort key. For one rover by camera, sol order is the same as time order but much
    faster."""
    key = "sol" if by_camera and rovers and len(set(rovers)) == 1 else "taken_at"
    return f"-{key}" if sort == "newest" else key


class Tools:
    """Tool implementations bound to one API client."""

    def __init__(self, client: SolIndexClient) -> None:
        self._client = client

    async def list_rovers(
        self,
        rover: Annotated[Rover | None, Field(description="One rover; omit for all.")] = None,
    ) -> str:
        items = (await self._client.get("/rovers"))["items"]
        return output.rovers_answer([r for r in items if rover is None or r.get("id") == rover])

    async def search_photos(
        self,
        rovers: Rovers = None,
        cameras: Cameras = None,
        sol: Annotated[
            _Sol | None,
            Field(description="Martian day of the mission; each rover counts its own sols."),
        ] = None,
        sol_min: SolMin = None,
        sol_max: SolMax = None,
        earth_date: Annotated[
            _Date | None, Field(description="Earth date (YYYY-MM-DD, UTC) the photo was taken.")
        ] = None,
        date_min: DateMin = None,
        date_max: DateMax = None,
        sort: Annotated[
            Literal["newest", "oldest"], Field(description="Order by time taken.")
        ] = "newest",
        limit: Annotated[int, Field(ge=1, le=25, description="Photos per page, at most 25.")] = 10,
        page: Annotated[int, Field(ge=1, le=10_000, description="Page number, from 1.")] = 1,
    ) -> str:
        _check_period(sol_min, sol_max, date_min, date_max, sol, earth_date)
        if page * limit > _MAX_WINDOW:
            raise ToolError("page * limit must not exceed 10000. Narrow the sols or dates.")
        # Checked against the rovers as asked, so that the error names them.
        camera = _camera_param(cameras, rovers)
        if cameras:
            rovers = rovers_with(cameras, rovers)
        params = {
            "rovers": _joined(rovers),
            "camera": camera,
            "sol": sol,
            "sol_min": sol_min,
            "sol_max": sol_max,
            "earth_date": earth_date,
            "date_min": date_min,
            "date_max": date_max,
            "sort": _search_order(sort, rovers, bool(cameras)),
            "page": page,
            "per_page": limit,
            "fields": "id,rover,sol,earth_date,camera,title,credit",
        }
        try:
            body = await self._client.get("/photos", params)
        except ApiError as exc:
            if exc.status == 503 and cameras and len(rovers or []) > 1:
                raise ApiError(f"{exc} {_BUSY_ADVICE}", exc.status, exc.code) from None
            raise
        return output.photos_answer(body, page, limit)

    async def get_photo(
        self,
        photo_id: Annotated[
            int, Field(ge=1, le=2**63 - 1, description="Photo id from search_photos.")
        ],
    ) -> str:
        return output.photo_answer(await self._client.get(f"/photos/{photo_id}"))

    async def sol_report(
        self,
        rover: Annotated[Rover, Field(description="Rover whose sol to report.")],
        sol: Annotated[_Sol, Field(description="Sol number of that rover.")],
    ) -> str:
        base = f"/rovers/{rover}"
        # return_exceptions lets every request finish before the first failure is raised.
        results = await asyncio.gather(
            self._client.get(f"{base}/manifest", {"from_sol": sol, "to_sol": sol}),
            self._client.get(f"{base}/cameras", {"sol": sol}),
            self._optional(f"{base}/weather/{sol}"),
            self._optional(f"{base}/radiation/{sol}"),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return _sol_report_answer(rover, sol, *results)

    async def _optional(self, path: str) -> dict[str, Any] | None:
        """``None`` only when the API says there is no such data; failures are raised."""
        try:
            return await self._client.get(path)
        except ApiError as exc:
            if exc.status == 404 and exc.code in _NO_DATA_CODES:
                return None
            raise

    async def photo_stats(
        self,
        rovers: Rovers = None,
        cameras: Cameras = None,
        group_by: Annotated[
            Literal["rover", "camera", "year", "month"],
            Field(
                description="How to split the totals; year and month are those of the Earth "
                "date on which each sol began."
            ),
        ] = "rover",
        sol_min: SolMin = None,
        sol_max: SolMax = None,
        date_min: StatsDateMin = None,
        date_max: StatsDateMax = None,
    ) -> str:
        _check_period(sol_min, sol_max, date_min, date_max)
        params = {
            "rovers": _joined(rovers),
            "camera": _camera_param(cameras, rovers),
            "group_by": group_by,
            "sol_min": sol_min,
            "sol_max": sol_max,
            "date_min": date_min,
            "date_max": date_max,
        }
        return output.stats_answer(await self._client.get("/photos/stats", params))


def _sol_report_answer(
    rover: str,
    sol: int,
    manifest: dict[str, Any],
    cameras: dict[str, Any],
    weather: dict[str, Any] | None,
    radiation: dict[str, Any] | None,
) -> str:
    """``null`` means there is no data; a zero is never made up."""
    day = next((row for row in manifest["sols"] if row.get("sol") == sol), None)
    dates = (source.get("earth_date") for source in (day, weather, radiation) if source)
    by_camera = [
        {
            "camera": output.text(item.get("code")),
            "name": output.text(item.get("name")),
            "total_photos": item["total_photos"],
        }
        for item in cameras["items"]
        if item.get("total_photos")
    ]
    return output.sol_answer(
        {
            "rover": rover,
            "sol": sol,
            "earth_date": output.text(next(dates, None)),
            "total_photos": day["total_photos"] if day else None,
            "photos_by_camera": by_camera or None,
            "weather": output.weather_summary(weather) if weather else None,
            "radiation": output.radiation_summary(radiation) if radiation else None,
        }
    )
