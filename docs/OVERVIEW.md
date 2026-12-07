# Overview

Civic lets citizens report local problems (garbage, potholes, streetlights, drains, water),
routes each report to a field worker, and gives a hierarchy of admins (state, district, taluka,
ward) the tools to manage both. This repository is the backend: one FastAPI codebase that runs
as two processes. The clients are in `civic-frontend`: the Next.js admin console and the Expo
mobile app for citizens and workers.

For running it, see [README.md](../README.md) and [RUN-LOCALLY.md](../RUN-LOCALLY.md). For the
rules every change follows, see [CLAUDE.md](../CLAUDE.md). For where the restructure stands,
see [PRODUCTION-READINESS.md](PRODUCTION-READINESS.md).

## Who uses it

| Role | Does |
|---|---|
| Citizen | Reports issues with photos or a voice note, follows wards, upvotes, comments, rates a fix, disputes one, complains about a worker |
| Worker | Accepts, rejects, blocks and resolves tasks with an after-photo; sets shifts, availability and location |
| Ward, taluka, district admin | Manages issues, workers and citizens inside their own area; scope is enforced on every read |
| State admin (`admin`) | Everything, plus sub-admins, role changes, override grants and custom issue types |

## The two processes

- **api** (`uvicorn app.main:app`, `RUN_BACKGROUND_JOBS=false`) serves HTTP. Requests never call
  an SMS or push provider. They queue the message in the `outbox` table in the same
  transaction as the change that caused it.
- **jobs** (`python -m app.jobs`) runs the loop in `app/jobs/job_runner.py`. It drains the
  outbox, escalates issues that breach their SLA, reclaims abandoned assignments, sends
  announcement pushes, runs AI moderation and cleans up old rows. Each cycle takes a Postgres
  advisory lock, so a second runner cannot repeat it.

Both use PostgreSQL 16 and, when `REDIS_URL` is set, Redis for shared rate limits and a short
read cache.

## The API

Everything new lives under `/api/v1` and answers with one envelope:

```json
{"success": true, "data": {}, "message": "", "errors": null, "request_id": "..."}
```

Lists put `{items, total, page, size}` in `data`. Errors use the same envelope with `success:
false`, and field errors in `errors`. The interactive reference is `/docs` (development only).

| Domain | Paths |
|---|---|
| Sign-in and account | `/api/v1/auth/*`, `/api/v1/me` |
| Issues | `/api/v1/issues` (report, list, nearby, search, photos, comments, upvotes, bookmarks, flags, disputes, surveys, timeline, SLA) |
| Workers | `/api/v1/workers/me/*` (tasks, availability, location, shifts, stats), `/api/v1/worker-complaints` |
| Notifications and rewards | `/api/v1/me/notifications`, `/api/v1/me/ward-subscriptions`, `/api/v1/announcements`, `/api/v1/rewards/*` |
| Places | `/api/v1/locations/*` (districts, talukas, wards, geocoding) |
| AI | `/api/v1/chat`, `/api/v1/ai/*` (transcription, report assist, translation) |
| Admin | `/api/v1/admin/*` (dashboard, issues, workers, citizens, admins, overrides, messages, announcements, geofences, flags, disputes, surveys, map) |
| Public | `/api/v1/public/*` (leaderboard, issue map), `/health/live`, `/health/ready` |
| Offline | `/api/v1/sync` replays actions the mobile app queued offline |

The old unversioned paths (`/issues`, `/admin/...`) are thin adapters over the same services,
kept for app releases that still call them. Both apps now call only `/api/v1`; the adapters go
once that release is out (P6 in the roadmap).

## How the code is layered

```
routes  →  services  →  repositories / integrations  →  core, constants, utils
```

- **Routes** (`app/api/v1/routes/`) parse the request and pick the response model. They never
  query the database or call an SDK.
- **Services** (`app/services/<domain>_service.py`) hold the business rules and own the
  transaction. One concept has one implementation: issue visibility, the leaderboard, ward
  health and SLA hours each live in exactly one service.
- **Repositories** (`app/repositories/`) are async `select()` queries on `BaseRepository`. They
  never commit.
- **Integrations** (`app/integrations/`) wrap third parties: Gemini, geocoding, Google sign-in,
  storage, SMS, email, push and Aadhaar. Each has a `console` backend that logs instead of
  sending.

## An issue's life

1. A citizen reports it (`POST /api/v1/issues`), optionally after
   `POST /api/v1/ai/report-assist` drafted the fields from a photo, voice note or text. The
   service checks the daily limit (10 a day) and looks for a duplicate: the same type in the
   same ward within 24 h, or, through Gemini embeddings, one meaning the same within 50 m and
   48 h. It then picks the ward and SLA hours and tries to auto-assign a
   worker in the area who is on shift and available.
2. The worker accepts it, or rejects it (it goes back for assignment), or blocks it (it stays
   with them, flagged for an admin).
3. The worker resolves it with an after-photo. Gemini compares it with the before-photo; a
   mismatch goes to admin review, never to a silent rejection. Points are paid through the
   rewards ledger, and the citizen gets a push and an SMS through the outbox.
4. The citizen rates the fix, or disputes it; an accepted dispute reopens the issue and takes
   the points back. Unfinished issues past their SLA are escalated by the jobs process.

## Where to look next

| For | Read |
|---|---|
| Setup, commands, settings | [README.md](../README.md), [RUN-LOCALLY.md](../RUN-LOCALLY.md) |
| Rules, naming, invariants | [CLAUDE.md](../CLAUDE.md) |
| Security model | [SECURITY.md](SECURITY.md) |
| Calling the API by hand | [POSTMAN-SETUP.md](POSTMAN-SETUP.md) |
| Day-to-day reference | [QUICK-REFERENCE.md](QUICK-REFERENCE.md) |
| Error monitoring | [SENTRY-INTEGRATION-GUIDE.md](SENTRY-INTEGRATION-GUIDE.md) |
| Backups | [RESTORE.md](../RESTORE.md) |
