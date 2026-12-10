# Quick reference

The page to keep open while working on the backend. The full rules are in
[CLAUDE.md](../CLAUDE.md); setup is in [RUN-LOCALLY.md](../RUN-LOCALLY.md).

## Commands

| Command | Does |
|---|---|
| `make run` / `make run-jobs` | API on 127.0.0.1:8000 with reload / the jobs process |
| `make migrate` / `make seed` | Dev Postgres (5434) up and migrated / districts, talukas, wards |
| `make test` / `make test-fast` | All tests with the coverage floor / stop at the first failure |
| `make lint` / `make format` / `make typecheck` | ruff, ruff with fixes, mypy |
| `make check` | Everything CI runs |
| `make migration m="…"` | Autogenerate a migration (ask before any schema change) |
| `make add pkg=<name>` / `make upgrade` | Add a dependency / move every dependency, then check |
| `make audit` | Vulnerability and secret scan |
| `make loadtest-smoke` | 20-user k6 run against a throwaway API and database |

Run heavy commands one at a time, under `nice -n 19`.

## Where things go

| You are adding | Put it in |
|---|---|
| A route | `app/api/v1/routes/<domain>_routes.py` (admin: `app/api/v1/routes/admin/`), registered in `app/api/v1/router.py` |
| Business logic | `app/services/<domain>_service.py`; it owns the transaction |
| A query | `app/repositories/<domain>_repository.py` on `BaseRepository`; never commit there |
| Request and response models | `app/schemas/<domain>_schemas.py` |
| A table or column | `app/models/<entity>_model.py` plus a migration in `alembic/versions/` |
| A third-party call | `app/integrations/<area>/<provider>_client.py`, with a `console` backend |
| A background task | `app/jobs/<job>_job.py`, called from `job_runner.py` |
| A constant or enum | `app/constants/<topic>.py` (`StrEnum` for roles, statuses, priorities) |
| A setting | `app/core/config.py` plus `.env.example`, and a README row if people set it |
| A test | `tests/test_<domain>_<topic>.py`; helpers in `tests/support/` |

## Helpers to reuse, not rewrite

| Need | Use |
|---|---|
| Current user, role guard | `get_current_user_async`, `require_role_async(UserRole...)` (`app/core/deps.py`) |
| Limit to an admin's area | `apply_admin_scope`, `user_scope_filter`, `user_in_area` |
| Which issues a user may see | `restrict_to_listable_issues`, `restrict_to_readable_issues` (`issue_access_service`) |
| Change an issue safely | `find_live_for_update` (row lock; a timeout is a 409) |
| Send a push or SMS | `outbox_service.queue_push` / `queue_sms`, or `notification_service.notify` / `queue_status_sms` (all queue; the jobs process sends) |
| Distance, bounding box | `haversine_km`, `bounding_box` (`app/utils/geo_math.py`) |
| SLA hours | `sla_hours_for` (`app/constants/sla.py`) |
| Current time | `now_utc()` (`app/core/time.py`) |
| Store a photo | `upload_image_or_raise` (`app/integrations/storage/storage_client.py`) |
| Call Gemini | `gemini_client.generate` / `generate_structured` / `embed`; prompts in `prompts.py` |
| A paged list | `PageParams` / `get_page_params`, `build_page`, `ApiResponse[PageResponse[T]]` |
| An error | a `CivicException` subclass from `app/core/exceptions.py` |
| A log line | `get_logger(__name__)` with `%` arguments |

## Names

`get_` returns one or raises; `find_` returns one or `None`; `list_` returns many;
`create_`/`update_`/`delete_` write; `is_`/`has_`/`can_`/`should_` return a bool. Units go in
names (`timeout_seconds`, `radius_km`). No `data`, `temp`, `obj`, `res` or single letters. Test
names read `test_<subject>_<expected outcome>_<condition>`.

## Local ports

| Port | Service |
|---|---|
| 8000 | API (`make run`) |
| 5434 | Dev Postgres: never run Alembic or tests against it |
| 5435, 6384 | Throwaway test Postgres and Redis (`make test-db`) |
| 8100 | The API that `make loadtest-smoke` starts and stops |

## Before you push

- `make check` passes; every bug fix has a test that failed before it.
- A model change has a migration, and there is still one Alembic head.
- README.md has the branch's row in "Status and recent changes", and any section the change made
  wrong is fixed. CLAUDE.md too, if a rule or the architecture changed.
- Commits are Conventional Commits with a bullet body, and carry no attribution.
