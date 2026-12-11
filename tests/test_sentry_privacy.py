"""Sentry sees where an error happened, never what a user sent (app/core/sentry.py)."""

import pytest

from app.core import sentry
from app.core.config import settings


def captured_init_options(monkeypatch) -> dict:
    captured: dict = {}
    monkeypatch.setattr(sentry.sentry_sdk, "init", lambda **options: captured.update(options))
    monkeypatch.setattr(sentry.sentry_sdk, "set_tag", lambda *args: None)
    sentry.init_sentry("api")
    return captured


def test_sentry_init_sends_no_locals_bodies_or_personal_data(monkeypatch):
    options = captured_init_options(monkeypatch)

    collection = options["data_collection"]
    assert collection["stack_frame_variables"] is False
    assert collection["user_info"] is False
    assert collection["http_bodies"] == []
    assert collection["cookies"] == {"mode": "off"}
    assert collection["url_query_params"] == {"mode": "off"}
    assert collection["database_query_data"] is False
    assert collection["gen_ai"] == {"inputs": False, "outputs": False}
    assert set(collection["http_headers"]["request"]["terms"]) == set(sentry.KEPT_REQUEST_HEADERS)
    assert options["max_request_body_size"] == "never"
    assert options["before_send"] is sentry.scrub_event
    assert options["before_send_span"] is sentry.scrub_span
    assert options["before_breadcrumb"] is sentry.scrub_breadcrumb


def test_logs_become_breadcrumbs_only_at_warning_and_events_at_error(monkeypatch):
    import logging

    from sentry_sdk.integrations.logging import LoggingIntegration

    options = captured_init_options(monkeypatch)

    [logging_integration] = [
        item for item in options["integrations"] if isinstance(item, LoggingIntegration)
    ]
    assert logging_integration._breadcrumb_handler.level == logging.WARNING
    assert logging_integration._event_handler.level == logging.ERROR
    assert logging_integration._logs_handler is None


def test_sentry_init_disables_google_genai_integration_when_started(monkeypatch):
    from sentry_sdk.integrations.google_genai import GoogleGenAIIntegration

    options = captured_init_options(monkeypatch)

    assert GoogleGenAIIntegration in options["disabled_integrations"]


@pytest.mark.asyncio
async def test_civic_exception_handler_logs_warning_without_stack_for_service_unavailable(
    caplog,
):
    import logging

    from starlette.requests import Request

    from app.core.exceptions import ServiceUnavailableError
    from app.main import civic_exception_handler

    request = Request(
        {"type": "http", "method": "POST", "path": "/api/v1/me/phone/send-otp", "headers": []}
    )
    caplog.set_level(logging.WARNING)

    response = await civic_exception_handler(request, ServiceUnavailableError("SMS is off"))

    assert response.status_code == 503
    [record] = [r for r in caplog.records if "ServiceUnavailableError" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert not record.exc_info


@pytest.mark.asyncio
async def test_civic_exception_handler_logs_error_with_stack_for_real_server_fault(caplog):
    import logging

    from starlette.requests import Request

    from app.core.exceptions import ProcessingError
    from app.main import civic_exception_handler

    request = Request({"type": "http", "method": "GET", "path": "/api/v1/issues", "headers": []})
    caplog.set_level(logging.WARNING)

    response = await civic_exception_handler(request, ProcessingError("export", "broken"))

    assert response.status_code == 500
    [record] = [r for r in caplog.records if "ProcessingError" in r.getMessage()]
    assert record.levelno == logging.ERROR
    assert record.exc_info


def test_scrub_event_blanks_personal_fields_in_extra_and_contexts():
    event = {
        "extra": {"phone": "+919876543210", "issue_id": "abc", "nested": {"otp": "123456"}},
        "contexts": {"job": {"refresh_token": "t", "attempt": 2}},
    }

    scrubbed = sentry.scrub_event(event, {})

    assert scrubbed["extra"] == {
        "phone": "[Filtered]",
        "issue_id": "abc",
        "nested": {"otp": "[Filtered]"},
    }
    assert scrubbed["contexts"] == {"job": {"refresh_token": "[Filtered]", "attempt": 2}}


def test_scrub_span_strips_the_query_string():
    span = {"op": "http.client", "description": "GET https://x.example/a?phone=1", "data": {}}

    assert sentry.scrub_span(span, {})["description"] == "GET https://x.example/a"


def test_scrub_event_drops_request_body_query_cookies_and_most_headers():
    event = {
        "request": {
            "url": "http://api/api/v1/admin/citizens?search=9876543210",
            "query_string": "search=9876543210",
            "data": {"phone": "+919876543210", "code": "123456"},
            "cookies": {"session": "abc"},
            "headers": {
                "Authorization": "Bearer secret",
                "User-Agent": "okhttp",
                "X-Forwarded-For": "1.2.3.4",
            },
        },
        "user": {"ip_address": "1.2.3.4"},
    }

    scrubbed = sentry.scrub_event(event, {})

    request = scrubbed["request"]
    assert request["url"] == "http://api/api/v1/admin/citizens"
    assert "query_string" not in request and "data" not in request and "cookies" not in request
    assert request["headers"] == {"User-Agent": "okhttp"}
    assert "user" not in scrubbed


def test_scrub_event_strips_queries_from_breadcrumbs_and_http_spans():
    event = {
        "breadcrumbs": {
            "values": [
                {"type": "http", "data": {"url": "https://sms.example/otp?mobile=9876543210"}}
            ]
        },
        "spans": [
            {
                "op": "http.client",
                "description": "GET https://sms.example/otp?mobile=9876543210",
                "data": {"url": "https://sms.example/otp", "http.query": "mobile=9876543210"},
            }
        ],
    }

    scrubbed = sentry.scrub_event(event, {})

    assert scrubbed["breadcrumbs"]["values"][0]["data"]["url"] == "https://sms.example/otp"
    span = scrubbed["spans"][0]
    assert span["description"] == "GET https://sms.example/otp"
    assert "http.query" not in span["data"]


def test_scrub_breadcrumb_strips_the_query_string():
    crumb = {"data": {"url": "https://x.example/a?otp=123456", "http.query": "otp=123456"}}

    assert sentry.scrub_breadcrumb(crumb, {}) == {"data": {"url": "https://x.example/a"}}


def test_jobs_process_starts_sentry(monkeypatch):
    from app.jobs import job_runner

    started: list[str] = []
    monkeypatch.setattr(job_runner, "init_sentry", started.append)
    monkeypatch.setattr(settings, "RUN_BACKGROUND_JOBS", False)

    with pytest.raises(SystemExit):
        import asyncio

        asyncio.run(job_runner.main())

    assert started == ["jobs"]


def test_tests_never_report_to_sentry():
    # conftest.py blanks SENTRY_DSN, whatever the developer's .env says.
    assert settings.SENTRY_DSN == ""
