# CLAUDE.md: civic-backend

Rules for working in this repo. They apply to every new edit and every new file; code that breaks
a rule is fixed when it is touched. If a rule is unclear or blocks a task, ask instead of working
around it. Keep this file true: when a change makes something here wrong, fix it in the same change.

## 1. Overview

FastAPI backend for the Civic issue platform: citizens report local issues, workers resolve them,
and a hierarchy of admins (state, district, taluka, ward) manages both. Clients are the Next.js
admin console and the Expo mobile app in `civic-frontend`.

Stack: Python 3.13, FastAPI, SQLAlchemy 2 (sync today, moving to async), Alembic, PostgreSQL 16,
Redis (rate limits and a short read cache, `app/integrations/cache`), slowapi, Sentry, Gemini (`google-genai`). Dependencies are managed with uv: names only in
`pyproject.toml`, exact versions in `uv.lock`, never `pip install`.

Two processes run the same code: `api` serves HTTP with `RUN_BACKGROUND_JOBS=false`, and `jobs`
(`python -m app.jobs`) runs the hourly loop.

The repo is in the middle of a planned restructure. The roadmap and its checklist live in
[docs/PRODUCTION-READINESS.md](docs/PRODUCTION-READINESS.md). Section 4 describes the code as it
is now; section 5 describes where new code goes.

## 2. Commands

```bash
make help              # every target, with a one-line description
make install           # .venv from uv.lock (Python 3.13 + dev tools) and the git hooks
cp .env.example .env   # then set SECRET_KEY: openssl rand -hex 32
make migrate           # starts the dev Postgres (127.0.0.1:5434) and applies migrations
make seed              # districts, talukas, wards; safe to re-run
make run               # API with auto-reload on 127.0.0.1:8000 (jobs off)
make run-jobs          # the background jobs process, in a second terminal
make test              # all tests + coverage floor, against the throwaway Postgres on 5435
make test-fast         # stop at the first failure, no coverage
make lint / format / typecheck
make migration m="add issue index"   # autogenerate a migration (ask before any schema change)
make check             # everything CI runs: lint, types, tests, migrations, audit, lock check
make loadtest-smoke    # k6 (Docker), 20 users against a throwaway API on 8100 and DB on 5435
make add pkg=<name> [group=dev]      # add a dependency by name (ask first)
```

Full local setup, seeding an admin, and signing in without SMS: [RUN-LOCALLY.md](RUN-LOCALLY.md).
Backups and restore: [RESTORE.md](RESTORE.md), `scripts/backup.sh`.

## 3. Rules for Claude

1. **Never commit or push unless the user asks.** Approval for one commit does not cover the next.
2. **Commits and PRs carry no attribution:** no `Co-Authored-By:`, no "Generated with Claude Code".
   Subjects use Conventional Commits (`feat`, `fix`, `refactor`, `docs`, `test`, `build`, `ci`,
   `chore`, `perf`), the body is bullet points, and commits are small. Work happens on feature
   branches off `development`.
3. **Ask before:** adding or removing a dependency, any schema change or migration, changing
   `app/core/*` or `app/database.py`, changing the public API contract, or adding a top-level folder.
4. Change only what the task needs. No unrelated refactors or reformatting.
5. Follow existing patterns before inventing new ones; when a convention changes, update this file.
6. **When something is removed, remove everything only it used** in the same change: routes,
   schemas, services, helpers, constants, settings (plus their `.env.example` keys, and tell the user
   which keys to drop from `.env`), tests and doc references. Then grep for the removed names.
7. After changes run lint and the affected tests, and report the results honestly, failures included.
8. **The user's PC must never hang.** Run heavy commands (installs, builds, test suites, Docker
   builds) one at a time under `nice -n 19` (plus `ionice -c3` on Linux; macOS has no
   ionice). Never run several in parallel.
9. Work only the user can do (cloud consoles, keys, accounts) goes into a numbered task file in
   `~/civic-tasks-for-me/`. Never read secrets from email or type them into web forms.
10. **Every branch updates `README.md`** so a reader can understand the repo as it is after the
    merge: fix any section the change makes wrong (layout, commands, settings, the list of domains
    on `/api/v1`) and add one line for the branch to the "Status and recent changes" table
    (PR number, branch name, what changed). A PR without its README line is not finished.

## 4. Architecture (current)

```
app/main.py          app, middleware, exception handlers, router registration
app/jobs/            one module per job + job_runner.py (the hourly loop); python -m app.jobs
app/constants/sla.py SLA_HOURS_BY_PRIORITY: the one SLA definition
app/routes/          15 routers; admin.py holds only legacy adapters over the /api/v1/admin services
app/services/        business logic mixed with integrations (sms, email, push, aadhaar, storage, AI)
app/models/          24 SQLAlchemy models, all registered in app/models/__init__.py
app/schemas/         6 modules; ~30 more Pydantic models are still defined inside route files
app/core/            config, deps (auth + scope), security, exceptions, logger, rate_limit, time
app/database.py      engine, SessionLocal, get_db, Base
app/core/database.py   async engine, AsyncSessionLocal, get_async_session (for /api/v1 code);
                       build_sync_database_url pins psycopg2 for the sync engine and Alembic
app/repositories/      BaseRepository (find_by_id, list_page) + <domain>_repository.py; never commit
app/utils/geo_math.py  haversine_km / haversine_meters / bounding_box / is_circle_overlapping: the only distance math
app/api/v1/router.py   the /api/v1 router: /meta + app/api/v1/routes/<domain>_routes.py; errors use the envelope
app/integrations/      third-party clients moved out of services (geocoding, google_auth)
app/constants/enums.py StrEnums for roles, statuses, priorities; new code compares against these
alembic/             migrations (hand-written revision ids)
tests/               pytest on real Postgres; helpers in tests/conftest.py
```

- **Middleware, outermost first:** `log_requests` (request id, kept only when 8-64 plain
  characters, + security headers) → CORS (so 413 and 429 carry its headers) → SlowAPI →
  request size limit → `IdempotencyMiddleware` (`Idempotency-Key` on `/api/v1` writes,
  `app/core/idempotency.py`) → router.
- **Auth:** HS256 JWT access + refresh (`app/core/security.py`), as bearer tokens, or for the
  admin console (`X-Auth-Mode: cookie`) in httpOnly cookies set by `app/api/auth_cookies.py`;
  a write authenticated by the cookie must echo the `civic_csrf` cookie in `X-CSRF-Token`
  (checked in `app/core/deps.py`). Sign-in flows live in
  `app/services/auth_service.py`, tokens in `app/services/token_service.py` (refresh tokens stored
  hashed and rotated, and a rotated one reused after 30 s ends every session; `end_all_sessions` revokes them and bumps `tokens_valid_from`), the account
  itself in `app/services/profile_service.py`. Access tokens carry a fractional `iat`, so a token
  issued right after a cutoff is newer than it. `get_current_user` in `app/core/deps.py` checks
  token type, active user and `tokens_valid_from`; `/api/v1` routes and the moved legacy adapters
  use `get_current_user_async` / `require_role_async`, the same checks on the async session.
- **Roles:** citizen < worker < ward_admin < taluka_admin < district_admin < admin
  (`ROLE_HIERARCHY` in `app/core/deps.py`). Route guards: `require_role(...)`, `require_any_admin`,
  and `require_role_async(UserRole...)` under `/api/v1`.
- **Scope:** `get_admin_scope_filter`, `apply_admin_scope` and `user_scope_filter` in
  `app/core/deps.py` limit admins to their district, taluka or ward. They fail closed with `DENY_ALL`.
  `apply_admin_scope` and `user_scope_filter` also allow the places in an admin's live override
  grants (`admin_overrides`, granted by the super admin; not revoked, not expired); a scope check
  that reads `get_admin_scope_filter` directly must add `granted_ward_ids` itself.
  `user_in_area` matches a user through their ward and taluka as well as their own columns, because
  workers often have only a ward recorded; assigning or routing a worker always goes through it.
- **Login paths:** phone OTP, password, Google, Aadhaar, worker invitation.
- **Integrations** have a real backend and a `console` backend that logs instead of sending
  (`SMS_BACKEND`, `EMAIL_BACKEND`, `PUSH_BACKEND`, `AADHAAR_BACKEND`, `GOOGLE_AUTH_BACKEND`).
- **Storage:** `STORAGE_BACKEND=local` writes to `uploads/` and serves it at `/uploads` only on
  signed links (`app/utils/signed_uploads.py`; photo fields in responses use `SignedUploadUrls`);
  `cloudinary` is the alternative.
- **AI:** Gemini is the only provider. Every call goes through `app/integrations/ai/gemini_client.py`
  (`generate_structured` and `generate`: async, timeout, retries on 429/5xx, monthly budget, token
  and cost ledger in `ai_usage_events`); prompts live in `app/integrations/ai/prompts.py`. Photo
  classification and verification (the after-photo compared with the before-photo, read back
  with `storage.read_stored_image`) are in `app/services/issue_ai_service.py`, voice notes in
  `transcription_service.py` (format from the bytes, `app/utils/audio_type.py`), the admin insight
  summary and the worker-suggestion write-up in `insight_ai_service.py`, draft reports from a photo, voice note or text in
  `report_assist_service.py` (nothing is filed), translations of an issue's words for workers and
  admins in `translation_service.py` (the original stays), duplicates by meaning in
  `semantic_duplicate_service.py` (embeddings in `issues.description_embedding`, cosine in
  `app/utils/vector_math.py`). The chat assistant (`chat_service.py`) runs a manual
  function-calling loop (at most 4 rounds of 4 lookups) over the typed, scope-checked lookups in
  `chat_tool_service.py`, closed over the signed-in user. User text goes through
  `redact_personal_numbers` (`app/utils/pii_redaction.py`) before any model sees it. There is no
  raw SQL tool.

## 5. Target architecture (new code goes here)

Decided 2026-12-03: full async SQLAlchemy with asyncpg, every route under `/api/v1`, one response
envelope. Domains move one PR at a time; the old unversioned paths stay as thin adapters until the
final cutover.

```
app/main.py               create_app() factory only
app/api/health_routes.py  /health/live, /health/ready (unversioned, no envelope)
app/api/v1/router.py      mounts every v1 router in the required order
app/api/v1/routes/        <domain>_routes.py; admin endpoints in app/api/v1/routes/admin/<domain>_routes.py
app/schemas/              <domain>_schemas.py; api_response_schemas.py holds ApiResponse[T], PageResponse[T]
app/services/             <domain>_service.py: business logic, owns the transaction
app/repositories/         <domain>_repository.py: async select() queries, never commit
app/integrations/         sms, email, push, aadhaar, google_auth, storage, geocoding, ai
app/jobs/                 one file per job + job_runner.py
app/constants/            enums.py (StrEnum), sla.py, auth.py, uploads.py, geo.py, messages.py
app/utils/                geo_math.py (the only haversine), phone_masking.py
```

- **Import direction:** routes → services → repositories / integrations → core / constants / utils.
  Routes never query the database or call an SDK. Repositories never commit.
- **Envelope:** `{"success", "data", "message", "errors", "request_id"}`; lists put
  `{items, total, page, size}` in `data`. One global handler renders every `CivicException`.
- **One implementation per concept:** leaderboard, ward health, SLA thresholds, scoped issue ids,
  photo validation and issue listing each live in exactly one service. `sync.py` calls the same
  services as the online endpoints. Done so far: issue visibility (`restrict_to_listable_issues` /
  `restrict_to_readable_issues` in `app/services/issue_access_service.py`, for sync queries and async
  selects alike), issue reads (`issue_query_service`), issue writes (`issue_command_service`; it calls
  auto-assignment, notifications and rewards through `session.run_sync` until those domains move), ward health (`ward_health_service`, also
  used by the public leaderboard), issue comments (`comment_service`; `can_read_internal_comments` in
  `issue_access_service`), upvotes, bookmarks and flags (`vote_service`, `bookmark_service`, `flag_service`), disputes,
  surveys and custom issue types (`dispute_service`, `survey_service`, `custom_issue_type_service`), a worker's
  tasks (`worker_task_service`), availability, location and shifts (`worker_service`; shift times in
  `app/utils/shift_schedule.py`, also used by routing), complaints about workers (`worker_complaint_service`), points and every leaderboard
  (`leaderboard_service` on `RewardRepository`; paying and taking back a resolution in `rewards_service`),
  the notification inbox (`notification_inbox_service`), ward subscriptions (`ward_subscription_service`),
  what announcements a reader sees (`announcement_service`), an admin's issue actions, with one rule
  for the assign, reassign and bulk-assign routes (`admin_issue_service.assign_worker` and `act_on_many`; PATCH `assigned_worker_id` still
  checks only an active worker in scope, see the admin 2 roadmap item),
  the admin dashboard, charts, insights, ward digest and SLA-risk list (`admin_insight_service`),
  worker management and worker suggestions for an issue (`admin_worker_service`),
  citizens for admins (`admin_citizen_service`), admin accounts, role changes and user deletion (`admin_account_service`),
  override grants (`admin_override_service`; enforced in the scope helpers),
  admin messages (`admin_message_service`), announcements admins post (`admin_announcement_service`; the place an
  admin targets is checked by `location_service.resolve_place_in_admin_scope`), flag moderation (`admin_flag_service`; AI moderation adds flags with `source` "ai" from the jobs process, `moderation_service`), the admin map: heatmap, time machine and SOS banner
  (`admin_map_service`), squads (`admin_squad_service`), the
  admin CSV export (`issue_export_service`; formula-looking cells are neutralised), the admin auto-assign sweep
  (`auto_assign_waiting_issue` in `issue_command_service`, also used after a reopen), geofences and geofence broadcasts
  (`admin_geofence_service`; recipients limited to the admin's area, queued in one transaction), first-run setup
  (`setup_service`, under an advisory lock), the public leaderboard and map (`public_service`; the leaderboard
  shares `ward_health_service.list_ward_stats`), health probes (`health_service`, `app/api/health_routes.py`), offline sync (`sync_service`: each action
  goes through the online service, claimed in `synced_actions` in the same transaction), resolving an issue (`announce_resolution` in `issue_command_service`: points,
  push, SMS and bookmark alerts, the same for PATCH and the task route) and SLA hours (`sla_hours_for` in `app/constants/sla.py`).
- **Async rules:** `AsyncSession` per request, `expire_on_commit=False`, load relationships with
  `selectinload`, never call blocking code inside `async def` (wrap it in `asyncio.to_thread`;
  bcrypt and the storage and Google clients are blocking). A sync service owned by a domain that
  has not moved yet is called with `await session.run_sync(...)`, never copied into an async twin.
- **Tests for a moved domain** use `async_session` / `async_client` and `make_async_user`: the
  legacy adapters run on the async session, which cannot see rows written through the sync `db`.
- StrEnums back the existing database enums with the same values, so no data migration is needed.

## 6. Invariants (do not break)

- Every issue read by a worker or admin goes through the scope helpers. Never treat an empty scope
  as "no restriction"; scope filters fail closed.
- Phone numbers never appear in base response schemas, nor as a fallback for a missing name.
  `IssueResponse` omits the reporter phone, and only admin variants add it back (`tests/test_issue_reporter_privacy.py`).
- Use `now_utc()` from `app/core/time.py`; never naive datetimes.
- A service that changes an existing issue loads it with `find_live_for_update` (a row lock held
  until commit), never read-then-write without a lock; a lock that times out becomes a 409. Jobs
  that sweep many rows use `FOR UPDATE SKIP LOCKED`.
- Background jobs run only in the `jobs` process. They take a Postgres advisory lock so a second
  runner cannot double-process a cycle and double-award rewards.
- Requests never call Firebase, MSG91 or another push or SMS provider. They queue the message with
  `outbox_service.queue_push` / `queue_sms` (or `notify`, `queue_status_sms`) in their own
  transaction, and the jobs process delivers it (`drain_outbox`). One-time codes are the one
  exception (sign-in and password reset, by SMS or by email under `OTP_DELIVERY`): the user is
  waiting for them. Where a code goes is decided only in `app/services/otp_delivery_service.py`.
- Router order matters: static paths (`/issues/search`, `/issues/nearby`, `/issues/sla/dashboard`)
  must be registered before `/issues/{issue_id}`. Today that means `features` and
  `citizen_features` are included before `issues` in `app/main.py`.
- Exactly one Alembic head, and every model change ships with a migration (`alembic check` in CI).
  Never edit a migration that has been applied or merged.
- `ENVIRONMENT=production` refuses unsafe config at startup (`validate_settings` in
  `app/core/config.py`). Never weaken that check to make something start.
- Uploads go through `upload_image_or_raise` (`app/services/storage.py`).
- A device token (`users.fcm_token`) belongs to one account at a time. Setting it takes it off any
  other account; sign-out, `end_all_sessions` and deactivation clear it; the outbox clears a token
  Firebase retires. Never queue a push for a token without going through the account that holds it.
- Google sign-in joins an existing account by email only when `users.email_verified_at` is set
  (an email-only code was used, Google vouched for a new account, or an admin invited the
  worker). A user who types a new address on their profile clears it. Never link on an
  address the user only typed.
- Sentry is started only by `init_sentry` (`app/core/sentry.py`), in the API and the jobs
  process. It receives no local variables, request bodies, cookies, query strings or client
  addresses, and personal field names are scrubbed. Never loosen those options, and never
  attach a user, phone number, code or token to an event yourself.
- One-time codes are issued and checked only through `app/services/otp_service.py`: stored as an
  HMAC, bound to a purpose, burned after `MAX_ATTEMPTS` wrong guesses, consumed atomically,
  and issued under a per-phone advisory lock so parallel sends give one code.

## 7. Conventions

**Names say what a thing is or does, in full words.**

| Element | Style | Example |
|---|---|---|
| Functions, variables, files | `snake_case` | `assign_issue`, `issue_service.py` |
| Classes, models, schemas | `PascalCase` | `IssueCreateRequest` |
| Constants, enum members | `UPPER_SNAKE_CASE` | `MAX_PHOTOS_PER_ISSUE` |
| Private helpers | `_leading_underscore` | `_build_scope_filter` |

**File names say what role a file plays.** Domain names are singular. Files the framework names
(`alembic/versions/*`, `__init__.py`, `__main__.py`, `conftest.py`) keep their names. Code that has
not moved yet is renamed in its domain's P4 PR; the P6 sweep renames what is left.

| Role | Pattern | Example |
|---|---|---|
| v1 routes | `app/api/v1/routes/<domain>_routes.py` | `issue_routes.py`, `profile_routes.py` (serves `/me`) |
| v1 admin routes | `app/api/v1/routes/admin/<domain>_routes.py` | `admin/worker_routes.py` |
| Service | `app/services/<domain>_service.py`, or `<domain>_query_service.py` / `<domain>_command_service.py` | `issue_access_service.py` |
| Repository | `app/repositories/<domain>_repository.py` | `issue_repository.py` |
| Schemas | `app/schemas/<domain>_schemas.py` | `issue_schemas.py`, `api_response_schemas.py` |
| Model | `app/models/<entity>_model.py` | `issue_model.py` |
| Third-party client | `app/integrations/<area>/<provider>_client.py` | `geocoding/nominatim_client.py` |
| Job | `app/jobs/<job>_job.py`, plus `job_runner.py` | `escalation_job.py` |
| Constants, utils, core | `app/constants/<topic>.py`, `app/utils/<topic>.py`, `app/core/<concern>.py` | `constants/sla.py`, `utils/geo_math.py` |
| Test | `tests/test_<domain>_<topic>.py`; helpers in `tests/support/<topic>.py` | `test_issue_reads.py` |

Markdown docs are named in UPPER-KEBAB-CASE (`docs/PRODUCTION-READINESS.md`, `RUN-LOCALLY.md`).

- **Function prefixes:** `get_` returns one item or raises `ResourceNotFoundError`; `find_` returns one item
  or `None`; `list_` returns many; `create_` / `update_` / `delete_` write; `is_` / `has_` / `can_` /
  `should_` return a bool; `build_` / `parse_` / `validate_` / `calculate_` transform.
- **Banned names:** `data`, `temp`, `tmp`, `obj`, `val`, `res`, `ret`, `info`, `stuff`, `item` when a
  better noun exists, single letters except `i`/`j` in short loops and `_`.
- **Units in names:** `timeout_seconds`, `file_size_bytes`, `radius_km`. Booleans read as yes/no
  questions (`is_active`). Collections are plural. IDs are specific (`issue_id`, not `id`).
- **No magic values in logic.** Roles, statuses and priorities are StrEnum members, never raw strings.
- Settings come only from `app.core.config.settings`; never read `os.environ` elsewhere.
- Log with `get_logger(__name__)` and `%`-style arguments, not f-strings. Never log phone numbers,
  OTPs, tokens or document contents; `get_logger` masks phone, Aadhaar and email numbers as a
  backstop (`PersonalNumberFilter`), and Sentry gets breadcrumbs only from WARNING up. No
  `print()` (ruff T20).
- Raise `CivicException` subclasses from `app/core/exceptions.py` instead of building errors in routes.
- Every new route has a typed response model, a `summary`, and its error codes in `responses=`.
- Comments explain why, in plain full sentences, on their own line. No commented-out code.

## 8. Testing

- Tests run against a real throwaway Postgres (`testdb` service, `tmpfs`), never the dev database.
  The suite refuses any database whose name does not contain "test".
- The suite blanks `GEMINI_API_KEY` unless `RUN_LIVE_AI_TESTS=1` (`tests/conftest.py`), so a real
  key in `.env` is never spent by ordinary tests; AI tests fake the client.
- Schema comes from `Base.metadata.create_all`; each test runs inside a SAVEPOINT that is rolled back.
- Async code is tested with `async_session` / `async_client` from `tests/support/async_db.py`
  (`pytest_plugins = ["tests.support.async_db"]`), rolled back like `db`.
- Helpers in `tests/conftest.py`: `make_user`, `auth_header`, `hierarchy`, and role fixtures
  (`citizen`, `worker`, `ward_admin`, `other_ward_admin`, `taluka_admin`, `super_admin`).
- A test that returns a value instead of asserting is an error (`pytest.ini`).
- A `DeprecationWarning` raised from `app` or `tests` is an error (`pytest.ini`): replace the
  deprecated API when it appears.
- Every security or bug fix ships with a test that fails before the fix and passes after it.
- Test names: `test_<subject>_<expected outcome>_<condition>`, e.g.
  `test_issue_timeline_returns_403_for_out_of_scope_admin`.

## 9. Things not to do

- Do not `pip install`, hand-edit `uv.lock`, or write a version number into `pyproject.toml`. Use
  `make add pkg=<name>` and `make upgrade`.
- Do not add a module to the mypy legacy list in `pyproject.toml`; that list only shrinks.
- Do not lower the coverage floor (`[tool.coverage.report] fail_under`).
- Do not run `docker compose down -v`: it deletes the `pgdata` volume with all local data.
- Do not expose a backend with `GOOGLE_AUTH_BACKEND=console` (accepts any Google token) or
  `OTP_ECHO_IN_RESPONSE=true` to anything outside this machine.
- Do not commit `.env`, `credentials/`, `uploads/` or `logs/`.
- Do not add endpoints to `app/routes/` for new work; new endpoints go under `app/api/v1/`.
- Do not add a second implementation of something that already exists (haversine, leaderboard,
  scoped issue ids). Reuse it, or move it to its target home and reuse it from there.

## 10. Rule history

- 2026-12-04: roadmap v2 approved by the user (Gemini only, multi-user hardening, file-naming
  table in section 7, UPPER-KEBAB-CASE doc names); CI actions moved to their Node 24 releases.
- 2026-12-04: rule 10 (every branch updates `README.md`), from the user. README rewritten to
  match the code; the stale endpoint counts and `DEV_MODE` section are gone.
- 2026-12-03: file created from a full review of the codebase. Git rules (no attribution), naming
  rules, uv + Makefile tooling, async + `/api/v1` + envelope target, and the task-file rule come from
  the user's decisions that day.
