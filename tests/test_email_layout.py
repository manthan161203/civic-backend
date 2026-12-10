"""The shared layout of every Civic Seva email: self-contained, small, dark-mode aware."""

import pytest

from app.constants.contact import ContactTopic
from app.schemas.contact_schemas import ContactMessageRequest
from app.services import email_service
from app.services.otp_service import OtpPurpose

# Gmail cuts a message off behind "View entire message" past this many bytes of HTML.
GMAIL_CLIP_BYTES = 102 * 1024


def _code_email():
    return email_service.build_one_time_code_message("asha@example.in", "482913", OtpPurpose.LOGIN)


def _invitation_email():
    return email_service.build_invitation_message(
        "worker@example.in", "ravi kumar", "+919900000042", "Tmp-pass-1"
    )


def _contact_email():
    contact = ContactMessageRequest(
        name="Asha Mehta",
        email="asha@example.in",
        topic=ContactTopic.REPORTING_HELP,
        message="The streetlight on MG Road has been off for a week.",
    )
    return email_service.build_contact_message(contact)


@pytest.fixture(params=[_code_email, _invitation_email, _contact_email])
def html_body(request):
    message = request.param()
    return message.get_body(preferencelist=("html",)).get_content()


def test_email_html_loads_nothing_from_outside_the_message(html_body):
    lowered = html_body.lower()
    assert "<img" not in lowered
    assert "<script" not in lowered
    assert "<link" not in lowered
    assert "@import" not in lowered
    assert "url(" not in lowered


def test_email_html_stays_well_under_the_gmail_clip(html_body):
    assert len(html_body.encode()) < GMAIL_CLIP_BYTES // 4


def test_email_html_has_no_coloured_left_border_card(html_body):
    assert "border-left" not in html_body


def test_email_html_keeps_dark_mode_and_a_hidden_preheader(html_body):
    assert "@media (prefers-color-scheme: dark)" in html_body
    assert "[data-ogsc] .civic-card" in html_body
    assert 'class="civic-card"' in html_body
    assert "display:none;max-height:0;overflow:hidden;" in html_body


def test_email_html_keeps_the_card_within_600px_in_every_client(html_body):
    assert "max-width:600px;" in html_body
    # Outlook for Windows ignores max-width, so it gets a fixed-width table of its own.
    assert '<!--[if mso]><table role="presentation" width="600"' in html_body
