#!/usr/bin/env bash
# The only command the GitHub deploy key may run on the server. Its line in
# ~deploy/.ssh/authorized_keys is:
#
#   restrict,command="/home/deploy/civic-backend/deploy/ssh-release.sh" ssh-ed25519 AAAA... github-deploy
#
# GitHub sends "backend v1.2.0" or "frontend v1.2.0" as the SSH command. Anything else is refused,
# so a leaked deploy key can release a published tag and nothing more.
#
# A backend release first checks out its tag, so the compose files, Caddyfile and scripts match
# the image being started. The script is one function, so the checkout cannot change the part of
# it bash has not read yet, and every path out of it ends in exec or exit for the same reason.
#
# One release at a time: the script runs itself again under flock on deploy/.release.lock and
# holds it from before the checkout until release.sh ends, so a second approved release waits
# instead of checking out other scripts or switching containers under the first.

set -euo pipefail

RELEASE_LOCK_WAIT_SECONDS=1800

main() {
  local part version extra
  read -r part version extra <<<"${SSH_ORIGINAL_COMMAND:-}"
  if [[ -n "${extra:-}" || ! "${part:-}" =~ ^(backend|frontend)$ \
    || ! "${version:-}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "refused: expected 'backend vX.Y.Z' or 'frontend vX.Y.Z'" >&2
    exit 2
  fi

  cd "$(dirname "$0")/.."
  if [[ -z "${CIVIC_RELEASE_LOCKED:-}" ]]; then
    local status=0
    CIVIC_RELEASE_LOCKED=1 flock --wait "$RELEASE_LOCK_WAIT_SECONDS" --conflict-exit-code 75 \
      deploy/.release.lock "$PWD/deploy/ssh-release.sh" || status=$?
    if [[ "$status" -eq 75 ]]; then
      echo "refused: another release still held the lock after ${RELEASE_LOCK_WAIT_SECONDS}s" >&2
    fi
    exit "$status"
  fi

  if [[ "$part" == backend ]]; then
    git fetch --quiet --force --tags origin
    git -c advice.detachedHead=false checkout --quiet --detach "refs/tags/$version"
  fi
  exec deploy/release.sh "$part" "$version"
}

main "$@"
