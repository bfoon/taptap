# TapTap update — Line fit: fix line problems from TapTap · restart alerts · crossed health checks

Built on master (6b58e0b). **One small migration** (`0152_net_test_line_fit`: a new test kind; no table change). The
web container applies it by itself at start. No new Python or app packages.

## Why

On 10 Dec the hAP ax³ "TapTap K" had three problems that only showed as "customers cannot log in or browse":

1. **Line 1 only carried packets up to ~1,400 bytes.** It answered pings, so every health check said "working".
   Customers' connections through it opened and then hung: no login page, a QR page that did not load. It was fixed
   by hand with two "MSS" rules.
2. **Line 1's port had power-over-cable on "auto-on"** with nothing to power.
3. **The router restarted several times a day** (power cuts). Nobody was told, and every restart signs all
   customers out.

On top of that, older "TapTap check" routes sent each line's health check out of the **other** modem.

## Line fit (`core/line_fit.py`, new section on **Internet lines**)

**"Check & fix lines".** For every internet line (at most 4), on the router itself:

* **Packet size.**
  * A temporary route sends one test address (Quad9) out of **that line only**.
  * Small pings first: does the line pass traffic at all?
  * Then "do not fragment" pings from 1,500 bytes down. The largest that answers is the line's packet size.
  * The route is removed at once.
* **Fix.**
  * Under 1,500 bytes: two rules for that port make new connections fit (MSS = size − 40), tagged
    `TapTap MTU <port>`.
  * They are kept when right and replaced when the size changes.
  * They are removed when the line carries full-size packets again.
  * The hand-made "TapTap: line 1 small packets (MSS 1360)" rule is replaced by them.
* **Port power.** Power-over-cable set to "auto-on" with nothing drawing power is switched off. A port that is
  powering something is never touched.
* **Clear results.** Each line shows Full size / Fixed / Too small / Down / Broken, in plain words, with the router's
  uptime.

**How it travels.**

* TapTap Link: one small command per line. Each fits a single check-in on RouterOS 6 and 7.
* Direct API / Tunnel: every line on one connection.

**It runs by itself:**

* after an Internet lines change is confirmed;
* the first time a sync sees the router;
* when the router's line ports change;
* once a day.

The owner gets a notification when something was fixed or a line is badly broken.

## Restart alerts

At every TapTap Link check-in TapTap compares the router's uptime. If it went down, the router restarted, and the
owner is told at once with a new notification, **"A router restarted"**:

* when it came back;
* how long it had been up;
* that several restarts a day usually mean power cuts, so a UPS for the router and the modems helps;
* that phones on other access points may stay "connected" without a login page.

The Line fit section shows the restarts of the last 24 hours.

## Crossed health checks (analysis v8)

A route that sends a line's health-check address out of **another** modem is now a top warning, with an alert. For
example, an old "TapTap check Starlink 2" route sending 8.8.8.8 out of ether3 while ether1 is checked with 8.8.8.8.
Applying Internet lines again switches such routes off; that was in the previous update.

## Apply

    cd /opt/taptap && git pull && docker compose up -d --build --force-recreate web worker live

Then open **Internet lines** for TapTap K and press **Check & fix lines**. It finds line 1's ~1,400-byte limit and
replaces the hand-made rules with its own, and checks the port power.

## Tests

* New: `core/tests/test_line_fit.py` (15 tests).
* The full suite (1447 tests) passes except the 2 failures that already fail on master.
