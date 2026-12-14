"""Response of ``GET /api/v2/admin/usage`` (docs/API.md, "Admin")."""

from datetime import date

from pydantic import BaseModel, Field

from app.services.usage import UsageReport


class UsageDayOut(BaseModel):
    date: date
    requests: int
    clients: int
    by_version: dict[str, int]
    by_status: dict[str, int]


class UsageRouteOut(BaseModel):
    api_version: str
    route: str
    requests: int
    by_status: dict[str, int]


class UsageResponse(BaseModel):
    from_: date = Field(serialization_alias="from")
    to: date
    days: list[UsageDayOut]
    routes: list[UsageRouteOut]


def usage_out(report: UsageReport) -> UsageResponse:
    return UsageResponse(
        from_=report.start,
        to=report.end,
        days=[
            UsageDayOut(
                date=d.day,
                requests=d.requests,
                clients=d.clients,
                by_version=d.by_version,
                by_status=d.by_status,
            )
            for d in report.days
        ],
        routes=[
            UsageRouteOut(
                api_version=r.api_version,
                route=r.route,
                requests=r.requests,
                by_status=r.by_status,
            )
            for r in report.routes
        ],
    )
