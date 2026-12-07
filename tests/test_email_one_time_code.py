"""The sign-in and password-reset code emails."""

import aiosmtplib
import pytest

from app.core.config import settings
from app.services import email_service
from app.services.otp_service import OTP_EXPIRY_MINUTES, OtpPurpose
from app.utils.email_masking import mask_email

EMAIL = "ravi.kumar@example.com"
CODE = "482913"


@pytest.fixture
def smtp(monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(settings, "SMTP_FROM", "sender@example.com")
    sent = []

    async def fake_send(message, **options):
        sent.append(message)

    monkeypatch.setattr(aiosmtplib, "send", fake_send)
    return sent


@pytest.mark.parametrize(
    ("purpose", "subject_word"),
    [(OtpPurpose.LOGIN, "sign-in"), (OtpPurpose.PASSWORD_RESET, "password reset")],
)
@pytest.mark.asyncio
async def test_one_time_code_email_carries_the_code_in_both_parts(smtp, purpose, subject_word):
    assert await email_service.send_one_time_code(EMAIL, CODE, purpose) is True

    [message] = smtp
    assert message["To"] == EMAIL
    assert message["Subject"].startswith(CODE)
    assert subject_word in message["Subject"]
    text = message.get_body(preferencelist=("plain",)).get_content()
    html_body = message.get_body(preferencelist=("html",)).get_content()
    assert CODE in text and CODE in html_body
    assert f"{OTP_EXPIRY_MINUTES} minutes" in text
    assert "Civic will never ask you for this code" in html_body


@pytest.mark.asyncio
async def test_one_time_code_email_refuses_a_phone_change_code(smtp):
    with pytest.raises(ValueError):
        await email_service.send_one_time_code(EMAIL, CODE, OtpPurpose.PHONE_CHANGE)
    assert smtp == []


@pytest.mark.asyncio
async def test_one_time_code_email_without_smtp_host_is_a_failure(smtp, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    assert await email_service.send_one_time_code(EMAIL, CODE, OtpPurpose.LOGIN) is False
    assert smtp == []


@pytest.mark.asyncio
async def test_one_time_code_email_logs_only_a_masked_address(smtp, monkeypatch):
    lines = []

    def record(message, *args, **_kwargs):
        lines.append(message % args if args else message)

    for level in ("info", "warning", "error"):
        monkeypatch.setattr(email_service.logger, level, record)

    await email_service.send_one_time_code(EMAIL, CODE, OtpPurpose.LOGIN)
    monkeypatch.setattr(settings, "EMAIL_BACKEND", "console")
    await email_service.send_one_time_code(EMAIL, CODE, OtpPurpose.LOGIN)

    assert lines
    assert all(EMAIL not in line for line in lines)


@pytest.mark.asyncio
async def test_worker_invitation_still_uses_the_shared_layout(smtp):
    await email_service.send_worker_invitation(EMAIL, "ravi", "+919812345678", "Tmp-pass-1")

    html_body = smtp[0].get_body(preferencelist=("html",)).get_content()
    assert "Welcome to the team, Ravi" in html_body
    assert "Worker invitation" in html_body
    assert "Tmp-pass-1" in html_body


@pytest.mark.parametrize(
    ("email", "masked"),
    [
        ("ravi.kumar@gmail.com", "r•••@gmail.com"),
        ("a@b.in", "a•••@b.in"),
        ("", "•••"),
        (None, "•••"),
    ],
)
def test_mask_email(email, masked):
    assert mask_email(email) == masked
