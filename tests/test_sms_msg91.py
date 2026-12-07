"""MSG91: the sign-in text, the issue status texts as DLT templates, and what is logged."""

from unittest.mock import MagicMock

import httpx
import pytest

from app.core.config import Settings, collect_problems, settings
from app.services import notification_service, sms_service

PHONE = "+919812345678"
MASKED = "+91******5678"


class _Response:
    def __init__(self, status_code: int, body: dict):
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body


@pytest.fixture
def msg91(monkeypatch):
    """MSG91 configured with a key and every flow; console off."""
    monkeypatch.setattr(settings, "SMS_BACKEND", "msg91")
    monkeypatch.setattr(settings, "MSG91_API_KEY", "test-key")  # pragma: allowlist secret
    monkeypatch.setattr(settings, "MSG91_TEMPLATE_ID", "otp-template")
    monkeypatch.setattr(settings, "MSG91_STATUS_FLOW_ID_EN", "flow-en")
    monkeypatch.setattr(settings, "MSG91_STATUS_FLOW_ID_HI", "flow-hi")
    monkeypatch.setattr(settings, "MSG91_STATUS_FLOW_ID_GU", "flow-gu")


@pytest.fixture
def log_lines(monkeypatch):
    lines = []

    def record(message, *args, **_kwargs):
        lines.append(message % args if args else message)

    for logger in (sms_service.logger, notification_service.logger):
        for level in ("info", "warning", "error"):
            monkeypatch.setattr(logger, level, record)
    return lines


@pytest.fixture
def queued(monkeypatch):
    calls = []
    monkeypatch.setattr(
        notification_service, "queue_sms", lambda db, **fields: calls.append(fields)
    )
    return calls


# ── The sign-in text ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_sms_otp_counts_only_a_success_body_as_sent(msg91, monkeypatch, log_lines):
    async def answer(self, url, **_kwargs):
        return _Response(200, {"type": "error", "message": "Template not approved"})

    monkeypatch.setattr(httpx.AsyncClient, "post", answer)

    assert await sms_service.send_otp(PHONE, "123456") is False
    assert any("Template not approved" in line for line in log_lines)


@pytest.mark.asyncio
async def test_sms_otp_never_logs_the_full_phone_number(msg91, monkeypatch, log_lines):
    async def answer(self, url, **_kwargs):
        return _Response(200, {"type": "success"})

    monkeypatch.setattr(httpx.AsyncClient, "post", answer)
    await sms_service.send_otp(PHONE, "123456")
    monkeypatch.setattr(settings, "SMS_BACKEND", "console")
    await sms_service.send_otp(PHONE, "123456")

    assert log_lines
    assert all(PHONE not in line for line in log_lines)
    assert any(MASKED in line for line in log_lines)


# ── Status texts ──────────────────────────────────────────────────────────────


def test_status_sms_is_queued_with_its_template_variables(msg91, queued):
    sent = notification_service.queue_status_sms(
        None, PHONE, "hi", "resolved", issue_type="street_light", issue_id_short="1a2b3c4d"
    )

    assert sent is True
    [fields] = queued
    assert fields["template"] == {
        "lang": "hi",
        "variables": {
            "issue_type": "street light",
            "issue_number": "1a2b3c4d",
            "update": "हल हो गई है",
        },
    }
    assert "#1a2b3c4d" in fields["message"]


def test_status_sms_falls_back_to_english_without_a_flow_for_the_language(
    msg91, queued, monkeypatch
):
    monkeypatch.setattr(settings, "MSG91_STATUS_FLOW_ID_GU", "")

    notification_service.queue_status_sms(
        None, PHONE, "gu", "assigned", issue_type="pothole", issue_id_short="1a2b3c4d"
    )

    [fields] = queued
    assert fields["template"]["lang"] == "en"
    assert fields["template"]["variables"]["update"] == "has been assigned to a worker"


def test_status_sms_is_not_queued_without_any_flow(msg91, queued, monkeypatch):
    for language in ("EN", "HI", "GU"):
        monkeypatch.setattr(settings, f"MSG91_STATUS_FLOW_ID_{language}", "")

    sent = notification_service.queue_status_sms(
        None, PHONE, "en", "assigned", issue_type="pothole", issue_id_short="1a2b3c4d"
    )

    assert sent is False
    assert queued == []


def test_status_sms_is_queued_on_the_console_backend_without_flows(queued, monkeypatch):
    monkeypatch.setattr(settings, "SMS_BACKEND", "console")
    for language in ("EN", "HI", "GU"):
        monkeypatch.setattr(settings, f"MSG91_STATUS_FLOW_ID_{language}", "")

    assert notification_service.queue_status_sms(
        None, PHONE, "gu", "in_progress", issue_type="garbage", issue_id_short="1a2b3c4d"
    )
    assert queued[0]["template"]["lang"] == "gu"


def test_status_sms_goes_through_the_flow_api_with_the_variables(msg91, monkeypatch):
    post = MagicMock(return_value=_Response(200, {"type": "success"}))
    monkeypatch.setattr(httpx.Client, "post", post)
    template = {
        "lang": "hi",
        "variables": {"issue_type": "pothole", "issue_number": "1a2b3c4d", "update": "हल हो गई है"},
    }

    assert notification_service.deliver_sms(PHONE, "rendered text", template) is True

    url = post.call_args.args[0]
    payload = post.call_args.kwargs["json"]
    assert url == notification_service.MSG91_FLOW_URL
    assert payload["template_id"] == "flow-hi"
    assert payload["recipients"] == [{"mobiles": "919812345678", **template["variables"]}]
    assert "message" not in payload
    assert post.call_args.kwargs["headers"]["authkey"] == "test-key"  # pragma: allowlist secret


def test_status_sms_counts_only_a_success_body_as_sent(msg91, monkeypatch):
    monkeypatch.setattr(
        httpx.Client, "post", MagicMock(return_value=_Response(200, {"type": "error"}))
    )
    template = {"lang": "en", "variables": {"issue_type": "x", "issue_number": "1", "update": "y"}}

    assert notification_service.deliver_sms(PHONE, "text", template) is False


def test_status_sms_without_a_template_is_not_sent_through_msg91(msg91, monkeypatch):
    post = MagicMock()
    monkeypatch.setattr(httpx.Client, "post", post)

    assert notification_service.deliver_sms(PHONE, "free text queued before this change") is False
    post.assert_not_called()


def test_status_sms_unreachable_msg91_is_a_failure_not_an_exception(msg91, monkeypatch):
    monkeypatch.setattr(httpx.Client, "post", MagicMock(side_effect=httpx.ConnectError("refused")))
    template = {"lang": "en", "variables": {"issue_type": "x", "issue_number": "1", "update": "y"}}

    assert notification_service.deliver_sms(PHONE, "text", template) is False


def test_status_sms_update_phrases_fit_one_dlt_variable():
    """DLT caps one variable at 30 characters."""
    for phrases in notification_service.STATUS_SMS_UPDATES.values():
        assert set(phrases) == set(notification_service.STATUS_SMS_TEMPLATES)
        for phrase in phrases.values():
            assert len(phrase) <= 30, phrase


# ── Production checks ─────────────────────────────────────────────────────────


def _production(**fields) -> Settings:
    return Settings(ENVIRONMENT="production", SMS_BACKEND="msg91", MSG91_API_KEY="", **fields)


@pytest.mark.parametrize("delivery", ["sms", "both"])
def test_production_needs_msg91_when_codes_go_by_sms(delivery):
    problems = collect_problems(_production(OTP_DELIVERY=delivery))

    assert any("MSG91_API_KEY" in problem for problem in problems)


def test_production_with_codes_by_email_does_not_need_msg91():
    problems = collect_problems(_production(OTP_DELIVERY="email", SMTP_HOST="smtp.example.com"))

    assert not any("MSG91" in problem for problem in problems)


def test_production_with_codes_by_email_needs_an_smtp_host():
    problems = collect_problems(
        _production(OTP_DELIVERY="email", EMAIL_BACKEND="smtp", SMTP_HOST="")
    )

    assert any("OTP_DELIVERY" in problem for problem in problems)
