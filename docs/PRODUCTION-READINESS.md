# Production readiness: civic-backend

The plan for turning this codebase into production-grade code, written 2026-12-03 after a full
review. Work happens in phases, one pull request per item, and the app stays fully working after
each one. Tick items off here as they merge. The matching frontend plan is in
`civic-frontend/docs/PRODUCTION-READINESS.md`; the two are paired phase by phase.

Decisions taken with the project owner:
- full async SQLAlchemy 2 with asyncpg
- every route under `/api/v1`, with one response envelope
- uv for dependencies and a `Makefile` for every common task
- phased delivery; old unversioned paths keep working until the final cutover

## Accepted dependency findings

`make audit` ignores these advisories, listed in `ACCEPTED_VULNERABILITIES` in the `Makefile`. Each
one is reviewed, not exploitable here, and leaves the list as soon as its cause is gone.

| Advisory | Package | Why it does not apply | Leaves when |
|---|---|---|---|
| PYSEC-2026-1325 (CVE-2024-23342) | `ecdsa` 0.19.2 | A timing attack on ECDSA *signing*. Civic signs tokens with HMAC only; `ecdsa` is installed only as a dependency of `python-jose`. | `python-jose` is replaced (P5) |
| PYSEC-2026-4298 (CVE-2026-85394) | `python-jose` 3.5.0 | Forging HS256 tokens needs the service to hold an asymmetric public key and not restrict algorithms. Civic decodes with `algorithms=[settings.ALGORITHM]` (`app/core/security.py`) and `validate_settings` only allows HS256/384/512 (`app/core/config.py`). | `python-jose` is replaced by `pyjwt` (P5) |

## P1. Tooling and safety net

- [x] Fix the lint job, which is red on `development` today: ruff `B007` at
      `scripts/seed_demo.py:338`, and 86 files are not formatted.
- [x] Move to uv. `pyproject.toml` `[project]` lists direct dependencies by name only, dev tools go
      in `[dependency-groups] dev`, and `uv.lock` pins versions. The first lock reproduces today's
      exact versions, so the migration upgrades nothing. Delete `requirements.txt` and
      `requirements-dev.txt`.
- [x] Replace black with `ruff format`, as one formatting-only commit with no other changes.
- [x] Add a `Makefile` with a self-documenting `make help` and these targets: `install`, `add`,
      `upgrade`, `lint`, `format`, `typecheck`, `test`, `test-fast`, `migrate`, `migration`,
      `db-up`, `run`, `run-jobs`, `seed`, `audit`, `check`, `docker-build`, `docker-up`,
      `docker-down`, `clean`. Heavy targets run under `nice`/`ionice`.
- [x] `.pre-commit-config.yaml` with local hooks through `uv run`: ruff format, ruff check, mypy,
      detect-secrets, `uv lock --check`.
- [x] Dockerfile installs with `uv sync --frozen --no-dev`. Keep the non-root two-stage layout and
      the CI check that the image contains no pytest or ruff. Add tests and scripts to `.dockerignore`.
- [x] CI uses `astral-sh/setup-uv` and calls `make` targets. Add mypy, `uv lock --check`, pip-audit
      and a coverage floor set at today's level.
- [x] Update README and RUN-LOCALLY.md to the `make` commands.
- [x] Upgrade the 23 packages with known advisories (97 findings); 2 without a fix are accepted above.
- [x] mypy runs in CI. Modules that fail today are listed as legacy in `pyproject.toml`; that list
      only shrinks as P3-P4 move each domain.
- [x] Coverage floor at 45% (measured 46%).

## P2. Critical fixes on today's code

Each fix ships with a test that fails before it and passes after it.

- [x] `/chat` puts any issue into the LLM context for scoped admins. Apply `apply_admin_scope`
      (`app/routes/chat.py:88`).
- [x] `GET /admin/squads/{issue_id}`: add the scope check, drop worker phone numbers, remove the
      N+1 query (`app/routes/admin.py:3299`). Phones stay: this is an admin endpoint and the
      console shows them, as the Workers page does; the leak was the missing scope check.
- [x] `GET /issues/{id}/timeline` has no authorization and shows deleted issues
      (`app/routes/issues.py:1160`).
- [x] `GET /issues/{id}/disputes` only restricts citizens. Scope it for workers and admins
      (`app/routes/citizen_features.py:241`).
- [x] The AI `team_workload` tool lists workers from the whole state (`app/services/ai_tools.py:270`).
- [x] An invalid status filter returns 500 at `issues.py:907`, `features.py:292`, `admin.py:1095` and
      the unauthenticated `public.py:172`. Reuse the validation at `admin.py:197`.
- [x] Default `RUN_BACKGROUND_JOBS` to `False` (`app/core/config.py:244`).
- [ ] Found in the browser check on 2026-12-03:
  - [x] `GET /announcements` and `GET /issues/search` always return 500: `features.py:326` and
    `:729` call `.all()` on `apply_pagination(...)`, which returns a tuple `(query, page, size)`.
    Fixing it exposed a scope hole: search did not scope admins. Both fixed together.
  - [x] `GET /admin/issues` has no `search` parameter, so the admin console's search box is ignored
  - [x] `GET /admin/complaints` returns `worker_id` but no `worker_name`, which the console displays
  - [x] `scripts/seed_demo.py`: no seeded citizen had an email, so every citizen landed on
    setup. Dates were already relative to the seed run; the charts were empty because the dev
    database was seeded in July. Re-run `uv run python scripts/seed_demo.py` to refresh them.
- [x] OTP hardening, as its own PR with a migration (approved 2026-12-03):
  - store a hash of the code, not the code
  - add a `purpose` column so a login OTP cannot reset a password
  - attempt counter with lockout
  - atomic consumption
  - rate-limit `/auth/phone/change/verify`, and revoke tokens on a phone change
- [x] Uploads (auth on `/uploads` moved to P5, decided 2026-12-03: signed URLs):
  - check magic bytes with `filetype`
  - cap the size while streaming instead of trusting `Content-Length`
  - align the transcribe limit with `MAX_BODY_SIZE`
  - decide whether `/uploads` needs auth

## P3. Foundation, with no endpoint moves yet

- [x] `create_app()` factory in `app/main.py`.
- [x] Async engine and `get_async_session` in `app/core/database.py`, alongside the sync session.
      Pool sizes come from settings.
- [ ] `app/constants/enums.py` with StrEnums (`UserRole`, `IssueStatus`, `IssuePriority`,
      `IssueSeverity`, ...). Remove the duplicate enum sets in `app/core/constants.py` and
      `app/schemas/issue.py`.
      Added 2026-12-03 (`app/constants/enums.py`); the duplicates go domain by domain in P4,
      because their lowercase members (`IssueStatusEnum.open`) are used across every route.
- [x] `app/schemas/api_response.py` with `ApiResponse[T]`, `PageResponse[T]` and `ErrorDetail`, plus
      one global exception handler.
- [ ] `app/core/pagination.py`, `app/repositories/base_repository.py`, and the
      `app/api/v1/router.py` skeleton. Pagination and the router (with `GET /api/v1/meta`) are
      in; the base repository lands with the async session.
- [x] Move the jobs from `app/main.py` into `app/jobs/` (one file per job plus `job_runner.py`).
      Update the Dockerfile, compose, `run.py` and the tests that import `app.main.run_*`.
- [x] `app/utils/geo_math.py` replaces the 7 haversine copies and 3 bounding-box approximations.
- [x] Async test infrastructure in `tests/support/`: pytest-asyncio, `httpx.AsyncClient`, SAVEPOINT
      isolation.

## P4. Domain migrations, one PR per domain

Each PR contains:
- v1 routes, a service, an async repository, schemas (inline schemas deleted) and tests
- the old path kept as a thin adapter that returns the old shape
- regenerated `@civic/api-types`

- [x] locations (geocoding moves to `app/integrations/geocoding`)
- [x] auth and `/me` (`auth_service`, `token_service`, `profile_service`; `/api/v1/auth`, `/api/v1/me`)
- [x] issues core, in two PRs:
  - [x] reads: list, following, get, timeline, search, nearby, SLA dashboard and per-issue SLA, and
        ward health (one formula, shared with the public leaderboard). Fixed on the way: the issue
        list and both SLA views ignored admin scope, and the priority filter could not select urgent
  - [x] writes: create, patch, photos, reopen (`issue_command_service`). Fixed on the way: PATCH
        never set `resolved_at`, an admin could assign any user as the worker, any admin could
        reopen any issue, and deleted issues counted as duplicates
- [ ] issue comments and feedback: votes, flags, disputes, surveys, bookmarks, custom types
- [ ] workers and worker tasks: status and availability merged, shifts, location, complaints
- [ ] notifications, announcements, rewards (one leaderboard implementation instead of three)
- [ ] admin 1: dashboard, analytics, insights, issues
- [ ] admin 2: workers, citizens, sub-admins, overrides; then delete the sync
      `token_service.revoke_all_user_tokens`, which only the legacy admin routes use
- [ ] admin 3: messages, announcements, geofences, bulk notifications
- [ ] admin 4: squads, moderation (flags, disputes, complaints, custom types), export, SOS, heatmap
- [ ] chat and AI (`app/integrations/ai`)
- [ ] sync (calls the same services as the online endpoints), public, setup

## P5. Hardening

- [ ] Redis-backed rate limiting, with `FORWARDED_ALLOW_IPS` documented.
- [ ] Refresh-token reuse detection.
- [ ] Replace `python-jose` and `passlib` with `pyjwt` and `argon2-cffi`.
- [ ] Mask phone numbers in logs (31 calls), send Sentry breadcrumbs only at WARNING, validate
      `X-Request-ID`, add CORS headers to 413 and 429 responses.
- [ ] Indexes on `issues(latitude, longitude)` and `parent_issue_id`; SOS broadcast as a bounded
      SQL query; advisory lock on `/setup/admin`.
      The SOS part is done (bounding box in SQL, `refactor/geo-math`); the indexes are not.
- [ ] Cookie-based tokens for the admin console (designed together with the frontend).
- [ ] Remove unused dependencies after checking imports (`langchain-community`,
      `langchain-classic`, `tenacity`, `orjson`, ...).

## P6. Cutover and cleanup

- [ ] Remove the legacy unversioned routes and adapters, once the mobile release on `/api/v1` is out.
- [ ] Remove the sync engine and `psycopg2`.
- [ ] Raise the coverage floor.
- [ ] Rewrite the stale docs:
  - ~~README: endpoint counts and the `DEV_MODE` section~~ done early (`docs/readme`); every
    branch now keeps the README current (CLAUDE.md rule 10)
  - `docs/OVERVIEW.md` and `docs/QUICK-REFERENCE.md`
  - `docs/POSTMAN-SETUP.md`, which points at a collection that does not exist
  - `docs/SECURITY.md`, which describes the frontends
- [ ] Replace the "current architecture" section of `CLAUDE.md` with the target architecture.
