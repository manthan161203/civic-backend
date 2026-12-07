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

INVITATION_SUBJECT = "Your Civic Worker Account Invitation"
INVITATION_VALID_DAYS = 7
SENDER_DISPLAY_NAME = "Civic"
# The SMTP port that is TLS from the first byte; every other port negotiates with STARTTLS.
IMPLICIT_TLS_PORT = 465
# A request waits on this send, so a mail server that hangs must not hold it for long.
SMTP_TIMEOUT_SECONDS = 20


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
    """Build plaintext version of the invitation email."""
    greeting = f"Hello {worker_name.title()}," if worker_name and worker_name.strip() else "Hello,"

    return f"""{greeting}

You have been invited to join Civic as a Worker. Here are your login credentials:

Phone: {phone}
Temporary Password: {temp_password}

This password is randomly generated and only visible in this email. Please keep it secure and change it immediately after logging in.

IMPORTANT: You must change your password within {INVITATION_VALID_DAYS} days of receiving this email.
Your account will be deactivated if you do not change your password by {_format_expiry_date()}.

How to get started:
1. Download the Civic mobile app from the App Store or Google Play.
2. Open the app and log in with your phone number and temporary password, or use OTP if available.
3. Change your password immediately when prompted.
4. Complete your profile and begin accepting tasks.

Need help? Contact your administrator or email {settings.SUPPORT_EMAIL}.

Useful links:
- App download: {settings.APP_DOWNLOAD_URL}
- Help center: {settings.APP_HELP_URL}

Best regards,
The Civic Team"""


def _build_html_email(worker_name: str, phone: str, temp_password: str) -> str:
    """Build HTML version of the invitation email.

    Every value is escaped: the name is typed by an admin, and a random password can contain
    characters such as ``<`` or ``&`` that HTML would otherwise swallow.
    """
    greeting = (
        f"Hello <strong>{html.escape(worker_name.title())}</strong>,"
        if worker_name and worker_name.strip()
        else "Hello,"
    )
    expiry_date = _format_expiry_date()
    safe_phone = html.escape(phone)
    safe_password = html.escape(temp_password)
    download_url = html.escape(settings.APP_DOWNLOAD_URL, quote=True)
    support_email = html.escape(settings.SUPPORT_EMAIL, quote=True)

    return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #333; }}
        .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
        .header {{ background-color: #1a56db; color: white; padding: 20px; border-radius: 8px; text-align: center; }}
        .content {{ background-color: #f9fafb; padding: 30px; border-radius: 8px; margin-top: 20px; }}
        .credentials {{ background-color: white; border: 2px solid #e5e7eb; padding: 20px; border-radius: 6px; margin: 20px 0; }}
        .credential-row {{ margin: 12px 0; font-family: monospace; }}
        .label {{ color: #6b7280; font-weight: 600; }}
        .value {{ color: #000; font-size: 16px; margin-top: 4px; }}
        .warning {{ background-color: #fef3c7; border-left: 4px solid #f59e0b; padding: 12px; margin: 20px 0; border-radius: 4px; }}
        .footer {{ text-align: center; color: #9ca3af; font-size: 12px; margin-top: 30px; }}
        .button {{ display: inline-block; background-color: #1a56db; color: white; padding: 12px 24px; text-decoration: none; border-radius: 6px; margin: 20px 0; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1 style="margin: 0;">Welcome to Civic</h1>
            <p style="margin: 10px 0 0 0;">Worker Account Invitation</p>
        </div>

        <div class="content">
            <p>{greeting}</p>
            <p>You have been invited to join <strong>Civic</strong> as a Worker. Below are your temporary login credentials:</p>

            <div class="credentials">
                <div class="credential-row">
                    <div class="label">Phone Number:</div>
                    <div class="value">{safe_phone}</div>
                </div>
                <div class="credential-row">
                    <div class="label">Temporary Password:</div>
                    <div class="value">{safe_password}</div>
                </div>
            </div>

            <div class="warning">
                <strong style="color: #d97706;">⚠️ Important:</strong>
                <p style="margin: 8px 0 0 0; color: #b45309;">You must change your password within <strong>{INVITATION_VALID_DAYS} days</strong> of receiving this email. Your account will be deactivated if you do not change your password by <strong>{expiry_date}</strong>.</p>
            </div>

            <h3 style="color: #1a56db;">Getting Started:</h3>
            <ol>
                <li>Download the Civic mobile app from the App Store or Google Play.</li>
                <li>Open the app and log in with your phone number and temporary password, or use OTP if available.</li>
                <li>Change your password immediately when prompted.</li>
                <li>Complete your profile and start accepting tasks.</li>
            </ol>

            <div style="margin-top: 20px;">
                <a href="{download_url}" class="button">Download the App</a>
            </div>

            <p style="margin-top: 24px; color: #374151;">This password is randomly generated and only visible in this email. Keep it secure and do not share it.</p>
            <p style="margin-top: 18px; color: #6b7280;">Need help? Contact your administrator or email <a href="mailto:{support_email}" style="color: #1a56db; text-decoration: none;">{support_email}</a>.</p>
        </div>

        <div class="footer">
            <p>© Civic Platform. All rights reserved.</p>
            <p>This is an automated email. Please do not reply directly to this message.</p>
        </div>
    </div>
</body>
</html>"""


def _format_expiry_date() -> str:
    """Return the invitation's expiry date in a readable format."""
    expiry = now_utc() + timedelta(days=INVITATION_VALID_DAYS)
    return expiry.strftime("%B %d, %Y")
