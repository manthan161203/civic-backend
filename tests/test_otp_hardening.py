"""One-time codes: stored hashed, bound to a purpose, limited, and used once.

Before `app/services/otp_service.py` the codes sat in plain text, a sign-in code
also reset the account's password, wrong guesses were unlimited, and two
concurrent requests could consume one code. Changing the phone number also left
every access token working until it expired.
"""

from app.models.otp import OTP
from app.services.otp_service import MAX_ATTEMPTS, OtpPurpose, consume_otp, issue_otp
from tests.conftest import auth_header, make_user

PHONE = "+919812345678"


def _wrong(code: str) -> str:
    return "000000" if code != "000000" else "111111"


def test_otp_is_stored_without_the_code(db):
    code = issue_otp(db, PHONE, OtpPurpose.LOGIN)

    row = db.query(OTP).filter(OTP.phone == PHONE).one()

    assert code not in row.code_hash
    assert not hasattr(row, "code")


def test_otp_works_only_for_the_purpose_it_was_sent_for(db):
    code = issue_otp(db, PHONE, OtpPurpose.LOGIN)

    assert consume_otp(db, PHONE, OtpPurpose.PASSWORD_RESET, code) is False
    assert consume_otp(db, PHONE, OtpPurpose.LOGIN, code) is True


def test_otp_is_consumed_only_once(db):
    code = issue_otp(db, PHONE, OtpPurpose.LOGIN)

    assert consume_otp(db, PHONE, OtpPurpose.LOGIN, code) is True
    assert consume_otp(db, PHONE, OtpPurpose.LOGIN, code) is False


def test_otp_is_burned_after_too_many_wrong_attempts(db):
    code = issue_otp(db, PHONE, OtpPurpose.LOGIN)
    for _ in range(MAX_ATTEMPTS):
        assert consume_otp(db, PHONE, OtpPurpose.LOGIN, _wrong(code)) is False

    assert consume_otp(db, PHONE, OtpPurpose.LOGIN, code) is False


def test_newer_otp_supersedes_the_previous_one(db):
    first = issue_otp(db, PHONE, OtpPurpose.LOGIN)
    second = issue_otp(db, PHONE, OtpPurpose.LOGIN, enforce_cooldown=False)

    if first != second:
        assert consume_otp(db, PHONE, OtpPurpose.LOGIN, first) is False
    assert consume_otp(db, PHONE, OtpPurpose.LOGIN, second) is True


def test_reset_password_returns_400_for_a_sign_in_code(client, db):
    user = make_user(db, "citizen", phone=PHONE)
    sign_in_code = issue_otp(db, user.phone, OtpPurpose.LOGIN)

    response = client.post(
        "/auth/reset-password",
        json={
            "phone": user.phone,
            "code": sign_in_code,
            "new_password": "N3w-Passw0rd!",  # pragma: allowlist secret
            "confirm_password": "N3w-Passw0rd!",  # pragma: allowlist secret
        },
    )

    assert response.status_code == 400


def test_verify_otp_signs_in_with_a_sign_in_code(client, db):
    code = issue_otp(db, PHONE, OtpPurpose.LOGIN)

    response = client.post("/auth/verify-otp", json={"phone": PHONE, "code": code})

    assert response.status_code == 200
    assert response.json()["access_token"]


def test_phone_change_ends_existing_access_tokens(client, db):
    user = make_user(db, "citizen")
    old_headers = auth_header(user)
    new_phone = "+919898989898"
    code = issue_otp(db, new_phone, OtpPurpose.PHONE_CHANGE)

    changed = client.post(
        "/auth/phone/change/verify",
        json={"new_phone": new_phone, "code": code},
        headers=old_headers,
    )
    after = client.get("/auth/me", headers=old_headers)

    assert changed.status_code == 200
    assert after.status_code == 401
