# TapTap update — the server stops freezing, and Platform › Server shows why

**No migration.** No new Python packages. One new container (`monitor`, ~30 MB of memory).

## What was wrong

The server (2.9 GB of RAM, no swap) froze on the morning of Nov 30; on Nov 29 the kernel had already killed a
Celery process for lack of memory 10 times. The `live` worker ran 3 children of ~280 MB each plus the scheduler
(~830 MB), and pulled about 6 MB/s from Postgres.

The heavy read was the **expired-voucher archive pass**, which ran inside the 15-second live loop:

* Every 15 seconds it read up to 10,000 expired vouchers per business **with their router and business joined in**.
* Each business row carries its logo as a data: URL (up to 400 KB), so the logo was copied onto every voucher row.
* Vouchers waiting for an unreachable router were read in full every pass, only to be skipped by a 10-minute retry gate.

Smaller ones in the same loop: every light live pass read the router's whole user table copy with `raw_data` (unused
on a light pass), every active voucher of each router, and one Redis call per expired voucher; the minute-by-minute
chat email and notification tasks read every business (with logo) and looked up each conversation's people once per
message.

## The fix

* `core/voucher_archive.py`, `core/expiry.py`: archiving runs every `ARCHIVE_SWEEP_SECONDS` (300) instead of every
  15 s, never joins the business logo, and reads only the vouchers of routers whose retry window is open.
* `core/live.py`: light passes no longer read the user-table copy; `raw_data` and logos stay in the database.
* `core/expiry.py`: the "uptime used up" check only reads vouchers when a fresh read shows users at their limit;
  freed-device markers are read 500 at a time.
* `core/chat.py`, `core/notify.py`, `core/member_notifications.py`: no logo column; people looked up per conversation.
* `docker-compose.yml`: `live` runs 1 child (`--max-tasks-per-child=50 --max-memory-per-child=250000`), every
  service has a memory limit, `restart: unless-stopped`, log rotation (3 × 10 MB) and an OOM priority (Celery is
  killed before Postgres). Redis keeps cache entries under `REDIS_MAXMEMORY` (256 MB) and never drops Celery's
  queues. The worker and vouchers containers also replace a child that grows too big. Gunicorn replaces a worker
  after ~2000 requests.
* coturn restart loop: without `CHAT_TURN_SECRET` it waited 60 s, exited with an error and was started again, for
  ever. Now it says why once and stops, and a real crash is retried at most 5 times.

## New: Platform › Server

Superusers only, in the platform menu. A small read-only agent (`tools/hostmon`) collects the data; the web app never
touches the Docker socket.

* **Overview**: live gauges for CPU (per core), memory, swap, disk and load; where the memory goes (each container,
  the rest of the server, cache, free); network, disk, swap activity and memory pressure; containers against their
  limits; the biggest processes with the container they run in; and a server checklist (swap, earlyoom, fail2ban,
  SSH password logins, firewall, memory limits, log rotation, persistent journal, updates, pending reboot), each open
  item with the command that fixes it.
* **History**: 1 hour to 14 days of CPU, memory, memory by container (stacked), network, load, disk and TapTap's
  response time. OOM kills, crashes and restarts are marked on every chart, gaps show when the server was down, and
  the hover line moves across all charts together. CSV download.
* **Docker**: a card per container with status, health, uptime, restarts, OOM flag, live CPU and memory against its
  limit, network, PIDs, log size and rotation. **Logs** opens the container's recent logs with filter, errors only,
  follow, copy and download (every opening is in the support log).
* **Incidents**: a container that keeps stopping is one entry that counts ("keeps stopping (exit 1): 14× in 13 min")
  and quotes its last log lines; OOM kills (naming the container), earlyoom kills, crashes and clean reboots (read from the journal of
  each boot), stalls, container crashes, restarts and health, TapTap not answering, SSH attack days and fail2ban bans:
  a by-day heat map and a timeline.
* **Security**: failed SSH logins per hour, top attacking addresses (copy a `ufw deny` rule), usernames tried,
  successful logins (password or key), and a warning when logins come back at a steady interval (like the hourly
  logins on Nov 24–25).
* **Background tasks**: every Celery task's runs, time and **how much it grows the worker's memory** — the next heavy
  task shows itself here instead of in an OOM kill.
* **Alerts**: a banner on every platform page and an email to superusers (or `MONITOR_ALERT_EMAILS`) when memory
  passes 85 %, swap is in use, a disk fills, a container is unhealthy, restarting or killed for memory, the kernel
  kills a process, or TapTap stops answering. Each alert is emailed once (after 2 minutes), reminded every 6 hours,
  and followed by "Resolved".

## Install

On the server, first the host (once; safe to run again):

    cd /opt/taptap
    sh tools/server-hardening.sh 77.239.124.153     # swap, earlyoom, fail2ban, persistent journal, block that IP
    free -h                                          # Swap: 2.0Gi

Then TapTap (with this update in place — `git pull`, or `git apply taptap-server-monitor.patch`):

    echo "MONITOR_TOKEN=$(openssl rand -hex 24)" >> .env
    docker compose build web worker vouchers live monitor
    docker compose up -d --force-recreate
    docker compose ps                                # monitor: healthy

`turn` (coturn) is in a compose profile, so the command above does not touch it. Recreate it on its own, or remove
it if you do not run the TURN relay:

    docker compose --profile turn up -d --force-recreate turn     # with CHAT_TURN_SECRET set in .env
    docker compose --profile turn rm -sf turn                     # not using it: stop and remove

Open **Platform › Server**. History fills from now on (one point a minute, kept 14 days); incidents and SSH logins are
read back 7 days from the journal at the first start.

## Settings (.env, all optional)

| Setting | Default | |
|---|---|---|
| `MONITOR_TOKEN` | – | shared by web and monitor; recommended |
| `MONITOR_ALERT_EMAILS` | superusers | comma-separated |
| `MONITOR_ALERT_EMAIL` | `1` | `0` turns the emails off (the banner stays) |
| `MONITOR_MEM_WARN` / `MONITOR_MEM_CRIT` | 85 / 95 | % of RAM |
| `MONITOR_SWAP_ALERT_MB` | 100 | swap in use before it is an alert |
| `MONITOR_DISK_WARN` / `MONITOR_DISK_CRIT` | 85 / 95 | % |
| `MONITOR_PROBES` | `web=http://web:8000/static/brand/mark.svg` | add `site=https://your-domain/` for an end-to-end check |
| `MONITOR_KEEP_DAYS` | 14 | history kept by the agent |
| `LIVE_MEM_LIMIT`, `WEB_MEM_LIMIT`, `WORKER_MEM_LIMIT`, `VOUCHERS_MEM_LIMIT`, `DB_MEM_LIMIT`, `REDIS_MEM_LIMIT`, `MONITOR_MEM_LIMIT`, `TURN_MEM_LIMIT`, `TUNNEL_MEM_LIMIT` | 700m, 900m, 768m, 768m, 768m, 512m, 160m, 256m, 384m | container memory limits |
| `REDIS_MAXMEMORY` | 256mb | cache size inside Redis |
| `DB_SHARED_BUFFERS`, `DB_JIT`, `DB_AUTOVACUUM_WORK_MEM` | 128MB, off, 32MB | Postgres memory (Dec 2026); a container's file cache is shown apart and not warned on |
| `ARCHIVE_SWEEP_SECONDS` | 300 | how often expired vouchers are archived |

## Changed files

New: `core/server_monitor.py`, `core/views_server.py`, `core/task_telemetry.py`, `core/tests/test_server_monitor.py`,
`templates/core/platform/server.html`, `static/js/server-monitor.js`, `static/js/server-banner.js`,
`static/css/server-monitor.css`, `tools/hostmon/{agent.py,Dockerfile,README.md,test_agent.py}`,
`tools/server-hardening.sh`, this file.

Changed: `docker-compose.yml`, `docker-compose.tunnel.yml`, `entrypoint.sh`, `config/celery.py`, `config/settings.py`,
`core/urls.py`, `core/tasks.py`, `core/live.py`, `core/expiry.py`, `core/voucher_archive.py`, `core/chat.py`,
`core/notify.py`, `core/member_notifications.py`, `templates/core/platform/base.html`.

Tests: `python manage.py test core` and `python3 -m unittest tools/hostmon/test_agent.py`.
