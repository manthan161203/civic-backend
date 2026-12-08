"""`create_app()` builds a complete, independent app with the middleware in order."""

from unittest.mock import AsyncMock, Mock

from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from slowapi.middleware import SlowAPIMiddleware

from app.core.idempotency import IdempotencyMiddleware
from app.main import RequestSizeLimitMiddleware, app, create_app


def test_create_app_builds_a_fresh_app_with_every_route():
    fresh = create_app()

    assert fresh is not app

    # API routes only: startup mounts /uploads on whichever app has been started.
    def api_paths(application):
        return {route.path for route in application.routes if isinstance(route, APIRoute)}

    assert api_paths(fresh) == api_paths(app)


def test_middleware_order_matches_the_documented_stack():
    # user_middleware lists the outermost layer first.
    layers = [middleware.cls for middleware in create_app().user_middleware]

    # CORS sits outside the rate limit and the size limit, so their 429 and 413 carry
    # CORS headers; Idempotency stays innermost.
    assert layers[-1] is IdempotencyMiddleware
    assert layers[-2] is RequestSizeLimitMiddleware
    assert layers[-3] is SlowAPIMiddleware
    assert layers[-4] is CORSMiddleware


def test_oversized_body_still_gets_the_request_id_header():
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/meta",
        content=b"x" * (11 * 1024 * 1024),
        headers={"Content-Length": str(11 * 1024 * 1024)},
    )

    assert response.status_code == 413
    assert response.headers.get("X-Request-ID")


def test_shutdown_closes_the_async_database_pool(monkeypatch):
    """Shutdown disposes the database pool, so connections do not outlive a restart."""
    import app.main as main_module

    engine = Mock(dispose=AsyncMock())
    monkeypatch.setattr(main_module, "async_engine", engine)
    # The startup check would leave a pooled connection on TestClient's own event loop.
    monkeypatch.setattr(main_module, "check_database_connection", AsyncMock(return_value=True))

    with TestClient(create_app()):
        pass

    engine.dispose.assert_awaited_once()
