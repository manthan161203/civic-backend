"""Error reporting to Sentry, for the API and the jobs process alike.

Civic handles phone numbers, one-time codes, Aadhaar numbers and tokens, so Sentry is told where
an error happened and nothing a user typed (the user's decision, 2026-12-07):

- no local variables in stack frames (``include_local_variables=False``);
- no request bodies, cookies, query strings or client addresses, and only a few plain headers;
- no URL query strings in breadcrumbs or spans, where an outgoing call could carry a number;
- known secret and personal field names blanked anywhere else they appear (``EventScrubber``).

The logging integration turns ERROR records into events and keeps INFO records as breadcrumbs,
which is safe because log lines never carry phone numbers, codes or tokens (CLAUDE.md, section 7).

An empty ``SENTRY_DSN`` turns the client off, so ``init_sentry`` is safe to call everywhere.
"""

import logging
from typing import Any, Optional, cast

import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration
from sentry_sdk.scrubber import DEFAULT_DENYLIST, DEFAULT_PII_DENYLIST, EventScrubber
from sentry_sdk.types import Breadcrumb, BreadcrumbHint, Event, Hint

from app.core.config import settings

# A tenth of requests and job cycles are traced, enough to see slow paths on the free plan.
TRACES_SAMPLE_RATE = 0.1

# Field names blanked wherever Sentry finds them, on top of Sentry's own secret names.
PERSONAL_FIELD_NAMES = [
    "phone",
    "mobile",
    "email",
    "identifier",
    "otp",
    "code",
    "dev_otp",
    "aadhaar_number",
    "aadhar_number",
    "aadhar_hash",
    "txn_id",
    "client_id",
    "id_token",
    "access_token",
    "refresh_token",
    "fcm_token",
    "new_password",
    "current_password",
    "confirm_password",
    "temp_password",
]

# The only request headers sent; the rest (cookies, authorization, forwarding addresses) stay.
KEPT_REQUEST_HEADERS = frozenset({"user-agent", "content-type", "x-request-id"})

_URL_DATA_KEYS = ("url", "http.url")
_QUERY_DATA_KEYS = ("http.query", "http.fragment")


def _without_query(url: str) -> str:
    return url.split("?", 1)[0].split("#", 1)[0]


def _strip_url_data(data: Optional[dict[str, Any]]) -> None:
    if not data:
        return
    for key in _QUERY_DATA_KEYS:
        data.pop(key, None)
    for key in _URL_DATA_KEYS:
        if isinstance(data.get(key), str):
            data[key] = _without_query(data[key])


def _strip_request(payload: dict[str, Any]) -> None:
    request = payload.get("request")
    if not isinstance(request, dict):
        return
    for key in ("data", "cookies", "query_string", "env"):
        request.pop(key, None)
    if isinstance(request.get("url"), str):
        request["url"] = _without_query(request["url"])
    headers = request.get("headers") or {}
    request["headers"] = {
        name: value for name, value in headers.items() if name.lower() in KEPT_REQUEST_HEADERS
    }


def _strip_spans(payload: dict[str, Any]) -> None:
    for span in payload.get("spans") or []:
        _strip_url_data(span.get("data"))
        description = span.get("description")
        if isinstance(description, str) and str(span.get("op", "")).startswith("http"):
            span["description"] = _without_query(description)


def scrub_breadcrumb(crumb: Breadcrumb, hint: BreadcrumbHint) -> Optional[Breadcrumb]:
    """Drop the query string from an HTTP breadcrumb before it is kept."""
    _strip_url_data(crumb.get("data"))
    return crumb


def scrub_event(event: Event, hint: Hint) -> Optional[Event]:
    """Remove what a user sent from an error or a trace before it leaves the server."""
    # Sentry's Event type is a TypedDict of unions; the payload is walked as a plain dict.
    payload = cast(dict[str, Any], event)
    _strip_request(payload)
    payload.pop("user", None)
    breadcrumbs = payload.get("breadcrumbs")
    if isinstance(breadcrumbs, dict):
        for crumb in breadcrumbs.get("values") or []:
            _strip_url_data(crumb.get("data"))
    _strip_spans(payload)
    return event


def init_sentry(process_name: str) -> None:
    """Start the Sentry client for ``process_name`` ("api" or "jobs"); off without a DSN."""
    sentry_sdk.init(
        dsn=settings.SENTRY_DSN,
        integrations=[
            FastApiIntegration(),
            SqlalchemyIntegration(),
            LoggingIntegration(level=logging.INFO, event_level=logging.ERROR),
        ],
        traces_sample_rate=TRACES_SAMPLE_RATE,
        release=settings.APP_VERSION,
        environment=settings.ENVIRONMENT,
        attach_stacktrace=True,
        send_default_pii=False,
        include_local_variables=False,
        max_request_body_size="never",
        event_scrubber=EventScrubber(
            denylist=[*DEFAULT_DENYLIST, *PERSONAL_FIELD_NAMES],
            pii_denylist=DEFAULT_PII_DENYLIST,
        ),
        before_send=scrub_event,
        before_send_transaction=scrub_event,
        before_breadcrumb=scrub_breadcrumb,
    )
    sentry_sdk.set_tag("process", process_name)
