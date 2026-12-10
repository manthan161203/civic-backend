#!/usr/bin/env bash
# docker compose with the production files, the secrets in .env and the release versions in
# deploy/.versions.env. Every production compose command goes through it:
#
#   deploy/compose.sh ps
#   deploy/compose.sh logs -f --tail 200 api
#
# deploy/.versions.env is written by deploy/release.sh and is not tracked by git.

set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
touch "$repo/deploy/.versions.env"
exec docker compose \
  --project-directory "$repo" \
  --env-file "$repo/.env" \
  --env-file "$repo/deploy/.versions.env" \
  -f "$repo/docker-compose.yml" \
  -f "$repo/deploy/docker-compose.prod.yml" \
  "$@"
