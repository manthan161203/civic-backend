"""
Authorization regression tests (Phase 7).
=========================================

Every test here corresponds to a hole that was open in the running system. The
name of each test says what an attacker could do before the fix.
"""

import uuid

import pytest

from tests.conftest import auth_header, make_user


# ── 7.1 — app/routes/optimization.py ──────────────────────────────────────────


@pytest.mark.parametrize(
    "method,path",
    [
        ("post", "/bulk/assign-issues"),
        ("post", "/bulk/mark-resolved"),
        ("post", "/tasks/cleanup-resolved"),
        ("get", "/search/advanced"),
        ("get", "/analytics/dashboard"),
        ("get", "/metrics/performance"),
    ],
)
def test_optimization_endpoints_are_gone(client, citizen, method, path):
    """The unguarded bulk/cleanup router must not be reachable at all.

    These were registered with no prefix and no role check. Any authenticated
    citizen could POST /tasks/cleanup-resolved?days=1 and hard-DELETE every
    resolved issue in the system, or POST /bulk/mark-resolved with a list of
    UUIDs harvested from the public map and close every open complaint.
    """
    kwargs = {"headers": auth_header(citizen)}
    if method == "post":
        kwargs["json"] = []
    response = getattr(client, method)(path, **kwargs)
    assert response.status_code == 404, (
        f"{method.upper()} {path} is still routed — returned {response.status_code}"
    )


# ── 7.2 — self-service privilege escalation ───────────────────────────────────


def test_scoped_admin_without_scope_sees_nothing(db):
    """A ward_admin with no ward_id must be denied, not handed the whole system.

    get_admin_scope_filter returned {} for this case — the same value that means
    "super-admin, unrestricted". A fresh database has no wards at all, so this
    was the default state for any admin created before seeding.
    """
    from app.core.deps import DENY_ALL, get_admin_scope_filter

    orphan = make_user(db, "ward_admin", ward_id=None)
    assert get_admin_scope_filter(orphan) == {DENY_ALL: True}


# ── 7.5 — worker task ownership ───────────────────────────────────────────────


def _make_issue(db, reporter, **kwargs):
    from app.models.issue_model import Issue

    defaults = dict(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description="test issue",
        latitude=23.02,
        longitude=72.57,
        status="in_progress",
        priority="medium",
        severity="medium",
        before_photos=[],
        after_photos=[],
    )
    defaults.update(kwargs)
    issue = Issue(**defaults)
    db.add(issue)
    db.flush()
    return issue


# ── 7.6 — /health/integrity ───────────────────────────────────────────────────


def test_health_integrity_requires_admin(client, citizen):
    """Was unauthenticated, rate-limit-exempt, and ran four full table scans."""
    assert client.get("/health/integrity").status_code in (401, 403)
    assert client.get("/health/integrity", headers=auth_header(citizen)).status_code == 403


def test_health_integrity_works_for_admin(client, super_admin):
    response = client.get("/health/integrity", headers=auth_header(super_admin))
    assert response.status_code == 200
    assert response.json()["status"] in ("healthy", "degraded", "unhealthy")


def test_liveness_and_readiness_stay_open(client):
    """The actual probes must not require auth — orchestrators cannot send one."""
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").status_code == 200
