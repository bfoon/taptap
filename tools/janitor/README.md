# TapTap disk helper ("janitor")

The engine behind **Platform › Server › Disk**. One file (`janitor.py`), standard-library Python, run as the `janitor`
service in `docker-compose.yml`. About 20 MB of memory.

The monitor agent only reads. This container is the one that may clear space, and only in the ways listed below.

## What it measures

| | How |
|---|---|
| the host's filesystems | `statvfs` through the read-only host root (`/host/root`) |
| Docker images, build cache, containers, volumes | Docker's `/system/df` |
| container log files | `<docker root>/containers/*/<id>-json.log*` |
| the system journal and other logs | `/var/log` |
| apt's package cache, crash dumps | `/var/cache/apt`, `/var/lib/systemd/coredump` |
| the biggest folders anywhere | a read-only walk of the host root, one filesystem, 25 s at most, cached 10 minutes |

## What it can clear

Every clean-up can be previewed first (`dry_run`, the default): the exact list of what would go.

| Recipe | | What goes |
|---|---|---|
| `build-cache` | safe | Docker build cache not used for a day |
| `dangling-images` | safe | images no tag points at and no container uses |
| `container-logs` | safe | rotated container logs; a current log over `JANITOR_LOG_MAX_MB` is emptied |
| `journal` | safe | archived journal files beyond `JANITOR_JOURNAL_MB`, or older than 30 days (never the active file) |
| `old-logs` | safe | rotated files in `/var/log` (`*.1`, `*.gz`, `*-20261101`…) older than 7 days |
| `apt-cache` | safe | downloaded `.deb` files (`apt-get clean`) |
| `core-dumps` | safe | crash dumps older than a day |
| `unused-images` | careful | tagged images over 7 days old that no container uses |
| `stopped-containers` | careful | stopped containers over 3 days old that docker compose does not manage (one-off runs) |
| `anonymous-volumes` | careful | unnamed volumes no container uses, over 7 days old |

**Never**: a named volume (the database, backups, CDN files), an image or a container in use, a compose service's
container, anything outside the folders mounted for it.

## How it is held in

- The Docker socket is mounted read-write (pruning needs it), but every request goes through an allow-list in
  `janitor.py` (`Docker.ALLOWED`): `GET` of `version`, `info`, `system/df`, `containers/json`, `images/json`; `POST` of
  `build|images|containers/prune`; `DELETE` of `volumes/<64 hex>` (unnamed volumes only). It cannot create, start,
  exec or remove a container, or remove a named volume.
- The host is mounted read-only (`/host/root`); only `/var/log`, `/var/cache/apt`, `/var/lib/systemd/coredump` and
  Docker's `containers` folder are writable.
- `read_only`, every capability dropped but `DAC_OVERRIDE` and `FOWNER` (to remove root-owned files there),
  `no-new-privileges`. No port is published; the web app reaches it as `http://janitor:9300`. With `MONITOR_TOKEN`
  set, every request but `/health` needs `Authorization: Bearer <token>`.

## Auto-clean

Every 5 minutes: when a filesystem is at or above `at` % (85), the safe recipes chosen run in order until it is under
`to` % (75), at most once an hour. The settings are changed on the page and kept in `/data/janitor.json` (the
`janitor_data` volume). Every clean-up, by hand or by itself, goes into `/data/history.json`.

TapTap's own clean-ups (stray CDN and router backup files, the trash, retired CDN files, kept databases, old backups
made by hand) are done by the web app itself: `core/disk_care.py`.

## Settings

| | Default | |
|---|---|---|
| `JANITOR_AUTO` | `1` | auto-clean on at the first start (then the page decides) |
| `JANITOR_AUTO_AT` / `JANITOR_AUTO_TO` | `85` / `75` | start at, clean down to (%) |
| `JANITOR_JOURNAL_MB` | `500` | journal size kept |
| `JANITOR_LOG_MAX_MB` | `100` | a current container log over this is emptied |
| `DOCKER_ROOT` | `/var/lib/docker` | where Docker keeps its data on the host |

## API

`/health` · `GET /v1/disk[?fresh=1]` · `GET /v1/biggest?path=/var` · `POST /v1/clean {"recipe", "dry_run", "by"}` ·
`GET|POST /v1/auto` · `GET /v1/history`

## Run it

    docker compose up -d --build janitor
    docker compose logs --tail 30 janitor

## Tests

    python3 -m unittest tools/janitor/test_janitor.py
