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
from app.models.issue import Issue
from tests.conftest import auth_header, make_user


def _issue(db, *, ward, reporter, desc, status="open", assigned_worker=None):
    issue = Issue(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description=desc,
        latitude=22.3,
        longitude=71.2,
        status=status,
        ward_id=ward.id,
        assigned_worker_id=assigned_worker.id if assigned_worker else None,
    )
    db.add(issue)
    db.flush()
    return issue


def _descriptions(payload):
    return {item["description"] for item in payload["items"]}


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


class TestIssueSearch:
    def test_issue_search_returns_200_and_only_own_issues_for_citizen(
        self, client, db, hierarchy, citizen, other_citizen
    ):
        _issue(db, ward=hierarchy["ward"], reporter=citizen, desc="mine: blocked drain")
        _issue(db, ward=hierarchy["ward"], reporter=other_citizen, desc="theirs: blocked drain")

        response = client.get("/issues/search", params={"q": "drain"}, headers=auth_header(citizen))

        assert response.status_code == 200
        assert _descriptions(response.json()) == {"mine: blocked drain"}

    def test_issue_search_excludes_other_wards_for_ward_admin(
        self, client, db, hierarchy, citizen, ward_admin
    ):
        _issue(db, ward=hierarchy["ward"], reporter=citizen, desc="in scope drain")
        _issue(db, ward=hierarchy["other_ward"], reporter=citizen, desc="out of scope drain")

        response = client.get(
            "/issues/search", params={"q": "drain"}, headers=auth_header(ward_admin)
        )

        assert response.status_code == 200
        assert _descriptions(response.json()) == {"in scope drain"}

    def test_issue_search_returns_nothing_for_ward_admin_without_a_ward(
        self, client, db, hierarchy, citizen
    ):
        """Scope fails closed: an admin whose ward was never set sees nothing, not everything."""
        unscoped_admin = make_user(db, "ward_admin")
        _issue(db, ward=hierarchy["ward"], reporter=citizen, desc="any drain")

        response = client.get(
            "/issues/search", params={"q": "drain"}, headers=auth_header(unscoped_admin)
        )

        assert response.status_code == 200
        assert response.json()["items"] == []

    def test_issue_search_sees_every_ward_for_super_admin(
        self, client, db, hierarchy, citizen, super_admin
    ):
        _issue(db, ward=hierarchy["ward"], reporter=citizen, desc="first drain")
        _issue(db, ward=hierarchy["other_ward"], reporter=citizen, desc="second drain")

        response = client.get(
            "/issues/search", params={"q": "drain"}, headers=auth_header(super_admin)
        )

        assert response.status_code == 200
        assert _descriptions(response.json()) == {"first drain", "second drain"}


@pytest.mark.parametrize(
    ("path", "params", "role"),
    [
        ("/issues", {}, "citizen"),
        ("/issues/search", {"q": "drain"}, "citizen"),
        ("/public/issues/map", {}, None),
        ("/admin/issues/export", {}, "admin"),
        ("/workers/tasks/history", {}, "worker"),
    ],
)
def test_status_filter_returns_422_for_unknown_status(client, db, path, params, role):
    headers = auth_header(make_user(db, role)) if role else {}

    response = client.get(path, params={**params, "status": "escalated"}, headers=headers)

    assert response.status_code == 422
