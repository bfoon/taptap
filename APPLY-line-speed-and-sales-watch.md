# Internet line speeds, main line (manual / automatic), router-down band, sales-drop alerts — phone app 1.11

**Server + app. One migration (`0146_line_speed_and_sales_drop`).**

## 1 · Each line's speed, two gateways = two speeds

| Where | What |
|---|---|
| Website › Router › **Internet lines** — new **Speed & main line** panel at the top | One card per line: download / upload **now** (3-minute sparkline, every 5 s), how full it is (live ÷ tested speed), tested speed, reply time, loss — and whether it may be the main line, with the reason |
| Phone › Routers › a router — new **Internet lines** card | Each line's ↓ / ↑ now (every 8 s). Tap → **Speed & main line**, the same as the website |

Live speeds come from Line Hub's reading (RouterOS `monitor-traffic` on Direct API / Tunnel, the TapTap Link heartbeat counters on Link), cached 3 s so the website and phones share one reading.

## 2 · Speed tests

* **Each line on its own, router → internet.** TapTap adds a temporary `/32` route for `speed.cloudflare.com` through the line being tested (the Internet Doctor's probe trick), downloads 1 MB, then 8–20 MB on fast lines, pings through the same route, and removes the route at once (also whatever a cut-off test left). Customers keep their own line.
  The line's own byte counter must grow by at least the download — if it does not, the download left by another line and the test says so instead of showing a wrong speed.
  The route comment starts with `TapTap Doctor speed …`, which every TapTap route reader already skips.
* **TapTap ↔ router.** How fast the router answers TapTap (API reply time), its ping to TapTap, and a download from TapTap (`/api/agent/v1/lineblob`, signed link valid 15 min, max 6 MB, 12 per 10 min per router).
* The phone also times **this phone → TapTap**; a strip shows every hop: phone → TapTap → router → internet.
* Direct API / Tunnel: run on the default Celery worker (a thread if no broker). TapTap Link: a `nettest` command at the next check-in (validated again in `agent.queue`). One run per router at a time, 12 runs per router per hour (they use real data — the screen says how much).
* Results are Network tools tests (kinds `wanspeed`, `reach`) and show in its history too.

## 3 · The main line

* **I choose**: *Make main* on a line → TapTap shows what will happen (who uses which line, the backup order, that a “Share the load” setup becomes “Backup line”, the safety timer) → applies Internet lines' **Backup line** with that line first through the normal apply (safety timer on the router, confirms itself once TapTap reaches the router again; through Link the usual Link apply).
* **Automatic**: TapTap keeps the fastest working, tested line as main. It switches only when another line is **1.5× faster**, at most every 30 minutes, never during another Internet lines change — and tells you (bell + phone) when it did. Optionally re-tests the lines every 6 / 12 / 24 h (the data it uses is shown). The router itself moves customers to the backup within seconds when the main line fails, as before.
* **Refused as main**, with the reason: a line that is down, not tested yet (*Test & make main* tests it first), losing ≥ 50 % of pings, under **2 Mbit/s**, or under a third of the fastest working line. Between a third and two thirds it is allowed with a warning.
* Advice (website + phone), most urgent first: line down (and where customers are now), a backup clearly faster than the main line (*Make … main*), main line weak, a line nearly full (≥ 85 % of its tested speed), losing pings, untested or old speeds, slow TapTap ↔ router, only one line, lines sharing the load.
* Every main-line change is kept (last 20) with who / automatic and why.

## 4 · Router down → band on the phone's Today page

A red band at the top of **Today** for each router that is offline (not for a planned restart — that is a blue band): how long, since when, the last reason TapTap saw, and what to check. Tap opens the router. Only for roles that see routers.

## 5 · Sales fell on a router → notification + band

New business alert **“Sales on a router fell below usual”** (`sales_drop`): a router's sales in the last *N* hours (default 3) are compared with the **median of the same hours on each of the last 7 days** (only days the router existed). It fires when they fell by at least *X* % (default 50 %), with what may explain it: router offline, nobody connected, no unsold vouchers left for it, a slow line tested today, or people online but not buying. Routers that usually sell fewer than 3 in that window are not judged. Opening hours (default 08–22) keep it quiet at night.

* Reaches the phones like every business alert (owners, and roles with daily sales / reports / network).
* The migration switches it **on** for every business that has a router (3 h, 50 %, 08–22). Change or pause it on **Alerts › Business alerts** — the phone band follows the rule (paused = no band).
* The phone's Today page shows an amber band per router that fell.

## Install

    cd /opt/taptap
    git apply taptap-line-speed-and-sales-watch.patch        # or copy the files from the zip
    docker compose build && docker compose up -d             # migrate runs at start (0146)

The beat schedule gains `taptap-line-auto` (every 10 min, default worker). Nothing to configure.

**Phone app 1.11.0 (13)**: build as usual (`mobile/`); no new permissions, no native changes.

## Files

Server: `core/line_speed.py` (new), `core/sales_watch.py` (new), `core/views_mobile_lines.py` (new), `core/models_line_speed.py` (new),
`core/migrations/0146_line_speed_and_sales_drop.py` (new), `core/nettools.py`, `core/agent.py` (validation), `core/business_alerts.py`,
`core/mobile_push.py`, `core/views_traffic.py`, `core/views_mobile.py` (home → `attention`), `core/models.py`, `core/models_events.py`,
`core/models_nettools.py`, `core/tasks.py`, `core/apps.py`, `core/urls.py`, `config/settings.py`,
`templates/core/wan_designer.html`, `templates/core/alerts.html`, `templates/core/network_tools.html`,
`static/js/line-speed.js` (new), `static/css/line-speed.css` (new), `static/js/nettools.js`.
Tests: `core/tests/test_line_speed.py` (31).

App: `mobile/lib/screens/router_lines_screen.dart` (new), `mobile/lib/widgets/attention_band.dart` (new),
`mobile/lib/screens/routers_screen.dart`, `mobile/lib/screens/today_screen.dart`, `mobile/lib/screens/shell.dart` (alert links open the router / its lines),
`mobile/pubspec.yaml`, `mobile/lib/app/version.dart`, `mobile/WHATS_NEW.md`, `mobile/test/widget_test.dart` (6 new tests).
