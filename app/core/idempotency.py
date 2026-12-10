"""Honour ``Idempotency-Key`` on /api/v1 writes, so a retried request is not done twice.

The clients retry a write after a timeout only when it carries an Idempotency-Key
(``@civic/api-client``). This middleware makes that safe:

- the first request with a key reserves it for the signed-in user and runs;
- its response is stored, and a retry with the same key and the same request gets the
  same response again (with ``Idempotent-Replayed: true``), without running anything;
- the same key with a different request is refused (422), and a key whose first request
  is still running answers 409; a reservation older than ``IDEMPOTENCY_ABANDONED_AFTER`` belonged to
  a request that died, and is taken over;
- a 5xx or an exception releases the key, so the client can retry the write.

Only signed-in POST, PUT, PATCH and DELETE requests under /api/v1 that send the header are
affected. The reservation is written on its own connection, outside the request's
transaction, so two concurrent requests with one key see each other.
"""

import hashlib
import json
import uuid
from typing import Any, Optional

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.constants.idempotency import (
    IDEMPOTENCY_ABANDONED_AFTER,
    IDEMPOTENCY_KEY_PATTERN,
    IDEMPOTENCY_MAX_STORED_RESPONSE_BYTES,
)
from app.core.database import AsyncSessionLocal
from app.core.logger import get_logger
from app.core.security import decode_access_token
from app.core.time import now_utc
from app.models.idempotency_key_model import IdempotencyKey

logger = get_logger(__name__)

IDEMPOTENCY_HEADER = b"idempotency-key"
REPLAYED_HEADER = b"idempotent-replayed"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
API_V1_PREFIX = "/api/v1/"


def _header(scope, name: bytes) -> Optional[str]:
    for header_name, value in scope.get("headers", []):
        if header_name == name:
            return value.decode("latin-1")
    return None


def _signed_in_user_id(scope) -> Optional[uuid.UUID]:
    authorization = _header(scope, b"authorization") or ""
    if not authorization.lower().startswith("bearer "):
        return None
    claims = decode_access_token(authorization[len("bearer ") :])
    if not isinstance(claims, dict) or not claims.get("sub"):
        return None
    try:
        return uuid.UUID(str(claims["sub"]))
    except ValueError:
        return None


def _json_response(status: int, message: str) -> tuple[int, list, bytes]:
    body = json.dumps(
        {"success": False, "data": None, "message": message, "errors": [{"message": message}]}
    ).encode()
    return status, [(b"content-type", b"application/json")], body


class IdempotencyMiddleware:
    """Pure ASGI, innermost (inside CORS), so a replayed response still gets CORS headers."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] not in WRITE_METHODS
            or not scope["path"].startswith(API_V1_PREFIX)
        ):
            await self.app(scope, receive, send)
            return
        key = _header(scope, IDEMPOTENCY_HEADER)
        user_id = _signed_in_user_id(scope) if key else None
        if key is None or user_id is None:
            await self.app(scope, receive, send)
            return
        if not IDEMPOTENCY_KEY_PATTERN.match(key):
            await self._send(
                send, *_json_response(422, "Idempotency-Key must be 8-100 letters, digits or -_:.")
            )
            return

        body = await self._read_body(receive)
        request_sha256 = hashlib.sha256(
            scope["method"].encode() + b" " + scope["path"].encode() + b"\n" + body
        ).hexdigest()

        outcome = await self._reserve(user_id, key, scope, request_sha256)
        if outcome is not None:
            await self._send(send, *outcome)
            return

        captured: dict[str, Any] = {"status": None, "headers": [], "body": b""}

        async def capture_send(message):
            if message["type"] == "http.response.start":
                captured["status"] = message["status"]
                captured["headers"] = message.get("headers", [])
            elif message["type"] == "http.response.body":
                captured["body"] += message.get("body", b"")
            await send(message)

        replayed = False

        async def replay_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        try:
            await self.app(scope, replay_receive, capture_send)
        except Exception:
            await self._release(user_id, key)
            raise
        await self._complete(user_id, key, captured)

    @staticmethod
    async def _read_body(receive) -> bytes:
        chunks = []
        while True:
            message = await receive()
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                return b"".join(chunks)

    @staticmethod
    async def _send(send, status: int, headers: list, body: bytes) -> None:
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    async def _reserve(user_id, key, scope, request_sha256) -> Optional[tuple[int, list, bytes]]:
        """None when this request may run; otherwise the response to send instead."""
        now = now_utc()
        async with AsyncSessionLocal() as session:
            # A reservation whose request died never completes; let a retry take it over.
            await session.execute(
                delete(IdempotencyKey).where(
                    IdempotencyKey.user_id == user_id,
                    IdempotencyKey.key == key,
                    IdempotencyKey.status_code.is_(None),
                    IdempotencyKey.created_at < now - IDEMPOTENCY_ABANDONED_AFTER,
                )
            )
            reserved = await session.scalar(
                pg_insert(IdempotencyKey)
                .values(
                    user_id=user_id,
                    key=key,
                    method=scope["method"],
                    path=scope["path"],
                    request_sha256=request_sha256,
                )
                .on_conflict_do_nothing(index_elements=["user_id", "key"])
                .returning(IdempotencyKey.key)
            )
            await session.commit()
            if reserved is not None:
                return None
            existing = await session.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.user_id == user_id, IdempotencyKey.key == key
                )
            )
        if existing is None:
            # It completed with a 5xx and was released between our insert and our read.
            return _json_response(409, "This request is being retried; try again.")
        # A retry racing the original is the usual case, so "wait" comes before "mismatch".
        if existing.status_code is None:
            return _json_response(409, "A request with this Idempotency-Key is still running.")
        if existing.request_sha256 != request_sha256:
            return _json_response(
                422, "This Idempotency-Key was already used for a different request."
            )
        headers = [(b"content-type", b"application/json"), (REPLAYED_HEADER, b"true")]
        return existing.status_code, headers, json.dumps(existing.response_body).encode()

    @staticmethod
    async def _complete(user_id, key, captured) -> None:
        status = captured["status"]
        body = captured["body"]
        is_json = any(
            name == b"content-type" and value.startswith(b"application/json")
            for name, value in captured["headers"]
        )
        too_large = len(body) > IDEMPOTENCY_MAX_STORED_RESPONSE_BYTES
        if status is None or status >= 500 or not is_json or too_large:
            await IdempotencyMiddleware._release(user_id, key)
            return
        try:
            stored_body = json.loads(body) if body else None
        except ValueError:
            await IdempotencyMiddleware._release(user_id, key)
            return
        async with AsyncSessionLocal() as session:
            await session.execute(
                update(IdempotencyKey)
                .where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
                .values(status_code=status, response_body=stored_body, completed_at=now_utc())
            )
            await session.commit()

    @staticmethod
    async def _release(user_id, key) -> None:
        async with AsyncSessionLocal() as session:
            await session.execute(
                delete(IdempotencyKey).where(
                    IdempotencyKey.user_id == user_id, IdempotencyKey.key == key
                )
            )
            await session.commit()
