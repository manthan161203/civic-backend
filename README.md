# Civic Backend

FastAPI backend for the Civic issue platform. Citizens report local problems (potholes, garbage,
streetlights), workers are assigned and resolve them, and a hierarchy of admins (state, district,
taluka, ward) manages both. The clients are the Next.js admin console and the Expo mobile app in
[civic-frontend](https://github.com/manthan161203/civic-frontend).

| | |
|---|---|
| Language and framework | Python 3.13, FastAPI |
| Database | PostgreSQL 16, SQLAlchemy 2 (sync today, async for `/api/v1`), Alembic |
| Dependencies | uv: names in `pyproject.toml`, exact versions in `uv.lock` |
| AI | Gemini only, through one client with a monthly budget: photo classification and verification, voice-note transcription, the chat assistant (native function calling over scoped lookups), and the admin insight summary |
| Integrations | MSG91 SMS, SMTP email, Firebase push, Surepass/IDfy Aadhaar, Google sign-in, Cloudinary or local photo storage, OpenStreetMap geocoding |
| Monitoring | Sentry, structured logs with a request id on every line |

## Run it locally

You need Docker, `make` and [uv](https://docs.astral.sh/uv/). No API keys are needed: every
integration has a `console` backend that logs instead of sending.

```bash
make install                 # .venv from uv.lock, plus the git hooks
cp .env.example .env         # then set SECRET_KEY: openssl rand -hex 32
make migrate                 # starts the dev Postgres (127.0.0.1:5434) and applies migrations
make seed                    # districts, talukas and wards; safe to re-run
make run                     # API with auto-reload on http://127.0.0.1:8000
make run-jobs                # background jobs, in a second terminal
```

- API docs (development only): http://127.0.0.1:8000/docs
- Health: `GET /health/live` and `GET /health/ready` (`app/api/health_routes.py`, outside `/api/v1` and the envelope)
- Creating the first admin and signing in without SMS: [RUN-LOCALLY.md](RUN-LOCALLY.md)
- The whole stack in Docker instead: `make docker-up`
- Backups and restore: [RESTORE.md](RESTORE.md)
- How it fits together, the security model, a working reference and calling the API by hand:
  [docs/OVERVIEW.md](docs/OVERVIEW.md), [docs/SECURITY.md](docs/SECURITY.md),
  [docs/QUICK-REFERENCE.md](docs/QUICK-REFERENCE.md), [docs/POSTMAN-SETUP.md](docs/POSTMAN-SETUP.md)

`make help` lists every target. The ones used daily:

| Command | What it does |
|---|---|
| `make test` | All tests with coverage, against a throwaway Postgres on port 5435 |
| `make test-fast` | Tests without coverage, stopping at the first failure |
| `make lint` / `make format` / `make typecheck` | ruff and mypy |
| `make migration m="add issue index"` | Generate a migration from model changes |
| `make check` | Everything CI runs: lint, types, tests, migrations, audit, lock check |
| `make add pkg=<name>` | Add a dependency (never `pip install`) |
| `make loadtest-smoke` | A 20-user k6 run against a throwaway API and database ([scripts/loadtest/README.md](scripts/loadtest/README.md)) |

## Deploy to production

[deploy/DEPLOY.md](deploy/DEPLOY.md) runs the whole platform on one server (a Hostinger KVM 2 in
India) with Docker Compose: the API, the jobs process, Postgres, Redis, the admin console and the
mobile web app behind Caddy (automatic HTTPS for `api.`, `admin.` and `app.` under one domain).
`deploy/production.env.example` lists every production setting; launch runs with sign-in codes by
email, no SMS and no Aadhaar. Backups go off the server every night (`deploy/nightly-backup.sh`).

Branches: `development` (default; feature branches start from it and return by pull request) and `production` (what is live). Both are protected: pull requests only, CI must pass. Releases: a pull request from `development` to `production`, then a tag on `production` (`v1.2.0`). The **Release** workflow
pushes the image to GHCR and, once approved in the GitHub `production` environment, runs
`deploy/release.sh` on the server: back up, migrate, switch, check health, and roll back to the
previous version if the new one is unhealthy. Migrations must keep working with the previous
release's code.

## How the code is organised

[CLAUDE.md](CLAUDE.md) sections 4 and 5 describe the layout and the rules in detail.

```
app/main.py                create_app(): middleware, exception handlers, routers
app/api/v1/router.py       the API; app/api/v1/routes/<domain>_routes.py, admin in routes/admin/
app/api/health_routes.py   /health/live, /health/ready, /health/integrity (outside /api/v1)
app/services/              business logic; <domain>_service.py owns the transaction
app/repositories/          async select() queries per domain; never commit
app/integrations/          third-party clients: Gemini, Redis, geocoding, Google sign-in, photo storage
app/schemas/               Pydantic request and response models
app/models/                SQLAlchemy models
app/core/                  config, the database engine, auth and scope dependencies, security, logging
app/constants/             StrEnums (roles, statuses, priorities), SLA hours, limits by topic
app/jobs/                  escalation, assignment reclaim, announcement push, cleanup
app/utils/geo_math.py      the only distance and bounding-box math
alembic/                   migrations
tests/                     pytest against a real Postgres, each test rolled back
```

### The API

Every route is under `/api/v1` except the health probes, and every response uses one envelope:
`{"success", "data", "message", "errors", "request_id"}`; lists put `{items, total, page, size}`
in `data`. Each entry of `errors` is `{field, message, code}`; `code` is set where a client must
react to the error (for example `phone_change_unavailable`). `GET /api/v1/meta` returns the API
version and `phone_change_enabled`. Routes are async and go route → service → repository. A signed-in write that sends
`Idempotency-Key` is done once: a retry with the same key gets the first response back
(`Idempotent-Replayed: true`), the same key with a different request gets 422, and a key whose
first request is still running gets 409. The original unversioned paths (`/issues`,
`/admin/...`) were removed once both apps called only `/api/v1`.

Domains: `locations`, `auth`, `me`, `issues` (with comments, upvotes, bookmarks, flags, disputes
and surveys), `custom-issue-types`, `chat`, `ai`, `workers/me` (a worker's tasks, day,
availability, location and shifts), `worker-complaints`, `rewards` (points, the leaderboard,
badges), `me/notifications`, `me/ward-subscriptions`, `announcements`, `public` (website contact form, leaderboard,
issue map), `setup`, `sync`, and `admin/...` (dashboard, analytics, insights, issues, workers,
citizens, admins, users, overrides, messages, announcements, geofences, geofence alerts, flags,
disputes, surveys, custom issue types, worker complaints, heatmap, SOS, scope).

### Two processes

The same code runs as `api` (HTTP, `RUN_BACKGROUND_JOBS=false`) and `jobs` (`python -m app.jobs`,
the hourly loop, which runs its first cycle as soon as it starts). Jobs take a Postgres advisory
lock on a dedicated connection, so a second runner cannot process a cycle twice.

Requests never call the push or SMS providers. They queue messages in `outbox_messages` in the
same transaction as the change, and the jobs process delivers them every `OUTBOX_POLL_SECONDS`
with retries (`app/services/outbox_service.py`). On the same beat it runs one batch of AI
moderation (`app/services/moderation_service.py`). Locally, run `make run-jobs` to see push
notifications and status SMS arrive (with the `console` backends they are logged there). Sign-in
codes are the exception and are still sent by the API.

### Database connections and timeouts

Each process keeps one pool (asyncpg) of `DB_POOL_SIZE` + `DB_MAX_OVERFLOW` connections; the
jobs process takes one more for its advisory lock. Keep `(api workers + 1) × (size + overflow) + 1`
under Postgres `max_connections` minus about 10. With the defaults (5 + 2), two API workers and the
jobs process use at most 22 connections. There is no sync engine: code written for a sync session
(the outbox, notifications, rewards, the jobs) runs through `AsyncSession.run_sync`.

Every connection carries `statement_timeout` (15 s; 120 s for the jobs process),
`lock_timeout` (5 s) and `idle_in_transaction_session_timeout` (30 s). A cancelled statement
answers 503 and a lock that could not be taken answers 409, so clients retry instead of seeing a
500. On SIGTERM the API gives requests in flight 20 s to finish.

## Roles and scope

`citizen < worker < ward_admin < taluka_admin < district_admin < admin`

Admins below `admin` only see and change data in their own district, taluka or ward. The scope
helpers in `app/core/deps.py` fail closed: an admin with no scope assigned sees nothing.

## Configuration

Every setting is in [.env.example](.env.example) with a comment. The ones that matter first:

| Setting | Notes |
|---|---|
| `SECRET_KEY` | Signs tokens; startup refuses a placeholder |
| `AUTH_COOKIE_SECURE`, `AUTH_COOKIE_SAMESITE`, `AUTH_COOKIE_DOMAIN` | Sign-in cookies for the admin console (`X-Auth-Mode: cookie`): Secure by default in production, `lax` by default; `none` needs Secure cookies. The console's origin must be in `CORS_ORIGINS` |
| `ENVIRONMENT` | `development` or `production`. Production refuses unsafe settings at startup |
| `SMS_BACKEND`, `EMAIL_BACKEND`, `PUSH_BACKEND`, `AADHAAR_BACKEND`, `GOOGLE_AUTH_BACKEND` | `console` locally, the real provider in production |
| `STORAGE_BACKEND` | `local` (writes to `uploads/`, served at `/uploads` only on signed links valid to the end of the next day) or `cloudinary` |
| `GEMINI_API_KEY` | Only the AI features need it; without it they answer empty or "unavailable" |
| `GEMINI_*_MODEL`, `AI_MONTHLY_BUDGET_USD` | Which Gemini model each task uses, and the monthly spending cap (calls stop when it is reached) |
| `AI_CHAT_TURNS_PER_USER_PER_DAY` | Chat turns per signed-in user per day on `/api/v1/chat` (default 30) |
| `AI_TRANSCRIPTIONS_PER_USER_PER_DAY` | Voice notes per signed-in user per day on `/api/v1/ai/transcriptions` (default 10) |
| `AI_WARD_DIGEST_ENABLED` | The written weekly ward digest for admins (`/api/v1/admin/insights/ward-digest`; default true; its numbers stay when false) |
| `AI_REPORT_ASSIST_ENABLED`, `AI_REPORT_ASSISTS_PER_USER_PER_DAY` | Draft reports from a photo, voice note or text (`/api/v1/ai/report-assist`; default true, 20 per user per day; "unavailable" when false or without a key) |
| `AI_RESOLUTION_CHECK_ENABLED` | Compare a resolution's after-photo with the before-photo on `GEMINI_SMART_MODEL` (default true); a mismatch goes to admin review; when false the after-photo is checked alone |
| `AI_MODERATION_ENABLED` | The jobs process reads new comments and issue descriptions; abuse and spam become AI flags in the admins' moderation queue (default true; nothing is hidden) |
| `AI_TRANSLATION_ENABLED` | Workers and admins can read an issue's description and comments translated (`/api/v1/ai/issues/{issue_id}/translation`; default true; originals unchanged) |
| `AI_SEMANTIC_DUPLICATES_ENABLED` | A report meaning the same as one within 50 m and 48 h, of any type, is marked its duplicate (`GEMINI_EMBEDDING_MODEL`; default true) |
| `AI_WORKER_SUGGESTION_EXPLANATION_ENABLED` | A written explanation of the worker suggestions when an admin asks (`?explain=true`; default true; the ranking itself is always in code) |
| `AI_SLA_RISK_ENABLED` | The written explanation of the SLA-risk list (`/api/v1/admin/insights/sla-risks`; default true; the list stays when false) |
| `RUN_BACKGROUND_JOBS` | `false` for the API; `make run-jobs` runs the jobs process |
| `GEOCODING_BACKEND` | `nominatim` (default; cached 30 days, one request a second across workers) or `console` offline |
| `EXTRA_CA_BUNDLE_PATH` | Development only: a TLS-inspecting firewall's CA, so outbound calls work behind it (see RUN-LOCALLY.md); refused in production |
| `REDIS_URL` | Shared rate limits for every API worker and a 60 s read cache; optional locally (one bucket per process, no cache) |
| `FORWARDED_ALLOW_IPS` | Behind a proxy, the proxy's address, so rate limits see the real client |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_*_TIMEOUT_MS` | Pool size per engine and database timeouts; see "Database connections and timeouts" |

Never expose a server running `GOOGLE_AUTH_BACKEND=console` (it accepts any Google token) or
`OTP_ECHO_IN_RESPONSE=true` beyond your own machine.

## Status and recent changes

The production-readiness roadmap (P1 tooling → P6 cutover) and its checklist live in
[docs/PRODUCTION-READINESS.md](docs/PRODUCTION-READINESS.md). Every branch adds one line here when
it merges, newest first.

| PR | Branch | What changed |
|---|---|---|
| #106 | `fix/build6-issue-flows` | Build 6 fixes: a report with no ward within 10 km is refused (422) and `confirmed_not_duplicate` files a "different problem" as its own routed issue; the reporter is told when a worker gets their issue; "can proceed" clears a block, and block replies and rejection reasons are staff-only internal comments; dispute decisions carry the admin's note and issues show `latest_dispute`; reopening clears the rating; pushes carry `issue_id`/`action_type`; custom issue types can be unapproved, renamed and deleted; ward and taluka announcements stay in their place; the admin CSV export takes the list's filters; `GET /api/v1/admin/issues/{issue_id}` |
| #105 | `fix/build6-safety-jobs-sentry` | Build 6 fixes: `seed_demo.py` refuses unless `ENVIRONMENT=development`; deleted issues no longer escalate; dead `create_admin.py` removed; the read transaction ends before every Gemini call (`end_read_transaction`), so slow AI no longer breaks the request after its response; Sentry's Google GenAI integration off, a busy Gemini gives chat a 503 "busy" reply, and expected 503s log at WARNING; SLA compliance counts resolved issues (`open_on_track` / `open_overdue` apart); first-report and first-resolution bonuses paid; ward health weighs open work by SLA (one fresh report no longer turns a ward red); worker report counts rejections; notifications name the issue type in words; timeline steps use their own times (new `issues.started_at`, an `unblocked` step); invited workers listed under `pending_invite` with their ward name |
| #104 | `fix/build6-auth-people` | Build 6 fixes: sub-admins get a vouched email (required while codes go by email) and a removed admin can be reactivated; message recipients up the chain and down the area for every admin role, enforced on send; override grants and audit log show names; changing the password keeps the caller signed in with new tokens and an account with none can set its first (`/me` says whether it has one); `verify-reset-code` checks a reset code without using it; `errors[].code` and `phone_change_enabled` in meta; needs-a-worker, SOS and reopened alerts reach every admin over the ward |
| #102 | `feat/gram-panchayat-wards` | Rural talukas get wards: 14,607 gram panchayats from LGD's PRI report (`build_lgd_locations.py --panchayats`), 16,034 wards in all; a taluka with no LGD ward gets one "(whole taluka)" ward; Godhra and Porbandar wards moved to their City talukas |
| #100 | `feat/official-gujarat-locations` | `scripts/locations_gujarat.csv` is now official Local Government Directory data (34 districts, 310 talukas, every urban ward) built by `scripts/build_lgd_locations.py`; `seed_locations.py` accepts talukas with no wards; `seed_demo.py` import fixed; DEPLOY.md section 10 |
| #98 | `fix/account-deletion-complete` | Deleting an account also deletes the profile photo file; `scripts/delete_account.py` runs the same deletion for requests sent by email (DEPLOY.md section 9); the Play privacy pages now live on the website |
| #96 | `fix/release-lock` | One release at a time on the server: `ssh-release.sh` and `release.sh` take `deploy/.release.lock` with `flock` (from before the tag checkout until the release ends), so two approved releases can no longer overwrite each other's recorded versions |
| #94 | `feat/email-templates-v2` | Sign-in code, worker invitation and contact-form emails redesigned to Civic Seva 2.0 (brand header, digit boxes for the code, soft notice boxes, reply button on contact mail); every email now says "Civic Seva"; new layout tests |
| #92 | `fix/offsite-backup-restricted-key` | Off-server backups work with a Backblaze key limited to one bucket: rclone no longer tries to create the bucket (`no_check_bucket`), which such a key may not do; env template notes the bucket lifecycle setting |
| #90 | `chore/production-branch` | Branches: `main` renamed to `production` (what is live) and `development` made the default; both protected (pull requests only, CI must pass, no force-push or deletion, admins included); CI runs on both; releases are a pull request `development` → `production`, then a `vX.Y.Z` tag |
| #89 | `feat/public-contact-form` | The public website's contact form: `POST /api/v1/public/contact` (5 an hour per address, honeypot for bots) emails the message to `SUPPORT_EMAIL` with the visitor as Reply-To; Caddy serves the website at the bare domain (`SITE_DOMAIN`, `www.` redirects) with a strict content security policy, and its origin is in `CORS_ORIGINS` |
| #88 | `fix/ci-test-tooling-check` | The CI check that the production image carries no test tools could never fail (a `!` line does not trip errexit); it now fails on pytest, ruff or mypy |
| #87 | `build/release-pipeline` | Tag-based releases: images built by the Release workflow and pushed to GHCR, deploy after approval through a restricted SSH command, `deploy/release.sh` with health check and automatic rollback, `deploy/compose.sh`; Postgres sized for an 8 GB Hostinger server; backups to Backblaze B2 and email through Brevo; runbook rewritten for Hostinger |
| #85 | `build/production-deploy` | One-server production deploy in `deploy/`: compose override (API on loopback, Caddy HTTPS, admin console, off-server backup copy), production settings template, nightly backup script and the runbook |
| #86 | `fix/account-deletion-erases-personal-data` | Deleting an account also erases the name, phone, email, Google link, Aadhaar hash, password and photo on it, so the person is no longer identifiable and the number can open a new account (Google Play and DPDP) |
| #84 | `fix/issue-ward-from-pin` | A report with no ward picked is filed in the ward nearest its pin (10 km); the reporter's home ward is never copied onto it, so the ward name and link always agree |
| #83 | `fix/relative-photo-links` | Local photo links are paths (`/uploads/...`), signed without an address, so the phone and the admin console both load them; `PUBLIC_BASE_URL` removed; removing a photo accepts the link the API gave out |
| #82 | `chore/final-cleanup` | Legacy routes, the sync engine and `psycopg2` removed (one asyncpg engine; sync code runs through `run_sync`); PATCH assignment follows the assign rule; worker stats say online/available; mypy legacy list empty |
| #81 | `refactor/rename-leftover-modules` | Geofence limit in `app/constants/geo.py`, the overlap test in `geo_math`; `pool_monitor` is `pool_health_service` |
| #80 | `docs/rewrite-stale-docs` | docs/OVERVIEW, QUICK-REFERENCE, POSTMAN-SETUP and SECURITY rewritten from the code |
| #79 | `chore/raise-coverage-floor` | Coverage floor 45% → 75% (measured 78.6%) |
| #78 | `chore/dev-cors-origins` | `.env.example` lists the local console origins instead of `*`, which refuses the console's sign-in cookies; RUN-LOCALLY explains it |
| #77 | `chore/k6-load-test` | k6 load test in `scripts/loadtest/` (one seeded citizen per virtual user, targets as thresholds); `make loadtest-smoke` runs 20 users against a throwaway API and database |
| #76 | `feat/admin-cookie-auth` | The admin console can sign in with httpOnly cookies (`X-Auth-Mode: cookie`); cookie writes need `X-CSRF-Token`; mobile keeps bearer tokens; `AUTH_COOKIE_*` settings |
| #75 | `feat/signed-upload-urls` | Local photos are served at `/uploads` only on signed links (HMAC, valid to the end of the next day); stored URLs and Cloudinary links unchanged |
| #74 | `feat/refresh-token-reuse-detection` | A rotated refresh token reused after 30 s ends every session of its user (migration `p4e5f6a7b8`, `refresh_tokens.rotated_at`); within the grace or after sign-out it is only refused |
| #73 | `chore/dependency-upgrades` | fastapi 0.165, SQLAlchemy 2.1, uvicorn 0.55, pydantic 2.14, pytest-cov 7, anyio 4.16; the sync engine and Alembic pin psycopg2 (`build_sync_database_url`) |
| #72 | `chore/log-and-sentry-hardening` | sentry-sdk 3 (`data_collection`), breadcrumbs only from WARNING, every logger masks phone, Aadhaar and email numbers, `X-Request-ID` checked, CORS headers on 413 and 429 |
| #71 | `refactor/pyjwt-argon2` | Tokens on PyJWT and passwords on argon2-cffi (python-jose and passlib gone); stored hashes still verify and are redone at the next password sign-in; no accepted audit findings left |
| #70 | `chore/remove-unused-dependencies` | Removed `requests`, and the dev tools `factory-boy`, `faker` and `pytest-mock`, which nothing imported |
| #69 | `feat/v1-ai-suggestion-explanation` | A written explanation of the worker suggestions (`?explain=true`, `AI_WORKER_SUGGESTION_EXPLANATION_ENABLED`); workers named #1, #2, never by name; the ranking stays in code. Wave 11 AI features done |
| #68 | `feat/v1-ai-semantic-duplicates` | Duplicates by meaning (`AI_SEMANTIC_DUPLICATES_ENABLED`, migration `o3d4e5f6a7`): a report embedded and compared with originals of any type within 50 m and 48 h; similar enough marks it a duplicate |
| #67 | `feat/v1-ai-translation` | Translation for workers and admins (`/api/v1/ai/issues/{issue_id}/translation`, `AI_TRANSLATION_ENABLED`): the description and readable comments in en, hi or gu, cached by content; originals unchanged |
| #66 | `feat/v1-ai-moderation` | AI moderation (`AI_MODERATION_ENABLED`, migration `n2c3d4e5f6`): the jobs process reads new comments and descriptions; abuse and spam become `source: "ai"` flags in the admins' queue; nothing is hidden |
| #65 | `feat/v1-ai-resolution-check` | The resolution check compares the after-photo with the before-photo (`AI_RESOLUTION_CHECK_ENABLED`); another place or an unfixed problem goes to admin review and the resolution stands |
| #64 | `feat/v1-ai-report-assist` | Report assist: `POST /api/v1/ai/report-assist` drafts a report (category, severity, description in en, hi or gu) from a photo, voice note or text; nothing is filed; behind `AI_REPORT_ASSIST_ENABLED`, 20 per user per day |
| #63 | `feat/sentry-setup` | Sentry for both processes and without personal data: one `init_sentry` in `app/core/sentry.py`, now also called by the jobs process (before, only the API reported); no local variables, request bodies, cookies, query strings, client addresses or non-plain headers, query strings stripped from breadcrumbs and HTTP spans, phone/code/Aadhaar/token field names scrubbed; events tagged with the process |
| #62 | `feat/v1-sync` | Offline sync through the online services (`/api/v1/sync`); fixes: any timestamp was accepted (a report could be backdated years), anyone could set a location, a deleted task could be accepted, an older fix overwrote a newer one. P4 domain moves are complete |
| #61 | `feat/v1-public-setup-health` | Public, setup and health on the async session (`/api/v1/public`, `/api/v1/setup`, `app/api/health_routes.py`); fixes: setup stored a bare phone the first admin could never sign in with and two parallel calls could create two admins, the integrity report always read "degraded", the public map accepted a negative radius, readiness blocked the event loop |
| #60 | `feat/v1-admin-map-moderation` | Flag moderation, the heatmap, the time machine and the SOS banner on `/api/v1/admin`; fixes: the SOS banner answered 500 whenever an SOS was active, an unknown flag status or malformed date answered 500, the heatmap and time machine had no limit. `app/routes/admin.py` now holds only legacy adapters |
| #59 | `feat/google-sign-in` | Google sign-in ready for the app and the admin console: an existing account is joined by email only when Civic confirmed that address (new `users.email_verified_at`, set by an email-only code, a Google-created account or a worker invitation, cleared when the user edits their email; existing admin emails backfilled), so typing someone's address on your profile no longer captures their Google sign-ins; `create_account: false` for the admin console refuses unknown Google accounts with 401 instead of creating a citizen; an account tied to another Google account is a 409; `GOOGLE_IOS_CLIENT_ID` accepted as a second audience; token claims and emails no longer logged |
| #58 | `feat/v1-admin-issue-operations` | Bulk actions, the auto-assign sweep, CSV export and squads on `/api/v1/admin/issues`; fixes: bulk assign took a worker from anywhere and reopened resolved or deleted issues, the sweep answered 500 on every call, exported cells could run as spreadsheet formulas, squad assistants were never checked. Legacy `/admin/issues/bulk`, `/auto-assign-open`, `/export` and `/admin/squads` are adapters |
| #57 | `feat/v1-admin-geofences` | Geofences and geofence broadcasts on `/api/v1/admin`; fixes: an ad-hoc broadcast reached people outside the admin's area, it committed once per recipient, its title and body were unbounded, moving or resizing a zone skipped the overlap check, a scoped admin with no area created a zone they could not see. Legacy `/admin/geofences*` and `/admin/notifications/geofence` are adapters |
| #56 | `fix/aadhaar-kyc-ready` | Aadhaar sign-in ready for a real provider: the send-otp transaction is signed to its Aadhaar number (before, a code for your own Aadhaar plus someone else's number signed in to their account with Surepass); a number Surepass rejects is a 400, not a 500; a bad key, outage or non-JSON answer is a 503, not "wrong code"; provider response bodies are no longer logged; the unused `AADHAR_KYC_PROVIDER` setting removed (`AADHAAR_BACKEND` picks the provider) |
| #55 | `fix/tests-pin-otp-delivery` | The test suite pins `OTP_DELIVERY=sms`, so a developer's `.env` with `OTP_DELIVERY=email` no longer fails the phone-code tests locally |
| #54 | `feat/v1-admin-messages-announcements` | Admin messages and announcements on `/api/v1/admin`; fixes: an admin could post to any ward, taluka or district, an announcement with no place was pushed to every citizen in the state, a district admin did not see their district's ward announcements, message type and urgency took any text |
| #53 | `feat/v1-admin-overrides` | Override grants take effect: the scope checks allow a sub-admin's live grants (a ward, taluka or district, until expiry or revocation) beside their own area; grants and revocations on `/api/v1/admin/overrides` are validated and audited; before, grants were stored and listed but never read |
| #52 | `feat/v1-admin-people` | Citizens, admin accounts, role changes and user deletion on `/api/v1/admin`; fixes: a new sub-admin's place was never checked (a district admin could create a taluka admin in another district), deleting a user compared the wrong place column, deactivating a citizen left them signed in, a role change left a worker's tasks assigned, a citizen's "resolved" skipped closed issues; the sync `revoke_all_user_tokens` removed |
| #51 | `feat/v1-admin-workers` | Worker management on `/api/v1/admin/workers` (list, invite, edit, deactivate, locations, profile, report) and worker suggestions for an issue, ranked by availability, shift, distance and workload with their reasons; fixes: an edit that deactivated left the worker signed in, a duplicate phone or email in a race answered 500, finished work counted only "resolved" and included deleted issues, the map showed unnamed workers by phone |
| #50 | `feat/otp-email-delivery` | Sign-in and password-reset codes by email while MSG91's DLT registration is pending (`OTP_DELIVERY` = sms, email or both; one decision in `otp_delivery_service`; phone changes stay SMS-only); a Civic-styled code email sharing the invitation's layout; MSG91 fixed: status texts were sent as free text through the OTP template's ID and now go as DLT template variables through one flow per language (`MSG91_STATUS_FLOW_ID_EN/HI/GU`), 200 answers are checked for success in the body, phone numbers masked in SMS logs |
| #49 | `feat/v1-admin-dashboard-analytics` | Admin dashboard, analytics and insights on `/api/v1/admin`, and two AI features behind settings: a weekly ward digest and an explained SLA-risk list; fixes: the dashboard counted deleted issues, skipped closed ones in "resolved today" and counted online workers across the state, the charts loaded every issue into Python by UTC day, the written summary was cached per process |
| #48 | `feat/v1-admin-dashboard-issues` | The admin issue list and actions on `/api/v1/admin/issues` (assign, escalate, delete, unblock, reply to a block, bulk unblock) and `/api/v1/admin/me/scope`; fixes: two assignment rules (assign ignored workers who turned the issue down; both pulled resolved issues back to assigned), deleted issues changed by admins, unblock and block replies answering 500 after saving, the bulk unblock telling no worker, `/me/scope` loading every place in the state |
| #47 | `fix/local-photo-storage` | Local photo storage (the `uploads_data` volume) checked end to end: a stored photo's extension and served Content-Type follow its real type (a PNG was saved as `.jpg`), a client's filename can no longer shape the stored path, and every backup now archives the photos beside the database dump (verified, pruned, restore steps in RESTORE.md) |
| #46 | `feat/v1-notifications-announcements` | Notification inbox, ward subscriptions and citizen announcements on `/api/v1`; push tokens cleared on sign-out, on ending every session, on deactivation, on a shared phone and when Firebase retires them (B23); migration `l0a1b2c3d4` indexes the inbox and `users.fcm_token`; fixes: subscribers never told of new issues, the subscription limit raced, citizens saw only state-wide announcements, the "needs a worker" admin alert never saved |
| #45 | `fix/smtp-email` | Worker invitation email sent properly over SMTP: STARTTLS once on 587, TLS on 465, a 20 s timeout, standard MIME with Date and Message-ID, escaped HTML, a named sender; redesigned in the Civic console look (logo mark, token colours, steps, deadline); phone numbers no longer logged; tested against Gmail |
| #44 | `feat/v1-rewards-leaderboard` | One leaderboard on the reward ledger for every board, and rewards on `/api/v1/rewards`; points are taken back when a reopen or an accepted dispute undoes a resolution; migration `k9f0a1b2c3` pays past PATCH resolutions; fixes: three meanings of points and four of completed (B21), ranks restarting on page 2, a windowed level, the app's page size ignored, phone numbers shown for unnamed workers, a weekly streak for workers who did no work |
| #43 | `feat/v1-worker-profile-complaints` | Worker availability, location and shifts on `/api/v1/workers/me`; complaints on `/api/v1/worker-complaints` and `/api/v1/admin/worker-complaints`; fixes: night shifts refused and never matched by routing, a day off counted as on shift, a double shift save answering 500, complaints against any worker with no issue, state-wide complaint alerts, unscoped complaint counts, photos uploaded on the event loop without a limit, decided complaints decided again |
| #42 | `build/greenlet-on-apple-silicon` | `greenlet` is a direct dependency, so `/api/v1` and the async tests work on Apple Silicon; heavy `make` targets skip `ionice` where it does not exist |
| #41 | `feat/v1-worker-tasks` | A worker's tasks on `/api/v1/workers/me` (list, history, stats, accept, reject, block, resolve); one resolution path for PATCH and the task route; fixes: deleted issues listed and changed as tasks, PATCH resolutions paid no points, escalation, blocked-task and poor-resolution alerts skipped the admins over the issue, parallel auto-assignments overfilling a worker |
| #40 | `docs/roadmap-ticks` | Roadmap: finished items ticked; the remaining domains move before the AI features |
| #39 | `feat/v1-disputes-surveys-custom-types` | Disputes, surveys and custom issue types on `/api/v1` with the first admin routes; fixes: disputes on unresolved issues and by the super admin, duplicate disputes, state-wide alerts, rejection without a resolution time, survey race 500 and citizen ids in admin stats, any admin approving types, a new custom label failing the report |
| #38 | `feat/v1-issue-votes-bookmarks-flags` | Upvotes, bookmarks and flags on `/api/v1`; `user_bookmarked` on issues; fixes: bookmark race 500, repeated and misattributed flags, upvotes on deleted issues, escalation alerting only the state admin, comment notifications that never sent |
| #37 | `feat/v1-issue-comments` | Issue comments on `/api/v1`; fixes: citizens could not read comments on issues they can see, internal notes counted for citizens, comments on deleted issues, scoped admins could not delete |
| #36 | `fix/local-tls-interception` | `EXTRA_CA_BUNDLE_PATH` lets a development machine behind a TLS-inspecting firewall reach Nominatim; refused in production |
| #35 | `feat/v1-geocoding` | `/api/v1/locations/geocode` and `/reverse-geocode`: cached 30 days, one Nominatim call a second across workers, failures never cached |
| #34 | `feat/v1-transcription-gemini` | `/api/v1/ai/transcriptions` on Gemini (format read from the bytes, en/hi/gu only, 10 a day); Whisper and `OPENAI_API_KEY` removed |
| #33 | `feat/v1-chat-gemini-agent` | `/api/v1/chat` on Gemini function calling over the scoped lookups (at most 4 rounds); insight summary on Gemini; LangChain, Groq and their settings removed |
| #32 | `refactor/gemini-client` | One Gemini client (async, retries, structured output, monthly budget, cost ledger); photo AI moved off the shut-down `gemini-2.5-flash` |
| #31 | `perf/indexes-and-bounds` | Indexes for the hot reads and trigram search; nearby returns the 200 closest; SLA lists capped; unique place keys |
| #30 | `feat/idempotency-keys` | `Idempotency-Key` honoured on `/api/v1` writes: a retried request gets the first response instead of running twice |
| #29 | `feat/redis-limits-cache` | Rate limits in Redis, shared by every worker and keyed by user; ward health and the public leaderboard cached for 60 s |
| #28 | `fix/fanout-and-escalation-scope` | Announcements reach every citizen in their area once, even after a retry; escalations alert only the issue's own area |
| #27 | `feat/outbox` | Push notifications and status SMS are queued in an outbox and delivered by the jobs process, never inside a request |
| #26 | `chore/no-deprecated-code` | Deprecated Pydantic and SQLAlchemy APIs replaced; a deprecation raised from our code now fails the tests |
| #25 | `feat/db-timeouts-pools-shutdown` | Statement, lock and idle-transaction timeouts (503/409 instead of 500); graceful shutdown; jobs run at start and no longer leak their lock |
| #24 | `fix/issue-write-races` | Issue writes take a row lock (409 on timeout); parallel photos all kept; reclaim skips locked rows; side effects cannot fail a saved report; daily limit locked, from local midnight |
| #23 | `fix/worker-assignment-scope` | Workers are assigned, routed and created only inside the admin's or issue's area; migration fills workers' taluka and district from their ward |
| #22 | `fix/issue-privacy-and-conflicts` | A nameless worker's phone no longer shows on issues; ratings wait for a resolved issue; raced duplicates return 409 |
| #21 | `fix/otp-attempt-race` | A stale wrong OTP guess can no longer revive a used code; parallel sends give one code |
| #20 | `refactor/file-names-moved-domains` | Files of the moved domains named by role (`*_routes`, `*_schemas`, `*_model`, `*_client`); renames only |
| #19 | `chore/node24-ci-roadmap` | CI actions on their Node 24 releases with Dependabot; docs renamed to UPPER-KEBAB-CASE; roadmap v2 recorded |
| #18 | `feat/v1-issues-writes` | Issue writes on `/api/v1`; fixes: resolved_at never set by PATCH, any user assignable as worker, out-of-scope reopen, deleted duplicates |
| #17 | `feat/v1-issues-reads` | Issue reads on `/api/v1`; ward health as one formula; fixes: issue list and SLA views ignored admin scope, urgent filter |
| #16 | `fix/phone-change-needs-code` | A profile edit can no longer set a new phone number; only the code-verified change can |
| #15 | `feat/v1-auth` | `/api/v1/auth` and `/api/v1/me` on async services; fixes: tokens after a reset, Google email linking, export timestamp |
| #14 | `docs/readme` | README rewritten to match the code; CLAUDE.md rule 10 keeps it current |
| #13 | `feat/v1-locations` | `/api/v1/locations` on an async service and repository; geocoding moved to `app/integrations`; legacy `/locations` became adapters |
| #12 | `refactor/create-app` | The app is built in a `create_app()` factory |
| #11 | `refactor/jobs-package` | Background jobs moved out of `main.py` into `app/jobs/` |
| #10 | `feat/async-database` | Async engine and session, `BaseRepository`, async test fixtures |
| #9 | `feat/api-v1-foundation` | The `/api/v1` router, response envelope, pagination and StrEnums |
| #8 | `refactor/geo-math` | One `geo_math` module instead of seven distance functions |
| #7 | `fix/upload-hardening` | Uploads must be real images; the body size cap holds while streaming |
| #6 | `fix/secret-scan-false-positives` | Allow-listed three secret-scan false positives |
| #5 | `feat/otp-hardening` | One-time codes stored hashed, bound to a purpose, limited to 5 attempts |
| #4 | `fix/api-contract-gaps` | Admin issue search, complaint worker names, jobs off by default in the API |
| #3 | `fix/scope-holes` | Five issue reads that skipped the admin scope check |
| #2 | `fix/api-500s` | List endpoints that answered 500, and a search scope hole |
| #1 | `build/uv-makefile-tooling` | uv, the Makefile and CI |

## Contributing

- Branch off `development`; one small pull request per change. Commit subjects follow
  Conventional Commits (`feat:`, `fix:`, `refactor:`, `docs:`, ...).
- Every model change ships with a migration; `make check` must pass before a PR is opened.
- Every branch updates this README for what it changes and adds its line to the table above.
- The rules for working in this repo, including for AI assistants, are in [CLAUDE.md](CLAUDE.md).
