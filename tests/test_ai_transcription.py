"""/api/v1/ai/transcriptions and the legacy /issues/transcribe: voice notes to text on Gemini."""

import pytest

from app.constants.enums import Language
from app.core.config import settings
from app.integrations.ai import gemini_client
from app.services import transcription_service
from app.utils.audio_type import detect_audio_type
from tests.conftest import auth_header
from tests.support.async_db import make_async_user
from tests.support.fake_gemini import text_answer

pytest_plugins = ["tests.support.async_db", "tests.support.fake_gemini"]

pytestmark = pytest.mark.asyncio

# Real headers, taken from files ffmpeg wrote in each format.
WAV = bytes.fromhex("5249464656b1020057415645") + b"\x00" * 2000
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 2000


def _audio_upload(content=WAV, name="note.wav", content_type="audio/wav"):
    return {"audio": (name, content, content_type)}


def _sent_parts(fake_gemini):
    return fake_gemini.call_args.kwargs["contents"]


@pytest.mark.parametrize(
    ("header_hex", "mime_type"),
    [
        ("5249464656b1020057415645", "audio/wav"),
        ("494433040000000000235453", "audio/mp3"),
        ("fffb9064000000000000000000", "audio/mp3"),
        ("4f6767530002000000000000", "audio/ogg"),
        ("664c61430000002212001200", "audio/flac"),
        ("0000001c667479704d344120", "audio/mp4"),
        ("1a45dfa39f4286810142f781", "audio/webm"),  # pragma: allowlist secret
        ("fff15040213ffcde02004c61", "audio/aac"),  # pragma: allowlist secret
    ],
)
async def test_audio_type_is_read_from_the_bytes(header_hex, mime_type):
    assert detect_audio_type(bytes.fromhex(header_hex) + b"\x00" * 100) == mime_type


@pytest.mark.parametrize("content", [PNG, b"x" * 2000, b"", b"\xff"])
async def test_bytes_that_are_not_audio_have_no_audio_type(content):
    assert detect_audio_type(content) is None


async def test_transcription_returns_the_text_in_the_envelope(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = [text_answer("  सड़क पर गड्ढा है  ")]

    response = await async_client.post(
        "/api/v1/ai/transcriptions",
        headers=auth_header(citizen),
        files=_audio_upload(),
        data={"language": "hi"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"text": "सड़क पर गड्ढा है", "language": "hi"}
    assert fake_gemini.call_args.kwargs["model"] == settings.GEMINI_TRANSCRIBE_MODEL
    audio_part, prompt = _sent_parts(fake_gemini)
    assert audio_part.inline_data.mime_type == "audio/wav"
    assert "Hindi" in prompt


async def test_transcription_defaults_to_the_users_own_language(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session, language=Language.GUJARATI)
    fake_gemini.side_effect = [text_answer("રસ્તો તૂટેલો છે")]

    response = await async_client.post(
        "/api/v1/ai/transcriptions", headers=auth_header(citizen), files=_audio_upload()
    )

    assert response.json()["data"]["language"] == "gu"
    assert "Gujarati" in _sent_parts(fake_gemini)[1]


async def test_transcription_rejects_a_language_outside_en_hi_gu(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session)

    versioned = await async_client.post(
        "/api/v1/ai/transcriptions",
        headers=auth_header(citizen),
        files=_audio_upload(),
        data={"language": "mr"},
    )
    legacy = await async_client.post(
        "/issues/transcribe?language=mr", headers=auth_header(citizen), files=_audio_upload()
    )

    assert (versioned.status_code, legacy.status_code) == (422, 422)
    fake_gemini.assert_not_awaited()


@pytest.mark.parametrize(
    ("content", "name", "content_type"),
    [
        (PNG, "note.mp3", "audio/mpeg"),
        (b"x" * 2000, "payload.exe", "audio/mpeg"),
        (WAV[:500], "note.wav", "audio/wav"),
    ],
)
async def test_transcription_rejects_what_is_not_usable_audio(
    async_client, async_session, fake_gemini, content, name, content_type
):
    citizen = await make_async_user(async_session)

    response = await async_client.post(
        "/api/v1/ai/transcriptions",
        headers=auth_header(citizen),
        files=_audio_upload(content, name, content_type),
    )

    assert response.status_code == 422
    fake_gemini.assert_not_awaited()


async def test_transcription_without_a_key_is_unavailable_on_both_paths(
    async_client, async_session, monkeypatch
):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    gemini_client.reset_client()
    citizen = await make_async_user(async_session)

    versioned = await async_client.post(
        "/api/v1/ai/transcriptions", headers=auth_header(citizen), files=_audio_upload()
    )
    legacy = await async_client.post(
        "/issues/transcribe", headers=auth_header(citizen), files=_audio_upload()
    )

    assert (versioned.status_code, legacy.status_code) == (503, 503)
    assert versioned.json()["message"] == transcription_service.UNAVAILABLE_MESSAGE


async def test_legacy_transcribe_keeps_its_reply_shape(async_client, async_session, fake_gemini):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = [text_answer("pothole near the school")]

    response = await async_client.post(
        "/issues/transcribe?language=en", headers=auth_header(citizen), files=_audio_upload()
    )

    assert response.status_code == 200
    assert response.json() == {
        "text": "pothole near the school",
        "language": "en",
        "model": settings.GEMINI_TRANSCRIBE_MODEL,
    }


async def test_transcriptions_are_limited_per_user_per_day_across_both_paths(
    async_client, async_session, fake_gemini, monkeypatch
):
    monkeypatch.setattr(settings, "AI_TRANSCRIPTIONS_PER_USER_PER_DAY", 1)
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = lambda **_: text_answer("ok")

    first = await async_client.post(
        "/api/v1/ai/transcriptions", headers=auth_header(citizen), files=_audio_upload()
    )
    second = await async_client.post(
        "/issues/transcribe", headers=auth_header(citizen), files=_audio_upload()
    )

    assert (first.status_code, second.status_code) == (200, 429)
