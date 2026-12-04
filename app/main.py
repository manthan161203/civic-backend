"""
Application Entry Point — FastAPI app factory and startup configuration
=======================================================================
Sets up:
  - CORS middleware (configurable via CORS_ORIGINS env var)
  - Global exception handlers (HTTP errors, validation errors)
  - Auto-escalation background task (runs every hour):
      * Escalates issues open > 48 h with no assignment
      * Awards weekly_streak bonuses to workers every Sunday
      * Purges expired OTPs and stale revoked refresh tokens
  - On startup: DB health check, dev-mode static file serving for uploads
  - All route routers (auth, issues, workers, admin, features, locations, rewards, chat, notifications)
"""

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager

import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration

from fastapi import FastAPI, Request
from sqlalchemy import text
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware


# FIX MEDIUM PRIORITY BUG #6: Request size limit middleware
class _BodyTooLarge(Exception):
    """Raised inside the wrapped ``receive`` once the body passes the limit."""


class RequestSizeLimitMiddleware:
    """Refuse request bodies larger than ``max_body_size`` with a 413.

    A plain ASGI middleware rather than ``BaseHTTPMiddleware``, because the
    limit has to hold while the body streams in. The previous version only read
    the ``Content-Length`` header, so a chunked upload that sent no length (or a
    false one) was read into memory in full whatever its size.
    """

    def __init__(self, app, max_body_size: int = 10 * 1024 * 1024):
        self.app = app
        self.max_body_size = max_body_size

    def _too_large_response(self) -> JSONResponse:
        return JSONResponse(
            status_code=413,
            content={
                "detail": f"Request body too large (max {self.max_body_size // (1024 * 1024)} MB)"
            },
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            await self.app(scope, receive, send)
            return

        declared_length = dict(scope.get("headers") or []).get(b"content-length")
        if declared_length is not None and declared_length.isdigit():
            if int(declared_length) > self.max_body_size:
                await self._too_large_response()(scope, receive, send)
                return

        received_bytes = 0
        response_started = False

        async def counting_receive():
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > self.max_body_size:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            if not response_started:
                await self._too_large_response()(scope, receive, send)


from app.core.config import settings, validate_settings
from sqlalchemy.exc import DBAPIError

from app.core.exceptions import CivicException, ConflictError, ServiceUnavailableError
from app.core.idempotency import IdempotencyMiddleware
from app.core.logger import get_logger
from app.core.rate_limit import limiter
from app.core.request_context import set_request_id
from app.core.database import LOCK_NOT_AVAILABLE_SQLSTATE, async_engine
from app.database import SessionLocal, check_db_connection, dispose_pool
from app.routes import (
    admin,
    auth,
    chat,
    citizen_features,
    complaints,
    features,
    health,
    issues,
    locations,
    notifications,
    public,
    rewards,
    setup,
    sync,
    workers,
)
from app.services.pool_monitor import PoolHealthCheckThread
from app.api.v1.router import API_V1_PREFIX, api_v1_router
from app.schemas.api_response_schemas import ErrorDetail, build_error

logger = get_logger("main")

# Initialize Sentry error tracking. An empty DSN disables the client entirely,
# so this is safe when Sentry is not configured.
sentry_sdk.init(
    dsn=settings.SENTRY_DSN,
    integrations=[
        FastApiIntegration(),
        SqlalchemyIntegration(),
        LoggingIntegration(
            level=logging.INFO,  # Capture info and above
            event_level=logging.ERROR,  # Send errors to Sentry
        ),
    ],
    # Performance Monitoring (sample 10% of transactions)
    traces_sample_rate=0.1,
    # Capture release information
    release=settings.APP_VERSION,
    # Environment flag
    environment=settings.ENVIRONMENT,
    # Custom user context
    attach_stacktrace=True,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan — see :func:`_startup` and :func:`_shutdown`."""
    await _startup(app)
    try:
        yield
    finally:
        await _shutdown()


_bg_task: asyncio.Task | None = None  # reference to the background escalation task
_pool_monitor_thread: PoolHealthCheckThread | None = None  # reference to pool health check thread


def _is_api_v1(request: Request) -> bool:
    """True for /api/v1 requests, whose errors use the ApiResponse envelope."""
    return request.url.path.startswith(API_V1_PREFIX + "/")


async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    message = "Too many requests. Please slow down."
    if _is_api_v1(request):
        return JSONResponse(status_code=429, content=build_error(message))
    return JSONResponse(status_code=429, content={"detail": message})


async def log_requests(request: Request, call_next):
    """Attach a unique request ID, log method/path/status/duration, add security headers."""
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    # Bind it for the whole request, so every logger below picks it up.
    set_request_id(request_id)
    start = time.time()
    response = await call_next(request)
    duration = round((time.time() - start) * 1000)
    logger.info(f"{request.method} {request.url.path} → {response.status_code} ({duration}ms)")

    # Request tracing header
    response.headers["X-Request-ID"] = request_id

    # Security headers
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if settings.is_production:
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"

    return response


async def civic_exception_handler(request: Request, exc: CivicException):
    """Map the application's exception hierarchy onto HTTP responses.

    Every CivicException already carries the status code it means (503 for a
    transient storage failure, 404 for a missing resource, ...). Without this
    handler none of that was read: the exceptions escaped as unhandled errors
    and every one of them became a generic 500.
    """
    log = logger.warning if exc.status_code < 500 else logger.error
    log(
        "%s on %s %s: %s",
        exc.__class__.__name__,
        request.method,
        request.url.path,
        exc.message,
        exc_info=exc.status_code >= 500,
    )
    if _is_api_v1(request):
        field = exc.details.get("field") if isinstance(exc.details, dict) else None
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error(exc.message, [ErrorDetail(field=field, message=exc.message)]),
        )
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.message, **exc.to_dict()},
    )


QUERY_CANCELED_SQLSTATE = "57014"


async def database_error_handler(request: Request, exc: DBAPIError):
    """A database timeout is the server being busy, not broken: tell the client to retry.

    ``statement_timeout`` cancels a slow statement (503) and ``lock_timeout`` gives up
    waiting for a row another request holds (409). Every other database error is a bug
    and still becomes a 500.
    """
    sqlstate = getattr(exc.orig, "sqlstate", None)
    if sqlstate == QUERY_CANCELED_SQLSTATE:
        return await civic_exception_handler(
            request, ServiceUnavailableError("The server is busy. Try again in a moment.")
        )
    if sqlstate == LOCK_NOT_AVAILABLE_SQLSTATE:
        return await civic_exception_handler(
            request, ConflictError("Someone else is changing this right now. Try again.")
        )
    raise exc


async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    if _is_api_v1(request):
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error(str(exc.detail)),
            headers=getattr(exc, "headers", None),
        )
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


async def validation_exception_handler(request: Request, exc: RequestValidationError):
    if _is_api_v1(request):
        details = [
            ErrorDetail(
                # ("query", "page") -> "page"; the location kind is noise to a client.
                field=".".join(str(part) for part in err["loc"][1:]) or None,
                message=err["msg"],
                code=err["type"],
            )
            for err in exc.errors()
        ]
        return JSONResponse(status_code=422, content=build_error("Validation error", details))
    errors = []
    for err in exc.errors():
        err_copy = {k: v for k, v in err.items() if k != "ctx"}
        if "ctx" in err:
            err_copy["ctx"] = {k: str(v) for k, v in err["ctx"].items()}
        errors.append(err_copy)
    return JSONResponse(
        status_code=422,
        content={"detail": errors, "message": "Validation error"},
    )


async def _startup(app: FastAPI) -> None:
    """Validate configuration, mount static uploads, start background workers."""
    global _bg_task, _pool_monitor_thread

    # First, before anything else touches the database or the network: a
    # production process with an unsafe configuration must not start at all.
    validate_settings()

    logger.info(
        "Civic API starting (environment=%s, version=%s)",
        settings.ENVIRONMENT,
        settings.APP_VERSION,
    )
    if settings.mocked_backends:
        logger.warning(
            "Mocked integrations active: %s — nothing is actually sent",
            ", ".join(settings.mocked_backends),
        )

    # Check database connection with retries
    if not check_db_connection():
        logger.critical("DATABASE IS UNREACHABLE — the API will return 503 on DB-dependent routes")

    # Serve locally stored photos. Gated on the storage backend, not on the
    # environment: it is the backend that decides whether these files exist on
    # disk. Gating this on DEV_MODE meant uploads succeeded and returned URLs
    # that 404'd for every client as soon as dev mode was turned off.
    if settings.STORAGE_BACKEND == "local":
        uploads_dir = settings.uploads_path
        uploads_dir.mkdir(parents=True, exist_ok=True)
        app.mount("/uploads", StaticFiles(directory=str(uploads_dir)), name="uploads")
        logger.info("Serving local uploads from %s", uploads_dir)

    if settings.RUN_BACKGROUND_JOBS:
        from app.jobs.job_runner import run_jobs_loop

        _bg_task = asyncio.create_task(run_jobs_loop())
        logger.info("Auto-escalation background task started (runs every hour)")

        _pool_monitor_thread = PoolHealthCheckThread(interval_seconds=30, daemon=True)
        _pool_monitor_thread.start()
        logger.info("Connection pool health monitoring started (interval: 30s)")
    else:
        logger.info("RUN_BACKGROUND_JOBS is false — escalation and pool monitor not started")


async def _shutdown() -> None:
    """Cancel background workers and close pooled database connections."""
    global _bg_task, _pool_monitor_thread
    logger.info("Civic API shutting down — cancelling background tasks")

    # Stop auto-escalation task
    if _bg_task and not _bg_task.done():
        _bg_task.cancel()
        try:
            await _bg_task
        except asyncio.CancelledError:
            pass

    # Stop pool monitoring thread
    if _pool_monitor_thread and _pool_monitor_thread.is_alive():
        _pool_monitor_thread.stop()
        _pool_monitor_thread.join(timeout=5)
        logger.info("Connection pool monitoring stopped")

    # Close all pooled DB connections, sync (legacy routes) and async (/api/v1).
    dispose_pool()
    await async_engine.dispose()
    logger.info("Civic API shutdown complete")


@limiter.exempt
def health_check():
    """Health check — pings the database to confirm connectivity."""

    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "message": "Civic API running", "database": "connected"}
    except Exception:
        return JSONResponse(
            status_code=503, content={"status": "error", "database": "disconnected"}
        )
    finally:
        db.close()


def pool_health_check():
    """Detailed connection pool health check — includes statistics and recommendations.

    Returns detailed pool statistics and health assessment. Useful for:
    - Monitoring connection pool usage
    - Debugging connection issues
    - Capacity planning

    Gated on POOL_HEALTH_ENDPOINT_ENABLED, which defaults off in production.
    """
    if not settings.POOL_HEALTH_ENDPOINT_ENABLED:
        return JSONResponse(status_code=404, content={"detail": "Not found"})

    from app.services.pool_monitor import get_pool_health

    return get_pool_health()


def create_app() -> FastAPI:
    """Build the API: middleware, exception handlers, routes.

    Module import only defines things; this assembles them, so a test or a
    second entry point can build a fresh app. ``uvicorn app.main:app`` uses the
    module-level ``app`` below.
    """
    app = FastAPI(
        title="Civic Issue API",
        version=settings.APP_VERSION,
        docs_url="/docs" if settings.DOCS_ENABLED else None,
        redoc_url="/redoc" if settings.DOCS_ENABLED else None,
        # Previously left at its default, so the complete API schema stayed
        # publicly readable even with /docs and /redoc disabled.
        openapi_url="/openapi.json" if settings.DOCS_ENABLED else None,
        lifespan=lifespan,
    )
    app.state.limiter = limiter

    origins = settings.cors_origin_list

    # Innermost: a retried /api/v1 write with the same Idempotency-Key gets the stored
    # response; inside CORS, so a replayed response still gets CORS headers.
    app.add_middleware(IdempotencyMiddleware)

    # Add CORS middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["*"],
        allow_headers=["*"],
        allow_credentials=origins != ["*"],
    )

    # MEDIUM PRIORITY BUG FIX #6: Add request size limit middleware
    app.add_middleware(RequestSizeLimitMiddleware, max_body_size=settings.MAX_BODY_SIZE)

    # Without this, `default_limits` on the Limiter above was never enforced and
    # every route outside app/routes/auth.py was unthrottled.
    app.add_middleware(SlowAPIMiddleware)

    # Added after the three above, so it is the outermost layer: the request id
    # and security headers apply to every response, including 413 and 429.
    app.middleware("http")(log_requests)

    # Starlette types a handler's exception parameter as the base Exception, so a
    # handler typed for the exception it actually handles needs the ignores; the
    # pairing below is what guarantees the type at runtime.
    app.add_exception_handler(RateLimitExceeded, rate_limit_handler)  # type: ignore[arg-type]
    app.add_exception_handler(CivicException, civic_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(DBAPIError, database_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_exception_handler)  # type: ignore[arg-type]

    app.add_api_route("/", health_check, methods=["GET"])
    app.add_api_route("/health/pool", pool_health_check, methods=["GET"])

    # Routers
    app.include_router(health.router)  # Health check endpoints (should be first)
    app.include_router(setup.router)
    app.include_router(auth.router)
    app.include_router(
        features.router
    )  # must be before issues — /issues/search must not be shadowed by /issues/{issue_id}
    app.include_router(citizen_features.router)  # disputes, surveys, bookmarks, custom types
    app.include_router(issues.router)
    app.include_router(workers.router)
    app.include_router(admin.router)
    app.include_router(complaints.router)  # worker complaints
    app.include_router(notifications.router)
    app.include_router(chat.router)
    app.include_router(locations.router)
    app.include_router(rewards.router)
    app.include_router(sync.router)  # offline sync
    # NOTE: app/routes/optimization.py was removed. Its six endpoints were registered
    # with no prefix and no role check, so `POST /tasks/cleanup-resolved` (a hard
    # DELETE of resolved issues) and `POST /bulk/mark-resolved` were reachable by any
    # authenticated citizen. Three of the six also referenced columns that do not
    # exist (`Issue.title`, `Issue.assigned_to`, `assigned_to_id`) and had never run.
    # The working functionality is duplicated by scoped equivalents in admin.py.
    app.include_router(public.router)
    # The versioned API. Its routes answer in the ApiResponse envelope, and so do its
    # errors (see the handlers above); the unversioned routes keep their old shapes.
    app.include_router(api_v1_router)
    return app


app = create_app()
