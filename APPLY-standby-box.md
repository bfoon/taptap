# TapTap update — the box leads, the MikroTik stands by

**One migration (`core 0167_router_twin_box_watch`). Works with any EasyHotSpot box version; no box update needed.**

## Why

TapTap Kerrserign (the EasyHotSpot box) and TapTap K (the MikroTik behind it) are twins: K stands in for the box.
Before this update:

- **K logged customers in by itself.** Its copies of the box's vouchers were live, and a MikroTik checks its own user
  list before it asks RADIUS (the box). K answered logins itself, so both routers showed *108 online* and TapTap counted
  the same people twice.
- **K was synced, offered in voucher pickers and counted** as if it were a second main router.
- **A switch-over came late.** It waited for the 3-minute *router offline* email, and twin commands for K could be
  handed to a box that was already down.
- **Internet lines** listed the hotspot bridge (`bridge-hotspot`, *customers (hotspot)*) as a line. It is the port
  customers connect on, not a way to the internet.

## How it works now

When the main router of a twin is an EasyHotSpot box (and the twin is *Copy all the time*, not paused):

| | Box answers (normal) | Box silent for about 40 s | Box answers again for 1 min |
|---|---|---|---|
| **Copies on K** | switched off: every login goes to the box | switched on: K carries the customers | switched off again |
| **TapTap and K** | heartbeat only: no sync, no data, not in voucher pickers | syncs, counts and takes vouchers | heartbeat only |
| **Card** | amber *Standby*: *Ready to take over from …* | red *Carrying TapTap Kerrserign* | amber again |

- **Two ways to take over.** TapTap decides at K's own check-in (K checks in about every 10 s) and sends the switch
  in the same reply, with the 15-second live beat as a backup. K also runs a small watch script (`taptap-standby`)
  that pings the box's RADIUS every 10 s. After 30 s of no answers it switches the copies on by itself, even if
  TapTap can't be reached.
- **Never locked out.** K switches its copies off only if it really asks RADIUS for hotspot logins. If it doesn't,
  the copies stay on and the card says why.
- **Frozen, expired and disabled vouchers stay off** when K takes over.
- **Internet lines.** K's page stays visible. While the box answers, changes are handed to the box, which applies
  them to K. If the box doesn't manage K yet, the page says so, and changes go to K directly. While K carries the
  customers, changes go to K directly (red banner).
- **The hotspot port** is no longer listed or read as an internet line.

*Copy only when I switch* and *Paused* twins, and twins whose main is a MikroTik, work as before.

## Files

- `core/twin_watch.py` (new): standby, takeover, hand-back, switch commands, watch script
- `core/models_router_twin.py`, `core/migrations/0167_router_twin_box_watch.py`: `copies_on`, `back_since`, `reflex_version`
- `core/router_twin.py`: copies sent switched off, hand-back waits for the minute, command hooks, unpair removes the script
- `core/agent.py`: K's check-in decides, a resting standby gets heartbeat only
- `core/ehs_brain.py`: the switch is never handed to the box; nothing is handed to a box that is down
- `core/link_breath.py`, `core/live.py`, `core/sync_control.py`, `core/tasks.py`, `core/views.py`
- `core/templatetags/router_twin_tags.py`: `for_vouchers` filter
- `core/views_router_twin.py`, `core/views_wan.py`, `core/views_mobile_routers.py`, `core/views_mobile_vouchers.py`
- `core/line_hub.py`, `core/wan.py`, `core/routeros_analysis.py`: the hotspot port is not a line
- `templates/core/routers.html`, `router_twin_detail.html`, `wan_designer.html`, `generate_vouchers.html`,
  `online_buy_admin.html`, `vouchers_to_router.html`, `single_voucher.html`, `_put_on_router.html`;
  `static/router_twin/twin.css`
- `core/tests/test_twin_watch.py` (new)

## After pulling

```bash
python manage.py migrate
python manage.py collectstatic --noinput
# restart the Celery workers and beat (new task: twin_failover_notice)
python manage.py test core.tests.test_twin_watch
```

At K's first check-in after the update, TapTap switches K's copies off and installs the watch script. The card turns
amber straight away. If K turns out not to ask RADIUS, its copies are switched back on and the card says
*switched on*, with the reason in the twin's last error.
