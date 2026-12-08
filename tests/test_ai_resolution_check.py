"""The resolution check: a worker's after-photo compared with the citizen's before-photo.

A mismatch (somewhere else, or not fixed) is recorded as a poor resolution, which alerts the
admins over the issue and lists it under the poor-resolution review; the resolution stands.
Without the setting, a readable before-photo or a working model, the after-photo is checked
alone as before.
"""

from unittest.mock import AsyncMock

import pytest

from app.constants.enums import IssueStatus, UserRole
from app.core.config import settings
from app.models.issue_model import Issue
from app.schemas.ai_schemas import ResolutionComparison, ResolutionVerification
from app.integrations.storage import storage_client as storage
from app.services import issue_command_service, worker_task_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user
from tests.support.fake_gemini import structured_answer

pytest_plugins = ["tests.support.async_db", "tests.support.fake_gemini"]

pytestmark = pytest.mark.asyncio

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00"
    b"\x00\x00\x00IEND\xaeB`\x82"
)
BEFORE_URL = "http://127.0.0.1:8000/uploads/u/i/before.png"
SAME_PLACE_FIXED = ResolutionComparison(
    is_same_place=True, is_resolved=True, confidence=0.9, resolution_quality="good", notes="Filled"
)
ELSEWHERE = ResolutionComparison(
    is_same_place=False, is_resolved=True, confidence=0.8, resolution_quality="good", notes="A park"
)
AFTER_ONLY = ResolutionVerification(
    is_resolved=True, confidence=0.7, resolution_quality="partial", notes="Looks better"
)


@pytest.fixture
def resolving(monkeypatch):
    """Storage keeps the after-photo; notifications and side effects are captured."""
    monkeypatch.setattr(
        "app.integrations.storage.storage_client.upload_image_or_raise",
        lambda *args, **kwargs: "https://x/a.png",
    )
    notify = AsyncMock()
    monkeypatch.setattr(issue_command_service, "notify_about_issue", notify)
    monkeypatch.setattr(worker_task_service, "notify_about_issue", notify)
    alert = AsyncMock()
    monkeypatch.setattr(worker_task_service, "alert_admins_over_issue", alert)
    return alert


@pytest.fixture
def before_photo(monkeypatch):
    read = lambda url: PNG if url == BEFORE_URL else None  # noqa: E731
    monkeypatch.setattr(storage, "read_stored_image", read)


async def _resolve(async_client, async_session, *, before_photos=(BEFORE_URL,)):
    worker = await make_async_user(async_session, UserRole.WORKER)
    reporter = await make_async_user(async_session)
    task = await make_async_issue(
        async_session,
        reporter,
        assigned_worker_id=worker.id,
        status=IssueStatus.IN_PROGRESS,
        before_photos=list(before_photos),
    )
    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/resolve",
        headers=auth_header(worker),
        files=[("after_photo", ("after.png", PNG, "image/png"))],
    )
    assert response.status_code == 200, response.text
    return await async_session.get(Issue, task.id, populate_existing=True)


async def test_the_after_photo_is_compared_with_the_before_photo(
    async_client, async_session, fake_gemini, resolving, before_photo
):
    fake_gemini.side_effect = [structured_answer(SAME_PLACE_FIXED)]

    issue = await _resolve(async_client, async_session)

    assert fake_gemini.call_args.kwargs["model"] == settings.GEMINI_SMART_MODEL
    before_part, after_part, _prompt = fake_gemini.call_args.kwargs["contents"]
    assert before_part.inline_data.data == PNG and after_part.inline_data.data == PNG
    assert (issue.ai_is_resolved, issue.ai_resolution_quality) == (True, "good")
    resolving.assert_not_awaited()


async def test_an_after_photo_of_another_place_goes_to_admin_review(
    async_client, async_session, fake_gemini, resolving, before_photo
):
    fake_gemini.side_effect = [structured_answer(ELSEWHERE)]

    issue = await _resolve(async_client, async_session)

    assert issue.status == IssueStatus.RESOLVED, "the resolution stands; an admin reviews it"
    assert (issue.ai_is_resolved, issue.ai_resolution_quality) == (False, "poor")
    assert issue.ai_resolution_notes.startswith("The after photo does not show the reported place")
    assert resolving.await_args.args[1] == "poor resolution"


@pytest.mark.parametrize("why", ["switched off", "no before photo", "unreadable", "model failed"])
async def test_the_after_photo_is_checked_alone_when_comparing_is_not_possible(
    async_client, async_session, fake_gemini, resolving, before_photo, monkeypatch, why
):
    before_photos = (BEFORE_URL,)
    answers = [structured_answer(AFTER_ONLY)]
    if why == "switched off":
        monkeypatch.setattr(settings, "AI_RESOLUTION_CHECK_ENABLED", False)
    elif why == "no before photo":
        before_photos = ()
    elif why == "unreadable":
        before_photos = ("http://127.0.0.1:8000/uploads/u/i/missing.png",)
    else:
        answers = [RuntimeError("boom"), structured_answer(AFTER_ONLY)]
    fake_gemini.side_effect = answers

    issue = await _resolve(async_client, async_session, before_photos=before_photos)

    assert fake_gemini.call_args.kwargs["model"] == settings.GEMINI_FAST_MODEL
    assert issue.ai_resolution_quality == "partial"


# ── Reading a stored photo back ───────────────────────────────────────────────


async def test_read_stored_image_reads_a_local_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "UPLOADS_DIR", tmp_path)
    (tmp_path / "u" / "i").mkdir(parents=True)
    (tmp_path / "u" / "i" / "before.png").write_bytes(PNG)

    assert storage.read_stored_image(BEFORE_URL) == PNG


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8000/uploads/../../etc/passwd",
        "http://169.254.169.254/latest/meta-data/",
        "https://res.cloudinary.com/someone-else/image/upload/x.png",
        "http://127.0.0.1:8000/uploads/u/i/notes.txt",
    ],
)
async def test_read_stored_image_reads_nothing_outside_our_storage(tmp_path, monkeypatch, url):
    monkeypatch.setattr(storage, "UPLOADS_DIR", tmp_path)
    monkeypatch.setattr(settings, "CLOUDINARY_CLOUD_NAME", "civic")
    (tmp_path / "u" / "i").mkdir(parents=True)
    (tmp_path / "u" / "i" / "notes.txt").write_text("not an image")

    assert storage.read_stored_image(url) is None
