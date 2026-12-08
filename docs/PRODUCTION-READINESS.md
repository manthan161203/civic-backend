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

Roadmap v2, approved 2026-12-04 (the full plan, with its research sources, was reviewed with the
owner that day). It adds these workstreams to P4-P6, woven into the order below:
- **A. CI on Node 24:** every GitHub Action on its Node 24 release; Dependabot keeps them current.
- **B. One naming convention for files** (CLAUDE.md section 7) and UPPER-KEBAB-CASE doc names.
- **C. One home for shared values:** `app/constants/`; settings only from `app.core.config`.
- **D. UI redesign** (frontend; the backend serves it, for example the geocoding endpoint).
- **E. Correct under many concurrent users:** scope checks, races, unique constraints, bounded
  lists, indexes, no blocking calls in `async def`, short transactions, `Idempotency-Key`, database
  timeouts, Redis, an outbox for push/SMS/email, and a load test.
- **F. Gemini as the only AI provider:** LangChain, Groq and OpenAI Whisper are removed; then new
  AI features, one PR each, each behind its own setting and working without a key.
- **G. No deprecated code:** DeprecationWarnings raised from `app` or `tests` fail the suite.

Facts this rests on (checked 2026-12-04):
- `gemini-2.5-flash`, our `GEMINI_MODEL` default, was shut down on 2026-12-01; Google now routes
  its calls to `gemini-3.5-flash-lite`. Models chosen per task: `gemini-3.5-flash-lite`
  (classify, moderate, translate, report assist, citizen chat), `gemini-4-hydrogen` (insights,
  digests, resolution comparison), `gemini-3.5-transcribe` (voice), `gemini-embedding-2`
  (duplicates). Each is a setting.
- Node 20 is end of life; GitHub forces Node 20 actions onto Node 24.
- Nominatim allows 1 request per second and no autocomplete; production geocoding needs a paid
  or self-hosted provider behind `GEOCODING_BACKEND`.

Decided 2026-12-04 (the owner delegated these choices):
- Every citizen who can read an issue reads its public comments, and any citizen may post one,
  with per-user rate limits and AI moderation. Internal comments never reach citizens; workers keep
  their internal notes in the worker app.
- AI budget: `AI_MONTHLY_BUDGET_USD=50`; per user per day 20 report assists, 30 chat turns and 10
  transcriptions.
- No realtime (SSE) for now; push notifications and refresh are enough.
- Sizing reference until a host is chosen: one 2 vCPU / 4 GB API host with 2 workers plus the jobs
  process, managed Postgres 16 with 100 connections, a small Redis.
- Rewards: points are backfilled for issues resolved through PATCH, and taken back when a dispute
  or reopen undoes a resolution.
- Only the state admin approves custom issue types.
- No pgvector: embeddings live in a `REAL[]` column, compared in Python over the few nearby
  candidates.
- The daily report limit resets at midnight IST (`APP_TIMEZONE=Asia/Kolkata`).
- English UI for now; Hindi and Gujarati are accepted as input by the AI features.

## Accepted dependency findings

`make audit` ignores these advisories, listed in `ACCEPTED_VULNERABILITIES` in the `Makefile`. Each
one is reviewed, not exploitable here, and leaves the list as soon as its cause is gone.

| Advisory | Package | Why it does not apply | Leaves when |
|---|---|---|---|
| (none) | | `ecdsa` and `python-jose` left with the pyjwt + argon2-cffi PR | |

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
- [x] Found in the browser check on 2026-12-03:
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
      `app/schemas/issue_schemas.py`.
      Added 2026-12-03 (`app/constants/enums.py`); the duplicates go domain by domain in P4,
      because their lowercase members (`IssueStatusEnum.open`) are used across every route.
- [x] `app/schemas/api_response_schemas.py` with `ApiResponse[T]`, `PageResponse[T]` and `ErrorDetail`, plus
      one global exception handler.
- [x] `app/core/pagination.py`, `app/repositories/base_repository.py`, and the
      `app/api/v1/router.py` skeleton. Pagination and the router (with `GET /api/v1/meta`) came
      first; the base repository landed with the async session (#10).
- [x] Move the jobs from `app/main.py` into `app/jobs/` (one file per job plus `job_runner.py`).
      Update the Dockerfile, compose, `run.py` and the tests that import `app.main.run_*`.
- [x] `app/utils/geo_math.py` replaces the 7 haversine copies and 3 bounding-box approximations.
- [x] Async test infrastructure in `tests/support/`: pytest-asyncio, `httpx.AsyncClient`, SAVEPOINT
      isolation.

## Bugs found on 2026-12-04

Found by reading `development` at `46c41e1`. Each fix ships with a test that fails before it. The
ones marked *suspected* get that test first and are dropped if it passes.

| ID | Bug | Where | Fixed in |
|---|---|---|---|
| B1 | A stale wrong OTP guess can mark a used code unused; parallel wrong guesses can get past `MAX_ATTEMPTS` | `repositories/auth_repository.py:51-56`, `otp_service.py:108-110` | OTP race |
| B2 | OTP send cooldown is check-then-insert: two parallel sends, two SMS, two valid codes | `otp_service.py:73-91` | OTP race |
| B3 | `assigned_worker_name` falls back to the worker's phone, which any citizen can read | `models/issue_model.py:236-238` | privacy and conflicts |
| B4 | Assignment checks only role and `is_active`, not the worker's area; auto-assign picks from the whole state; a worker can set their own `ward`; legacy worker create/update accepts any `ward_id` | `issue_command_service.py:545-550`, `user_repository.py:69-74`, `geo_service.py:107-116`, `profile_service.py:46`, `routes/admin.py:1536-1563,1702` | worker scope |
| B5 | Lost updates: no row lock in update, reopen, rating or photos; the reclaim job overwrites a worker's update; parallel photo uploads drop URLs | `issue_command_service.py:437-452,502-552,661-681`, `jobs/assignment_reclaim_job.py:43-77` | issue write races |
| B6 | Rating an unresolved issue pays rating rewards | `issue_command_service.py:514-517` | privacy and conflicts |
| B7 | A duplicate register, email change or phone change answers 500 | `auth_service.py:164-184`, `profile_service.py:71-74,115-121` | privacy and conflicts |
| B8 | Push and SMS run on the event loop through `run_sync`; one SOS stalls an API worker | `notification_service.py:600,665` | outbox |
| B9 | Announcement push stops after 500 recipients; a retry re-sends to the first ones | `jobs/announcement_push_job.py:54,80` | fan-out |
| B10 | Escalation alerts go to admins outside the issue's area | `jobs/escalation_job.py:67-72,93` | fan-out |
| B11 | The async engine is never disposed; no database timeouts; jobs wait an hour after a restart; the advisory lock may unlock on another connection (*suspected*) | `main.py:331`, `core/database.py`, `jobs/job_runner.py:78,100,118-122` | DB timeouts |
| B12 | A failing side effect is swallowed without a rollback, so the client may get a 500 after the issue was saved (*suspected*) | `issue_command_service.py:129-134` | issue write races |
| B13 | Photo upload holds a transaction open through storage and Gemini (up to 30 s) | `issue_command_service.py:427-453` | outbox |
| B14 | `/issues/nearby` and the SLA dashboard are unbounded; no lat/lng, `parent_issue_id` or trigram indexes | `issue_repository.py:127-146` | indexes |
| B15 | Comments: a citizen who can read an issue gets 403 on its comments; citizens never see worker comments but are notified of them; counts include hidden comments; deleted issues not filtered; scoped admins cannot delete | `routes/issues.py:299-312,476,491-497,549`, `issue_repository.py:148-157` | comments and votes |
| B16 | Bookmarks are check-then-insert (a race is a 500) and there is no bookmarked flag | `routes/citizen_features.py:597-626` | comments and votes |
| B17 | Flags: unlimited duplicates; `comment_id` not checked against `issue_id`; comment flags stored without `issue_id` are hidden from scoped admins | `routes/features.py:229-261`, `routes/admin.py:3275,3306` | comments and votes |
| B18 | Disputes reopen without a transition check and notify every admin; rejecting forces `resolved` with no `resolved_at`; `under_review` never set | `routes/citizen_features.py:131-187,297-332` | disputes and surveys |
| B19 | The super admin can submit a survey on any issue; check-then-insert; survey stats return every survey with `citizen_id`, unpaginated | `routes/citizen_features.py:398-423,510-577` | disputes and surveys |
| B20 | Any admin approves a custom type globally; the new-slug race fails the report with a 500 | `routes/citizen_features.py:728-747`, `issue_command_service.py:153-165` | disputes and surveys |
| B21 | Worker "points" mean the ledger sum on some screens and tasks x rating on others; "completed" has four meanings; three rank methods; resolving through PATCH awards nothing | `rewards_service.py`, `routes/workers.py:84-173,668-689`, `routes/admin.py:1779-1876` | rewards |
| B22 | Upvote escalation is read-modify-write and alerts only the state admin; upvotes on deleted issues | `routes/features.py:82,129-140` | comments and votes |
| B23 | `fcm_token` is never cleared on sign-out (*suspected*) | notifications | notifications |
| B24 | Rate limits are in memory per process, so two workers double every limit | `core/rate_limit.py:29-32` | Redis |
| B25 | `/issues/transcribe` accepts any `language` (fixed: en, hi, gu); chat makes two model calls per message (fixed: one call unless a lookup is needed) | `routes/issues.py:604-691`, `services/ai_service.py` | Gemini PRs |
| B26 | `Idempotency-Key` is ignored, so a retried `POST /api/v1/issues` creates a duplicate | (no handler exists) | idempotency |
| B27 | The frontend geocodes in the browser (Google key, Photon); the backend needs a geocoding endpoint | `app/integrations/geocoding/nominatim_client.py` | geocoding |

## P4. Domain migrations, one PR per domain

Each PR contains:
- v1 routes, a service, an async repository, schemas (inline schemas deleted) and tests
- the old path kept as a thin adapter that returns the old shape
- regenerated `@civic/api-types`
- file names from CLAUDE.md section 7 for everything it touches
- the workstream E audit of that domain (scope, races, constraints, bounds, blocking calls)
- deprecated code in the touched files fixed

Order decided 2026-12-07: the remaining domains move first and the AI features follow, because the
resolution check needs the one worker resolution path and moderation needs the admin moderation
queue. Waves: workers and notifications/rewards; admin 1-2; admin 3-4 with sync, public and
setup; the AI features; then P5 and P6.

- [x] locations (geocoding moves to `app/integrations/geocoding`)
- [x] auth and `/me` (`auth_service`, `token_service`, `profile_service`; `/api/v1/auth`, `/api/v1/me`)
- [x] issues core, in two PRs:
  - [x] reads: list, following, get, timeline, search, nearby, SLA dashboard and per-issue SLA, and
        ward health (one formula, shared with the public leaderboard). Fixed on the way: the issue
        list and both SLA views ignored admin scope, and the priority filter could not select urgent
  - [x] writes: create, patch, photos, reopen (`issue_command_service`). Fixed on the way: PATCH
        never set `resolved_at`, an admin could assign any user as the worker, any admin could
        reopen any issue, and deleted issues counted as duplicates
- [x] CI on Node 24, doc renames, this roadmap (`chore/node24-ci-roadmap`)
- [x] File renames for the domains that already moved (`refactor/file-names-moved-domains`)
- [x] Fixes in the moved domains:
  - [x] OTP attempt race and parallel sends (B1, B2)
  - [x] privacy and conflicts: worker phone (B3), rating an open issue (B6), 409 on duplicates
        (B7), dispose the async engine
  - [x] worker assignment scope, with a migration that fills workers' taluka and district from
        their ward (B4)
  - [x] issue write races: row locks, photo append under the lock, reclaim job skips locked rows,
        side effects cannot break a saved report, daily limit locked and counted from local
        midnight (B5, B12)
  - [x] database timeouts, pool size per process, graceful shutdown, jobs runner (B11)
  - [x] no deprecated code; DeprecationWarnings from `app` and `tests` fail the suite (G). Both
        third-party warnings are gone: anyio's pytest plugin (fixed by the dependency upgrades)
        and passlib's argon2 handler (gone with pyjwt + argon2-cffi in P5)
- [x] Many concurrent users:
  - [x] outbox table drained by the jobs process for push and status SMS (B8). Worker-invitation
        email is already async (aiosmtplib) and stays inline; post-upload AI classification moves
        with the Gemini client (B13's open transaction was closed in the issue write races PR)
  - [x] announcement fan-out without the 500 cap, each recipient told once even after a retry,
        areas matched through the ward; escalation alerts inside the issue's area (B9, B10)
  - [x] Redis rate limits and cache, keyed by user (B24; was in P5): a signed-in request counts
        against its user, an anonymous one against its address; ward health and the public
        leaderboard are cached for 60 s
  - [x] `Idempotency-Key` on `/api/v1` writes (B26): the response is stored for 24 h and replayed
        on a retry; a 5xx releases the key
  - [x] indexes and bounded lists, unique keys for districts, talukas and wards (B14): nearby
        returns the 200 closest, the SLA dashboard lists 100 each with exact counts, trigram
        indexes serve search, location writes geocode with no transaction open
- [x] Gemini only (this replaces the old "chat and AI" item):
  - [x] `app/integrations/ai/gemini_client.py`: async client, timeouts, retries with backoff,
        structured output, token and latency logging without content, one prompts module, PII
        redaction, an AI usage ledger and a monthly budget. Photo calls moved off
        `gemini-2.5-flash` (shut down 2026-12-01) to `gemini-3.5-flash-lite`; google-genai stays
        on 1.x until the dependency-upgrade PR
  - [x] `/api/v1/chat` (the legacy `/chat` is an adapter) on Gemini function calling over the
        typed, scoped lookups in `chat_tool_service.py`: a manual loop of at most 4 rounds of 4
        lookups, one model call when no lookup is needed, 30 turns per user per day across both
        paths, the user's text redacted and delimited. The insight summary moved to the smart
        model. `langchain`, `langchain-core`, `langchain-groq` (and 19 packages only they used),
        `GROQ_API_KEY` and `GROQ_MODEL` are gone. Citizens chat about their own issues
  - [x] transcription on Gemini (B25): `/api/v1/ai/transcriptions` (the legacy
        `/issues/transcribe` is an adapter), the format read from the audio bytes (WAV, MP3, M4A,
        AAC, OGG, FLAC, WebM, each checked live), `language` limited to en, hi and gu, 10 per user
        per day. The Whisper call and `OPENAI_API_KEY` are gone
- [x] geocoding endpoints `/api/v1/locations/geocode` and `/reverse-geocode` (signed in, 30 a
      minute) behind `GEOCODING_BACKEND` (nominatim, console), cached 30 days on the normalised
      query, one Nominatim call a second across every worker (a Redis slot, or a per-process
      lock without Redis; 503 after 5 s), failures never cached; the centroid lookup uses the
      same path (B27, backend half)
- [x] issue comments and feedback, in three PRs:
  - [x] comments on `/api/v1/issues/{id}/comments` (`comment_service`, `CommentRepository`): any
        citizen who can read an issue reads and posts public comments; internal notes are staff
        only and the count matches what the reader sees; deleted issues are 404; the author or an
        in-scope admin deletes; replies at most 5 deep; the legacy routes are adapters (B15)
  - [x] upvotes, bookmarks and flags on `/api/v1/issues/{id}/upvote`, `/bookmark` (PUT and
        DELETE, answering with the state) and `/flags` (`vote_service`, `bookmark_service`,
        `flag_service`): votes and bookmarks are `INSERT … ON CONFLICT`, the counter moves in
        SQL, one conditional UPDATE escalates at 10 upvotes and alerts the admins over the
        issue's ward (not only the state admin), no votes on deleted issues; `user_bookmarked`
        on every issue response; a reader flags each issue or comment once (409), a comment
        flag must name a comment of that issue the reader can see and always stores its issue
        (M5 backfills, removes duplicates, adds the unique partial indexes); legacy routes are
        adapters (B16, B17, B22)
  - [x] disputes, surveys and custom issue types (`dispute_service`, `survey_service`,
        `custom_issue_type_service`; admin routes in `app/api/v1/routes/admin/`): only the
        reporter disputes, only a resolved issue, under the issue's row lock; one active dispute
        per issue (M6); alerts go to the admins over the issue; admins move a dispute to
        `under_review`, and a rejection restores the resolution with its time; only the reporter
        answers the survey, a repeat is a 409; admin survey stats are SQL totals plus a paginated
        list without the citizen's id; only the state admin approves a custom type, and a new
        label is counted with one upsert; legacy routes are adapters; the comment, vote, bookmark,
        flag, dispute, survey and custom-type models renamed to `*_model.py` (B18, B19, B20)
- [x] workers and worker tasks, in two PRs:
  - [x] tasks on `/api/v1/workers/me` (`worker_task_service`, `WorkerTaskRepository`): list,
        history, stats, accept, reject, block, resolve; deleted issues are never tasks; every
        change takes the issue's row lock; one resolution path (`announce_resolution`) for PATCH
        and the task route, so a PATCH resolution pays the worker and the reporter and sends the
        SMS and bookmark alerts too (B21, the PATCH half); escalation, blocked-task and
        poor-resolution alerts go to the admins over the issue's ward; auto-assign locks the
        chosen worker's row and counts their tasks again; legacy task routes are adapters
  - [x] availability, location and shifts on `/api/v1/workers/me` (`worker_service`,
        `WorkerShiftRepository`): `is_online` and `is_available` in one call; a shift is one
        upsert per day and may cross midnight (`app/utils/shift_schedule.py`), which routing now
        honours, and a worker with a schedule is off shift on a day off; complaints on
        `/api/v1/worker-complaints` and `/api/v1/admin/worker-complaints`
        (`worker_complaint_service`): a complaint names an issue the caller reported and is about
        its worker, one open per citizen per issue, alerts the admins over the issue, photos off
        the event loop and capped, the per-worker summary scoped, a decided complaint final;
        legacy routes are adapters; worker shift and complaint models renamed to `*_model.py`
        and typed with `Mapped`
- [x] notifications, announcements, rewards, in two PRs:
  - [x] rewards and one leaderboard (`leaderboard_service`, `RewardRepository`) on
        `/api/v1/rewards` and `/api/v1/admin/workers/leaderboard`: every board ranks by ledger
        points, a completed task is a live resolved or closed issue, ranks count from the page
        offset, levels are lifetime, an unnamed user is never shown by phone (B21); the worker
        report counts closed issues; points are paid per resolution and taken back when a
        reopen, an admin or an accepted dispute undoes it; the weekly streak needs finished
        work; migration `k9f0a1b2c3` pays past PATCH resolutions; legacy boards are adapters;
        reward models renamed to `reward_model.py` and typed
  - [x] the inbox on `/api/v1/me/notifications` (`notification_inbox_service`), ward
        subscriptions on `/api/v1/me/ward-subscriptions` (`ward_subscription_service`; the limit
        counted under the citizen's row lock; new issues now push to subscribers, which never
        happened) and announcements on `/api/v1/announcements` (`announcement_service`; a reader
        sees the state's and their own ward's, taluka's, district's and followed wards', where
        citizens used to get state-wide only); `fcm_token` cleared on sign-out, on ending every
        session, on deactivation and on a shared phone, and a token Firebase retires is dropped
        after one try (B23); the "needs a worker" admin alert saves; migration `l0a1b2c3d4`
        indexes the inbox and `users.fcm_token`; legacy routes are adapters; notification,
        announcement and ward-subscription models renamed to `*_model.py` and typed
- [x] admin 1, in two PRs:
  - [x] issues on `/api/v1/admin/issues` and `/api/v1/admin/me/scope` (`admin_issue_service`,
        `AdminIssueRepository`): one assignment rule for the assign and reassign routes (an unfinished live
        issue in the area; an active, online, available worker in the area under the task limit
        who has not turned it down); every action under the issue's row lock and only on live
        issues in the area; unblock and block replies no longer 500 (missing templates); the bulk
        unblock is one scoped statement and tells each worker; legacy routes are adapters
  - [x] dashboard, analytics and insights on `/api/v1/admin` (`admin_insight_service`,
        `AdminInsightRepository`): counts in SQL over the area without deleted issues, "resolved
        today" from local midnight including closed issues, online workers in the area, charts by
        local day, the written summary cached in Redis; the ward digest
        (`AI_WARD_DIGEST_ENABLED`) and the SLA-risk list ranked in code and explained by Gemini
        (`AI_SLA_RISK_ENABLED`), both answering with their numbers and no text without a key
- [ ] admin 2, in two PRs:
  - [x] workers on `/api/v1/admin/workers` (`admin_worker_service`, `AdminWorkerRepository`):
        list, invite (temporary password returned when the email fails), edit, deactivate (every
        session ends and pushes stop, also when an edit sets `is_active` false), reactivate,
        locations, profile and report counted as on every board, never a phone for a missing
        name; suggestions for an issue at `/api/v1/admin/issues/{id}/worker-suggestions`, ranked in
        code by availability, shift, distance and workload with plain reasons (a Gemini
        explanation of the ranking waits for the AI features); legacy routes are adapters
  - [x] citizens, admin accounts, roles and user deletion on `/api/v1/admin`
        (`admin_citizen_service`, `admin_account_service`): a sub-admin's place must lie in the
        caller's area on create as on update, the place matching the role is required and the
        ones above it are filled in; deletion is checked through `user_in_area`; deactivating
        a citizen or deleting a user ends every session; a former worker's open tasks reopen;
        the sync `token_service.revoke_all_user_tokens` is gone
  - [x] overrides that apply (decided 2026-12-07; they were stored and listed but never read):
        `apply_admin_scope`, `user_scope_filter` and `WardRepository.is_in_admin_scope` allow
        an admin's live grants beside their own area, a taluka grant covering its wards and a
        district grant its talukas; grants on `/api/v1/admin/overrides` name a real place and
        last 1 minute to 30 days or until revoked; grants and revocations are audited
  - [x] PATCH `/issues/{id}` with `assigned_worker_id` takes the assign route's rule: it accepted
        an offline worker, a worker who turned the issue down, and a finished issue
        (`manual_assignment_service.ensure_assignable`, decided 2026-12-08). The worker stats also
        say whether the worker is online and taking tasks, for the app's profile switch
- [x] admin 3, in two PRs:
  - [x] messages and announcements on `/api/v1/admin` (`admin_message_service`,
        `admin_announcement_service`): an announcement's place must match its scope and lie in
        the admin's area (`location_service.resolve_place_in_admin_scope`), the places above it
        are filled in, state-wide is the super admin's; the push job sends a placeless ward,
        taluka or district announcement to nobody (it went to every citizen); messages take only
        their listed types and urgencies; legacy routes are adapters
  - [x] geofences and geofence broadcasts on `/api/v1/admin` (`admin_geofence_service`): a
        broadcast reaches only people in the admin's area (an ad-hoc circle reached other
        districts), its notifications, pushes and alert record are one transaction through the
        outbox (it committed per recipient), title and body are bounded; moving or resizing a
        zone runs the overlap check; a scoped admin with no area gets 403 (it created a
        state-level zone it could not see); legacy routes are adapters
- [x] admin 4, in two PRs:
  - [x] bulk actions, the auto-assign sweep, CSV export and squads on `/api/v1/admin/issues`
        (`admin_issue_service.act_on_many` / `auto_assign_open`, `issue_export_service`,
        `admin_squad_service`): bulk assign checks the worker like the assign route and skips
        finished, deleted and refused issues (it took a worker from anywhere and reopened
        resolved issues), an unknown priority is a 422 (it was a 500); the sweep worked (it
        answered 500 on every call) and no longer alerts every super admin once per issue it
        could not place; exported cells that start like a formula get an apostrophe; a squad's
        lead and assistants must be active workers in the admin's area (assistants were never
        checked) and a finished issue gets no squad; legacy routes are adapters
  - [x] flag moderation, the heatmap, the time machine and the SOS banner on `/api/v1/admin`
        (`admin_flag_service`, `admin_map_service`; disputes, complaints and custom types moved
        earlier): the SOS banner answered 500 whenever an SOS was active, an unknown flag status
        or a malformed date answered 500, and the heatmap and time machine had no limit; a
        snapshot shows the issues open at the end of its day; `app/routes/admin.py` now holds
        only adapters
- [x] sync, public, setup and health, in two PRs:
  - [x] public, setup and health (`public_service`, `setup_service`, `health_service`;
        `app/api/health_routes.py`): setup normalises the phone as sign-in does (a bare
        10-digit number could never sign in) and takes an advisory lock; the public leaderboard
        shares the ward health aggregation; the map refuses a non-positive radius; readiness
        pings on the async session (it ran a blocking query on the event loop); the integrity
        report's soft-delete check works (it failed every time); legacy routes are adapters
  - [x] sync (`sync_service`, `/api/v1/sync`) calls the same services as the online
        endpoints (`report_issue`, `accept_task`, `update_location`, `add_comment`), each action
        claimed in `synced_actions` in the transaction that applies it; an action's time must
        be within the last 7 days (any was accepted, so a report could be backdated years); only
        workers sync task and location actions (anyone could set a location), a deleted task
        cannot be accepted, an older location fix does not overwrite a newer one, and a
        client_id over 128 characters is a 422. **P4 domain moves are complete.**
- [x] AI features, one PR each, each behind its own setting:
  - [x] report assist (`report_assist_service`, `POST /api/v1/ai/report-assist`,
        `AI_REPORT_ASSIST_ENABLED`, 20 per user per day): photo, voice or text (en, hi, gu)
        becomes a suggested category, severity and description (its first line sums it up:
        issues have no title column); nothing is filed until the citizen confirms
  - [x] resolution check (`issue_ai_service.compare_resolution`, `AI_RESOLUTION_CHECK_ENABLED`):
        the worker's after-photo is compared with the first before-photo on the smart model; an
        after-photo of another place or an unfixed problem is a poor resolution, which alerts the
        admins over the issue and lists it under the poor-resolution review, and the resolution
        stands; stored photos are read back only from our uploads folder or Cloudinary account
  - [x] moderation (`moderation_service`, run by the jobs process, `AI_MODERATION_ENABLED`):
        each new public comment and issue description is read once (`moderated_at`); abuse,
        hate, harassment, sexual content, threats and spam become a pending flag with
        `source` "ai" and no reporter in the admins' queue (`GET /api/v1/admin/flags`); nothing
        is hidden or deleted (the owner's choice), and text the model could not read is
        retried on the next pass
  - [x] translation (`translation_service`, `GET /api/v1/ai/issues/{issue_id}/translation`,
        `AI_TRANSLATION_ENABLED`): a worker or admin who can read the issue gets its description
        and the comments they can read in en, hi or gu, in one model call cached for a week by
        content; the originals are unchanged; a failed answer is never cached
  - [x] duplicates by meaning (`semantic_duplicate_service`, migration `o3d4e5f6a7`,
        `AI_SEMANTIC_DUPLICATES_ENABLED`): a new report's description is embedded
        (`issues.description_embedding REAL[]`) and compared in Python with the embedded originals
        of any type within 50 m and 48 h; at cosine 0.88 or more it is marked a duplicate as the
        type rule does; no backfill (the owner's choice)
  - [x] a written explanation of the worker suggestions (`?explain=true` on
        `/api/v1/admin/issues/{issue_id}/worker-suggestions`,
        `insight_ai_service.explain_worker_suggestions`,
        `AI_WORKER_SUGGESTION_EXPLANATION_ENABLED`): the ranking stays in code; the model only
        writes it up, with workers named #1, #2, never by name

## P5. Hardening

- [x] Redis-backed rate limiting, with `FORWARDED_ALLOW_IPS` documented. Done in P4 ("Many
      concurrent users").
- [x] Refresh-token reuse detection, with a short grace for two refreshes at the same moment:
      `refresh_tokens.rotated_at` (migration `p4e5f6a7b8`); a rotated token presented again after
      30 s (`REFRESH_REUSE_GRACE_SECONDS`) ends every session of its user; within the grace, or
      after a sign-out, it is only refused.
- [x] Replace `python-jose` and `passlib` with `pyjwt` and `argon2-cffi`: the stored Argon2id hashes
      still verify and are redone with argon2-cffi's parameters at the next password sign-in;
      tokens are unchanged; the two accepted audit findings (`ecdsa`, `python-jose`) are gone.
- [x] Mask phone numbers in logs (every logger masks phone, Aadhaar and email numbers; the
      calls were already masked), send Sentry breadcrumbs only at WARNING, validate
      `X-Request-ID` (8-64 letters, digits, `-`, `_`), add CORS headers to 413 and 429 responses
      (CORS is now outside the size and rate limits); move to sentry-sdk 3 (`data_collection`
      replaces `send_default_pii`, `include_local_variables` and `EventScrubber`).
- [ ] Indexes on `issues(latitude, longitude)` and `parent_issue_id`; SOS broadcast as a bounded
      SQL query; advisory lock on `/setup/admin`.
      The SOS part is done (bounding box in SQL, `refactor/geo-math`) and the indexes are done in P4
      ("Many concurrent users"); the setup lock is done in the public, setup and health PR.
- [x] Cookie-based tokens for the admin console (decided 2026-12-07: httpOnly cookies with a
      double-submit CSRF token). A sign-in, refresh or sign-out with `X-Auth-Mode: cookie` puts
      the tokens in `civic_access` and `civic_refresh` (httpOnly; the refresh cookie only on
      `/api/v1/auth`) and blanks them in the body; every cookie-authenticated write echoes the
      readable `civic_csrf` cookie in `X-CSRF-Token` or gets a 403. Mobile keeps bearer tokens.
- [x] Signed URLs for `/uploads` (decided 2026-12-03): photo URLs in responses carry `expires` and
      `signature` (an HMAC under `SECRET_KEY`, valid to the end of the next day); `/uploads`
      answers 404 without a valid one; stored URLs and Cloudinary links are unchanged.
- [ ] Load test with k6 (Docker image, scripts in `scripts/loadtest/`) against a branch build on
      the sizing reference above: 500 concurrent users, read p95 under 300 ms, write p95 under
      600 ms, report with photo p95 under 2 s, errors under 0.5%.
      The script, its seeding and `make loadtest-smoke` are done (`chore/k6-load-test`; 20 users
      locally: read p95 24 ms, write 77 ms, photo 39 ms, no errors); the 500-user run on a
      staging host is task 02 in `~/civic-tasks-for-me/`.
- Realtime updates over SSE: not now (decided 2026-12-04); revisit if push plus refresh falls short.
- [x] Upgrade dependencies within the lock: fastapi 0.165, sqlalchemy 2.1, uvicorn 0.55, pydantic
      2.14, pytest-cov 7, anyio 4.16. SQLAlchemy 2.1 makes psycopg 3 the default driver for a bare
      `postgresql://` URL, so the sync engine, Alembic and the tests address psycopg2 explicitly
      (`build_sync_database_url`) until P6 removes it.
- [x] Remove unused dependencies after checking imports: `requests`, and the dev tools
      `factory-boy`, `faker` and `pytest-mock`, which nothing imported. `tenacity`, the LangChain
      family and `orjson` had already gone with the Gemini chat PR.

## P6. Cutover and cleanup

- [x] Remove the legacy unversioned routes and adapters (2026-12-09, `chore/final-cleanup`; both
      apps call only `/api/v1`): `app/routes/`, the legacy-only schemas and the sync guards in
      `app/core/deps.py`; their tests deleted, or moved to the `/api/v1` paths when they tested
      behaviour.
- [x] Remove the sync engine and `psycopg2`: one asyncpg engine (`app/core/database.py`, which
      also holds `Base`). Code written for a sync `Session` (outbox, notifications, rewards, the
      jobs, the seed scripts) runs through `AsyncSession.run_sync`; Alembic runs on asyncpg; sync
      tests that take `db` run inside `async_session.run_sync`. The mypy legacy list is empty.
- [x] Raise the coverage floor: 45% → 75% (measured 78.7% on 2026-12-07), then 77% after the legacy
      routes went (measured 79.0%).
- [x] Rename every file the P4 PRs did not reach to the CLAUDE.md section 7 names.
  - [x] `app/services/geofence_utils.py` split into `app/constants/geo.py` (the radius limit) and
        `is_circle_overlapping` in `app/utils/geo_math.py`; `app/services/pool_monitor.py` is
        `pool_health_service.py`.
  - [x] `app/services/utils.py` removed (photo validation is `app/utils/photo_validation.py`);
        `app/schemas/admin.py` and `worker.py` removed; `app/core/constants.py` split into
        `app/constants/` (uploads, issues, auth; its ~50 unused constants dropped);
        `app/services/storage.py` is `app/integrations/storage/storage_client.py`.
- [x] Rewrite the stale docs:
  - ~~README: endpoint counts and the `DEV_MODE` section~~ done early (`docs/readme`); every
    branch now keeps the README current (CLAUDE.md rule 10)
  - `docs/OVERVIEW.md`: what the system is, the two processes, the API by domain, the layers and
    an issue's life
  - `docs/QUICK-REFERENCE.md`: commands, where new code goes, the helpers to reuse, ports
  - `docs/POSTMAN-SETUP.md`: import the live `/openapi.json` instead of a collection that did not
    exist; sign in, the envelope, idempotency keys
  - `docs/SECURITY.md`: the backend's security model (it described the frontends' env files)
- [x] Replace the "current architecture" section of `CLAUDE.md` with the target architecture.
