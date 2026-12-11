"""Sign-in constants shared by the auth services and repositories."""

# First key of the two-key advisory lock that serialises code issuance for one phone and purpose
# (the second key is a hash of both). Two-key locks never collide with the single-key lock the
# jobs runner takes, because Postgres keeps the two key spaces apart.
OTP_ISSUE_LOCK_NAMESPACE = 7301

# First key of the two-key advisory lock that lets one first-admin setup run at a time.
SETUP_LOCK_NAMESPACE = 7303
SETUP_LOCK_KEY = 0

# A rotated refresh token presented again this soon is a second tab or a retry refreshing at
# the same moment: refused, nothing more. Later, it was copied: every session is ended.
REFRESH_REUSE_GRACE_SECONDS = 30

# Cookie sign-in for the admin console (a browser): the tokens live in httpOnly cookies, out of
# reach of page scripts, and writes carry the CSRF cookie's value in a header (double submit).
# Mobile clients keep bearer tokens; a client asks for cookies with AUTH_MODE_HEADER.
AUTH_MODE_HEADER = "X-Auth-Mode"
COOKIE_AUTH_MODE = "cookie"
ACCESS_COOKIE = "civic_access"
REFRESH_COOKIE = "civic_refresh"
CSRF_COOKIE = "civic_csrf"
CSRF_HEADER = "X-CSRF-Token"
# The refresh cookie is sent only to the sign-in routes that read it.
REFRESH_COOKIE_PATH = "/api/v1/auth"

# Password length limits for sign-up, reset and change.
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

# Machine-readable error codes sent in ``errors[].code``, so the apps can react without reading
# the message: a phone-number change while codes cannot be texted, and a code-by-email sign-in
# for a number whose account has no email address.
PHONE_CHANGE_UNAVAILABLE_CODE = "phone_change_unavailable"
NO_EMAIL_FOR_CODE_CODE = "no_email_for_code"
