# TapTap update — new vouchers go at once · "valid but cannot connect" · load balancing

Built on master (5c6ad23). **No migration.** No new Python or app packages.

## 1. New vouchers stayed "Waiting for the router"

**Cause.** This came from the previous update (expired vouchers leave the router at once).

* TapTap Link sends at most about 3.6 KB of commands per router check-in. Voucher commands go **oldest first**.
* The new expiry clean-up queued large "remove expired vouchers" commands: up to 10 per router every 2 minutes,
  50 codes each, plus a list of phones.
* These are voucher commands too, so everything newer waited behind them:
  * newly sold vouchers;
  * the voucher a customer was typing at the login page.
* A new batch is only queued once the previous one has left, so the whole voucher queue piled up.

**Fix**

* Expired-voucher clean-up now rides **last** in every check-in, behind all other voucher work, and at most one per
  check-in (`core/agent.py`).
* Only **one** clean-up command per router is on its way at a time, with 20 codes (`core/expiry_purge.py`).
* The push made when a customer types a code at the login page is sent **first**, ahead of any backlog
  (`core/voucher_ready.py`, `core/voucher_priority.front`).
* **Add time** on an expired voucher whose removal is still waiting takes it out of that removal. A removal that has
  already left makes TapTap send the voucher again in full.
* Picking out the clean-up commands is done in Python. Excluding a JSON key in SQL would also have dropped every
  command without that key, so voucher-bin removals would never have been sent.

**Note.** If a router shows vouchers as **"Waiting"** (Held), that is its Sync control setting ("quiet hours" or
"manual"), set by the owner. Set it to **Instant** under *Routers › Sync control* to send new batches at once.

## 2. "Shows a device on the voucher, says valid, but cannot connect"

**Cause**

1. The customer's **old** voucher had just run out. They bought a new one and typed it at the login page.
2. TapTap locked the phone to the new voucher (the device you see on it) and said "valid".
3. The old voucher's clean-up reached the router at the same moment and freed "its" phones. Those were every MAC it
   had seen in 3 days, plus the phones holding its cookies.
4. The router only spares a phone that is **online**. This phone was still at the login page, so it was thrown off
   Wi-Fi in the middle of its login.

The second cause was the queue problem above: the new voucher was not on the router yet when the customer logged in.

**Fix**

* A phone TapTap has locked to another **live** voucher is never dropped by an old voucher's clean-up.
* On TapTap Link this is checked when the command **leaves**, not when it was queued, so a code typed in the
  meantime counts too.
* Direct API and Tunnel routers (`MikroTikService.release_devices`) check the same.
* A phone that only has a **cookie** of the expired voucher keeps its Wi-Fi. The cookie itself is still deleted.
* Phones that were online with the expired voucher are still freed, so their login page comes back.

## 3. Load balancing — review and fixes

The sharing rules (PCC), per-line tables, health checks, FastTrack guard and per-customer line switching are correct.
All 189 load-balancing tests pass. Two bugs fixed:

* **Late parts after the safety timer** (`core/wan_link.py`). A setup applied over TapTap Link arms an 8-minute
  undo timer, then sends the setup in parts, one per check-in. On a busy router voucher work goes first, so
  delivery could outlast the timer. The router undid the change, then the **remaining parts were still applied**
  on top of it: half a load-balancing setup, DHCP default routes switched off, and no timer left to undo it. The
  router could lose its internet. Now:
  * every part refuses to run once the timer has fired;
  * a failed part cancels the parts still waiting and TapTap sends a clean undo;
  * the timer is 5 minutes plus 1 minute per part (at least 8).
* **FastTrack guard in the wrong place.** The analysis counted the "keep shared traffic out of FastTrack" guard even
  when it sat **below** the FastTrack rule, where it does nothing and one line carries almost everything. It now
  checks the order and shows the warning. The analysis version is bumped to 6, so every router is re-checked from
  its stored configuration.

## Apply

    cd /opt/taptap && git pull && docker compose up -d --build web worker live

Any clean-up commands already queued are sent behind other voucher work from now on, one per check-in.

## Tests

* `core/tests/test_login_queue.py`: 13 new tests. 11 of them fail on the previous code.
* The full suite (1391 tests) passes except two failures in `test_community` and `test_mobile_cash`. They fail the
  same way on master.
