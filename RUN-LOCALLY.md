# Running the whole stack locally

Three surfaces: FastAPI backend, Next.js admin console, Expo mobile app.

**The short version: you need no API keys at all to run and test everything
except AI features and real SMS/email delivery.** Every external integration has
a console backend that prints to stdout instead of calling out. That is what
`ENVIRONMENT=development` selects.

---

## 1. Backend

```bash
cd civic-backend
cp .env.example .env          # then edit — see below
docker compose up -d db
docker compose up -d          # migrate runs first, then api + jobs
```

Check it came up:

```bash
curl -s localhost:8000/health/live          # 200
docker compose ps                           # api, db, jobs all "Up"
```

### The only two variables you must set

| Variable | Why |
|---|---|
| `SECRET_KEY` | Signs JWTs. Startup **refuses** a placeholder value. Generate one: `openssl rand -hex 32` |
| `POSTGRES_PASSWORD` | Defaults to `civic` if unset, which is fine locally but is checked in production |

`DATABASE_URL` is already wired for the compose network — leave it.

### Seeding

**Seed the location hierarchy first.** A fresh database has no districts,
talukas or wards. Citizens can still report (`ward_id` is optional), but every
scoped admin role depends on it — a `ward_admin` with a NULL `ward_id` is
refused by `get_admin_scope_filter` rather than silently widened, so without
this they see nothing:

```bash
docker compose run --rm api python scripts/seed_locations.py
```

Idempotent — safe to re-run. Gujarat data ships in
`scripts/locations_gujarat.csv`: every district and taluka, every urban ward and every gram
panchayat (the wards of rural talukas) from the official Local Government Directory, rebuilt with `scripts/build_lgd_locations.py`
(see `deploy/DEPLOY.md` section 10). Pass `--file` for your own.

### A first admin

While the database has no admin, the API creates the first one (afterwards this answers 403):

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/setup/admin \
  -H 'Content-Type: application/json' \
  -d '{"phone": "+919900000001", "name": "Local Admin"}'
```

`GET /api/v1/setup/status` says whether setup is still needed. Then sign in with that phone (see
below).

### Signing in without SMS

`SMS_BACKEND=console` means OTPs are **printed to the logs**, not sent. (Status SMS and push
notifications are queued and printed by the jobs process instead: run `make run-jobs`.)

Until MSG91's DLT registration is approved, codes can go by email instead: `OTP_DELIVERY=email`
sends sign-in and password-reset codes to the email address on the account, through
`EMAIL_BACKEND` (with `console`, the code is in the log; with `smtp`, it is a real email). A number
with no account email gets a clear 400 asking the user to create an account with their email
first, and phone-number changes answer 503 until SMS works. `OTP_DELIVERY=both` sends both.

```bash
curl -s -X POST localhost:8000/api/v1/auth/send-otp \
  -H 'Content-Type: application/json' -d '{"phone":"+919900000001"}'

docker compose logs api --tail=30 | grep -i otp     # the code is here
```

In development `OTP_ECHO_IN_RESPONSE` may also return it in the response body.

---

## 2. Admin console

```bash
cd civic-frontend/admin
npm install
echo 'NEXT_PUBLIC_API_URL=http://localhost:8000' > .env.local
npm run dev            # http://localhost:3000
```

Sign in with the admin phone above and the OTP from the backend logs.

The console signs in with httpOnly cookies, so the backend's `CORS_ORIGINS` must list
`http://localhost:3000` (`*` refuses cookies), and open the console on `localhost`, not
`127.0.0.1`, when the API is on `localhost`. `NEXT_PUBLIC_AUTH_MODE=bearer` in `.env.local`
goes back to tokens in localStorage.

### Optional

| Variable | Without it |
|---|---|
| `NEXT_PUBLIC_GOOGLE_MAPS_ID` + a Maps JS API key | Map panes render grey. Everything else works. Affects `/dashboard/map`, the issue detail modal, geofence and bulk-notification pickers |

> **Build note:** `next/font` downloads Inter and IBM Plex Mono at build time, so
> the first `npm run build` needs network access. If you build offline it will
> fail there — swap to `next/font/local` with the woff2 files in `public/`.

---

## 3. Mobile app

```bash
cd civic-frontend/mobile
npm install
npx expo start
```

Scan the QR with **Expo Go**.

**`localhost` on a phone means the phone.** Point it at your machine's LAN
address:

```bash
EXPO_PUBLIC_API_URL=http://192.168.1.x:8000 npx expo start
```

Find yours with `hostname -I | awk '{print $1}'`, and make sure
`CORS_ORIGINS` in the backend `.env` includes it.

There is a written test plan at `mobile/DEVICE-CHECKLIST.md` — 40 checks
covering the things that cannot be verified without real hardware (haptics,
safe-area insets, keyboard behaviour).

---

## 4. What each API key actually unlocks

Everything below is **optional**. The app runs, and every screen loads, without
any of them.

| Key | Unlocks | Without it |
|---|---|---|
| `GEMINI_API_KEY` | Photo classification on report, resolution verification (after-photo against the before-photo), voice-note transcription (`POST /api/v1/ai/transcriptions`), draft reports (`POST /api/v1/ai/report-assist`), translations for staff (`GET /api/v1/ai/issues/{id}/translation`), `POST /api/v1/chat` (and `/chat`), and the written summary on `/dashboard/ai-insights` | The photo fields stay null and issues still file and resolve normally. Transcription answers 503. Report assist and translation answer `is_available: false`. `/api/v1/chat` answers 503 and the legacy `/chat` a fixed "unavailable" reply. Insights returns **all its numbers** and `narrative: null`, so a provider outage never blanks the dashboard |
| `CLOUDINARY_*` (3 vars) | Cloud photo storage | Photos are stored on local disk under `UPLOADS_DIR`. Fine for local |
| `EMAIL_BACKEND=smtp` + `SMTP_*` | Real worker-invitation emails (Gmail works: `smtp.gmail.com`, 587, an app password; see `.env.example`) | `EMAIL_BACKEND=console` logs the recipient only; the temporary password comes back in the admin API response |
| `FIREBASE_CREDENTIALS_PATH` | Real push notifications | `PUSH_BACKEND=console` logs them. In-app notification rows are still created, so the bell badge works |
| `GOOGLE_CLIENT_ID` (+ optional `GOOGLE_IOS_CLIENT_ID`) | Google sign-in in the app and the admin console | The button is hidden; OTP and password sign-in both work |
| `AADHAR_KYC_*` | Real Aadhaar verification | `AADHAAR_BACKEND=console` accepts any well-formed number |
| `SENTRY_DSN` | Error reporting from the API and the jobs process | Errors stay in the logs. The apps have their own DSNs: `NEXT_PUBLIC_SENTRY_DSN` (admin console) and `EXPO_PUBLIC_SENTRY_DSN` (mobile) |
| Google Maps JS key | Map panes in the admin console | Grey boxes |

**Startup tells you.** `validate_settings` prints a warning line at boot naming
every integration running in mocked mode, so you never have to guess whether a
key took effect:

```
Mocked integrations active: SMS_BACKEND, EMAIL_BACKEND, PUSH_BACKEND,
AADHAAR_BACKEND, GOOGLE_AUTH_BACKEND — nothing is actually sent
```

---

## 5. Running the tests

```bash
# Backend: 237 tests against a throwaway in-memory Postgres on 127.0.0.1:5435
cd civic-backend
make test                 # from the local .venv (make install first)
docker compose --profile test run --rm tests pytest -q   # or inside the image

# Migrations are verified separately: the suite builds its schema with
# create_all and never exercises alembic, so a correct model with a missing
# migration passes the suite and fails a deploy.
make migrations-check     # exactly one head, and the models match the migrations

# Everything CI runs, in one go
make check

# Admin — 128 tests
cd civic-frontend/admin && npx jest

# Shared types drift check — the frontend's equivalent of `alembic check`.
# Needs the backend running.
cd civic-frontend/packages/api-types && node scripts/generate.mjs --check
```

---

## 6. Gotchas that cost time

**Compose services run baked images, not your working tree.** After editing
backend source, `docker compose restart` does nothing — it re-runs the old
image. You need:

```bash
docker compose build api jobs migrate && docker compose up -d
```

The `tests` service is the exception; it bind-mounts `app/` and `tests/` so the
test loop reflects your edits immediately. That is deliberate — without it a
stale image made the suite pass against code that no longer existed.

**The `jobs` container reports no health status.** It serves no HTTP, so the
image's healthcheck is disabled for it. `Up` without `(healthy)` is correct.

**Ports.** Backend `8000` (`PORT`), admin `3000`, Postgres `5434`
(`DB_PORT`) — bound to `127.0.0.1` only, so it is never reachable from your
LAN. 5434 rather than 5432 to avoid colliding with a Postgres you may already
have running.

**A stale test database.** The suite drops and recreates its schema each run, so
a model change is picked up automatically. It refuses to do that against any
database whose name does not contain "test".

## Behind a firewall that inspects TLS

Some office networks (a FortiGate, for example) re-sign outbound HTTPS with their own CA.
Python 3.13 rejects those certificates (`Missing Authority Key Identifier`), so address
lookups through Nominatim answer 503 even though `curl` works. Save the firewall's CA
certificate (PEM) somewhere outside the repository, or in the git-ignored `credentials/`,
and point `EXTRA_CA_BUNDLE_PATH` at it in `.env`. Certificates are still verified against
that CA and the system's own; only the strict format check is relaxed. Production refuses
to start with this set. Alternatively, `GEOCODING_BACKEND=console` works offline.
