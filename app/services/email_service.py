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

# The light and dark palettes of packages/ui-tokens in civic-frontend, so the email looks like the
# console and the app. Copied as hex values: mail clients cannot read the CSS variables the web
# uses. Inline styles carry the light palette; the dark one is applied by the <style> block in
# clients that support prefers-color-scheme, and by Outlook's data-ogsc / data-ogsb hooks.
EMAIL_COLORS = {
    "canvas": "#f8fafc",
    "surface": "#ffffff",
    "surface-tint": "#eff4ff",
    "border": "#e5e7eb",
    "ink": "#111827",
    "ink-muted": "#4b5563",
    "ink-subtle": "#6b7280",
    "primary": "#1d4ed8",
    "primary-strong": "#1e3a8a",
    "primary-soft": "#eff4ff",
    "on-primary": "#ffffff",
    "warning": "#92400e",
    "warning-soft": "#fef3c7",
    "warning-strong": "#78350f",
}
EMAIL_DARK_COLORS = {
    "canvas": "#070b14",
    "surface": "#0b1020",
    "surface-tint": "#16224a",
    "border": "#222a3d",
    "ink": "#e8ecf5",
    "ink-muted": "#a3acbf",
    "ink-subtle": "#8a93a8",
    "primary": "#7aa2ff",
    "warning-soft": "#3a2a0b",
    "warning-strong": "#fde68a",
}
# The header keeps its brand blue in dark mode; these are its text tints on that blue.
HERO_EYEBROW_COLOR = "#bfd1ff"
HERO_SUBTITLE_COLOR = "#dbe5ff"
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
    name = worker_name.strip().title() if worker_name and worker_name.strip() else ""
    headline = f"Welcome to the Civic team, {name}" if name else "Welcome to the Civic team"
    expiry_date = _format_expiry_date()

    return f"""{headline}

Your Civic worker account is ready. Sign in to the Civic app with these details.

  Phone number:        {phone}
  Temporary password:  {temp_password}

Choose a new password by {expiry_date}. The app asks you to the first time you sign in,
and an account still using this password after that date is deactivated.

Get the Civic app: {settings.APP_DOWNLOAD_URL}

Your first five minutes
  1. Sign in with your phone number and the temporary password.
  2. Choose your own password when the app asks.
  3. Complete your profile, then start accepting tasks.

Civic will never ask for this password by phone, SMS or email.

Need help? Email {settings.SUPPORT_EMAIL} or visit {settings.APP_HELP_URL}

You are receiving this because an administrator added you to Civic as a worker.
This is an automated message; replies are not monitored."""


def _build_dark_mode_css() -> str:
    """Dark palette overrides, by class, for clients that honour prefers-color-scheme, and the
    same rules under Outlook's data-ogsc (text) / data-ogsb (background) attributes."""
    dark = EMAIL_DARK_COLORS
    rules = {
        ".civic-canvas": f"background-color:{dark['canvas']} !important;",
        ".civic-card": (
            f"background-color:{dark['surface']} !important;border-color:{dark['border']} !important;"
        ),
        ".civic-tint": (
            f"background-color:{dark['surface-tint']} !important;border-color:{dark['border']} !important;"
        ),
        ".civic-ink": f"color:{dark['ink']} !important;",
        ".civic-muted": f"color:{dark['ink-muted']} !important;",
        ".civic-subtle": f"color:{dark['ink-subtle']} !important;",
        ".civic-link": f"color:{dark['primary']} !important;",
        ".civic-rule": f"border-color:{dark['border']} !important;",
        ".civic-warning": (
            f"background-color:{dark['warning-soft']} !important;color:{dark['warning-strong']} !important;"
        ),
    }
    media_rules = "".join(f"{selector}{{{body}}}" for selector, body in rules.items())
    outlook_rules = "".join(
        f"[data-ogsc] {selector},[data-ogsb] {selector}{{{body}}}"
        for selector, body in rules.items()
    )
    return f"@media (prefers-color-scheme: dark){{{media_rules}}}{outlook_rules}"


def _build_html_email(worker_name: str, phone: str, temp_password: str) -> str:
    """The HTML part, in the look of the Civic admin console and app.

    One column of tables with inline styles, so Gmail, Outlook and Apple Mail render it alike;
    the <style> block only adds dark mode and the narrow-screen padding, and the email still
    reads correctly where a client drops it. Every value is escaped: the name is typed by an
    admin, and a random password can contain characters such as ``<`` or ``&``.
    """
    name = html.escape(worker_name.strip().title()) if worker_name and worker_name.strip() else ""
    headline = f"Welcome to the team, {name}" if name else "Welcome to the Civic team"
    expiry_date = _format_expiry_date()
    safe_phone = html.escape(phone)
    phone_link = html.escape(
        "tel:"
        + "".join(character for character in phone if character.isdigit() or character == "+"),
        quote=True,
    )
    safe_password = html.escape(temp_password)
    download_url = html.escape(settings.APP_DOWNLOAD_URL, quote=True)
    help_url = html.escape(settings.APP_HELP_URL, quote=True)
    support_email = html.escape(settings.SUPPORT_EMAIL, quote=True)
    preheader = html.escape(
        f"Your Civic worker account is ready. Choose your own password by {expiry_date}."
    )
    colors = EMAIL_COLORS

    steps = (
        "Sign in with your phone number and the temporary password.",
        "Choose your own password when the app asks.",
        "Complete your profile, then start accepting tasks.",
    )
    step_rows = "".join(
        f"""<tr>
<td width="36" valign="top" style="padding:0 12px 14px 0;"><div style="width:26px;height:26px;line-height:26px;border-radius:13px;background-color:{colors["primary"]};color:{colors["on-primary"]};font-size:13px;font-weight:700;text-align:center;">{number}</div></td>
<td valign="top" class="civic-muted" style="padding:3px 0 14px 0;font-size:15px;line-height:21px;color:{colors["ink-muted"]};">{text}</td>
</tr>"""
        for number, text in enumerate(steps, start=1)
    )

    return f"""<!DOCTYPE html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<meta name="color-scheme" content="light dark">
<meta name="supported-color-schemes" content="light dark">
<title>{html.escape(INVITATION_SUBJECT)}</title>
<style>
:root{{color-scheme:light dark;supported-color-schemes:light dark;}}
body{{margin:0;padding:0;-webkit-text-size-adjust:100%;}}
@media (max-width:600px){{.civic-pad{{padding-left:24px !important;padding-right:24px !important;}}.civic-headline{{font-size:24px !important;line-height:30px !important;}}}}
{_build_dark_mode_css()}
</style>
</head>
<body class="civic-canvas" style="margin:0;padding:0;background-color:{colors["canvas"]};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;mso-hide:all;">{preheader}&#8199;&#847;&#8199;&#847;&#8199;&#847;&#8199;&#847;</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" class="civic-canvas" style="background-color:{colors["canvas"]};">
<tr><td align="center" style="padding:32px 12px;font-family:{EMAIL_FONT};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:580px;">

<tr><td class="civic-card" style="background-color:{colors["surface"]};border:1px solid {colors["border"]};border-radius:16px;overflow:hidden;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">

<tr><td class="civic-pad" bgcolor="{colors["primary"]}" style="background-color:{colors["primary"]};background-image:linear-gradient(135deg,{colors["primary"]} 0%,{colors["primary-strong"]} 100%);padding:32px 40px 36px 40px;">
<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
<td width="34" height="34" align="center" valign="middle" style="width:34px;height:34px;border-radius:9px;background-color:{colors["on-primary"]};color:{colors["primary"]};font-size:18px;font-weight:800;">C</td>
<td style="padding-left:10px;font-size:17px;font-weight:700;color:{colors["on-primary"]};">Civic</td>
</tr></table>
<div style="padding-top:28px;font-size:12px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:{HERO_EYEBROW_COLOR};">Worker invitation</div>
<h1 class="civic-headline" style="margin:8px 0 0 0;font-size:28px;line-height:34px;font-weight:800;color:{colors["on-primary"]};">{headline}</h1>
<p style="margin:10px 0 0 0;font-size:16px;line-height:23px;color:{HERO_SUBTITLE_COLOR};">Your worker account is ready. Sign in to the Civic app with the details below.</p>
</td></tr>

<tr><td class="civic-pad" style="padding:32px 40px 8px 40px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" class="civic-tint" style="background-color:{colors["surface-tint"]};border:1px solid {colors["border"]};border-radius:12px;">
<tr><td style="padding:18px 20px;">
<div class="civic-subtle" style="font-size:11px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:{colors["ink-subtle"]};">Phone number</div>
<div style="padding-top:4px;font-size:17px;line-height:24px;font-weight:600;"><a href="{phone_link}" class="civic-ink" style="color:{colors["ink"]};text-decoration:none;">{safe_phone}</a></div>
</td></tr>
<tr><td style="padding:0 20px;"><div class="civic-rule" style="border-top:1px solid {colors["border"]};font-size:0;line-height:0;">&nbsp;</div></td></tr>
<tr><td style="padding:18px 20px;">
<div class="civic-subtle" style="font-size:11px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:{colors["ink-subtle"]};">Temporary password</div>
<div class="civic-ink" style="padding-top:6px;font-family:{EMAIL_MONO_FONT};font-size:24px;line-height:30px;font-weight:600;letter-spacing:1.5px;color:{colors["ink"]};">{safe_password}</div>
</td></tr>
</table>

<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:16px;">
<tr><td class="civic-warning" style="background-color:{colors["warning-soft"]};border-left:4px solid {colors["warning"]};border-radius:8px;padding:14px 16px;font-size:14px;line-height:21px;color:{colors["warning-strong"]};">
<strong>Choose your own password by {expiry_date}.</strong> The app asks you to the first time you sign in, and an account still using this password after that date is deactivated.
</td></tr>
</table>

<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:28px;">
<tr><td align="center" bgcolor="{colors["primary"]}" style="border-radius:10px;background-color:{colors["primary"]};">
<a href="{download_url}" style="display:block;padding:15px 24px;font-size:16px;font-weight:700;color:{colors["on-primary"]};text-decoration:none;border-radius:10px;">Get the Civic app</a>
</td></tr>
</table>

<h2 class="civic-ink" style="margin:32px 0 16px 0;font-size:17px;line-height:23px;font-weight:700;color:{colors["ink"]};">Your first five minutes</h2>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
{step_rows}
</table>
</td></tr>

<tr><td class="civic-pad" style="padding:8px 40px 32px 40px;">
<div class="civic-rule civic-subtle" style="border-top:1px solid {colors["border"]};padding-top:20px;font-size:13px;line-height:20px;color:{colors["ink-subtle"]};">Civic will never ask for this password by phone, SMS or email. Keep it to yourself until you have changed it.</div>
</td></tr>

</table>
</td></tr>

<tr><td align="center" class="civic-subtle" style="padding:24px 24px 0 24px;font-size:12px;line-height:19px;color:{colors["ink-subtle"]};">
Need help? Email <a href="mailto:{support_email}" class="civic-link" style="color:{colors["primary"]};text-decoration:none;">{support_email}</a> or visit the <a href="{help_url}" class="civic-link" style="color:{colors["primary"]};text-decoration:none;">help centre</a>.<br>
You are receiving this because an administrator added you to Civic as a worker.<br>
© Civic Platform · This is an automated message; replies are not monitored.
</td></tr>

</table>
</td></tr>
</table>
</body>
</html>"""


def _format_expiry_date() -> str:
    """Return the invitation's expiry date in a readable format."""
    expiry = now_utc() + timedelta(days=INVITATION_VALID_DAYS)
    return expiry.strftime("%B %d, %Y")
