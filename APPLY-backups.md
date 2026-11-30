# TapTap update — Backups: one click to back up, download, test and restore

**Built on the server-monitor update. No migration.** One new container (`backup`), two new Docker volumes
(`backups`, `router_backups`).

## What you get — Platform › Server › Backups

* **Back up now**: everything (database, setup files, server settings, router backups), the database only, or the
  setup only, with or without `.env`. A live checklist shows each step: counting every table, copying the
  database (table by table), reading the copy back, collecting the setup, packing one file.
* **Download** to your computer: one ordinary `.tar` file with a `README-RESTORE.md` inside that explains how to
  restore it on a brand-new server even without TapTap, and `SHA256SUMS` to check it.
* **Test restore**: proves a backup really works — it is loaded into a scratch database, every table is counted
  against the backup, and the scratch copy is removed. The result stays on the backup ("Restore tested 2 d ago").
* **Restore…** from a backup on the server, or **Restore from a file…** from your computer (drag and drop works;
  big files go up in pieces and resume after a dropped connection). Before anything changes you see:
  * the database now and in the backup, table by table (Vouchers 5,300 → 5,000)
  * whether the backup is from an older or newer TapTap
  * each setup file with what would change (passwords in `.env` are shown only as fingerprints)
  and you choose: the database, any of the setup files, the router backups. Then type the database name.
* **Safe restores**: a safety backup is made first; the backup is loaded into a **new** database and checked;
  TapTap is switched to it in a second or two; people stay signed in; the replaced data is **kept** — **Switch
  back** undoes the restore the same way.
* **Nightly backups** at 03:00 (UTC, the same as Banjul), keeping the last 7. A **timeline** of the last 30 days, and
  an alert (banner and email) when there has been no database backup for 36 hours or last night's failed.
* Every backup, download, restore, switch and delete is written to the support log.

Router backup files (`.rsc` / `.backup` that routers upload to TapTap) were kept inside the web container, so
recreating it — as the server-monitor update did — loses them. They now live on the `router_backups` volume and are
part of every full backup.

## Install

    cd /opt/taptap
    git apply taptap-backups.patch          # or copy the files from the zip
    docker compose build backup web worker live
    docker compose up -d
    docker compose ps backup                # healthy

Open Platform › Server › Backups and press **Back up now**, then **Test restore** on it, then **Download**.

## Settings (.env, optional)

| Setting | Default | |
|---|---|---|
| `BACKUP_HOUR` | 3 | nightly backup hour (UTC); `-1` turns nightly backups off |
| `BACKUP_KEEP` | 7 | nightly backups kept |
| `SERVER_NAME` | host name | appears in the file names |
| `BACKUP_MEM_LIMIT` | 384m | the helper's memory limit |

## Good to know

* Restoring needs free disk space of about the database's size plus the backup file; the restore window says so
  before you start. Kept databases use disk space: delete them from the Backups tab once you are sure.
* A backup from an older TapTap: after restoring, `docker compose restart web` brings the database up to date.
* Restored setup files take effect after `docker compose up -d --build` (the restore window gives the command).
* Behind nginx or Cloudflare, uploads go up in 4 MB pieces (smaller by themselves if the proxy refuses 4 MB).

Changed: `docker-compose.yml`, `core/views_server.py`, `core/urls.py`, `core/server_monitor.py`,
`config/settings.py`, `templates/core/platform/server.html`, `templates/core/platform/base.html`,
`static/js/server-monitor.js`, `static/css/server-monitor.css`, `tools/hostmon/agent.py` (+ its test).
New: `core/server_backup.py`, `static/js/server-backup.js`, `tools/backup/{service.py,Dockerfile,README.md,test_service.py}`,
this file. Tests: `python manage.py test core`, `python3 -m unittest tools/backup/test_service.py tools/hostmon/test_agent.py`.
