# Backup and restore

## Why this file exists

Until recently there was no backup of any kind. The only durability mechanism was
the `pgdata` named volume — and `docker compose down -v` destroys it. Three of
the integrity migrations are explicitly non-reversible, so `alembic downgrade`
cannot rescue a bad deploy either. Without a dump, a mistake was unrecoverable.

## Taking a backup

```bash
docker compose --profile backup run --rm backup
```

Writes a compressed custom-format dump to the `backups` volume and **verifies it**
with `pg_restore --list`, then archives the photos from the `uploads_data` volume beside
it (`civic_uploads_<stamp>.tar.gz`, verified with `tar -t`; see [Photos](#photos)), before
pruning anything older than
`BACKUP_RETENTION_DAYS` (default 14). A dump that fails verification is deleted
and the script exits non-zero, so a broken backup never silently replaces a good
one.

Schedule it from the host crontab:

```cron
30 2 * * * cd /path/to/civic-backend && docker compose --profile backup run --rm backup >> /var/log/civic-backup.log 2>&1
```

Copy the dumps and photo archives off this host. A backup on the same disk as the database is not a
backup — it is a second copy of the same failure domain.

```bash
docker run --rm -v civic_backups:/backups -v "$PWD/offsite":/out alpine \
  sh -c 'cp /backups/*.dump /out/'
```

## Listing what you have

```bash
docker compose --profile backup run --rm --entrypoint sh backup \
  -c 'ls -lh /backups/'
```

## Restoring

### Practise first, into a scratch database

This is the drill. Run it after any change to the backup setup — a restore path
you have never exercised is a guess.

```bash
DUMP=/backups/civic_YYYYMMDDTHHMMSSZ.dump

docker compose --profile backup run --rm --entrypoint sh backup -c "
  psql -h db -U civic -d postgres -c 'CREATE DATABASE civic_restore_drill;'
  pg_restore -h db -U civic -d civic_restore_drill --no-owner $DUMP
  psql -h db -U civic -d civic_restore_drill -c 'select count(*) from users;'
  psql -h db -U civic -d civic_restore_drill -c 'select version_num from alembic_version;'
  psql -h db -U civic -d postgres -c 'DROP DATABASE civic_restore_drill;'
"
```

Check that `alembic_version` matches the revision the application code expects.
A dump from before a migration restores a schema the current code cannot run
against — you must either restore the matching code revision or run
`alembic upgrade head` afterwards.

### Real restore, over the live database

Stop everything that writes first. `pg_restore` into a database with open
connections leaves you with a half-restored schema.

```bash
# 1. Stop the writers, keep the database up
docker compose stop api jobs

# 2. Recreate the database empty
docker compose exec db psql -U civic -d postgres -c \
  "DROP DATABASE civic WITH (FORCE);"
docker compose exec db psql -U civic -d postgres -c \
  "CREATE DATABASE civic OWNER civic;"

# 3. Restore
docker compose --profile backup run --rm --entrypoint sh backup -c \
  "pg_restore -h db -U civic -d civic --no-owner /backups/civic_YYYYMMDDTHHMMSSZ.dump"

# 4. Bring the schema up to the code's expectation
docker compose run --rm migrate

# 5. Start the writers
docker compose up -d api jobs
docker compose logs -f api | head -30
```

### Photos

With `STORAGE_BACKEND=local`, uploaded photos live in the `uploads_data` volume, not in
Postgres. Every backup run archives them next to the dump, as
`civic_uploads_<stamp>.tar.gz` in the `backups` volume (the backup container mounts the
photos read-only, checks the archive with `tar -t`, and prunes on the same schedule as the
dumps). Restore the photos from the same run as the database, or issues keep photo URLs that 404:

```bash
docker compose stop api jobs
docker run --rm -v civic_uploads_data:/uploads -v civic_backups:/backups:ro alpine \
  tar xzf /backups/civic_uploads_<stamp>.tar.gz -C /uploads
docker compose start api jobs
```

Local photo links are stored as paths (`/uploads/...`) with no address in front, so a
restore works behind any address. Rows written before 2026-12-09 still carry
`http://<old address>`; the API drops that address when it answers, so they work too.

## Recovery objectives

The current setup gives you, at a daily cadence:

- **RPO** (data you can lose): up to 24 hours.
- **RTO** (time to recover): minutes — the dump of a small database restores fast.

If 24 hours of lost reports is unacceptable, daily `pg_dump` is the wrong tool:
turn on WAL archiving for point-in-time recovery, or move to a managed Postgres
with continuous backup. That is a deployment decision, not an application one.
