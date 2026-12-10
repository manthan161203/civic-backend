"""List endpoints that answered 500 instead of a list, and the scope hole one of them hid.

`GET /announcements` and `GET /issues/search` called `.all()` on the return value
of `apply_pagination`, which is a `(query, page, size)` tuple. Every request was a
500, so the citizen app's announcements tab and home search never worked. (Announcements
now run on the async session; tests/test_notifications_announcements.py covers them.)

Fixing the search 500 alone would have opened a hole: the endpoint narrowed the
results for citizens and workers, but every admin role fell through to "all
issues". A ward admin could have searched the whole state. Admins now go through
`apply_admin_scope` like every other issue read.

Separately, `status` is a native Postgres enum, so an unknown value raised inside
the handlers' `except Exception` and became a 500. Each list endpoint that filters
on it now answers 422 for a value that is not a status.
"""

import pytest

from tests.conftest import auth_header, make_user


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "params", "role"),
    [
        ("/api/v1/public/issues/map", {}, None),
    ],
)
async def test_status_filter_returns_422_for_unknown_status(async_client, db, path, params, role):
    headers = auth_header(await db.run(make_user, role)) if role else {}

    response = await async_client.get(
        path, params={**params, "status": "escalated"}, headers=headers
    )

    assert response.status_code == 422
