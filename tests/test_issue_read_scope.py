"""Side endpoints that read an issue without the scope check the main ones have.

Each of these let a scoped admin (or a worker) reach an issue outside their
jurisdiction: the chat context (tested in `test_chat_assistant.py`), the squad lookup (in
`test_admin_issue_operations.py`), the timeline,
the single-issue read itself (the dispute list is in `test_issue_disputes.py`), and the AI `team_workload` tool, whose issue counts
were scoped while its worker list covered the whole state. They all go through
`app/services/issue_access_service.py` now.
"""

import uuid


from app.models.issue_model import Issue
from app.services.chat_tool_service import build_tools
from tests.conftest import make_user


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


class TestTeamWorkloadTool:
    def test_team_workload_lists_only_workers_in_the_admins_ward(self, db, hierarchy, ward_admin):
        make_user(db, "worker", name="Ward Worker", ward_id=hierarchy["ward"].id)
        make_user(db, "worker", name="Elsewhere Worker", ward_id=hierarchy["other_ward"].id)
        tools = {tool.name: tool for tool in build_tools(db, ward_admin)}

        answer = tools["team_workload"].invoke({})

        assert "Ward Worker" in answer
        assert "Elsewhere Worker" not in answer
