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
# it bash has not read yet.

set -euo pipefail

main() {
  local part version extra
  read -r part version extra <<<"${SSH_ORIGINAL_COMMAND:-}"
  if [[ -n "${extra:-}" || ! "${part:-}" =~ ^(backend|frontend)$ \
    || ! "${version:-}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "refused: expected 'backend vX.Y.Z' or 'frontend vX.Y.Z'" >&2
    exit 2
  fi

  cd "$(dirname "$0")/.."
  if [[ "$part" == backend ]]; then
    git fetch --quiet --force --tags origin
    git -c advice.detachedHead=false checkout --quiet --detach "refs/tags/$version"
  fi
  exec deploy/release.sh "$part" "$version"
}

main "$@"
