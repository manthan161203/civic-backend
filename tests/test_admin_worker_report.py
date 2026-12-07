"""The admin worker report counts finished work the way every board does (B21).

"Resolved" meant status resolved only, so an issue the citizen closed after the
resolution dropped out of the worker's numbers; deleted issues counted; and an unnamed
worker was shown by phone number.
"""

from app.core.time import now_utc
from tests.conftest import auth_header, make_user
from tests.test_phase8_endpoints import _make_issue


def test_worker_report_counts_closed_issues_and_skips_deleted_ones(client, db, super_admin):
    worker = make_user(db, "worker", name=None)
    reporter = make_user(db, "citizen")
    for status, is_deleted in (("resolved", False), ("closed", False), ("resolved", True)):
        _make_issue(
            db,
            reporter,
            assigned_worker_id=worker.id,
            status=status,
            resolved_at=now_utc(),
            is_deleted=is_deleted,
        )

    response = client.get(f"/admin/workers/{worker.id}/report", headers=auth_header(super_admin))

    assert response.status_code == 200, response.text
    report = response.json()
    assert (report["total_assigned"], report["resolved"]) == (2, 2)
    assert report["name"] == "Assigned worker"
    assert worker.phone not in response.text
