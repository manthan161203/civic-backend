# Security

How the backend protects accounts, data and the people in it. The rules that keep this true
are in [CLAUDE.md](../CLAUDE.md) sections 6 (invariants) and 7; this page explains them in one
place. Report a vulnerability to the maintainers privately, not in an issue.

## Secrets and configuration

- Settings come only from `app.core.config.settings` (environment variables, or `.env` locally).
  `.env`, `credentials/`, `uploads/` and `logs/` are never committed; `make audit` runs a secret
  scan, and so does the pre-commit hook.
- `ENVIRONMENT=production` refuses to start with unsafe settings (`validate_settings`): a weak or
  placeholder `SECRET_KEY`, any `console` integration backend, `OTP_ECHO_IN_RESPONSE`, `DEV_MODE`,
  an extra CA bundle, `CORS_ORIGINS=*` or a non-HTTPS origin, insecure sign-in cookies, and
  missing provider credentials. It lists every problem at once. Never weaken this check to make
  something start.
- `/docs`, `/redoc` and `/openapi.json` are served only in development unless `DOCS_ENABLED`
  says otherwise; turning them on in production logs a warning at startup.

## Signing in

- Five ways in: phone one-time code, password, Google, Aadhaar, and a worker invitation.
  Sign-in routes are rate-limited per client address (5 to 30 a minute).
- **One-time codes** (`app/services/otp_service.py`) are stored as an HMAC, bound to a purpose,
  valid for 10 minutes, burned after 5 wrong guesses and consumed atomically. A per-phone
  advisory lock means parallel sends give one code. Where a code goes (SMS or email) is
  decided only in `otp_delivery_service.py`.
- **Passwords** are Argon2id (`argon2-cffi`). Older hashes are redone with current parameters at
  the next successful sign-in.
- **Google** joins an existing account by email only when that email was verified
  (`users.email_verified_at`). An address the user only typed is never linked.

## Tokens and sessions

- Access tokens are HS256 JWTs (PyJWT), valid for `ACCESS_TOKEN_EXPIRE_MINUTES` (60). Every
  request checks the token type, that the user is active, and that the token is newer than
  `users.tokens_valid_from`. That cutoff is how "sign out everywhere", a password change and
  deactivation end every session at once.
- Refresh tokens last 30 days, are stored hashed and rotate on every use. A rotated token used
  again more than 30 seconds later was copied, so every session of that user ends. Inside the
  30 seconds (two tabs refreshing at once) it is only refused.
- **Mobile** sends `Authorization: Bearer`.
- **The admin console** signs in with `X-Auth-Mode: cookie`. Its tokens are then in httpOnly
  cookies (`civic_access`, and `civic_refresh` only on `/api/v1/auth`), which page scripts
  cannot read. Every write authenticated by the cookie must send the readable `civic_csrf`
  cookie's value back in `X-CSRF-Token`, or it gets a 403. Cookies are `Secure` in production and
  `SameSite=lax` by default (`AUTH_COOKIE_*`).
- A device push token belongs to one account at a time. Sign-out, "sign out everywhere" and
  deactivation clear it.

## Who may see what

- Roles: citizen < worker < ward admin < taluka admin < district admin < state admin. Routes
  guard with `require_role_async(...)`.
- Every issue a worker or admin reads goes through the scope helpers in `app/core/deps.py`
  (`apply_admin_scope`, `user_scope_filter`) and `issue_access_service`. An empty scope means
  *nothing*, never *everything*: the helpers fail closed. The state admin can grant another
  admin a temporary override for one area; it expires or is revoked, and every use is logged.
- Phone numbers never appear in base response schemas, nor as a fallback for a missing name.
  Only admin variants add the reporter's phone back.

## Requests

- Each response carries `X-Request-ID` (a caller's ID is kept only if it is 8 to 64 plain
  characters), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, a referrer policy, a
  permissions policy and, in production, HSTS.
- CORS allows only `CORS_ORIGINS`, and credentials only when origins are listed explicitly.
  Its headers are also on 413 and 429 answers.
- Bodies over `MAX_BODY_SIZE` (10 MB) are refused before they are read. Rate limits are per user
  for signed-in requests, otherwise per address, and shared through Redis across workers.
- `Idempotency-Key` on an `/api/v1` write is honoured for 24 hours: a retry gets the first
  response instead of a second write.
- Changes to an existing issue take a row lock (`find_live_for_update`); a lock timeout is a 409.

## Files

- Uploads go through `upload_image_or_raise`: the type is read from the bytes (JPEG, PNG, WebP,
  GIF), at most 10 MB each and 10 photos per issue.
- With local storage, `/uploads` serves a file only on a signed link that expires at the end of
  the next day. Photo URLs in responses are signed when they are sent; stored URLs are not.

## Personal data in logs, errors and AI

- `get_logger` masks phone, Aadhaar and email numbers in every log line. Code must not log phone
  numbers, codes, tokens or document contents in the first place.
- Sentry starts only through `init_sentry`. It receives no local variables, request bodies,
  cookies, query strings or client addresses; personal field names are scrubbed; breadcrumbs
  come only from WARNING up.
- Text a user wrote goes through `redact_personal_numbers` before any model sees it. The chat
  assistant can call only typed, scope-checked lookups, closed over the signed-in user; there is
  no raw SQL tool. Gemini calls have a monthly budget and are recorded in `ai_usage_events`.
- CSV exports neutralise cells that look like spreadsheet formulas.

## Dependencies

`make audit` runs `pip-audit` on the locked dependencies; CI fails on a known vulnerability
unless it is listed, with a reason, in the roadmap's "Accepted dependency findings" (empty
today). Versions are pinned in `uv.lock`; `make upgrade` moves them and runs every check.
