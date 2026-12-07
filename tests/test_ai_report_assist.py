"""POST /api/v1/ai/report-assist: a photo, a voice note or text becomes a draft report."""

import pytest
from sqlalchemy import func, select

from app.constants.enums import UserRole
from app.core.config import settings
from app.integrations.ai import gemini_client
from app.models.issue_model import Issue
from app.schemas.ai_schemas import ReportSuggestion
from tests.conftest import auth_header
from tests.support.async_db import make_async_user
from tests.support.fake_gemini import structured_answer, text_answer

pytest_plugins = ["tests.support.async_db", "tests.support.fake_gemini"]

pytestmark = pytest.mark.asyncio

ASSIST = "/api/v1/ai/report-assist"
WAV = bytes.fromhex("5249464656b1020057415645") + b"\x00" * 2000
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 2000
DRAFT = ReportSuggestion(
    issue_type="pothole",
    severity="high",
    description="मुख्य सड़क पर गहरा गड्ढा\nबस स्टॉप के पास, दो दिनों से।",
    confidence=0.9,
)


def _sent_prompt(fake_gemini):
    return fake_gemini.call_args.kwargs["contents"][-1]


async def test_report_assist_drafts_from_a_photo_and_files_nothing(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session, language="hi")
    fake_gemini.side_effect = [structured_answer(DRAFT)]
    issues_before = await async_session.scalar(select(func.count()).select_from(Issue))

    response = await async_client.post(
        ASSIST, headers=auth_header(citizen), files={"photo": ("pothole.png", PNG, "image/png")}
    )

    assert response.status_code == 200, response.text
    draft = response.json()["data"]
    assert draft["is_available"] is True
    assert draft["suggestion"]["issue_type"] == "pothole"
    assert draft["language"] == "hi"
    photo_part = fake_gemini.call_args.kwargs["contents"][0]
    assert photo_part.inline_data.mime_type == "image/png"
    assert "Hindi" in _sent_prompt(fake_gemini)
    assert fake_gemini.call_args.kwargs["model"] == settings.GEMINI_FAST_MODEL
    issues_after = await async_session.scalar(select(func.count()).select_from(Issue))
    assert issues_after == issues_before


async def test_report_assist_transcribes_a_voice_note_and_hides_numbers(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = [
        text_answer("Garbage near the temple, call me on 9876543210"),
        structured_answer(DRAFT),
    ]

    response = await async_client.post(
        ASSIST,
        headers=auth_header(citizen),
        files={"audio": ("note.wav", WAV, "audio/wav")},
        data={"language": "gu", "text": "Since Monday"},
    )

    assert response.status_code == 200, response.text
    draft = response.json()["data"]
    assert draft["transcript"] == "Garbage near the temple, call me on 9876543210"
    prompt = _sent_prompt(fake_gemini)
    assert "Since Monday" in prompt and "Garbage near the temple" in prompt
    assert "9876543210" not in prompt
    assert "Gujarati" in prompt


@pytest.mark.parametrize("setup", ["no key", "switched off", "model failed"])
async def test_report_assist_says_unavailable_instead_of_failing(
    async_client, async_session, fake_gemini, monkeypatch, setup
):
    citizen = await make_async_user(async_session)
    if setup == "no key":
        monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
        monkeypatch.setattr(gemini_client, "get_client", lambda: None)
    elif setup == "switched off":
        monkeypatch.setattr(settings, "AI_REPORT_ASSIST_ENABLED", False)
    else:
        fake_gemini.side_effect = RuntimeError("boom")

    response = await async_client.post(
        ASSIST, headers=auth_header(citizen), data={"text": "Streetlight out on 5th lane"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["is_available"] is False
    assert response.json()["data"]["suggestion"] is None
    if setup == "switched off":
        fake_gemini.assert_not_called()


@pytest.mark.parametrize(
    ("files", "data"),
    [
        ({}, {}),
        ({"photo": ("x.png", b"not an image at all" * 10, "image/png")}, {}),
        ({}, {"text": "x" * 2001}),
        ({}, {"text": "pothole", "language": "fr"}),
    ],
)
async def test_report_assist_returns_422_for_nothing_or_bad_input(
    async_client, async_session, fake_gemini, files, data
):
    citizen = await make_async_user(async_session)

    response = await async_client.post(
        ASSIST, headers=auth_header(citizen), files=files or None, data=data
    )

    assert response.status_code == 422, response.text
    fake_gemini.assert_not_called()


async def test_report_assist_is_for_people_who_can_file_reports(async_client, async_session):
    worker = await make_async_user(async_session, UserRole.WORKER)

    response = await async_client.post(ASSIST, headers=auth_header(worker), data={"text": "x"})

    assert response.status_code == 403


async def test_report_assist_is_limited_per_user_per_day(
    async_client, async_session, fake_gemini, monkeypatch
):
    monkeypatch.setattr(settings, "AI_REPORT_ASSISTS_PER_USER_PER_DAY", 1)
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = lambda **_: structured_answer(DRAFT)

    first = await async_client.post(ASSIST, headers=auth_header(citizen), data={"text": "a"})
    second = await async_client.post(ASSIST, headers=auth_header(citizen), data={"text": "b"})

    assert (first.status_code, second.status_code) == (200, 429)
