#!/bin/sh
# Nightly backup on the production server: a verified database dump and photo archive into the
# `backups` volume (scripts/backup.sh), then a copy of both off the server (offsite-backup).
#
# Host crontab, daily at 02:30 server time:
#   30 2 * * * /home/ubuntu/civic-backend/deploy/nightly-backup.sh >> /home/ubuntu/civic-backup.log 2>&1
#
# Exits non-zero when either step fails, so the cron log shows which one.

set -eu

cd "$(dirname "$0")/.."
compose="docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml"

echo "[nightly] $(date -u +%Y-%m-%dT%H:%M:%SZ) backup"
$compose --profile backup run --rm backup

echo "[nightly] $(date -u +%Y-%m-%dT%H:%M:%SZ) off-server copy"
$compose --profile backup run --rm offsite-backup

echo "[nightly] $(date -u +%Y-%m-%dT%H:%M:%SZ) done"
