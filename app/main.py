"""Application factory."""

import asyncio
import contextlib
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES

from app import __version__
from app.api.apikeys import API_KEY_HEADER
from app.api.backpressure import BackpressureMiddleware
from app.api.caching import CachingMiddleware, VaryAcceptEncodingMiddleware
from app.api.frontend import mount_frontend
from app.api.health import router as health_router
from app.api.home import root_router as root_home_router
from app.api.home import router as home_router
from app.api.legacy import router as legacy_router
from app.api.llms import router as llms_router
from app.api.middleware.usage import UsageMiddleware
from app.api.nocors import NoCorsMiddleware
from app.api.ratelimit import RateLimitMiddleware, ResponseSizeMiddleware
from app.api.sitemap import SitemapCache
from app.api.sitemap import router as sitemap_router
from app.api.v2 import router as v2_router
from app.api.v2.account import deletion_router
from app.api.v2.account import router as account_router
from app.api.v2.admin import accounts_router, admin_auth_limiter
from app.api.v2.admin import router as admin_router
from app.api.v2.keys import router as keys_router
from app.core.config import (
    Settings,
    check_admin_token,
    check_pool_settings,
    check_signup_settings,
    check_site_base_url,
    get_settings,
)
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.overload import HeavyQueryGate
from app.core.ratelimit import REQUEST_MAX_KEYS, SITE_MAX_KEYS, RateLimiter
from app.db.session import create_engine, create_session_factory
from app.services.admin import AdapterFactory, cancel_background
from app.services.alerts import AlertMonitor, TelegramNotifier
from app.services.api_key_resolver import ApiKeyResolver
from app.services.api_keys import ApiKeyService, ApiKeyUsage
from app.services.health import FreshnessCache
from app.services.key_mail import KeyMailOutbox
from app.services.key_signup import KeySignupService
from app.services.location_sync import LocationSyncService
from app.services.mail import SmtpMailer
from app.services.mer_images import MerImageService
from app.services.sample_sync import SampleSyncService
from app.services.scheduler import AlertScheduler, ApiKeyScheduler, SyncScheduler, UsageScheduler
from app.services.signup_guard import PowGuard, SignupAlerts, SignupStats
from app.services.site_pages import RoverCache
from app.services.sync import SyncService
from app.services.usage import UsageCounter, UsageService
from app.sources.base import SourceAdapter
from app.sources.http import UpstreamClient
from app.sources.registry import build_adapter

logger = logging.getLogger(__name__)

# Most clients (addresses or networks) one mail request limiter tracks.
SIGNUP_MAX_KEYS = 5_000
# Bodies below this many bytes are sent as is.
GZIP_MINIMUM_SIZE = 1000
# zlib level 1: an 8 MB v1 list compresses ~85x in ~11 ms; level 6 gains ~25% more ratio at
# ~3x the time (it would push the largest v1 lists past the 200 ms target).
GZIP_COMPRESS_LEVEL = 1


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. Test hooks (replace on ``app.state`` before requests):

    - ``adapter_factory``: ``Callable[[str], SourceAdapter]`` used by the admin sync;
      the default builds the real adapter with the shared upstream client (lifespan).
    - ``sync_tasks``: set of the running background sync tasks (await them in tests).
    - ``rate_limiter`` and ``site_rate_limiter`` (the /48 budget of IPv6 clients; only with
      RATE_LIMIT_ENABLED) and ``admin_auth_limiter`` (only with admin enabled):
      ``RateLimiter`` instances; tests may replace their ``clock``. ``page_limiter`` and
      ``site_page_limiter``: the concurrency-only limiters of paths outside the API.
    - ``v1_bytes_per_request`` (only with RATE_LIMIT_ENABLED): bytes of a v1 response per charged
      request; tests may change it. ``v1_raw_bytes_per_request``: same for the uncompressed body.
    - ``key_rate_limiter``, ``api_key_auth_limiter``, ``api_key_resolver``, ``api_key_usage``,
      ``api_key_service`` (only with API_KEYS_ENABLED; the limiters also need RATE_LIMIT_ENABLED):
      limiter of requests with a key (per account), of failed key attempts (per IP), key lookup
      cache (``clock``, ``clear()``), usage counters (``await flush()``), account service.
    - ``mailer`` (``Mailer``; tests set a ``MemoryMailer``), ``key_mail_outbox`` (``run_once()``,
      ``wake()``, ``degraded``, ``status()``; ``auto_wake = False`` stops the background send),
      ``signup_limiter`` and ``signup_network_limiter`` (``RateLimiter`` of mail requests per
      address and per network), ``pow_guard`` (``PowGuard``; ``used``, ``clock``), ``signup_stats``
      (``SignupStats``), ``signup_alerts`` (``SignupAlerts``; ``await drain()``) and
      ``key_signup_service``
      (only with API_KEYS_ENABLED, KEY_SIGNUP_ENABLED and SMTP_HOST).
    - ``alert_monitor``: ``AlertMonitor`` when Telegram alerts are configured, else None.
    - ``mer_image_service``: ``MerImageService`` of the Spirit/Opportunity full frames (a stub
      with ``async get_full_jpeg(photo) -> bytes`` also works; ``aclose()`` is optional).
    - ``usage_counter`` (``UsageCounter``, ``clock``, ``dropped``, ``pending``; only with
      USAGE_STATS_ENABLED, else None) and ``usage_service`` (``UsageService``: ``await flush()``,
      ``await rollup()``, ``clock``; always present): request statistics of stage 23.
    - ``site_base_url`` (SITE_BASE_URL or None), ``site_rover_cache`` (``RoverCache``),
      ``sitemap_cache`` (``SitemapCache``: ``ttl``, ``clock``, ``clear()``) and ``frontend``
      (``FrontendFallback`` or None without a web interface build).
    - ``health_sync_cache``: ``FreshnessCache`` of /health/sync (``ttl``, ``clock``, ``clear()``).
    """
    settings = settings or get_settings()
    # model_copy(update=...) skips the validators: repeat the token and pool/gate checks.
    check_admin_token(settings.admin_token)
    check_pool_settings(settings)
    check_signup_settings(settings)
    site_base_url = check_site_base_url(settings.site_base_url)
    configure_logging(settings.log_level)
    if site_base_url is None:
        logger.warning("SITE_BASE_URL is not set: no canonical links and no sitemap")

    # Requests get a statement timeout and a short pool wait; the sync service, alerts and
    # loaders use their own engine without a statement limit (long upserts and backfills).
    engine = create_engine(
        settings.database_url,
        connect_timeout=settings.db_connect_timeout_seconds,
        statement_timeout=settings.db_statement_timeout_seconds,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        disable_jit=True,
        no_parallel_workers=True,
        application_name="mars-api",
    )
    worker_engine = create_engine(
        settings.database_url,
        connect_timeout=settings.db_connect_timeout_seconds,
        application_name="mars-worker",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            if settings.sync_enabled or settings.admin_enabled:
                app.state.upstream_client = UpstreamClient(settings)
            if settings.sync_enabled:
                _start_scheduler(app, settings)
            _start_alerts(app, settings)
            _start_api_key_jobs(app, settings)
            _start_usage_jobs(app, settings)
            yield
        finally:
            try:
                try:
                    _stop_alerts(app)
                finally:
                    try:
                        await _stop_converter(app)
                    finally:
                        try:
                            await _stop_sync(app)
                        finally:
                            try:
                                await _stop_api_key_jobs(app)
                            finally:
                                await _stop_usage_jobs(app)
            finally:
                try:
                    await engine.dispose()
                finally:
                    await worker_engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=(
            "Unofficial replacement for the archived Mars Rover Photos API. "
            "Not affiliated with or endorsed by NASA or JPL. "
            "Images courtesy of NASA/JPL-Caltech and instrument partners."
        ),
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.worker_engine = worker_engine
    app.state.session_factory = create_session_factory(engine)
    app.state.worker_session_factory = create_session_factory(worker_engine)
    # Heavy v2 searches in flight (tests may read ``in_use`` or replace the gate).
    app.state.heavy_query_gate = HeavyQueryGate(settings.heavy_query_concurrency)
    app.state.upstream_client = None
    app.state.site_base_url = site_base_url
    app.state.site_rover_cache = RoverCache()
    app.state.sitemap_cache = SitemapCache()
    app.state.frontend = None
    app.state.scheduler = None
    # Set when the scheduler starts (SYNC_ENABLED): the rover position loader.
    app.state.location_sync_service = None
    # Set at the same time: the samples page loader.
    app.state.sample_sync_service = None
    # One service for the scheduler and the admin endpoints.
    app.state.sync_service = SyncService(app.state.worker_session_factory, settings)
    app.state.adapter_factory = _default_adapter_factory(app, settings)
    app.state.sync_tasks = set()
    app.state.alert_monitor = _alert_monitor(app, settings)
    app.state.alert_scheduler = None
    app.state.mer_image_service = MerImageService(settings)
    # /health/sync result cache (HEALTH_SYNC_CACHE_SECONDS; tests may clear() it or set ttl).
    app.state.health_sync_cache = FreshnessCache(settings.health_sync_cache_seconds)
    if settings.admin_enabled:
        app.state.admin_auth_limiter = admin_auth_limiter(settings)
    # Stage 23: request statistics (counters in memory, written by the usage scheduler).
    app.state.usage_counter = UsageCounter() if settings.usage_stats_enabled else None
    app.state.usage_service = UsageService(
        app.state.worker_session_factory, app.state.usage_counter
    )
    app.state.usage_scheduler = None
    # Stage 20 (API_KEYS_ENABLED): key lookup, usage counters and the account service.
    app.state.api_key_resolver = None
    app.state.api_key_usage = None
    app.state.api_key_scheduler = None
    _document_api_key(app)
    app.state.mailer = None
    app.state.key_mail_outbox = None
    app.state.pow_guard = None
    app.state.signup_stats = None
    app.state.signup_alerts = None
    if settings.api_keys_enabled:
        _setup_api_keys(app, settings)

    # Added first = inner: CORS headers also reach 304 responses.
    app.add_middleware(CachingMiddleware)
    if settings.rate_limit_enabled:
        app.state.rate_limiter = RateLimiter(
            [(settings.rate_limit_per_minute, 60), (settings.rate_limit_per_hour, 3600)],
            max_concurrent=settings.rate_limit_concurrent,
            max_keys=REQUEST_MAX_KEYS,
        )
        # IPv6 only: the /48 network of the client shares a larger budget.
        factor = settings.rate_limit_ipv6_site_factor
        app.state.site_rate_limiter = RateLimiter(
            [
                (settings.rate_limit_per_minute * factor, 60),
                (settings.rate_limit_per_hour * factor, 3600),
            ],
            max_concurrent=settings.rate_limit_concurrent * factor,
            max_keys=SITE_MAX_KEYS,
        )
        # Paths outside the API: concurrency only (no windows), separate from the API limiters.
        # The window is a placeholder: nothing is ever hit, only slots are taken.
        app.state.page_limiter = RateLimiter(
            [(1, 1.0)],
            max_concurrent=settings.rate_limit_page_concurrent,
            max_keys=REQUEST_MAX_KEYS,
        )
        app.state.site_page_limiter = RateLimiter(
            [(1, 1.0)],
            max_concurrent=settings.rate_limit_page_concurrent * factor,
            max_keys=SITE_MAX_KEYS,
        )
        if settings.api_keys_enabled:
            _setup_key_limiters(app, settings)
        # Inside CORS (browsers can read the 429), outside caching (304s count too).
        app.add_middleware(RateLimitMiddleware)
        # Test hook: bytes of a v1 response that cost one request.
        app.state.v1_bytes_per_request = settings.rate_limit_v1_bytes_per_request
        # Test hook: bytes of the uncompressed v1 body that cost one request.
        app.state.v1_raw_bytes_per_request = settings.rate_limit_v1_raw_bytes_per_request
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET"],
        allow_headers=["*"],
        expose_headers=[
            "ETag",
            "Retry-After",
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-RateLimit-Reset",
        ],
    )
    # Outside the caching middleware: the ETag is computed on the uncompressed body, so it
    # does not depend on the encoding (see app.api.caching).
    # Outside CORS: strips its headers from the key endpoints.
    app.add_middleware(NoCorsMiddleware)
    app.add_middleware(
        GZipMiddleware,
        minimum_size=GZIP_MINIMUM_SIZE,
        compresslevel=GZIP_COMPRESS_LEVEL,
        exclude_content_types=(*DEFAULT_EXCLUDED_CONTENT_TYPES, "image/*"),
    )
    if settings.rate_limit_enabled:
        # Outside GZip: v1 responses are charged by the bytes on the wire (after compression).
        app.add_middleware(ResponseSizeMiddleware)
    app.add_middleware(VaryAcceptEncodingMiddleware)
    if settings.usage_stats_enabled:
        # Outside the rate limiter (counts its 429) and the gzip layers.
        app.add_middleware(UsageMiddleware)
    # Outermost: splits large bodies so a client that does not read keeps its request (and the
    # limiter slots) alive. Harmless without the limiter, so always on.
    app.add_middleware(BackpressureMiddleware)
    register_exception_handlers(app)

    app.include_router(home_router)
    app.include_router(llms_router)
    app.include_router(sitemap_router)
    if not mount_frontend(app, settings.frontend_dist_dir):
        app.include_router(root_home_router)
    app.include_router(health_router)
    app.include_router(legacy_router, prefix="/api/v1")
    app.include_router(legacy_router, prefix="/mars-photos/api/v1", include_in_schema=False)
    app.include_router(v2_router, prefix="/api/v2")
    if settings.api_keys_enabled:
        app.include_router(account_router, prefix="/api/v2")
    if settings.key_signup_available:
        app.include_router(keys_router, prefix="/api/v2")
        app.include_router(deletion_router, prefix="/api/v2")
    if settings.admin_enabled:
        app.include_router(admin_router, prefix="/api/v2")
        if settings.api_keys_enabled:
            app.include_router(accounts_router, prefix="/api/v2")
    return app


def _setup_api_keys(app: FastAPI, settings: Settings) -> None:
    """Key lookup with its cache, usage counters and the account service.

    Lookups use the API engine (statement timeout); counters are written on the worker one.
    """
    resolver = ApiKeyResolver(app.state.session_factory, settings.api_key_cache_seconds)
    app.state.api_key_resolver = resolver
    app.state.api_key_usage = ApiKeyUsage(app.state.worker_session_factory)
    app.state.api_key_service = ApiKeyService(settings, resolver)
    if settings.key_signup_available:
        _setup_signup(app, settings)


def _setup_signup(app: FastAPI, settings: Settings) -> None:
    """Mail sender, outbox, per-IP limiter and the sign-up service (stage 20B)."""
    app.state.mailer = SmtpMailer(settings)
    # The outbox reads the mailer from app.state at send time, so a test double may replace it.
    app.state.key_mail_outbox = KeyMailOutbox(
        app.state.worker_session_factory, lambda: app.state.mailer, settings
    )
    # Per client address: hour and 24 hours; per network: 24 hours (in memory, stage 20B).
    app.state.signup_limiter = RateLimiter(
        [
            (settings.key_signup_per_ip_per_hour, 3600),
            (settings.key_signup_per_ip_per_day, 86400),
        ],
        max_keys=SIGNUP_MAX_KEYS,
    )
    app.state.signup_network_limiter = RateLimiter(
        [(settings.key_signup_per_network_per_day, 86400)], max_keys=SIGNUP_MAX_KEYS
    )
    # The secret lives as long as the process: challenges of an earlier run are not valid.
    app.state.pow_guard = PowGuard(secrets.token_bytes(32), settings)
    app.state.signup_stats = SignupStats()
    monitor: AlertMonitor | None = app.state.alert_monitor
    notifier = TelegramNotifier.from_settings(settings)
    app.state.signup_alerts = SignupAlerts(notifier, settings, stats=app.state.signup_stats)
    if monitor is not None:
        monitor.signup_alerts = app.state.signup_alerts
    app.state.key_signup_service = KeySignupService(settings, app.state.api_key_service)


def _document_api_key(app: FastAPI) -> None:
    """Describe the optional ``X-Api-Key`` header in the OpenAPI schema (every operation
    accepts it; ``security: [{}, ...]`` marks it optional)."""
    original = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = original()
            schemes = schema.setdefault("components", {}).setdefault("securitySchemes", {})
            schemes["ApiKeyHeader"] = {
                "type": "apiKey",
                "in": "header",
                "name": API_KEY_HEADER,
                "description": (
                    "Optional API key (si_ and 32 letters or digits), used when the server has API "
                    "keys enabled (otherwise ignored): the account limits apply instead of the "
                    "per-IP ones. Also accepted as the api_key query parameter; "
                    "the header wins. Wrong keys answer 401 invalid_api_key, revoked ones "
                    "401 api_key_revoked, blocked accounts 403 account_blocked."
                ),
            }
            schema["security"] = [{}, {"ApiKeyHeader": []}]
        return app.openapi_schema or schema

    app.openapi = openapi  # type: ignore[method-assign]


def _setup_key_limiters(app: FastAPI, settings: Settings) -> None:
    """Limiters of requests with a key (per account) and of failed key attempts (per IP)."""
    app.state.key_rate_limiter = RateLimiter(
        [(settings.rate_limit_key_per_minute, 60), (settings.rate_limit_key_per_hour, 3600)],
        max_concurrent=settings.rate_limit_key_concurrent,
        max_keys=REQUEST_MAX_KEYS,
    )
    app.state.api_key_auth_limiter = RateLimiter(
        [(settings.api_key_auth_max_failures, settings.api_key_auth_window_minutes * 60)]
    )


def _start_api_key_jobs(app: FastAPI, settings: Settings) -> None:
    """Periodic flush of the usage counters and the daily cleanup."""
    if app.state.api_key_usage is None:
        return
    scheduler = ApiKeyScheduler(
        app.state.api_key_usage,
        app.state.worker_session_factory,
        settings,
        app.state.key_mail_outbox,
    )
    app.state.api_key_scheduler = scheduler
    scheduler.start()


def _start_usage_jobs(app: FastAPI, settings: Settings) -> None:
    """Periodic write of the request statistics and the daily summing up of clients."""
    if app.state.usage_counter is None:
        return
    app.state.usage_scheduler = UsageScheduler(app.state.usage_service, settings)
    app.state.usage_scheduler.start()


async def _stop_usage_jobs(app: FastAPI) -> None:
    scheduler = app.state.usage_scheduler
    if scheduler is not None:
        app.state.usage_scheduler = None
        await scheduler.shutdown()


async def _stop_api_key_jobs(app: FastAPI) -> None:
    """Stop the jobs and write the counters that are still in memory."""
    scheduler = app.state.api_key_scheduler
    if scheduler is not None:
        app.state.api_key_scheduler = None
        await scheduler.shutdown()
    if app.state.signup_alerts is not None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(app.state.signup_alerts.drain(), 10)
    if app.state.key_mail_outbox is not None:
        await app.state.key_mail_outbox.aclose()


def _default_adapter_factory(app: FastAPI, settings: Settings) -> AdapterFactory:
    """Real adapters over the shared upstream client created in the lifespan."""

    def factory(rover_id: str) -> SourceAdapter:
        client: UpstreamClient | None = app.state.upstream_client
        if client is None:
            raise RuntimeError("The upstream client is not running (application not started)")
        return build_adapter(rover_id, client, settings)

    return factory


def _alert_monitor(app: FastAPI, settings: Settings) -> AlertMonitor | None:
    """Telegram alerts, if configured; sync results reach it through the sync service."""
    notifier = TelegramNotifier.from_settings(settings)
    if notifier is None:
        return None
    monitor = AlertMonitor(app.state.worker_session_factory, settings, notifier)
    app.state.sync_service.add_listener(monitor.on_sync_finished)
    return monitor


def _start_alerts(app: FastAPI, settings: Settings) -> None:
    """Periodic freshness check (independent of SYNC_ENABLED)."""
    if app.state.alert_monitor is None:
        return
    app.state.alert_scheduler = AlertScheduler(app.state.alert_monitor, settings)
    app.state.alert_scheduler.start()


def _stop_alerts(app: FastAPI) -> None:
    """Stop scheduling checks; ``shutdown(wait=False)`` does not wait for a running check
    (it may still be querying while the engine is disposed; its errors are only logged).
    """
    if app.state.alert_scheduler is not None:
        app.state.alert_scheduler.shutdown()
        app.state.alert_scheduler = None


def _start_scheduler(app: FastAPI, settings: Settings) -> None:
    """Start the periodic sync on the shared client and service."""
    locations = LocationSyncService(app.state.worker_engine, app.state.upstream_client, settings)
    app.state.location_sync_service = locations
    samples = SampleSyncService(app.state.worker_engine, app.state.upstream_client, settings)
    app.state.sample_sync_service = samples
    app.state.scheduler = SyncScheduler(
        app.state.sync_service, app.state.upstream_client, settings, locations, samples
    )
    app.state.scheduler.start()


async def _stop_converter(app: FastAPI) -> None:
    """Cancel running conversions and close the converter's own upstream client."""
    aclose = getattr(app.state.mer_image_service, "aclose", None)
    if aclose is not None:
        await aclose()


async def _stop_sync(app: FastAPI) -> None:
    """Stop the scheduler and background syncs, then close the client (always)."""
    try:
        try:
            if app.state.scheduler is not None:
                await app.state.scheduler.shutdown()
        finally:
            tasks: set[asyncio.Task[None]] = app.state.sync_tasks
            await cancel_background(tasks)
    finally:
        if app.state.upstream_client is not None:
            await app.state.upstream_client.aclose()
            app.state.upstream_client = None


app = create_app()
