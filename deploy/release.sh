#!/usr/bin/env bash
# One release on the production server: pull the new images, back up and migrate (backend only),
# switch the containers, check health, and put the previous version back if the new one is
# unhealthy.
#
#   deploy/release.sh backend  v1.2.0    # civic-backend image
#   deploy/release.sh frontend v1.2.0    # civic-admin and civic-web images
#   deploy/release.sh all      v1.0.0    # both; the very first release must be this
#
# GitHub Actions runs it through deploy/ssh-release.sh after a tag is approved. A person can run
# it the same way to release or to roll back to an earlier tag.
#
# Migrations are never undone automatically: several cannot be reversed. A failed migration
# leaves the running release untouched. A rollback after a successful migration starts the
# previous code against the new schema, so every migration must keep working with the previous
# release's code (add first, remove in a later release). When one does not, restore the backup
# taken here (RESTORE.md).
#
# The whole script is one function, so bash has read all of it before a step can change it.
#
# One release at a time: unless deploy/ssh-release.sh already holds it, the script runs itself
# again under flock on deploy/.release.lock, waiting up to RELEASE_LOCK_WAIT_SECONDS for a release
# in progress to finish.

set -euo pipefail

RELEASE_LOCK_WAIT_SECONDS=1800

main() {
  local part="${1:-}" version="${2:-}"
  if [[ ! "$part" =~ ^(backend|frontend|all)$ || ! "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "usage: deploy/release.sh backend|frontend|all vMAJOR.MINOR.PATCH" >&2
    exit 2
  fi

  cd "$(dirname "$0")/.."
  if [[ -z "${CIVIC_RELEASE_LOCKED:-}" ]]; then
    local status=0
    CIVIC_RELEASE_LOCKED=1 flock --wait "$RELEASE_LOCK_WAIT_SECONDS" --conflict-exit-code 75 \
      deploy/.release.lock "$PWD/deploy/release.sh" "$part" "$version" || status=$?
    if [[ "$status" -eq 75 ]]; then
      log "another release still held the lock after ${RELEASE_LOCK_WAIT_SECONDS}s; nothing changed"
    fi
    exit "$status"
  fi

  local versions=deploy/.versions.env
  local last_good=deploy/.versions.last-good.env
  touch "$versions"

  local old_backend old_frontend new_backend new_frontend
  old_backend="$(read_key BACKEND_VERSION "$versions")"
  old_frontend="$(read_key FRONTEND_VERSION "$versions")"
  new_backend="$old_backend"
  new_frontend="$old_frontend"
  [[ "$part" != frontend ]] && new_backend="$version"
  [[ "$part" != backend ]] && new_frontend="$version"
  if [[ -z "$new_backend" || -z "$new_frontend" ]]; then
    log "no version of the other part is recorded yet: the first release must be 'all'"
    exit 2
  fi

  log "backend ${old_backend:-none} -> $new_backend, frontend ${old_frontend:-none} -> $new_frontend"
  write_versions "$versions" "$new_backend" "$new_frontend"

  # Nothing running changes until every new image is on this machine.
  if ! deploy/compose.sh pull --quiet api jobs migrate admin web; then
    log "pulling the images failed; the running release is untouched"
    write_versions "$versions" "$old_backend" "$old_frontend"
    exit 1
  fi

  if [[ "$part" != frontend ]]; then
    log "backup before migrating"
    deploy/compose.sh --profile backup run --rm backup
    log "migrating"
    if ! deploy/compose.sh run --rm migrate; then
      log "the migration failed; the running release is untouched"
      write_versions "$versions" "$old_backend" "$old_frontend"
      exit 1
    fi
  fi

  log "switching containers"
  deploy/compose.sh up -d --remove-orphans
  if is_healthy; then
    cp "$versions" "$last_good"
    docker image prune --force --filter "until=168h" >/dev/null || true
    log "release healthy"
    return 0
  fi

  log "the new release is unhealthy"
  if [[ -z "$old_backend" || -z "$old_frontend" ]]; then
    log "there is no previous release to go back to; see deploy/DEPLOY.md, Rollback"
    exit 1
  fi
  log "putting back backend $old_backend, frontend $old_frontend"
  write_versions "$versions" "$old_backend" "$old_frontend"
  # --no-deps: the previous migrate image does not know the newer schema and would fail.
  deploy/compose.sh up -d --no-deps api jobs admin web
  if is_healthy; then
    log "rolled back; the previous release is healthy"
  else
    log "the previous release is unhealthy too; see deploy/DEPLOY.md, Rollback"
  fi
  exit 1
}

# The value of KEY in an env file, or nothing.
read_key() {
  grep -E "^$1=" "$2" 2>/dev/null | tail -n 1 | cut -d= -f2- || true
}

write_versions() {
  printf 'BACKEND_VERSION=%s\nFRONTEND_VERSION=%s\n' "$2" "$3" >"$1.tmp"
  mv "$1.tmp" "$1"
}

# The API answers /health/ready (database and Redis reachable), and the admin console, the web
# app and the website answer through the internal network. Up to two and a half minutes.
is_healthy() {
  local port
  port="$(read_key PORT .env)"
  for _ in $(seq 1 30); do
    if curl -fsS --max-time 5 "http://127.0.0.1:${port:-8000}/health/ready" >/dev/null 2>&1 \
      && deploy/compose.sh exec -T caddy wget -q -T 5 -O /dev/null http://admin:3000/login \
      && deploy/compose.sh exec -T caddy wget -q -T 5 -O /dev/null http://web:8080/ \
      && deploy/compose.sh exec -T caddy wget -q -T 5 -O /dev/null http://web:8081/; then
      return 0
    fi
    sleep 5
  done
  return 1
}

log() {
  echo "[release] $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"
}

main "$@"
