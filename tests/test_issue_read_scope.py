"""Side endpoints that read an issue without the scope check the main ones have.

Each of these let a scoped admin (or a worker) reach an issue outside their
jurisdiction: the chat context, the squad lookup, the timeline, the dispute list,
the single-issue read itself, and the AI `team_workload` tool, whose issue counts
were scoped while its worker list covered the whole state. They all go through
`app/services/issue_access.py` now.
"""

import uuid

import pytest

from app.models.issue import Issue
from app.models.issue_squad import IssueSquad
from app.services.ai_tools import build_tools
from tests.conftest import auth_header, make_user


def _issue(db, *, ward, reporter, desc="issue", assigned_worker=None, is_deleted=False):
    issue = Issue(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description=desc,
        latitude=22.3,
        longitude=71.2,
        status="assigned" if assigned_worker else "open",
        ward_id=ward.id,
        assigned_worker_id=assigned_worker.id if assigned_worker else None,
        is_deleted=is_deleted,
    )
    db.add(issue)
    db.flush()
    return issue


@pytest.fixture
def out_of_scope_issue(db, hierarchy, citizen):
    return _issue(db, ward=hierarchy["other_ward"], reporter=citizen, desc="secret other ward")


class TestSingleIssueRead:
    def test_issue_read_returns_404_for_out_of_scope_admin(
        self, client, ward_admin, out_of_scope_issue
    ):
        response = client.get(f"/issues/{out_of_scope_issue.id}", headers=auth_header(ward_admin))
        assert response.status_code == 404

    def test_issue_read_returns_200_for_citizen_on_any_issue(
        self, client, db, other_citizen, out_of_scope_issue
    ):
        response = client.get(
            f"/issues/{out_of_scope_issue.id}", headers=auth_header(other_citizen)
        )
        assert response.status_code == 200


class TestTimeline:
    def test_issue_timeline_returns_404_for_out_of_scope_admin(
        self, client, ward_admin, out_of_scope_issue
    ):
        response = client.get(
            f"/issues/{out_of_scope_issue.id}/timeline", headers=auth_header(ward_admin)
        )
        assert response.status_code == 404

    def test_issue_timeline_returns_403_for_unassigned_worker(
        self, client, worker, out_of_scope_issue
    ):
        response = client.get(
            f"/issues/{out_of_scope_issue.id}/timeline", headers=auth_header(worker)
        )
        assert response.status_code == 403

    def test_issue_timeline_returns_404_for_deleted_issue(self, client, db, hierarchy, citizen):
        deleted = _issue(db, ward=hierarchy["ward"], reporter=citizen, is_deleted=True)
        response = client.get(f"/issues/{deleted.id}/timeline", headers=auth_header(citizen))
        assert response.status_code == 404

    def test_issue_timeline_returns_200_for_in_scope_admin(
        self, client, db, hierarchy, citizen, ward_admin
    ):
        issue = _issue(db, ward=hierarchy["ward"], reporter=citizen)
        response = client.get(f"/issues/{issue.id}/timeline", headers=auth_header(ward_admin))
        assert response.status_code == 200


class TestDisputes:
    def test_issue_disputes_returns_404_for_out_of_scope_admin(
        self, client, ward_admin, out_of_scope_issue
    ):
        response = client.get(
            f"/issues/{out_of_scope_issue.id}/disputes", headers=auth_header(ward_admin)
        )
        assert response.status_code == 404

    def test_issue_disputes_returns_403_for_unassigned_worker(
        self, client, worker, out_of_scope_issue
    ):
        response = client.get(
            f"/issues/{out_of_scope_issue.id}/disputes", headers=auth_header(worker)
        )
        assert response.status_code == 403


class TestSquad:
    def test_squad_returns_404_for_out_of_scope_admin(
        self, client, db, ward_admin, out_of_scope_issue, worker
    ):
        db.add(IssueSquad(issue_id=out_of_scope_issue.id, lead_worker_id=worker.id))
        db.flush()

        response = client.get(
            f"/admin/squads/{out_of_scope_issue.id}", headers=auth_header(ward_admin)
        )

        assert response.status_code == 404

    def test_squad_lists_lead_and_assistants_for_in_scope_admin(
        self, client, db, hierarchy, citizen, ward_admin, worker, other_worker
    ):
        issue = _issue(db, ward=hierarchy["ward"], reporter=citizen, assigned_worker=worker)
        db.add(
            IssueSquad(
                issue_id=issue.id, lead_worker_id=worker.id, assistant_ids=[str(other_worker.id)]
            )
        )
        db.flush()

        response = client.get(f"/admin/squads/{issue.id}", headers=auth_header(ward_admin))

        assert response.status_code == 200
        body = response.json()
        assert body["lead_worker"]["id"] == str(worker.id)
        assert [assistant["id"] for assistant in body["assistants"]] == [str(other_worker.id)]


class TestChatContext:
    def test_chat_leaves_out_of_scope_issue_out_of_the_model_context(
        self, client, monkeypatch, ward_admin, out_of_scope_issue
    ):
        captured = {}

        def fake_chat_response(message, issue_context, db):
            captured["context"] = issue_context
            return "ok"

        monkeypatch.setattr("app.routes.chat.chat_response", fake_chat_response)
        monkeypatch.setattr(
            "app.services.ai_service.build_dynamic_context",
            lambda message, user, db, base_context="": base_context,
        )

        response = client.post(
            "/chat",
            json={"message": "What is happening?", "issue_id": str(out_of_scope_issue.id)},
            headers=auth_header(ward_admin),
        )

        assert response.status_code == 200
        assert "secret other ward" not in captured["context"]


class TestTeamWorkloadTool:
    def test_team_workload_lists_only_workers_in_the_admins_ward(self, db, hierarchy, ward_admin):
        make_user(db, "worker", name="Ward Worker", ward_id=hierarchy["ward"].id)
        make_user(db, "worker", name="Elsewhere Worker", ward_id=hierarchy["other_ward"].id)
        tools = {tool.name: tool for tool in build_tools(db, ward_admin)}

        answer = tools["team_workload"].invoke({})

        assert "Ward Worker" in answer
        assert "Elsewhere Worker" not in answer
