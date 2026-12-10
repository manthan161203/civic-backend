#!/usr/bin/env bash
# A small load test on this machine, isolated from the dev database.
#
# 1. A fresh database, civic_loadtest_test, in the throwaway test Postgres (127.0.0.1:5435),
#    migrated to head. The dev database on 5434 is never touched.
# 2. Load-test citizens and their tokens (seed_users.py).
# 3. The API on 127.0.0.1:8100 (two workers, no jobs, no Gemini, no Sentry, uploads in a
#    temporary folder), then k6 in Docker against it.
# 4. The API stopped, the database dropped and the temporary files removed, even on failure.
#
# VUS (default 20), RAMP (30s) and HOLD (1m) are passed on to k6. K6_IMAGE picks the image.
set -euo pipefail

cd "$(dirname "$0")/../.."
SCRIPT_DIR=scripts/loadtest
DATABASE=civic_loadtest_test
PORT=8100
DATABASE_URL="postgresql://civic:civic@127.0.0.1:5435/$DATABASE"  # pragma: allowlist secret
K6_IMAGE=${K6_IMAGE:-grafana/k6}
VUS=${VUS:-20}
WORK_DIR=$(mktemp -d)
TOKENS_FILE=.tokens.json
API_PID=""

[[ "$DATABASE_URL" == *":5435/$DATABASE" && "$DATABASE" == *test* ]] || {
  echo "refusing: not the throwaway test database" >&2
  exit 1
}

psql_test() { docker compose exec -T testdb psql -U civic -v ON_ERROR_STOP=1 -q -d "$1"; }

cleanup() {
  [[ -n "$API_PID" ]] && kill "$API_PID" 2>/dev/null && wait "$API_PID" 2>/dev/null || true
  echo "DROP DATABASE IF EXISTS $DATABASE WITH (FORCE);" | psql_test civic_test || true
  rm -rf "$WORK_DIR" "$SCRIPT_DIR/$TOKENS_FILE"
}
trap cleanup EXIT

echo "== database $DATABASE on 5435"
docker compose --profile test up -d --wait testdb
echo "DROP DATABASE IF EXISTS $DATABASE WITH (FORCE); CREATE DATABASE $DATABASE;" \
  | psql_test civic_test
DATABASE_URL="$DATABASE_URL" nice -n 19 uv run --frozen alembic upgrade head 2>&1 | tail -1

echo "== $VUS load-test citizens"
DATABASE_URL="$DATABASE_URL" uv run --frozen python "$SCRIPT_DIR/seed_users.py" \
  --users "$VUS" --output "$SCRIPT_DIR/$TOKENS_FILE"

echo "== API on 127.0.0.1:$PORT (log: $WORK_DIR/api.log)"
env DATABASE_URL="$DATABASE_URL" ENVIRONMENT=development RUN_BACKGROUND_JOBS=false \
  GEMINI_API_KEY= SENTRY_DSN= REDIS_URL= GEOCODING_BACKEND=console STORAGE_BACKEND=local \
  UPLOADS_DIR="$WORK_DIR/uploads" SMS_BACKEND=console PUSH_BACKEND=console \
  EMAIL_BACKEND=console LOG_LEVEL=WARNING \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --workers 2 \
  >"$WORK_DIR/api.log" 2>&1 &
API_PID=$!
for _ in $(seq 1 60); do
  curl -sf "http://127.0.0.1:$PORT/health/live" >/dev/null && break
  sleep 1
done
curl -sf "http://127.0.0.1:$PORT/health/live" >/dev/null || {
  echo "the API did not start:" >&2
  tail -20 "$WORK_DIR/api.log" >&2
  exit 1
}

echo "== k6 ($K6_IMAGE), $VUS users"
nice -n 19 docker run --rm -i \
  -v "$PWD/$SCRIPT_DIR:/scripts:ro" -w /scripts \
  -e BASE_URL="http://host.docker.internal:$PORT" -e TOKENS_FILE="$TOKENS_FILE" \
  -e VUS="$VUS" -e RAMP="${RAMP:-30s}" -e HOLD="${HOLD:-1m}" \
  "$K6_IMAGE" run --quiet civic-load.js
