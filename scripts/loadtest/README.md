# Load test

k6, run from its Docker image (`grafana/k6`), so nothing is installed. `civic-load.js` plays
citizens on `/api/v1`: the issue list, the nearby map, the profile and the public leaderboard,
with 1 to 3 s pauses, and now and then a report (10% of rounds, at most 8 per user) with a photo
(half of the reports).

The run fails when a target is missed: read p95 under 300 ms, write p95 under 600 ms, photo
upload p95 under 2 s, failed requests under 0.5%.

## On this machine

```bash
make loadtest-smoke              # 20 users, 30 s ramp, 1 min hold
VUS=50 HOLD=3m make loadtest-smoke
```

`run-local-smoke.sh` makes a fresh `civic_loadtest_test` database in the throwaway test Postgres
(5435), migrates it, seeds the users, starts the API on `127.0.0.1:8100` (two workers; no jobs,
Gemini, Sentry or Redis; uploads in a temporary folder), runs k6 and then removes all of it. The
dev database on 5434 is never used. A laptop is not the sizing reference, so this checks that the
script and the paths work, not that the targets hold at 500 users.

## Against a staging host

Every virtual user signs in as its own citizen, because rate limits count per user. The accounts
are made directly in the database, with tokens valid for `ACCESS_TOKEN_EXPIRE_MINUTES` (60 by
default), so seed shortly before the run:

```bash
DATABASE_URL=<staging database> uv run --frozen python scripts/loadtest/seed_users.py \
    --users 500 --output scripts/loadtest/.tokens.json --staging
make loadtest BASE_URL=https://<staging API> VUS=500      # 2 min ramp, 5 min hold
```

`--staging` is needed when the settings say `ENVIRONMENT=production`. The accounts (phones
`+9155` and eight digits, names `loadtest-<n>`, in a "Load Test" ward) and the issues they file
stay in that database: use a staging copy you can restore afterwards (RESTORE.md). A citizen may
report 10 issues a day, so a second run on the same day needs new accounts: `--first-index 500`.
`.tokens.json` is git-ignored; delete it after the run.
