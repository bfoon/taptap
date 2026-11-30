# TapTap host monitor agent

The data behind **Platform › Server**. One file (`agent.py`), Python standard library plus `journalctl`, run as the
`monitor` service in `docker-compose.yml`. About 30 MB of memory.

## What it reads (all read-only)

| Source | Mounted as | For |
|---|---|---|
| host `/proc` | `/host/proc:ro` | CPU, memory, swap, load, pressure, OOM-kill counter, disks I/O, processes and their container |
| host `/sys` | `/host/sys:ro` | network counters (fallback) |
| host `/` | `/host/root:ro,rslave` | disk usage, `/var/log/journal`, sshd_config, fail2ban.log, checklist files, container log sizes |
| Docker socket | `/var/run/docker.sock:ro` | containers, stats, events, logs — **GET requests only** |

The container is `read_only`, drops every capability and has `no-new-privileges`. No port is published: the web app
reaches it as `http://monitor:9100` on the internal network. With `MONITOR_TOKEN` set, every request but `/health`
needs `Authorization: Bearer <token>`.

## What it keeps

`/data/hostmon.sqlite3` (the `monitor_data` volume): one row per minute for the host, each container and each probe
(`MONITOR_KEEP_DAYS`, 14), incidents (30 days), SSH logins and failures, boots. The last 10 minutes at 5-second
resolution stay in memory for the live view. Roughly 30 MB on disk for 14 days.

## API

`/health` · `/v1/overview` · `/v1/history?range=1h|6h|24h|7d|14d` · `/v1/incidents?days=7&kind=` ·
`/v1/security?hours=24` · `/v1/alerts` · `/v1/checks` · `/v1/processes` · `/v1/logs?container=live&tail=500`

## Run it by hand

    docker compose logs -f monitor
    docker compose exec monitor python -c "import urllib.request,os;print(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:9100/v1/alerts',headers={'Authorization':'Bearer '+os.environ.get('MONITOR_TOKEN','')})).read().decode())"

## Tests

    python3 -m unittest tools/hostmon/test_agent.py
