"""?explain=true on the worker suggestions: the ranking written up, without names, on request."""

import json

import pytest

from app.constants.enums import UserRole
from app.core.config import settings
from app.integrations.ai import gemini_client
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user
from tests.support.fake_gemini import text_answer

pytest_plugins = ["tests.support.async_db", "tests.support.fake_gemini"]

pytestmark = pytest.mark.asyncio

WRITE_UP = "#1 is closest and free; #2 is farther away."


async def _ranked_issue(async_session, async_hierarchy):
    ward = async_hierarchy["ward"]
    admin = await make_async_user(async_session, UserRole.WARD_ADMIN, ward_id=ward.id)
    for name, latitude in (("Asha Near", 22.301), ("Ravi Far", 22.5)):
        await make_async_user(
            async_session,
            UserRole.WORKER,
            ward_id=ward.id,
            name=name,
            is_online=True,
            latitude=latitude,
            longitude=71.2,
        )
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, ward_id=ward.id)
    return admin, issue


def _path(issue):
    return f"/api/v1/admin/issues/{issue.id}/worker-suggestions"


async def test_explain_adds_a_write_up_that_names_no_worker(
    async_client, async_session, async_hierarchy, fake_gemini
):
    fake_gemini.side_effect = [text_answer(WRITE_UP)]
    admin, issue = await _ranked_issue(async_session, async_hierarchy)

    response = await async_client.get(
        _path(issue), headers=auth_header(admin), params={"explain": "true"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["explanation"] == WRITE_UP
    sent = fake_gemini.call_args.kwargs["contents"][0]
    facts = json.loads(sent)
    assert [worker["rank"] for worker in facts["ranked_workers"]] == ["#1", "#2"]
    assert "Asha" not in sent and "Ravi" not in sent


async def test_no_write_up_unless_asked(async_client, async_session, async_hierarchy, fake_gemini):
    admin, issue = await _ranked_issue(async_session, async_hierarchy)

    response = await async_client.get(_path(issue), headers=auth_header(admin))

    assert response.json()["data"]["explanation"] is None
    fake_gemini.assert_not_awaited()


@pytest.mark.parametrize("setup", ["switched off", "no key", "model failed"])
async def test_the_ranking_still_comes_back_without_a_write_up(
    async_client, async_session, async_hierarchy, fake_gemini, monkeypatch, setup
):
    if setup == "switched off":
        monkeypatch.setattr(settings, "AI_WORKER_SUGGESTION_EXPLANATION_ENABLED", False)
    elif setup == "no key":
        monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
        monkeypatch.setattr(gemini_client, "get_client", lambda: None)
    else:
        fake_gemini.side_effect = RuntimeError("boom")
    admin, issue = await _ranked_issue(async_session, async_hierarchy)

    response = await async_client.get(
        _path(issue), headers=auth_header(admin), params={"explain": "true"}
    )

    assert response.status_code == 200, response.text
    assert len(response.json()["data"]["suggestions"]) == 2
    assert response.json()["data"]["explanation"] is None
