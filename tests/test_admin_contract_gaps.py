"""Fields and parameters the admin console relied on that the API never had.

Found in the browser check on 2026-12-03: the console's issue search box sent
`search`, which `GET /admin/issues` did not declare, so FastAPI dropped it and the
list never narrowed; and the worker-complaints page read `worker_name`, which the
API did not return, so every row said "Unknown". Also here: background jobs are
off unless a process asks for them.
"""

import uuid

from app.core.config import Settings
from app.models.issue_model import Issue
from app.models.worker_complaint import WorkerComplaint
from tests.conftest import auth_header


def _issue(db, *, ward, reporter, desc):
    issue = Issue(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description=desc,
        latitude=22.3,
        longitude=71.2,
        status="open",
        ward_id=ward.id,
    )
    db.add(issue)
    db.flush()
    return issue


def test_admin_issue_list_narrows_to_search_term(client, db, hierarchy, citizen, ward_admin):
    _issue(db, ward=hierarchy["ward"], reporter=citizen, desc="Pothole near the school")
    _issue(db, ward=hierarchy["ward"], reporter=citizen, desc="Streetlight flickering")
    _issue(db, ward=hierarchy["other_ward"], reporter=citizen, desc="Pothole elsewhere")

    response = client.get(
        "/admin/issues", params={"search": "pothole"}, headers=auth_header(ward_admin)
    )

    assert response.status_code == 200
    assert [item["description"] for item in response.json()["items"]] == ["Pothole near the school"]


def test_admin_complaint_list_includes_worker_name(client, db, citizen, worker, super_admin):
    db.add(
        WorkerComplaint(
            worker_id=worker.id,
            citizen_id=citizen.id,
            reason="poor_work",
            description="Left without fixing it.",
        )
    )
    db.flush()

    response = client.get("/admin/complaints", headers=auth_header(super_admin))

    assert response.status_code == 200
    assert response.json()[0]["worker_name"] == worker.name


def test_background_jobs_default_to_off():
    assert Settings.model_fields["RUN_BACKGROUND_JOBS"].default is False
