"""Email Service — Worker Invitations
===================================

Sends the worker invitation (a temporary password) as a plaintext + HTML email over SMTP.
With ``EMAIL_BACKEND="console"`` the message is logged instead of sent.

Main function:
    send_worker_invitation(to_email, worker_name, phone, temp_password) -> bool

Returns True on success, False on failure. A missing SMTP configuration is a failure, not a
success: the caller needs to know the worker never received their credentials.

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

import aiosmtplib

from app.core.config import settings
from app.core.logger import get_logger
from app.core.time import now_utc

logger = get_logger("email_service")

INVITATION_SUBJECT = "Your Civic worker account is ready"
INVITATION_VALID_DAYS = 7
SENDER_DISPLAY_NAME = "Civic"
# The SMTP port that is TLS from the first byte; every other port negotiates with STARTTLS.
IMPLICIT_TLS_PORT = 465
# A request waits on this send, so a mail server that hangs must not hold it for long.
SMTP_TIMEOUT_SECONDS = 20

# The light palette of packages/ui-tokens in civic-frontend, so the email looks like the console
# and the app. Copied as hex values: mail clients cannot read the CSS variables the web uses.
EMAIL_COLORS = {
    "canvas": "#f8fafc",
    "surface": "#ffffff",
    "surface-tint": "#eff4ff",
    "border": "#e5e7eb",
    "ink": "#111827",
    "ink-muted": "#4b5563",
    "ink-subtle": "#6b7280",
    "primary": "#1d4ed8",
    "primary-soft": "#eff4ff",
    "on-primary": "#ffffff",
    "warning-soft": "#fef3c7",
    "warning-strong": "#78350f",
}
EMAIL_FONT = (
    "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
)
EMAIL_MONO_FONT = "'IBM Plex Mono', SFMono-Regular, Menlo, Consolas, monospace"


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

    # Previously this returned True, so POST /admin/workers answered 201 while the worker
    # never received anything and the only copy of their password was a log line.
    if not settings.SMTP_HOST:
        logger.error(
            "SMTP_HOST is not configured — cannot send the worker invitation to %s", to_email
        )
        return False

    try:
        message = build_invitation_message(to_email, worker_name, phone, temp_password)
    except ValueError:
        # EmailMessage refuses a header with a line break, which is how header injection
        # through a crafted address would arrive.
        logger.error("Refused to build an invitation for an invalid address: %r", to_email)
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
            "Could not send the worker invitation to %s through %s:%s (%s)",
            to_email,
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            type(error).__name__,
            exc_info=True,
        )
        return False

    logger.info("Worker invitation email sent to %s", to_email)
    return True


def build_smtp_options() -> dict[str, object]:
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
    """The invitation as a multipart/alternative message, with the headers mail servers expect.

    ``Date`` and ``Message-ID`` are set here because a message without them is more likely to
    be filed as spam; EmailMessage also encodes the bodies with properly wrapped lines.
    """
    sender = _build_sender()
    message = EmailMessage()
    message["Subject"] = INVITATION_SUBJECT
    message["From"] = sender
    message["To"] = to_email
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain=_sender_domain(sender))
    message.set_content(_build_text_email(worker_name, phone, temp_password))
    message.add_alternative(_build_html_email(worker_name, phone, temp_password), subtype="html")
    return message


def _build_sender() -> str:
    """SMTP_FROM with a display name, unless it already carries one."""
    display_name, address = parseaddr(settings.SMTP_FROM)
    return formataddr((display_name or SENDER_DISPLAY_NAME, address))


def _sender_domain(sender: str) -> str | None:
    _, address = parseaddr(sender)
    return address.rpartition("@")[2] or None


def _build_text_email(worker_name: str, phone: str, temp_password: str) -> str:
    """The plaintext part: the same content as the HTML part, in the same order."""
    greeting = f"Hello {worker_name.title()}," if worker_name and worker_name.strip() else "Hello,"
    expiry_date = _format_expiry_date()

    return f"""{greeting}

An administrator has created a Civic worker account for you. Use these details to sign
in to the Civic app for the first time.

  Phone number:        {phone}
  Temporary password:  {temp_password}

Change this password by {expiry_date}. An account still using it after that date is
deactivated.

How to get started
  1. Install the Civic app: {settings.APP_DOWNLOAD_URL}
  2. Sign in with your phone number and the temporary password.
  3. Choose a new password when the app asks.
  4. Complete your profile, then start accepting tasks.

Civic will never ask for this password by phone, SMS or email.

Need help? Email {settings.SUPPORT_EMAIL} or visit {settings.APP_HELP_URL}

The Civic Team
This is an automated message; replies are not monitored."""


def _build_html_email(worker_name: str, phone: str, temp_password: str) -> str:
    """The HTML part, in the look of the Civic admin console and app.

    Tables and inline styles only: Gmail, Outlook and Apple Mail all render those the same,
    while a <style> block is dropped by some of them. Every value is escaped: the name is
    typed by an admin, and a random password can contain characters such as ``<`` or ``&``.
    """
    name = html.escape(worker_name.title()) if worker_name and worker_name.strip() else ""
    greeting = f"Hello {name}," if name else "Hello,"
    expiry_date = _format_expiry_date()
    safe_phone = html.escape(phone)
    phone_link = html.escape(
        "tel:" + "".join(c for c in phone if c.isdigit() or c == "+"), quote=True
    )
    safe_password = html.escape(temp_password)
    download_url = html.escape(settings.APP_DOWNLOAD_URL, quote=True)
    help_url = html.escape(settings.APP_HELP_URL, quote=True)
    support_email = html.escape(settings.SUPPORT_EMAIL, quote=True)
    preheader = (
        f"Your Civic worker account is ready. Change the temporary password by {expiry_date}."
    )
    colors = EMAIL_COLORS

    steps = (
        "Install the Civic app from the App Store or Google Play.",
        "Sign in with your phone number and the temporary password.",
        "Choose a new password when the app asks.",
        "Complete your profile, then start accepting tasks.",
    )
    step_rows = "".join(
        f"""<tr>
          <td width="28" valign="top" style="padding:0 12px 12px 0;">
            <div style="width:24px;height:24px;line-height:24px;border-radius:12px;background:{colors["primary-soft"]};color:{colors["primary"]};font-size:12px;font-weight:700;text-align:center;">{number}</div>
          </td>
          <td valign="top" style="padding:2px 0 12px 0;font-size:14px;line-height:20px;color:{colors["ink-muted"]};">{text}</td>
        </tr>"""
        for number, text in enumerate(steps, start=1)
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light">
  <meta name="supported-color-schemes" content="light">
  <title>{html.escape(INVITATION_SUBJECT)}</title>
</head>
<body style="margin:0;padding:0;background:{colors["canvas"]};">
  <div style="display:none;max-height:0;overflow:hidden;opacity:0;">{html.escape(preheader)}</div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{colors["canvas"]};">
    <tr>
      <td align="center" style="padding:32px 16px;font-family:{EMAIL_FONT};">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:560px;">

          <tr>
            <td style="padding:0 4px 20px 4px;">
              <table role="presentation" cellpadding="0" cellspacing="0" border="0">
                <tr>
                  <td width="36" height="36" align="center" valign="middle" style="width:36px;height:36px;border-radius:9px;background:{colors["primary"]};color:{colors["on-primary"]};font-size:18px;font-weight:700;">C</td>
                  <td style="padding-left:10px;">
                    <div style="font-size:16px;font-weight:700;color:{colors["ink"]};line-height:20px;">Civic</div>
                    <div style="font-size:12px;color:{colors["primary"]};line-height:16px;">Community Platform</div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <tr>
            <td style="background:{colors["surface"]};border:1px solid {colors["border"]};border-radius:12px;padding:32px;">
              <h1 style="margin:0 0 16px 0;font-size:22px;line-height:28px;font-weight:700;color:{colors["ink"]};">Your worker account is ready</h1>
              <p style="margin:0 0 8px 0;font-size:15px;line-height:22px;color:{colors["ink"]};">{greeting}</p>
              <p style="margin:0 0 24px 0;font-size:15px;line-height:22px;color:{colors["ink-muted"]};">An administrator has created a Civic worker account for you. Use these details to sign in to the Civic app for the first time.</p>

              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{colors["surface-tint"]};border-radius:10px;">
                <tr>
                  <td style="padding:20px 20px 8px 20px;">
                    <div style="font-size:11px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;color:{colors["ink-subtle"]};">Phone number</div>
                    <div style="padding-top:4px;font-size:16px;line-height:22px;color:{colors["ink"]};"><a href="{phone_link}" style="color:{colors["ink"]};text-decoration:none;">{safe_phone}</a></div>
                  </td>
                </tr>
                <tr>
                  <td style="padding:12px 20px 20px 20px;">
                    <div style="font-size:11px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;color:{colors["ink-subtle"]};">Temporary password</div>
                    <div style="margin-top:6px;padding:12px 14px;background:{colors["surface"]};border:1px dashed {colors["border"]};border-radius:8px;font-family:{EMAIL_MONO_FONT};font-size:20px;line-height:26px;letter-spacing:1px;color:{colors["ink"]};">{safe_password}</div>
                  </td>
                </tr>
              </table>

              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:16px;background:{colors["warning-soft"]};border-radius:10px;">
                <tr>
                  <td style="padding:14px 16px;font-size:14px;line-height:20px;color:{colors["warning-strong"]};">
                    Change this password by <strong>{expiry_date}</strong>. An account still using it after that date is deactivated.
                  </td>
                </tr>
              </table>

              <h2 style="margin:28px 0 14px 0;font-size:16px;line-height:22px;font-weight:700;color:{colors["ink"]};">How to get started</h2>
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                {step_rows}
              </table>

              <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin-top:12px;">
                <tr>
                  <td align="center" style="border-radius:8px;background:{colors["primary"]};">
                    <a href="{download_url}" style="display:inline-block;padding:12px 22px;font-size:15px;font-weight:600;color:{colors["on-primary"]};text-decoration:none;border-radius:8px;">Get the Civic app</a>
                  </td>
                </tr>
              </table>

              <p style="margin:28px 0 0 0;padding-top:20px;border-top:1px solid {colors["border"]};font-size:13px;line-height:19px;color:{colors["ink-subtle"]};">Civic will never ask for this password by phone, SMS or email. Keep it to yourself until you have changed it.</p>
            </td>
          </tr>

          <tr>
            <td align="center" style="padding:24px 16px 0 16px;font-size:12px;line-height:18px;color:{colors["ink-subtle"]};">
              Need help? Email <a href="mailto:{support_email}" style="color:{colors["primary"]};text-decoration:none;">{support_email}</a> or visit the <a href="{help_url}" style="color:{colors["primary"]};text-decoration:none;">help centre</a>.<br>
              © Civic Platform · This is an automated message; replies are not monitored.
            </td>
          </tr>

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def _format_expiry_date() -> str:
    """Return the invitation's expiry date in a readable format."""
    expiry = now_utc() + timedelta(days=INVITATION_VALID_DAYS)
    return expiry.strftime("%B %d, %Y")
