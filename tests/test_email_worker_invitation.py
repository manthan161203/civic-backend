"""The worker invitation email: how it connects, what it sends, and what it never logs."""

import aiosmtplib
import pytest

from app.core.config import settings
from app.services import email_service

pytestmark = pytest.mark.asyncio

WORKER_EMAIL = "worker@example.com"
WORKER_PHONE = "+919900000042"
TEMP_PASSWORD = "Tmp<&>pass1"  # pragma: allowlist secret


@pytest.fixture
def smtp_settings(monkeypatch):
    """A configured SMTP backend, as a Gmail account on port 587 would be."""
    monkeypatch.setattr(settings, "EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(settings, "SMTP_PORT", 587)
    monkeypatch.setattr(settings, "SMTP_TLS", True)
    monkeypatch.setattr(settings, "SMTP_USER", "sender@example.com")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "app-password")  # pragma: allowlist secret
    monkeypatch.setattr(settings, "SMTP_FROM", "sender@example.com")


@pytest.fixture
def sent_messages(monkeypatch):
    """Replaces the network send; every call is recorded as (message, connection options)."""
    calls = []

    async def fake_send(message, **options):
        calls.append((message, options))

    monkeypatch.setattr(aiosmtplib, "send", fake_send)
    return calls


@pytest.fixture
def log_lines(monkeypatch):
    """Every message the email service logs, formatted, at any level."""
    lines = []

    def record(message, *args, **_kwargs):
        lines.append(message % args if args else message)

    for level in ("info", "warning", "error"):
        monkeypatch.setattr(email_service.logger, level, record)
    return lines


async def _send():
    return await email_service.send_worker_invitation(
        to_email=WORKER_EMAIL,
        worker_name="ravi kumar",
        phone=WORKER_PHONE,
        temp_password=TEMP_PASSWORD,
    )


async def test_worker_invitation_uses_starttls_once_on_port_587(smtp_settings, sent_messages):
    assert await _send() is True

    [(_, options)] = sent_messages
    assert options["start_tls"] is True
    assert options["use_tls"] is False
    assert options["hostname"] == "smtp.example.com"
    assert options["username"] == "sender@example.com"
    assert options["timeout"] == email_service.SMTP_TIMEOUT_SECONDS


async def test_worker_invitation_uses_implicit_tls_on_port_465(
    smtp_settings, sent_messages, monkeypatch
):
    monkeypatch.setattr(settings, "SMTP_PORT", 465)

    assert await _send() is True

    [(_, options)] = sent_messages
    assert options["use_tls"] is True
    assert options["start_tls"] is False


async def test_worker_invitation_skips_tls_when_smtp_tls_is_off(
    smtp_settings, sent_messages, monkeypatch
):
    monkeypatch.setattr(settings, "SMTP_TLS", False)

    assert await _send() is True

    [(_, options)] = sent_messages
    assert options["start_tls"] is False
    assert options["use_tls"] is False


async def test_worker_invitation_message_has_headers_and_both_parts(smtp_settings, sent_messages):
    await _send()

    [(message, _)] = sent_messages
    assert message["To"] == WORKER_EMAIL
    assert message["From"] == "Civic Seva <sender@example.com>"
    assert message["Subject"] == email_service.INVITATION_SUBJECT
    assert message["Date"]
    assert message["Message-ID"].endswith("@example.com>")
    text_part = message.get_body(preferencelist=("plain",))
    html_part = message.get_body(preferencelist=("html",))
    assert TEMP_PASSWORD in text_part.get_content()
    assert WORKER_PHONE in text_part.get_content()
    assert "Tmp&lt;&amp;&gt;pass1" in html_part.get_content()


async def test_worker_invitation_escapes_the_name_in_html(smtp_settings):
    message = email_service.build_invitation_message(
        WORKER_EMAIL, "<script>alert(1)</script>", WORKER_PHONE, TEMP_PASSWORD
    )

    html_body = message.get_body(preferencelist=("html",)).get_content()
    assert "<script>" not in html_body
    assert "&lt;Script&gt;" in html_body


async def test_worker_invitation_keeps_a_display_name_already_in_smtp_from(
    smtp_settings, monkeypatch
):
    monkeypatch.setattr(settings, "SMTP_FROM", "Civic Support <support@example.com>")

    message = email_service.build_invitation_message(WORKER_EMAIL, "", WORKER_PHONE, TEMP_PASSWORD)

    assert message["From"] == "Civic Support <support@example.com>"


async def test_worker_invitation_returns_false_when_login_refused(
    smtp_settings, monkeypatch, log_lines
):
    async def refuse_login(message, **options):
        raise aiosmtplib.SMTPAuthenticationError(535, "Username and Password not accepted")

    monkeypatch.setattr(aiosmtplib, "send", refuse_login)

    assert await _send() is False
    assert any("app password" in line for line in log_lines)


async def test_worker_invitation_returns_false_when_server_unreachable(smtp_settings, monkeypatch):
    async def refuse_connection(message, **options):
        raise aiosmtplib.SMTPConnectError("Connection refused")

    monkeypatch.setattr(aiosmtplib, "send", refuse_connection)

    assert await _send() is False


async def test_worker_invitation_returns_false_for_an_address_with_a_line_break(
    smtp_settings, sent_messages
):
    sent = await email_service.send_worker_invitation(
        to_email="worker@example.com\r\nBcc: attacker@example.com",
        worker_name="",
        phone=WORKER_PHONE,
        temp_password=TEMP_PASSWORD,
    )

    assert sent is False
    assert sent_messages == []


async def test_worker_invitation_returns_false_without_smtp_host(
    smtp_settings, sent_messages, monkeypatch
):
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    assert await _send() is False
    assert sent_messages == []


async def test_worker_invitation_never_logs_phone_or_password(
    smtp_settings, sent_messages, log_lines, monkeypatch
):
    await _send()
    monkeypatch.setattr(settings, "EMAIL_BACKEND", "console")
    await _send()

    assert log_lines
    for line in log_lines:
        assert WORKER_PHONE not in line
        assert TEMP_PASSWORD not in line
