#!/bin/sh
# Take a compressed, verified pg_dump of the civic database, and an archive of the photos.
# ===================================================================================
#
# There was no backup of any kind. The only durability mechanism was the
# `pgdata` named volume, and `docker compose down -v` — documented in the README
# two lines below the safe variant — destroys it. Compounding that, three of the
# integrity migrations are explicitly non-reversible, so `alembic downgrade`
# cannot get you out of a bad deploy either.
#
# Run one:
#     docker compose --profile backup run --rm backup
#
# Schedule it (host crontab, daily at 02:30):
#     30 2 * * * cd /path/to/civic-backend && docker compose --profile backup run --rm backup
#
# Restore — see RESTORE.md. Practise it before you need it.

set -eu

: "${POSTGRES_USER:=civic}"
: "${POSTGRES_DB:=civic}"
: "${BACKUP_RETENTION_DAYS:=14}"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="/backups/civic_${STAMP}.dump"

echo "[backup] dumping ${POSTGRES_DB} as ${POSTGRES_USER} -> ${OUT}"

# Custom format (-Fc): compressed, and restorable selectively with pg_restore.
# --no-owner so the dump can be restored into a database owned by a different
# role, which is what happens on any restore-to-a-fresh-environment drill.
pg_dump \
  --host=db \
  --username="${POSTGRES_USER}" \
  --dbname="${POSTGRES_DB}" \
  --format=custom \
  --no-owner \
  --file="${OUT}"

# A dump you have not verified is not a backup. pg_restore --list fails on a
# truncated or corrupt archive, which is the failure mode that otherwise stays
# invisible until the day you need it.
if ! pg_restore --list "${OUT}" > /dev/null 2>&1; then
    echo "[backup] FAILED: ${OUT} is not a readable archive" >&2
    rm -f "${OUT}"
    exit 1
fi

SIZE="$(du -h "${OUT}" | cut -f1)"
echo "[backup] ok: ${OUT} (${SIZE}), archive verified"

# Prune old dumps. Runs after the new one is verified, so a failing backup
# never deletes the last good copy.
DELETED="$(find /backups -name 'civic_*.dump' -type f -mtime "+${BACKUP_RETENTION_DAYS}" -print -delete | wc -l)"
echo "[backup] pruned ${DELETED} dump(s) older than ${BACKUP_RETENTION_DAYS} days"

# Photos. With STORAGE_BACKEND=local they live in the uploads_data volume (mounted read-only
# at /uploads), not in Postgres, so a database dump alone restores issues whose photos are
# gone. With Cloudinary the folder is empty and this archives nothing, which is harmless.
if [ -d /uploads ]; then
    PHOTOS_OUT="/backups/civic_uploads_${STAMP}.tar.gz"
    echo "[backup] archiving photos /uploads -> ${PHOTOS_OUT}"
    tar -czf "${PHOTOS_OUT}" -C /uploads .
    # Same rule as the dump: an archive that cannot be listed is not a backup.
    if ! tar -tzf "${PHOTOS_OUT}" > /dev/null 2>&1; then
        echo "[backup] FAILED: ${PHOTOS_OUT} is not a readable archive" >&2
        rm -f "${PHOTOS_OUT}"
        exit 1
    fi
    PHOTO_COUNT="$(tar -tzf "${PHOTOS_OUT}" | grep -c -v '/$' || true)"
    PHOTOS_SIZE="$(du -h "${PHOTOS_OUT}" | cut -f1)"
    echo "[backup] ok: ${PHOTOS_OUT} (${PHOTOS_SIZE}, ${PHOTO_COUNT} file(s)), archive verified"
    DELETED_PHOTOS="$(find /backups -name 'civic_uploads_*.tar.gz' -type f -mtime "+${BACKUP_RETENTION_DAYS}" -print -delete | wc -l)"
    echo "[backup] pruned ${DELETED_PHOTOS} photo archive(s) older than ${BACKUP_RETENTION_DAYS} days"
else
    echo "[backup] no /uploads mounted; photos not archived"
fi
