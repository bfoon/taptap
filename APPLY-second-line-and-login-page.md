# TapTap update — second internet line · login page after time runs out

Built on top of `APPLY-vouchers-go-first.md` (apply that one too). **No migration.** No new Python or app packages.

## 1. "Connected" with no login page after the time ran out (QR code too)

This was a regression from the "expired vouchers leave the router at once" update.

* **How the login page comes back.** When a voucher's time runs out, the router ends the session. The phone
  stays on the Wi-Fi with no internet and does not look for a login page again until it rejoins. TapTap therefore
  drops it from the Wi-Fi once (by MAC), and the login page pops up.
* **What broke.** On TapTap Link, the expiry clean-up forgot the voucher's devices **before** the step that frees
  the phones, and that step skipped vouchers whose removal was queued. The phones were only freed by the slow
  removal command, which waits behind every other voucher change. Customers stayed "connected" with no login page.
* **Fix** (`core/expiry_purge.py`, `core/expiry.py`):
  * The phones' MACs are read first and freed **at once** in the fast voucher lane: switch off, end sessions,
    drop from Wi-Fi.
  * Only deleting the user waits in the clean-up lane.
  * The normal expiry pass frees phones for vouchers whose removal is still queued too.

## 2. Sales stopped after the second line was connected

The router's login page lets customers log in even when TapTap does not answer within 4 seconds. Logins stopping
for everyone therefore points at the router's own internet, and with it TapTap Link. When TapTap Link fails, sold
vouchers do not reach the router and no sessions come back, so sales look like they stopped. A second line breaks
this in two ways that TapTap did not catch:

* **A route that ties with TapTap's lines.** A DHCP client adds its own default route at distance 1 by default.
  TapTap's quick recipe *Ports › DHCP WAN with NAT* did this too. Next to the health-checked lines TapTap manages,
  RouterOS sends about half of all connections out of the new line, TapTap Link's check-ins included. If that line
  has no real internet they fail, and nothing ever moves them back. TapTap's analysis called this "ECMP" and gave
  no warning.
* **The modem on the customers' side.** A modem plugged into a bridged LAN port (ether2–5 on a hAP), or a modem
  that hands out the customers' own address range, makes phones take the modem as their gateway. They skip the
  login page and cannot enter vouchers.

**Fix**

* **Quick recipe** (`core/agent.py`, `core/mikrotik.py`). With a TapTap Internet lines setup active, a new line adds
  **no** default route; Internet lines adds it as a health-checked line. Without a setup, it becomes a **backup**
  at distance 10.
* **Analysis** (`core/routeros_analysis.line_dangers`, version 7). It now flags, at the top of the warnings:
  * a default route with no health check that ties with, or beats, TapTap's lines;
  * a line whose modem gave the router an address in the HotSpot network;
  * a DHCP client running on the HotSpot port.
* **Alert** (`core/wan_analysis.alarm`, new notification **"An internet line stops customers"**, critical). It is
  sent when a sync finds either problem: once per problem per router every 6 hours.

## Apply

    cd /opt/taptap && git pull && docker compose up -d --build web worker live

## Tests

* New: `core/tests/test_line_dangers.py` (11 tests).
* `test_expiry_purge` was updated: phones are now freed at once.
* The related suites pass (743 tests). The full suite has only the 2 failures that already fail on master.
