"""
Rate limiting — the single shared Limiter
==========================================
Every ``@limiter.limit(...)`` decorator and ``SlowAPIMiddleware`` must use the
*same* ``Limiter`` instance.

There used to be two. ``app/main.py`` built one with ``default_limits`` and
assigned it to ``app.state.limiter``; ``app/routes/auth.py`` built a second one
that the route decorators registered against. Two consequences:

  - ``SlowAPIMiddleware`` was never added at all, so ``default_limits`` never
    applied to anything. Every route outside ``auth`` was completely unthrottled
    and ``RATE_LIMIT_PER_MINUTE`` was a no-op setting.

  - Had the middleware simply been added, the decorated auth routes would have
    been limited twice — once by their decorator's instance and once by the
    middleware's — which is confusing to debug and not what either limit meant.

Counters live in Redis when ``REDIS_URL`` is set, so every API worker shares them.
Without it they live in each process's memory and N workers allow N times each
limit. If Redis stops answering, the limiter falls back to memory rather than
failing requests.

A signed-in request is counted against its user, so a crowd behind one carrier NAT
does not share one bucket; anonymous requests (sign-in, OTP) are counted by client
address, which is what slows down guessing.
"""

from typing import Optional

from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request

from app.core.config import settings
from app.core.security import decode_access_token

BEARER_PREFIX = "bearer "


def rate_limit_key(request: Request) -> str:
    """``user:<id>`` for a request with a valid access token, otherwise ``ip:<address>``."""
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith(BEARER_PREFIX):
        try:
            claims = decode_access_token(authorization[len(BEARER_PREFIX) :])
        except Exception:
            claims = None
        user_id = claims.get("sub") if isinstance(claims, dict) else None
        if user_id:
            return f"user:{user_id}"
    return f"ip:{get_remote_address(request)}"


def build_limiter(storage_uri: Optional[str]) -> Limiter:
    """The limiter, counting in Redis at ``storage_uri`` or in memory when it is None."""
    return Limiter(
        key_func=rate_limit_key,
        default_limits=[f"{settings.RATE_LIMIT_PER_MINUTE}/minute"],
        storage_uri=storage_uri or "memory://",
        in_memory_fallback_enabled=storage_uri is not None,
    )


limiter = build_limiter(settings.REDIS_URL)
