# TapTap update — EasyHotSpot boxes: vouchers made on the box reach TapTap at once, as batches

No migration. No new packages. Built on the current `main` (c67aeaf). Needs EasyHotSpot with the matching update
(it sends `uv` in its heartbeat and the `ehs-*` fields on its users); with an older box nothing changes.

    cd /opt/taptap
    git apply taptap-easyhotspot-sync.patch        # or copy the files listed below over your install
    docker compose build web worker
    docker compose up -d --force-recreate web worker

## What changes

**At once, not at the next sync.** A MikroTik's own vouchers reach TapTap at the next full sync (every 30 minutes by
default). An EasyHotSpot box makes and sells vouchers all day by itself — its own batches, the shop counter, its
resellers, mobile-money sales, its phone app — so its heartbeat now says when it last changed a voucher itself
(`uv`). When that moves, TapTap reads the box's two voucher tables again (plans and users), not a full sync:

* through TapTap Tunnel, the next live pass (≤ 15 s) reads the whole user table;
* over TapTap Link, the two tables are queued ahead of any running sync's other tables and arrive with the box's
  next check-in.

Bursts are merged: one read per minute at most (five minutes for a box with more than 5 000 vouchers, as every read
uploads the whole table). A change that has to wait is read at the first chance; nothing is lost. Changes TapTap
made itself are never reported back by the box, so TapTap's own vouchers cause no extra reads.

**As TapTap batches, at the box's price.** A voucher the box made carries `ehs-batch`, `ehs-batch-name`,
`ehs-batch-size` and `ehs-price` in its `/ip/hotspot/user` row (fields no RouterOS has). Every import path — full
sync over the API or the tunnel, TapTap Link inventory, the live watch — files it under one TapTap batch per box
batch (same name, the plan of its profile, created by "EasyHotSpot box <router>") at the box's price. A voucher
imported before this update is filed at the next sync. The batch is found again by its note
(`EasyHotSpot batch <id>`), so a later sync never makes a second one. A batch you delete in TapTap stays deleted.
Vouchers made in TapTap and MikroTik rows are never touched.

**Prices for every plan.** The box also writes each plan's price (and, for calendar plans, its length) in the
profile comment, the way TapTap already reads Mikhmon/price comments — so even a TapTap without this update gets the
plan prices right.

## Files
* new: `core/ehs_sync.py`, `core/tests/test_ehs_sync.py`
* changed: `core/agent.py` (heartbeat hands `uv` to `ehs_sync`; the box's voucher tables ride ahead of a running
  sync's other tables), `core/agent_inventory.py`, `core/sync.py`, `core/live.py` (file box vouchers under their
  batch, at the box price)

Tests: `python manage.py test core.tests.test_ehs_sync` (16 tests). Also exercised end-to-end against a real
EasyHotSpot box: connect with a Link token → the box's 50-voucher batch arrives as one TapTap batch at its price
in the first check-in; a batch, a counter sale and a switch-off made on the box arrive at the next read; vouchers
made in TapTap reach the box without bouncing back; a full sync over the RouterOS API files the same batches.
