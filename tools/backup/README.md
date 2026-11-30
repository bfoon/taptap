# TapTap backup helper

The engine behind **Platform › Server › Backups**: `service.py`, standard-library Python on the `postgres:16-alpine`
image (so `pg_dump` / `pg_restore` are exactly the database's version). Runs as the `backup` service in
`docker-compose.yml`, on the internal network only (`http://backup:9200`), protected by `MONITOR_TOKEN`.

## A backup file

One plain `.tar`, readable anywhere:

| Inside | |
|---|---|
| `manifest.json` | when, which server and code version, database size, **every table and its exact row count** (counted in the same snapshot pg_dump copies), migrations |
| `README-RESTORE.md` | how to restore it by hand on a brand-new server, without TapTap |
| `SHA256SUMS` | `sha256sum -c SHA256SUMS` checks every file |
| `database.dump` | `pg_dump -Fc` of the whole database |
| `setup/` | `.env`, docker-compose files, Dockerfiles, `entrypoint.sh`, `requirements.txt` |
| `host/` | copies of the server's own settings (nginx, fail2ban, earlyoom, ssh, sysctl, ufw, cron; never keys) and the container list, from the monitor agent |
| `routers/` | the RouterOS backup files TapTap keeps for routers |

Every backup is read back with `pg_restore --list` right after it is made. **Test restore** loads it into a scratch
database, counts every table against the manifest, and drops the scratch copy.

## A restore

1. checks the file (checksums) and the free space
2. makes a safety backup of the data now
3. loads the backup into a **new** database (`<db>_restore_<time>`), runs `ANALYZE`, counts every table
4. copies current sign-in sessions into it (people stay signed in)
5. swaps: blocks connections to the live database, ends them, renames it to `<db>_prev_<time>` and the new one to
   `<db>` — a second or two
6. puts chosen setup files back (`.env`, compose…), keeping each old one as `*.before-restore-<time>`

The live database is never overwritten in place. **Switch back** swaps a kept `<db>_prev_<time>` in the same way.
If anything fails before the swap, the half-loaded copy is dropped and nothing changes.

## Settings

| | Default | |
|---|---|---|
| `BACKUP_HOUR` | `3` | nightly full backup at this hour, container time (UTC); `-1` turns it off |
| `BACKUP_KEEP` | `7` | nightly backups kept (made-by-hand and uploaded ones are kept until you delete them) |
| `BACKUP_SAFETY_KEEP` | `3` | "before restore" backups kept |
| `BACKUP_MAX_UPLOAD_MB` | `20480` | largest file accepted from the browser |
| `SERVER_NAME` | the host name | used in file names |

Backups live in the `backups` volume (`docker volume inspect taptap_backups`). A copy that stays on the server is
lost with the server: download them.

## Tests

    python3 -m unittest tools/backup/test_service.py

With PostgreSQL 16 client tools on PATH and `PGHOST`/`PGUSER`/`PGPASSWORD` pointing at a server where that user is a
superuser, the end-to-end tests run too (on their own throwaway database).
