"""Email Service — Worker Invitations, One-Time Codes and Contact Messages
=======================================================================

Sends three kinds of email over SMTP, each as plaintext + HTML in the Civic Seva look:

    send_worker_invitation(to_email, worker_name, phone, temp_password) -> bool
    send_one_time_code(to_email, code, purpose) -> bool   # sign-in and password-reset codes
    send_contact_message(contact) -> bool                 # the website's contact form, to support

With ``EMAIL_BACKEND="console"`` the message is logged instead of sent. Both return True on
success and False on failure; a missing SMTP configuration is a failure, not a success, because
the caller needs to know the recipient never got it.

The connection follows the port: 465 speaks TLS from the first byte, any other port upgrades
with STARTTLS when ``SMTP_TLS`` is on (Gmail: ``smtp.gmail.com``, 587, an app password).

Temporary passwords and phone numbers are never written to the log. Log files are retained for
30 days and the Sentry logging integration ships INFO-level records as breadcrumbs, so a secret
logged here outlives and outruns the email it came from.
"""

import html
import ssl
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from typing import Any
from urllib.parse import quote

import aiosmtplib

from app.constants.contact import CONTACT_TOPIC_LABELS
from app.core.config import settings
from app.core.logger import get_logger
from app.core.time import now_local, now_utc
from app.schemas.contact_schemas import ContactMessageRequest
from app.services.otp_service import OTP_EXPIRY_MINUTES, OtpPurpose
from app.utils.email_masking import mask_email

logger = get_logger("email_service")

INVITATION_SUBJECT = "Your Civic Seva worker account is ready"
INVITATION_VALID_DAYS = 7
SENDER_DISPLAY_NAME = "Civic Seva"
# The SMTP port that is TLS from the first byte; every other port negotiates with STARTTLS.
IMPLICIT_TLS_PORT = 465
# A request waits on this send, so a mail server that hangs must not hold it for long.
SMTP_TIMEOUT_SECONDS = 20

# The Civic Seva 2.0 palettes of packages/ui-tokens in civic-frontend, so the email looks like the
# console and the app. Copied as hex values: mail clients cannot read the CSS variables the web
# uses. Inline styles carry the light palette; the dark one is applied by the <style> block in
# clients that support prefers-color-scheme, and by Outlook's data-ogsc / data-ogsb hooks.
# Every text colour meets WCAG AA on the background it is drawn on, in both palettes.
EMAIL_COLORS = {
    "canvas": "#f6f8fc",
    "surface": "#ffffff",
    "surface-alt": "#f6f8fc",
    "surface-tint": "#f8faff",
    "footer": "#fbfcfe",
    "border": "#e6eaf2",
    "border-strong": "#dbe3f0",
    "divider": "#eef1f6",
    "ink": "#0b1220",
    "ink-muted": "#3b4559",
    "ink-subtle": "#5f6880",
    "primary": "#1d4ed8",
    "primary-bright": "#2563eb",
    "primary-deep": "#1e3a8a",
    "primary-soft": "#eef3ff",
    "sky": "#0ea5e9",
    "on-primary": "#ffffff",
    "saffron": "#f59e0b",
    "saffron-soft": "#fff4dc",
    "saffron-text": "#b45309",
    "saffron-strong": "#92400e",
}
EMAIL_DARK_COLORS = {
    "canvas": "#0b1220",
    "surface": "#111a2e",
    "surface-alt": "#0f1729",
    "surface-tint": "#16224a",
    "footer": "#0f1729",
    "border": "#22304a",
    "divider": "#18223a",
    "ink": "#e8ecf5",
    "ink-muted": "#a3acbf",
    "ink-subtle": "#8f98ad",
    "primary": "#7aa2ff",
    "primary-soft": "#16224a",
    "saffron-text": "#fbbf24",
    "saffron-soft": "#3a2a0b",
    "saffron-strong": "#fde68a",
}
EMAIL_FONT = (
    "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
)
EMAIL_MONO_FONT = "'IBM Plex Mono', SFMono-Regular, Menlo, Consolas, monospace"
# Outlook for Windows drops the whole stack when its first font is not installed, so it gets its own.
EMAIL_OUTLOOK_FONT = "'Segoe UI', Arial, sans-serif"

# The words of each one-time-code email, by what the code is for. Phone-number changes are
# never emailed: their code proves the user has the new phone, which an email cannot.
_CODE_EMAIL_COPY: dict[OtpPurpose, dict[str, str]] = {
    OtpPurpose.LOGIN: {
        "subject": "{code} is your Civic Seva sign-in code",
        "headline": "Your sign-in code",
        "subtitle": "Enter this code in the Civic Seva app to sign in.",
        "ignore": "You can ignore this email. Someone may have typed your address by mistake, "
        "and nobody can sign in without this code.",
        "reason": "You are receiving this because someone asked to sign in to Civic Seva with the "
        "phone number on your account.",
    },
    OtpPurpose.PASSWORD_RESET: {
        "subject": "{code} is your Civic Seva password reset code",
        "headline": "Reset your password",
        "subtitle": "Enter this code in the Civic Seva app to choose a new password.",
        "ignore": "You can ignore this email. Someone may have typed your address by mistake, "
        "and your password stays the same.",
        "reason": "You are receiving this because someone asked to reset the password of your "
        "Civic Seva account.",
    },
}


# ── Public interface ──────────────────────────────────────────────────────────


async def send_worker_invitation(
    to_email: str,
    worker_name: str,
    phone: str,
    temp_password: str,
) -> bool:
    """Send the worker invitation email with the temporary password.

    Args:
        to_email: Recipient email address.
        worker_name: Worker's display name (optional, used in greeting).
        phone: Worker's phone number (included in the email, never in the log).
        temp_password: Temporary password (included in the email, never in the log).

    Returns:
        True if the email was sent (or logged by the console backend), False on failure,
        including when SMTP is not configured.

    With ``EMAIL_BACKEND="console"`` only the recipient and expiry are logged. The caller
    receives the plaintext password back and is responsible for surfacing it; see
    ``POST /admin/workers``.
    """
    if settings.EMAIL_BACKEND == "console":
        logger.info(
            "[console] Worker invitation email (not actually sent) to %s, expires %s; "
            "the temporary password is returned in the API response",
            to_email,
            _format_expiry_date(),
        )
        return True

    try:
        message = build_invitation_message(to_email, worker_name, phone, temp_password)
    except ValueError:
        # EmailMessage refuses a header with a line break, which is how header injection
        # through a crafted address would arrive.
        logger.error("Refused to build an invitation for an invalid address: %r", to_email)
        return False
    return await _deliver(message, to_email, "worker invitation")


async def send_one_time_code(to_email: str, code: str, purpose: OtpPurpose) -> bool:
    """Email a sign-in or password-reset code, while SMS sender registration is pending.

    Returns:
        True if the email was sent (or logged by the console backend), False on failure.

    Raises:
        ValueError: for a purpose that is never emailed (a phone-number change).
    """
    if purpose not in _CODE_EMAIL_COPY:
        raise ValueError(f"A {purpose.value} code is not sent by email")
    if settings.EMAIL_BACKEND == "console":
        # Like the console SMS backend, which logs the code the same way: it exists to hand a
        # developer the code, and production refuses it.
        logger.warning(
            "[console] %s code email (not actually sent) to %s: %s",
            purpose.value,
            mask_email(to_email),
            code,
        )
        return True

    try:
        message = build_one_time_code_message(to_email, code, purpose)
    except ValueError:
        logger.error("Refused to build a code email for an invalid address: %r", to_email)
        return False
    return await _deliver(message, mask_email(to_email), f"{purpose.value} code email")


async def send_contact_message(contact: ContactMessageRequest) -> bool:
    """Email a message from the website's contact form to SUPPORT_EMAIL.

    The visitor's address is the Reply-To, so answering it is one click. Their message and phone
    number are never logged, only a masked address.

    Returns:
        True if the email was sent (or logged by the console backend), False on failure.
    """
    if settings.EMAIL_BACKEND == "console":
        logger.info(
            "[console] contact message (not actually sent) from %s about %s",
            mask_email(contact.email),
            contact.topic.value,
        )
        return True

    try:
        message = build_contact_message(contact)
    except ValueError:
        # The schema refuses line breaks in single-line fields; this is the backstop.
        logger.error("Refused to build a contact email from %s", mask_email(contact.email))
        return False
    return await _deliver(message, mask_email(settings.SUPPORT_EMAIL), "contact message")


def build_smtp_options() -> dict[str, Any]:
    """Connection settings for aiosmtplib, from the SMTP_* settings."""
    uses_implicit_tls = settings.SMTP_PORT == IMPLICIT_TLS_PORT
    return {
        "hostname": settings.SMTP_HOST,
        "port": settings.SMTP_PORT,
        "username": settings.SMTP_USER or None,
        "password": settings.SMTP_PASSWORD or None,
        "use_tls": uses_implicit_tls,
        "start_tls": settings.SMTP_TLS and not uses_implicit_tls,
        "timeout": SMTP_TIMEOUT_SECONDS,
        "tls_context": ssl.create_default_context(),
    }


def build_invitation_message(
    to_email: str,
    worker_name: str,
    phone: str,
    temp_password: str,
) -> EmailMessage:
    """The invitation as a multipart/alternative message, with the headers mail servers expect."""
    return _build_message(
        to_email,
        INVITATION_SUBJECT,
        _build_text_email(worker_name, phone, temp_password),
        _build_html_email(worker_name, phone, temp_password),
    )


def build_one_time_code_message(to_email: str, code: str, purpose: OtpPurpose) -> EmailMessage:
    """A sign-in or password-reset code as a multipart/alternative message."""
    copy = _CODE_EMAIL_COPY[purpose]
    return _build_message(
        to_email,
        copy["subject"].format(code=code),
        _build_code_text_email(code, copy),
        _build_code_html_email(code, copy),
    )


def build_contact_message(contact: ContactMessageRequest) -> EmailMessage:
    """A contact-form message to SUPPORT_EMAIL, with the visitor as Reply-To."""
    topic = CONTACT_TOPIC_LABELS[contact.topic]
    message = _build_message(
        settings.SUPPORT_EMAIL,
        f"Website contact: {topic} — {contact.name}",
        _build_contact_text_email(contact, topic),
        _build_contact_html_email(contact, topic),
    )
    message["Reply-To"] = formataddr((contact.name, contact.email))
    return message


def _build_contact_text_email(contact: ContactMessageRequest, topic: str) -> str:
    return (
        "A message from the Civic Seva website's contact form.\n\n"
        f"Name:  {contact.name}\n"
        f"Email: {contact.email}\n"
        f"Phone: {contact.phone or '(not given)'}\n"
        f"Topic: {topic}\n\n"
        f"{contact.message}\n\n"
        "Reply to this email to answer them directly.\n"
    )


def _build_contact_html_email(contact: ContactMessageRequest, topic: str) -> str:
    """The HTML part: who wrote, then their message with its line breaks kept, all escaped.

    Every value here was typed by a website visitor, so each one goes through ``html.escape``
    before it reaches the markup, the reply link included.
    """
    colors = EMAIL_COLORS
    safe_email = html.escape(contact.email, quote=True)
    email_link_html = (
        f'<a href="mailto:{safe_email}" class="civic-link" '
        f'style="color:{colors["primary"]};text-decoration:none;">{safe_email}</a>'
    )
    rows = [
        ("From", f'<strong style="font-weight:700;">{html.escape(contact.name)}</strong>'),
        ("Email", email_link_html),
        ("Phone", html.escape(contact.phone or "(not given)")),
        ("Topic", html.escape(topic)),
        ("Received", html.escape(now_local().strftime("%a %d %b %Y, %H:%M %Z"))),
    ]
    details_html = "".join(
        f"""<tr>
<td valign="top" width="96" class="civic-subtle" style="width:96px;padding:5px 12px 5px 0;font-size:14px;line-height:20px;color:{colors["ink-subtle"]};">{label}</td>
<td valign="top" class="civic-ink" style="padding:5px 0;font-size:14px;line-height:20px;color:{colors["ink"]};word-break:break-word;">{value_html}</td>
</tr>"""
        for label, value_html in rows
    )
    message_html = html.escape(contact.message).replace("\n", "<br>")
    first_name = contact.name.split()[0] if contact.name.split() else contact.name
    reply_link = "mailto:" + quote(contact.email, safe="@") + "?subject=" + quote(f"Re: {topic}")
    body_html = f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" class="civic-panel" bgcolor="{colors["surface-alt"]}" style="background-color:{colors["surface-alt"]};border:1px solid {colors["border"]};border-radius:14px;">
<tr><td style="padding:12px 18px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{details_html}</table>
</td></tr>
</table>

<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:20px;">
<tr><td class="civic-tint civic-muted" bgcolor="{colors["surface-tint"]}" style="padding:16px 18px;background-color:{colors["surface-tint"]};border:1px solid {colors["border"]};border-radius:14px;font-size:15px;line-height:26px;color:{colors["ink-muted"]};word-break:break-word;">{message_html}</td></tr>
</table>

{_build_button_html(reply_link, f"Reply to {first_name}")}
<p class="civic-subtle" style="margin:14px 0 0 0;font-size:13px;line-height:20px;color:{colors["ink-subtle"]};">Replying goes straight to the sender: their address is in Reply-To.</p>"""
    return _build_html_layout(
        title=f"Website contact: {topic}",
        preheader=f"{contact.name} wrote about: {topic}",
        header_chip="Website contact form",
        eyebrow=f"New message · {topic}",
        headline_html=html.escape(f"Message from {contact.name}"),
        intro="Sent through the contact form on the Civic Seva website.",
        body_html=body_html,
        card_footer="You receive this because this address is the Civic Seva support mailbox.",
        is_automated=False,
    )


# ── Sending ───────────────────────────────────────────────────────────────────


async def _deliver(message: EmailMessage, recipient_for_log: str, description: str) -> bool:
    """Send over SMTP; every failure is logged and becomes False."""
    # Previously this returned True, so POST /admin/workers answered 201 while the worker
    # never received anything and the only copy of their password was a log line.
    if not settings.SMTP_HOST:
        logger.error(
            "SMTP_HOST is not configured — cannot send the %s to %s",
            description,
            recipient_for_log,
        )
        return False
    try:
        await aiosmtplib.send(message, **build_smtp_options())
    except aiosmtplib.SMTPAuthenticationError:
        logger.error(
            "SMTP login to %s was refused; check SMTP_USER and SMTP_PASSWORD "
            "(for Gmail, an app password rather than the account password)",
            settings.SMTP_HOST,
        )
        return False
    except (aiosmtplib.SMTPException, OSError) as error:
        # OSError covers refused connections, DNS failures and TLS handshake errors.
        logger.error(
            "Could not send the %s to %s through %s:%s (%s)",
            description,
            recipient_for_log,
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            type(error).__name__,
            exc_info=True,
        )
        return False
    logger.info("Sent the %s to %s", description, recipient_for_log)
    return True


def _build_message(to_email: str, subject: str, text_body: str, html_body: str) -> EmailMessage:
    """A multipart/alternative message with the headers mail servers expect.

    ``Date`` and ``Message-ID`` are set here because a message without them is more likely to
    be filed as spam; EmailMessage also encodes the bodies with properly wrapped lines, and
    refuses a header value with a line break in it.
    """
    sender = _build_sender()
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = to_email
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain=_sender_domain(sender))
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    return message


def _build_sender() -> str:
    """SMTP_FROM with a display name, unless it already carries one."""
    display_name, address = parseaddr(settings.SMTP_FROM)
    return formataddr((display_name or SENDER_DISPLAY_NAME, address))


def _sender_domain(sender: str) -> str | None:
    _, address = parseaddr(sender)
    return address.rpartition("@")[2] or None


# ── Worker invitation ─────────────────────────────────────────────────────────


def _build_text_email(worker_name: str, phone: str, temp_password: str) -> str:
    """The plaintext part: the same content as the HTML part, in the same order."""
    name = worker_name.strip().title() if worker_name and worker_name.strip() else ""
    headline = (
        f"Welcome to the Civic Seva team, {name}" if name else "Welcome to the Civic Seva team"
    )
    expiry_date = _format_expiry_date()

    return f"""{headline}

Your Civic Seva worker account is ready. Sign in to the Civic Seva app with these details.

  Phone number:        {phone}
  Temporary password:  {temp_password}

Choose a new password by {expiry_date}. The app asks you to the first time you sign in,
and an account still using this password after that date is deactivated.

Get the Civic Seva app: {settings.APP_DOWNLOAD_URL}

Your first five minutes
  1. Sign in with your phone number and the temporary password.
  2. Choose your own password when the app asks.
  3. Complete your profile, then start accepting tasks.

Civic Seva will never ask for this password by phone, SMS or email.

Need help? Email {settings.SUPPORT_EMAIL} or visit {settings.APP_HELP_URL}

You are receiving this because an administrator added you to Civic Seva as a worker.
This is an automated message; replies are not monitored."""


def _build_html_email(worker_name: str, phone: str, temp_password: str) -> str:
    """The invitation's HTML part. Every value is escaped: the name is typed by an admin, and a
    random password can contain characters such as ``<`` or ``&``."""
    name = html.escape(worker_name.strip().title()) if worker_name and worker_name.strip() else ""
    expiry_date = _format_expiry_date()
    safe_phone = html.escape(phone)
    phone_link = html.escape(
        "tel:"
        + "".join(character for character in phone if character.isdigit() or character == "+"),
        quote=True,
    )
    safe_password = html.escape(temp_password)
    colors = EMAIL_COLORS
    label_style = (
        f"font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.8px;"
        f"text-transform:uppercase;color:{colors['ink-subtle']};"
    )

    steps = (
        "Sign in with your phone number and the temporary password.",
        "Choose your own password when the app asks.",
        "Complete your profile, then start accepting tasks.",
    )
    step_rows = "".join(
        f"""<tr>
<td width="40" valign="top" style="width:40px;padding:0 0 14px 0;">
<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr><td width="28" height="28" align="center" valign="middle" class="civic-chip" bgcolor="{colors["primary-soft"]}" style="width:28px;height:28px;border-radius:14px;background-color:{colors["primary-soft"]};color:{colors["primary"]};font-size:13px;line-height:28px;font-weight:800;">{number}</td></tr></table>
</td>
<td valign="top" class="civic-muted" style="padding:4px 0 14px 0;font-size:15px;line-height:21px;color:{colors["ink-muted"]};">{text}</td>
</tr>"""
        for number, text in enumerate(steps, start=1)
    )
    body_html = f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" class="civic-panel" bgcolor="{colors["surface-alt"]}" style="background-color:{colors["surface-alt"]};border:1px solid {colors["border"]};border-radius:16px;">
<tr><td style="padding:18px 22px;">
<div class="civic-subtle" style="{label_style}">Phone number</div>
<div style="padding-top:4px;font-size:17px;line-height:24px;font-weight:600;"><a href="{phone_link}" class="civic-ink" style="color:{colors["ink"]};text-decoration:none;">{safe_phone}</a></div>
</td></tr>
<tr><td style="padding:0 22px;"><div class="civic-rule" style="border-top:1px solid {colors["border"]};font-size:0;line-height:0;">&nbsp;</div></td></tr>
<tr><td style="padding:18px 22px;">
<div class="civic-subtle" style="{label_style}">Temporary password</div>
<div class="civic-ink civic-mono" style="padding-top:6px;font-family:{EMAIL_MONO_FONT};font-size:24px;line-height:30px;font-weight:600;letter-spacing:1.5px;color:{colors["ink"]};word-break:break-all;">{safe_password}</div>
</td></tr>
</table>

{_build_notice_html(f"<strong>Choose your own password by {expiry_date}.</strong> The app asks you to the first time you sign in, and an account still using this password after that date is deactivated.")}

{_build_button_html(settings.APP_DOWNLOAD_URL, "Get the Civic Seva app", is_full_width=True)}

<h2 class="civic-ink" style="margin:32px 0 16px 0;font-size:17px;line-height:23px;font-weight:700;color:{colors["ink"]};">Your first five minutes</h2>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
{step_rows}
</table>

<p class="civic-subtle" style="margin:10px 0 0 0;font-size:13px;line-height:20px;color:{colors["ink-subtle"]};">Civic Seva will never ask for this password by phone, SMS or email. Keep it to yourself until you have changed it.</p>"""

    return _build_html_layout(
        title=INVITATION_SUBJECT,
        preheader=f"Your Civic Seva worker account is ready. Choose your own password by {expiry_date}.",
        header_chip="Worker invitation",
        headline_html=f"Welcome to the team, {name}" if name else "Welcome to the Civic Seva team",
        intro="Your worker account is ready. Sign in to the Civic Seva app with the details below.",
        body_html=body_html,
        card_footer="You are receiving this because an administrator added you to Civic Seva as a "
        "worker.",
    )


def _format_expiry_date() -> str:
    """Return the invitation's expiry date in a readable format."""
    expiry = now_utc() + timedelta(days=INVITATION_VALID_DAYS)
    return expiry.strftime("%B %d, %Y")


# ── One-time codes ────────────────────────────────────────────────────────────


def _build_code_text_email(code: str, copy: dict[str, str]) -> str:
    """The plaintext part of a code email, with the same words as the HTML part."""
    return f"""{copy["headline"]}

{copy["subtitle"]}

  {code}

The code expires in {OTP_EXPIRY_MINUTES} minutes and works once.

Never share this code. Civic Seva will never ask you for it, by phone, SMS or email.

Didn't ask for this? {copy["ignore"]}

Need help? Email {settings.SUPPORT_EMAIL} or visit {settings.APP_HELP_URL}

{copy["reason"]}
This is an automated message; replies are not monitored."""


def _build_code_html_email(code: str, copy: dict[str, str]) -> str:
    """The HTML part of a code email: the code as a row of digit boxes, in its own panel.

    The boxes are inline-block spans with nothing between them, so selecting the row copies the
    code as one string. Outlook for Windows cannot size a span, so it gets the plain code instead.
    """
    colors = EMAIL_COLORS
    safe_code = html.escape(code)
    digit_boxes_html = "".join(
        f'<span class="civic-digit" style="display:inline-block;width:48px;height:60px;'
        f"margin:4px 3px;border:1px solid {colors['border-strong']};border-radius:14px;"
        f"background-color:{colors['surface']};font-family:{EMAIL_FONT};font-size:30px;"
        f"line-height:60px;font-weight:800;color:{colors['primary']};text-align:center;"
        f'vertical-align:middle;">{html.escape(character)}</span>'
        for character in code
    )
    body_html = f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" class="civic-panel" bgcolor="{colors["surface-alt"]}" style="background-color:{colors["surface-alt"]};border:1px solid {colors["border"]};border-radius:16px;">
<tr><td align="center" class="civic-code-pad" style="padding:18px 12px;">
<!--[if mso]><div style="font-family:Consolas,monospace;font-size:36px;line-height:44px;font-weight:700;letter-spacing:8px;color:{colors["primary"]};">{safe_code}</div><![endif]-->
<!--[if !mso]><!--><div>{digit_boxes_html}</div><!--<![endif]-->
</td></tr>
<tr><td align="center" class="civic-muted" style="padding:0 20px 18px 20px;font-size:14px;line-height:20px;color:{colors["ink-muted"]};">It expires in {OTP_EXPIRY_MINUTES} minutes and works once.</td></tr>
</table>

<p class="civic-subtle" style="margin:24px 0 0 0;font-size:14px;line-height:22px;color:{colors["ink-subtle"]};"><strong class="civic-muted" style="color:{colors["ink-muted"]};">Didn't ask for this?</strong> {html.escape(copy["ignore"])}</p>

{_build_notice_html("<strong>Never share this code.</strong> Civic Seva will never ask you for this code, by phone, SMS or email.", top_margin_px=24)}"""
    return _build_html_layout(
        title=copy["subject"].format(code=safe_code),
        preheader=f"{copy['subtitle']} It expires in {OTP_EXPIRY_MINUTES} minutes.",
        headline_html=html.escape(copy["headline"]),
        intro=copy["subtitle"],
        body_html=body_html,
        card_footer=copy["reason"],
    )


# ── The shared layout ─────────────────────────────────────────────────────────


def _build_notice_html(message_html: str, *, top_margin_px: int = 16) -> str:
    """A soft saffron box for the one thing the reader must not miss. ``message_html`` is
    trusted markup built by this module, never user input."""
    colors = EMAIL_COLORS
    return f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:{top_margin_px}px;">
<tr><td class="civic-warning" bgcolor="{colors["saffron-soft"]}" style="background-color:{colors["saffron-soft"]};border-radius:14px;padding:14px 16px;font-size:14px;line-height:21px;color:{colors["saffron-strong"]};">{message_html}</td></tr>
</table>"""


def _build_button_html(url: str, label: str, *, is_full_width: bool = False) -> str:
    """The brand's pill button. Outlook for Windows draws it square, on the solid bgcolor."""
    colors = EMAIL_COLORS
    safe_url = html.escape(url, quote=True)
    width_attribute = ' width="100%"' if is_full_width else ""
    link_display = "block" if is_full_width else "inline-block"
    return f"""<table role="presentation"{width_attribute} cellpadding="0" cellspacing="0" border="0" style="margin-top:24px;">
<tr><td align="center" bgcolor="{colors["primary"]}" style="border-radius:999px;background-color:{colors["primary"]};background-image:linear-gradient(135deg,{colors["primary"]} 0%,{colors["primary-bright"]} 100%);">
<a href="{safe_url}" style="display:{link_display};padding:14px 26px;font-family:{EMAIL_FONT};font-size:15px;line-height:20px;font-weight:700;color:{colors["on-primary"]};text-decoration:none;border-radius:999px;">{html.escape(label)}</a>
</td></tr>
</table>"""


def _build_dark_mode_css() -> str:
    """Dark palette overrides, by class, for clients that honour prefers-color-scheme, and the
    same rules under Outlook's data-ogsc (text) / data-ogsb (background) attributes."""
    dark = EMAIL_DARK_COLORS
    rules = {
        ".civic-canvas": f"background-color:{dark['canvas']} !important;",
        ".civic-card": (
            f"background-color:{dark['surface']} !important;border-color:{dark['border']} !important;"
        ),
        ".civic-panel": (
            f"background-color:{dark['surface-alt']} !important;border-color:{dark['border']} !important;"
        ),
        ".civic-tint": (
            f"background-color:{dark['surface-tint']} !important;border-color:{dark['border']} !important;"
        ),
        ".civic-footer": (
            f"background-color:{dark['footer']} !important;border-color:{dark['divider']} !important;"
        ),
        ".civic-digit": (
            f"background-color:{dark['surface']} !important;border-color:{dark['border']} !important;"
            f"color:{dark['primary']} !important;"
        ),
        ".civic-chip": (
            f"background-color:{dark['primary-soft']} !important;color:{dark['primary']} !important;"
        ),
        ".civic-ink": f"color:{dark['ink']} !important;",
        ".civic-muted": f"color:{dark['ink-muted']} !important;",
        ".civic-subtle": f"color:{dark['ink-subtle']} !important;",
        ".civic-link": f"color:{dark['primary']} !important;",
        ".civic-eyebrow": f"color:{dark['saffron-text']} !important;",
        ".civic-rule": f"border-color:{dark['border']} !important;",
        ".civic-warning": (
            f"background-color:{dark['saffron-soft']} !important;color:{dark['saffron-strong']} !important;"
        ),
    }
    media_rules = "".join(f"{selector}{{{body}}}" for selector, body in rules.items())
    outlook_rules = "".join(
        f"[data-ogsc] {selector},[data-ogsb] {selector}{{{body}}}"
        for selector, body in rules.items()
    )
    return f"@media (prefers-color-scheme: dark){{{media_rules}}}{outlook_rules}"


def _build_html_layout(
    *,
    title: str,
    preheader: str,
    headline_html: str,
    intro: str,
    body_html: str,
    card_footer: str,
    header_chip: str | None = None,
    eyebrow: str | None = None,
    is_automated: bool = True,
) -> str:
    """Every Civic Seva email: the brand row, one card with the brand stripe, and the footer.

    One 600px column of tables with inline styles, so Gmail, Outlook and Apple Mail render it
    alike; the <style> block only adds dark mode and the narrow-screen sizes, and the email still
    reads correctly where a client drops it. The logo tile is drawn in HTML: no image is loaded.
    ``headline_html`` and ``body_html`` are already escaped by the caller; the other strings are
    escaped here. ``is_automated`` is False for mail whose replies someone does read.
    """
    colors = EMAIL_COLORS
    help_url = html.escape(settings.APP_HELP_URL, quote=True)
    support_email = html.escape(settings.SUPPORT_EMAIL, quote=True)
    chip_html = (
        f"""<td align="right" valign="middle" style="padding-left:12px;"><span class="civic-chip" style="display:inline-block;padding:4px 10px;border-radius:999px;background-color:{colors["primary-soft"]};font-size:12px;line-height:16px;font-weight:700;color:{colors["primary"]};white-space:nowrap;">{html.escape(header_chip)}</span></td>"""
        if header_chip
        else ""
    )
    eyebrow_html = (
        f"""<div class="civic-eyebrow" style="padding-bottom:8px;font-size:13px;line-height:18px;font-weight:700;letter-spacing:0.5px;text-transform:uppercase;color:{colors["saffron-text"]};">{html.escape(eyebrow)}</div>"""
        if eyebrow
        else ""
    )
    if is_automated:
        footer_html = (
            f'Need help? Email <a href="mailto:{support_email}" class="civic-link" '
            f'style="color:{colors["primary"]};text-decoration:none;">{support_email}</a> '
            f'or visit the <a href="{help_url}" class="civic-link" '
            f'style="color:{colors["primary"]};text-decoration:none;">help centre</a>.<br>'
            "© Civic Seva · This is an automated message; replies are not monitored."
        )
    else:
        footer_html = "© Civic Seva"

    return f"""<!DOCTYPE html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml" xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<meta name="format-detection" content="telephone=no,date=no,address=no,email=no">
<meta name="color-scheme" content="light dark">
<meta name="supported-color-schemes" content="light dark">
<title>{html.escape(title)}</title>
<!--[if mso]><noscript><xml><o:OfficeDocumentSettings><o:PixelsPerInch>96</o:PixelsPerInch></o:OfficeDocumentSettings></xml></noscript><style>body,table,td,div,p,a,span,h1,h2,strong{{font-family:{EMAIL_OUTLOOK_FONT} !important;}}.civic-mono{{font-family:Consolas,'Courier New',monospace !important;}}</style><![endif]-->
<style>
:root{{color-scheme:light dark;supported-color-schemes:light dark;}}
body{{margin:0;padding:0;-webkit-text-size-adjust:100%;}}
@media (max-width:600px){{.civic-pad{{padding-left:24px !important;padding-right:24px !important;}}.civic-headline{{font-size:23px !important;line-height:29px !important;}}.civic-code-pad{{padding:16px 4px !important;}}.civic-digit{{width:32px !important;height:44px !important;line-height:44px !important;font-size:22px !important;margin:3px 2px !important;border-radius:10px !important;}}}}
{_build_dark_mode_css()}
</style>
</head>
<body class="civic-canvas" style="margin:0;padding:0;background-color:{colors["canvas"]};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;mso-hide:all;">{html.escape(preheader)}&#8199;&#847;&#8199;&#847;&#8199;&#847;&#8199;&#847;</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" class="civic-canvas" bgcolor="{colors["canvas"]}" style="background-color:{colors["canvas"]};">
<tr><td align="center" style="padding:32px 12px;font-family:{EMAIL_FONT};">
<!--[if mso]><table role="presentation" width="600" align="center" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;">

<tr><td style="padding:0 4px 16px 4px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
<td valign="middle"><table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
<td width="34" height="34" align="center" valign="middle" bgcolor="{colors["primary"]}" style="width:34px;height:34px;border-radius:10px;background-color:{colors["primary"]};background-image:linear-gradient(135deg,{colors["primary-deep"]} 0%,{colors["primary"]} 55%,{colors["sky"]} 100%);color:{colors["on-primary"]};font-size:18px;line-height:34px;font-weight:800;">C</td>
<td valign="middle" class="civic-ink" style="padding-left:10px;font-size:18px;line-height:24px;font-weight:800;letter-spacing:-0.3px;color:{colors["ink"]};">Civic Seva</td>
</tr></table></td>
{chip_html}
</tr></table>
</td></tr>

<tr><td class="civic-card" bgcolor="{colors["surface"]}" style="background-color:{colors["surface"]};border:1px solid {colors["border"]};border-radius:20px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">

<tr><td height="6" bgcolor="{colors["primary"]}" style="height:6px;font-size:0;line-height:0;border-radius:20px 20px 0 0;background-color:{colors["primary"]};background-image:linear-gradient(90deg,{colors["primary"]} 0%,{colors["sky"]} 55%,{colors["saffron"]} 100%);">&nbsp;</td></tr>

<tr><td class="civic-pad" style="padding:36px 40px 36px 40px;">
{eyebrow_html}<h1 class="civic-ink civic-headline" style="margin:0 0 10px 0;font-size:26px;line-height:32px;font-weight:800;letter-spacing:-0.5px;color:{colors["ink"]};">{headline_html}</h1>
<p class="civic-muted" style="margin:0 0 24px 0;font-size:16px;line-height:25px;color:{colors["ink-muted"]};">{html.escape(intro)}</p>
{body_html}
</td></tr>

<tr><td class="civic-pad civic-footer civic-subtle" bgcolor="{colors["footer"]}" style="padding:18px 40px;border-top:1px solid {colors["divider"]};border-radius:0 0 20px 20px;background-color:{colors["footer"]};font-size:12px;line-height:19px;color:{colors["ink-subtle"]};">{html.escape(card_footer)}</td></tr>

</table>
</td></tr>

<tr><td align="center" class="civic-subtle" style="padding:20px 24px 0 24px;font-size:12px;line-height:19px;color:{colors["ink-subtle"]};">
{footer_html}
</td></tr>

</table>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr>
</table>
</body>
</html>"""
