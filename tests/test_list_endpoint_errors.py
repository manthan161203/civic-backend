"""List endpoints that answered 500 instead of a list, and the scope hole one of them hid.

`GET /announcements` and `GET /issues/search` called `.all()` on the return value
of `apply_pagination`, which is a `(query, page, size)` tuple. Every request was a
500, so the citizen app's announcements tab and home search never worked.

Fixing the search 500 alone would have opened a hole: the endpoint narrowed the
results for citizens and workers, but every admin role fell through to "all
issues". A ward admin could have searched the whole state. Admins now go through
`apply_admin_scope` like every other issue read.

Separately, `status` is a native Postgres enum, so an unknown value raised inside
the handlers' `except Exception` and became a 500. Each list endpoint that filters
on it now answers 422 for a value that is not a status.
"""

import uuid

import pytest

from app.models.announcement import Announcement
from tests.conftest import auth_header, make_user


class TestAnnouncementsList:
    def test_announcements_returns_200_with_state_announcements_for_citizen(
        self, client, db, citizen, super_admin
    ):
        db.add(
            Announcement(
                id=uuid.uuid4(),
                title="Monsoon drive",
                body="Report blocked drains.",
                author_id=super_admin.id,
                scope="state",
            )
        )
        db.flush()

        response = client.get(
            "/announcements", params={"page": 1, "size": 50}, headers=auth_header(citizen)
        )

        assert response.status_code == 200
        assert [item["title"] for item in response.json()["items"]] == ["Monsoon drive"]


@pytest.mark.parametrize(
    ("path", "params", "role"),
    [
        ("/public/issues/map", {}, None),
        ("/admin/issues/export", {}, "admin"),
        ("/workers/tasks/history", {}, "worker"),
    ],
)
def test_status_filter_returns_422_for_unknown_status(client, db, path, params, role):
    headers = auth_header(make_user(db, role)) if role else {}

    response = client.get(path, params={**params, "status": "escalated"}, headers=headers)

    assert response.status_code == 422
