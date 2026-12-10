"""/api/v1/auth/aadhaar: a code is bound to its Aadhaar number, and provider failures map to 400/503."""

import httpx
import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.models import User

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

OWN_AADHAAR = "234567890123"
VICTIM_AADHAAR = "987654321098"
SUREPASS_URL = "https://sandbox.surepass.example/api/v1"


@pytest.fixture
def surepass(monkeypatch):
    """Surepass configured, with each HTTP call answered from ``answers`` in order."""
    monkeypatch.setattr(settings, "AADHAAR_BACKEND", "surepass")
    monkeypatch.setattr(settings, "AADHAR_KYC_API_KEY", "test-key")  # pragma: allowlist secret
    monkeypatch.setattr(settings, "AADHAR_KYC_URL", SUREPASS_URL)
    calls: list[tuple[str, dict]] = []
    answers: list[httpx.Response] = []

    real_post = httpx.AsyncClient.post

    # Only calls to the provider are answered here; the test client's own
    # requests to the app go through untouched.
    async def fake_post(client, url, *args, **kwargs):
        if not str(url).startswith(SUREPASS_URL):
            return await real_post(client, url, *args, **kwargs)
        calls.append((str(url), kwargs.get("json")))
        return answers.pop(0)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    return calls, answers


def surepass_sent(client_id: str = "aadhaar_v2_abc") -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": {"client_id": client_id}})


def surepass_verified() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "success": True,
            "data": {"full_name": "Test Holder", "address": {"state": "Gujarat"}},
        },
    )


async def count_users(async_session) -> int:
    return (await async_session.execute(select(func.count()).select_from(User))).scalar_one()


async def test_aadhaar_verify_returns_400_when_the_code_was_sent_for_another_number(
    async_client, async_session, surepass
):
    calls, answers = surepass
    answers.append(surepass_sent())
    sent = await async_client.post(
        "/api/v1/auth/aadhaar/send-otp", json={"aadhaar_number": OWN_AADHAAR}
    )
    assert sent.status_code == 200, sent.text
    users_before = await count_users(async_session)

    # The attacker's own code and transaction, submitted with someone else's number.
    answers.append(surepass_verified())
    hijack = await async_client.post(
        "/api/v1/auth/aadhaar/verify",
        json={
            "aadhaar_number": VICTIM_AADHAAR,
            "otp": "123456",
            "txn_id": sent.json()["data"]["client_id"],
        },
    )

    assert hijack.status_code == 400, hijack.text
    assert len(calls) == 1, "the provider must not be asked to verify a mismatched transaction"
    assert await count_users(async_session) == users_before


async def test_aadhaar_verify_signs_in_and_sends_the_provider_its_own_client_id(
    async_client, surepass
):
    calls, answers = surepass
    answers.extend([surepass_sent("aadhaar_v2_xyz"), surepass_verified()])
    sent = await async_client.post(
        "/api/v1/auth/aadhaar/send-otp", json={"aadhaar_number": OWN_AADHAAR}
    )
    transaction = sent.json()["data"]["client_id"]
    assert sent.json()["data"]["txn_id"] == transaction

    verified = await async_client.post(
        "/api/v1/auth/aadhaar/verify",
        json={"aadhaar_number": OWN_AADHAAR, "otp": "123456", "txn_id": transaction},
    )

    assert verified.status_code == 200, verified.text
    assert verified.json()["data"]["user"]["aadhar_verified"] is True
    assert calls[1] == (
        f"{SUREPASS_URL}/aadhaar-v2/submit-otp",
        {"client_id": "aadhaar_v2_xyz", "otp": "123456"},
    )


async def test_aadhaar_verify_returns_400_for_an_unsigned_transaction(async_client, surepass):
    calls, answers = surepass

    verified = await async_client.post(
        "/api/v1/auth/aadhaar/verify",
        json={"aadhaar_number": OWN_AADHAAR, "otp": "123456", "txn_id": "aadhaar_v2_guessed"},
    )

    assert verified.status_code == 400, verified.text
    assert calls == []


async def test_aadhaar_send_returns_400_when_surepass_rejects_the_number(async_client, surepass):
    _, answers = surepass
    answers.append(httpx.Response(422, json={"success": False, "message": "Invalid Aadhaar"}))

    sent = await async_client.post(
        "/api/v1/auth/aadhaar/send-otp", json={"aadhaar_number": OWN_AADHAAR}
    )

    assert sent.status_code == 400, sent.text


async def test_aadhaar_send_returns_400_when_surepass_answers_success_false(async_client, surepass):
    _, answers = surepass
    answers.append(httpx.Response(200, json={"success": False, "message": "No mobile linked"}))

    sent = await async_client.post(
        "/api/v1/auth/aadhaar/send-otp", json={"aadhaar_number": OWN_AADHAAR}
    )

    assert sent.status_code == 400, sent.text


async def test_aadhaar_verify_returns_503_when_surepass_rejects_the_api_key(async_client, surepass):
    _, answers = surepass
    answers.extend([surepass_sent(), httpx.Response(401, json={"success": False})])
    sent = await async_client.post(
        "/api/v1/auth/aadhaar/send-otp", json={"aadhaar_number": OWN_AADHAAR}
    )

    verified = await async_client.post(
        "/api/v1/auth/aadhaar/verify",
        json={
            "aadhaar_number": OWN_AADHAAR,
            "otp": "123456",
            "txn_id": sent.json()["data"]["client_id"],
        },
    )

    assert verified.status_code == 503, verified.text


async def test_aadhaar_send_returns_503_when_surepass_answers_with_html(async_client, surepass):
    _, answers = surepass
    answers.append(httpx.Response(200, text="<html>maintenance</html>"))

    sent = await async_client.post(
        "/api/v1/auth/aadhaar/send-otp", json={"aadhaar_number": OWN_AADHAAR}
    )

    assert sent.status_code == 503, sent.text
