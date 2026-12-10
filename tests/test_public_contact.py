"""``POST /api/v1/public/contact``: the website's contact form, emailed to the support team."""

from unittest.mock import AsyncMock

import pytest

from app.constants.contact import ContactTopic
from app.core.config import settings
from app.schemas.contact_schemas import ContactMessageRequest
from app.services import email_service

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

CONTACT_URL = "/api/v1/public/contact"


def contact_body(**overrides):
    body = {
        "name": "Asha Mehta",
        "email": "asha@example.in",
        "phone": "+91 98765 43210",
        "topic": "reporting_help",
        "message": "The streetlight on MG Road has been off for a week.",
    }
    body.update(overrides)
    return body


@pytest.fixture
def sent_messages(monkeypatch):
    """Replace delivery, so a test sees the message instead of an SMTP server."""
    delivered = AsyncMock(return_value=True)
    monkeypatch.setattr(email_service, "send_contact_message", delivered)
    return delivered


async def test_contact_form_returns_200_and_emails_support_for_a_valid_message(
    async_client, sent_messages
):
    response = await async_client.post(CONTACT_URL, json=contact_body())

    assert response.status_code == 200, response.text
    assert response.json()["success"] is True
    sent_messages.assert_awaited_once()
    contact = sent_messages.await_args.args[0]
    assert contact.name == "Asha Mehta"
    assert contact.topic is ContactTopic.REPORTING_HELP


async def test_contact_form_drops_message_silently_when_honeypot_is_filled(
    async_client, sent_messages
):
    response = await async_client.post(CONTACT_URL, json=contact_body(website="http://spam"))

    assert response.status_code == 200
    sent_messages.assert_not_awaited()


@pytest.mark.parametrize(
    "overrides",
    [
        {"email": "not-an-email"},
        {"email": "a@b.co\nBcc: victim@example.com"},
        {"name": "Asha\r\nBcc: victim@example.com"},
        {"name": " "},
        {"message": "short"},
        {"message": "x" * 2001},
        {"phone": "call me"},
        {"topic": "lottery"},
    ],
)
async def test_contact_form_returns_422_for_invalid_input(async_client, sent_messages, overrides):
    response = await async_client.post(CONTACT_URL, json=contact_body(**overrides))

    assert response.status_code == 422, response.text
    sent_messages.assert_not_awaited()


async def test_contact_form_returns_503_when_email_cannot_be_sent(async_client, monkeypatch):
    monkeypatch.setattr(email_service, "send_contact_message", AsyncMock(return_value=False))

    response = await async_client.post(CONTACT_URL, json=contact_body())

    assert response.status_code == 503
    assert settings.SUPPORT_EMAIL in response.json()["message"]


async def test_contact_form_returns_429_after_five_messages_an_hour(async_client, sent_messages):
    statuses = [
        (await async_client.post(CONTACT_URL, json=contact_body())).status_code for _ in range(6)
    ]

    assert statuses[:5] == [200] * 5
    assert statuses[5] == 429


async def test_contact_email_goes_to_support_with_visitor_as_reply_to_and_escaped_html():
    contact = ContactMessageRequest(
        **contact_body(
            name="Asha Mehta", message="Broken <script>alert(1)</script> light\nNear the school"
        )
    )

    message = email_service.build_contact_message(contact)

    assert message["To"] == settings.SUPPORT_EMAIL
    assert message["Reply-To"] == "Asha Mehta <asha@example.in>"
    assert "Asha Mehta" in message["Subject"]
    text_part = message.get_body(preferencelist=("plain",)).get_content()
    html_part = message.get_body(preferencelist=("html",)).get_content()
    assert "Near the school" in text_part
    assert "<script>" not in html_part
    assert "&lt;script&gt;" in html_part
    assert "light<br>Near the school" in html_part


async def test_contact_email_escapes_every_visitor_field_in_html():
    contact = ContactMessageRequest(
        **contact_body(
            name="Asha <b>Mehta</b>",
            email='asha"onmouseover="alert(1)@example.in',
            message="Broken & dark <img src=x onerror=alert(1)> since Monday",
        )
    )

    message = email_service.build_contact_message(contact)

    html_part = message.get_body(preferencelist=("html",)).get_content()
    assert "<b>" not in html_part
    assert "Asha &lt;b&gt;Mehta&lt;/b&gt;" in html_part
    assert '"onmouseover="' not in html_part
    assert "asha&quot;onmouseover=&quot;alert(1)@example.in" in html_part
    assert "<img" not in html_part
    assert "Broken &amp; dark &lt;img src=x onerror=alert(1)&gt; since Monday" in html_part
    assert "Reply to Asha" in html_part


async def test_contact_schema_trims_name_and_drops_empty_phone():
    contact = ContactMessageRequest(**contact_body(name="  Asha   Mehta ", phone="  "))

    assert contact.name == "Asha Mehta"
    assert contact.phone is None
