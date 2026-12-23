"""Key requests and link confirmation (docs/API.md, "Ключи API (этап 20B)").

Mounted by ``create_app`` only with API_KEYS_ENABLED, KEY_SIGNUP_ENABLED and SMTP_HOST.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.apikeys import signup_network_key, site_key
from app.api.v2.bodies import body_schema, read_json_body
from app.api.v2.key_schemas import (
    ChallengeOut,
    ConfirmKeyIn,
    MailRequestIn,
    MailRequestOut,
    PowIn,
    confirmed_key_out,
)
from app.api.v2.schemas import ErrorResponse, IssuedKeyOut
from app.core.errors import InvalidChallenge, RateLimited
from app.db.session import get_session
from app.services.key_signup import KeySignupService
from app.services.signup_guard import PowSolution

router = APIRouter(prefix="/keys", tags=["keys"])

Session = Annotated[AsyncSession, Depends(get_session)]

_COMMON: dict[int | str, dict[str, Any]] = {
    413: {"model": ErrorResponse, "description": "payload_too_large"},
    415: {"model": ErrorResponse, "description": "unsupported_media_type"},
    422: {"model": ErrorResponse, "description": "validation_error"},
}
REQUEST_ERRORS: dict[int | str, dict[str, Any]] = {
    **_COMMON,
    400: {"model": ErrorResponse, "description": "invalid_challenge"},
    429: {"model": ErrorResponse, "description": "rate_limited"},
    503: {"model": ErrorResponse, "description": "mail_unavailable"},
}


def signup_service(request: Request) -> KeySignupService:
    service: KeySignupService = request.app.state.key_signup_service
    return service


def _reject(request: Request, reason: str) -> None:
    request.app.state.signup_stats.record_rejection(reason)


def _check_pow(request: Request, pow: PowIn | None) -> str | None:
    try:
        solution = PowSolution(pow.challenge, pow.nonce) if pow is not None else None
        return request.app.state.pow_guard.check(solution)
    except InvalidChallenge:
        _reject(request, "challenge")
        raise


def _limit_clients(request: Request) -> None:
    """Check the address and network limits without counting, then count in both."""
    state = request.app.state
    ip_key, net_key = site_key(request.scope), signup_network_key(request.scope)
    ip_wait = state.signup_limiter.check(ip_key)
    net_wait = state.signup_network_limiter.check(net_key)
    if ip_wait is not None or net_wait is not None:
        _reject(request, "ip" if ip_wait is not None else "network")
        raise RateLimited(max(ip_wait or 0.0, net_wait or 0.0))
    state.signup_limiter.record(ip_key)
    state.signup_network_limiter.record(net_key)


async def queue_mail(request: Request, session: AsyncSession, purpose: str) -> MailRequestOut:
    """The shared flow of ``/keys/requests`` and ``/account/deletion-requests``: the answer
    does not depend on the address. Order: body, proof-of-work, limits, spending the
    challenge, honeypot, then the service (daily limit, address rules, the stored row)."""
    state = request.app.state
    body = await read_json_body(request, MailRequestIn)
    rand = _check_pow(request, body.pow)
    _limit_clients(request)
    if rand is not None and not state.pow_guard.spend(rand):
        _reject(request, "challenge")
        raise InvalidChallenge()
    outbox = state.key_mail_outbox
    if body.website:
        _reject(request, "honeypot")
        return MailRequestOut(mail_delayed=outbox.degraded)
    outcome = await signup_service(request).request(session, body.email, purpose)
    state.signup_alerts.on_request(outcome.day, outcome.day_total)
    if outcome.queued:
        outbox.wake()
    return MailRequestOut(mail_delayed=outbox.degraded)


@router.get("/challenge", response_model=ChallengeOut)
async def get_challenge(request: Request) -> ChallengeOut:
    """A proof-of-work challenge for one mail request (solve it, send it with the request)."""
    issued = request.app.state.pow_guard.issue()
    return ChallengeOut(
        challenge=issued.challenge,
        algorithm=issued.algorithm,
        difficulty=issued.difficulty,
        expires_at=issued.expires_at,
    )


@router.post(
    "/requests",
    status_code=202,
    response_model=MailRequestOut,
    responses=REQUEST_ERRORS,
    openapi_extra=body_schema(MailRequestIn),
)
async def request_key(request: Request, session: Session) -> MailRequestOut:
    """Ask for a key: a one-time link is mailed to the address (the answer is the same for
    every valid address)."""
    return await queue_mail(request, session, "key")


@router.post(
    "/confirm",
    status_code=201,
    response_model=IssuedKeyOut,
    responses={
        **_COMMON,
        400: {"model": ErrorResponse, "description": "invalid_token"},
        403: {"model": ErrorResponse, "description": "account_blocked"},
        409: {"model": ErrorResponse, "description": "key_limit_reached"},
    },
    openapi_extra=body_schema(ConfirmKeyIn),
)
async def confirm_key(request: Request, session: Session) -> IssuedKeyOut:
    """Spend the link and get the key; it is shown only in this response."""
    body = await read_json_body(request, ConfirmKeyIn)
    issued = await signup_service(request).confirm_key(session, body.token, body.revoke_existing)
    return confirmed_key_out(issued)
