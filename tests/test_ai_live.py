"""Opt-in checks against the real Gemini API: the configured models exist and answer.

Skipped unless ``RUN_LIVE_AI_TESTS=1`` and ``GEMINI_API_KEY`` is set; never runs in CI.
Each run costs a fraction of a cent. Run with: ``RUN_LIVE_AI_TESTS=1 uv run pytest -m live_ai``.
"""

import os
import struct
import zlib

import pytest

from app.core.config import settings
from app.integrations.ai import gemini_client
from app.schemas.issue_schemas import IssueTypeEnum
from app.services import insight_ai_service, issue_ai_service

pytestmark = [
    pytest.mark.live_ai,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("RUN_LIVE_AI_TESTS") != "1" or not settings.GEMINI_API_KEY,
        reason="live AI tests are opt-in: RUN_LIVE_AI_TESTS=1 and GEMINI_API_KEY",
    ),
]


def _grey_png(size: int = 64) -> bytes:
    """A plain grey square, built in memory."""
    rows = b"".join(b"\x00" + b"\x80\x80\x80" * size for _ in range(size))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


async def test_the_fast_model_classifies_a_photo():
    gemini_client.reset_client()

    result = await issue_ai_service.classify_issue(_grey_png(), "image/png")

    assert result["issue_type"] in {issue_type.value for issue_type in IssueTypeEnum}
    assert 0.0 <= result["confidence"] <= 1.0


async def test_the_smart_model_writes_an_insight_summary():
    """At its default thinking level the smart model spent the whole output cap thinking."""
    gemini_client.reset_client()
    payload = {"period_days": 7, "throughput": {"opened": 40, "resolved": 30}, "anomalies": []}

    summary = await insight_ai_service.summarise_insights(payload)

    assert summary
