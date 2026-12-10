# TapTap update — unsold vouchers no longer flood the Link queue · old health-check routes switched off

Built on master (2346063). **No migration.** No new Python or app packages.

## 1. 517 "Match router time to TapTap (4 vouchers)" on Hap Ax3

**What was wrong**

* The router-time repair treated any **never-used** voucher whose router time differed from its plan as **urgent**.
* It sent 4 vouchers per command, and each command expired after an hour.
* A router with thousands of unsold vouchers therefore queued about 500 commands in the voucher lane, could not get
  through them within the hour, and after every sync queued them all again.

**Fix** (`core/router_time.py`)

* Never-used vouchers are corrected in the **background lane** (`hotspot_users_time`), behind every voucher change:
  10 per command, staying queued for 24 h.
* A voucher in use whose router time would cut a customer early is still **urgent**, as before.
* **At the login page** (`core/voucher_ready.needs_send`): a voucher whose correction is still waiting is sent exact
  and **first** before the customer logs in. TapTap's copy already shows the corrected time, so it could not tell
  on its own.

**The existing backlog.** The commands already waiting expire within the hour; the next sync queues them in the
right lane. To clear them at once:

    docker compose exec web python manage.py shell -c "from core.models import AgentCommand as A; from django.utils import timezone; print(A.objects.filter(status='queued', kind='hotspot_users_limit', label__startswith='Match router time').update(status='cancelled', result='Re-queued in the right lane', done_at=timezone.now()))"

## 2. Old "TapTap check …" health-check routes stayed active

* **What was wrong.** Applying Internet lines switches off hand-made health-check routes for its check hosts, but
  it skipped any route whose comment starts with "TapTap". Routes from an older TapTap version ("TapTap check
  Starlink 1/2") therefore stayed active.
* **On Hap Ax3** they pin **8.8.8.8 to ether3 and 1.1.1.1 to ether1**, the opposite of the current setup, where
  ether1 is checked with 8.8.8.8. The line health checks there are cross-wired.
* **Fix** (`core/wan.py`). An apply now leaves alone only its own routes (`TapTap WAN`) and the Internet Doctor's.
  Older TapTap routes are switched off like hand-made ones (marked ` ~tt-wan-off`, so undo puts them back).
* **On the router.** Apply Internet lines once more from TapTap after deploying. This also switches off the old
  "TapTap Starlink 1/2 pinned" default routes.

## Apply

    cd /opt/taptap && git pull && docker compose up -d --build --force-recreate web worker live

## Tests

* New: `core/tests/test_unused_time_lane.py` (5 tests).
* `test_wan_link_apply` expects the new filter.
* The full suite (1432 tests) passes except the 2 failures that already fail on master.
