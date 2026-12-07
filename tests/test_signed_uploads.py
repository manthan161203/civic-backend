"""Local photos are served only on signed, unexpired links.

Before this, ``/uploads/<user>/<issue>/<file>`` served any stored photo to anyone, forever.
"""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Mount

from app.core.time import now_utc
from app.main import SignedStaticFiles
from app.utils import signed_uploads
from app.utils.signed_uploads import is_valid_upload_link, sign_upload_url
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

PHOTO = "http://127.0.0.1:8000/uploads/u1/i1/before.png"


def _query(url):
    parts = urlsplit(url)
    return parts.path, parts.query


async def test_a_signed_link_is_valid_for_its_own_path_only():
    path, query = _query(sign_upload_url(PHOTO))

    assert is_valid_upload_link(path, query)
    assert not is_valid_upload_link("/uploads/u2/i2/other.png", query)
    assert not is_valid_upload_link(path, query.replace("signature=", "signature=0"))
    assert not is_valid_upload_link(path, "")


async def test_a_link_expires_after_the_next_day(monkeypatch):
    path, query = _query(sign_upload_url(PHOTO))
    expires = int(parse_qs(query)["expires"][0])

    assert expires - now_utc().timestamp() <= timedelta(days=2).total_seconds()
    later = now_utc() + timedelta(days=3)
    monkeypatch.setattr(signed_uploads, "now_utc", lambda: later)
    assert not is_valid_upload_link(path, query)


async def test_links_elsewhere_are_left_as_they_are():
    cloud = "https://res.cloudinary.com/civic/image/upload/x.png"

    assert sign_upload_url(cloud) == cloud
    assert sign_upload_url(None) is None


async def test_the_uploads_mount_serves_only_signed_links(tmp_path):
    (tmp_path / "u1" / "i1").mkdir(parents=True)
    (tmp_path / "u1" / "i1" / "before.png").write_bytes(b"\x89PNG photo")
    app = Starlette(routes=[Mount("/uploads", SignedStaticFiles(directory=str(tmp_path)))])
    transport = httpx.ASGITransport(app=app)
    signed = sign_upload_url("/uploads/u1/i1/before.png")

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        unsigned = await client.get("/uploads/u1/i1/before.png")
        allowed = await client.get(signed)
        wrong_file = await client.get(signed.replace("before.png", "other.png"))

    assert unsigned.status_code == 404
    assert allowed.status_code == 200 and allowed.content == b"\x89PNG photo"
    assert wrong_file.status_code == 404


async def test_an_issue_response_carries_signed_photo_links(async_client, async_session):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, before_photos=[PHOTO])

    response = await async_client.get(f"/api/v1/issues/{issue.id}", headers=auth_header(reporter))

    [link] = response.json()["data"]["before_photos"]
    path, query = _query(link)
    assert path == "/uploads/u1/i1/before.png"
    assert is_valid_upload_link(path, query)
    assert issue.before_photos == [PHOTO], "the stored URL stays plain"
