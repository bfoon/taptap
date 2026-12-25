# Platform › Server › Disk — where the disk goes, and clearing space safely

A new **Disk** tab on Platform › Server, and a small new container, `janitor`, that is allowed to clear space.

## Put it on the server

    cd /opt/taptap
    git pull
    docker compose up -d --build web worker live janitor

No migration. `MONITOR_TOKEN` in `.env` is used by the new container as well (same value as web and monitor).

## What the tab shows

- **Used, free, "fills in ~N days"** (from the monitor's last 7 days), and how much can be freed safely now.
- **Where the space goes**: Docker images, build cache, volumes (the database, backups, CDN files… each named),
  containers, container logs, system logs, package cache, the rest of the server.
- **Free up space**: each clean-up says what it removes and how much, and shows the exact list before anything goes.
  - **Safe** ones (Docker build cache, untagged images, old container logs, the journal beyond 500 MB, rotated logs,
    apt's cache, crash dumps, stray CDN and router backup files, the trash after 7 days) can also run by themselves.
  - **Careful** ones (unused images, stopped one-off containers, unnamed volumes, retired CDN files, databases kept by
    restores, old backups made by hand) only when someone presses, after the list.
  - **Free X safely** runs all the safe ones at once.
- **Clean by itself**: at 85 % down to 75 % by default, at most once an hour, with the clean-ups you tick.
- **TapTap's own data**: database size and biggest tables, backups, kept databases, CDN and router backup files.
- **Biggest folders** anywhere on the server, one folder at a time (only looks).
- **Trash**: stray files are moved aside first (same disk, instant). **Put back** for 7 days.
- **What was cleared**: by hand and by itself, with the disk before and after. Every clean-up is in the support log.

An alert appears on the server page when the disk will fill within a week at the current rate.

## The new container

`janitor` writes to the Docker socket, but only through an allow-list in `tools/janitor/janitor.py`: list, prune,
and remove unnamed volumes. It cannot create, start or exec a container, or remove a named volume. The host is
mounted read-only except `/var/log`, `/var/cache/apt`, `/var/lib/systemd/coredump` and Docker's `containers` folder.
Details: `tools/janitor/README.md`.

Without it, the tab still shows and clears TapTap's own files, and says how to start it.

## Files

- `tools/janitor/` (new): `janitor.py`, `Dockerfile`, `README.md`, `test_janitor.py`
- `docker-compose.yml`: the `janitor` service and its `janitor_data` volume
- `core/disk_care.py` (new), `core/views_server.py`, `core/urls.py`, `core/tasks.py` (`disk_care_tick`),
  `config/settings.py` (`JANITOR_URL`, beat every 10 minutes)
- `templates/core/platform/server.html`, `templates/core/platform/base.html`, `static/js/server-disk.js` (new),
  `static/css/server-monitor.css`
- `core/tests/test_disk_care.py` (new)
