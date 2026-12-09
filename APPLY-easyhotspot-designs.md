# EasyHotSpot boxes: Portal Studio pages and Voucher Studio designs on the box

An EasyHotSpot box is one of your routers in TapTap. With this update:

* **Portal Studio → the box.** Nothing changes in TapTap for the pages themselves: *Put on routers* (or the automatic
  re-install after you change a page, a plan or a price) installs them on a box exactly like on a MikroTik. The box
  keeps every version, shows the newest to its customers, and keeps EasyHotSpot's own page one click away
  (Hotspot › Portal & voucher designs on the box). *Box default page* (the reset button, for a box) brings back
  EasyHotSpot's page. A box that runs MikroTiks itself can pass the page on to them.
* **Voucher Studio → the box.** A box prints its own vouchers, so it gets your voucher designs: one file with TapTap's
  card renderer, your business details and every design (`/p/ehs-files/<token>/voucher-designs.json`, signed link,
  2 hours). Sent when a design is created, saved, duplicated, deleted or made default — and whenever a box's
  heartbeat says it holds an older version (`vd`), at most every 10 minutes. Never sent to a MikroTik.
* **What the box shows.** The Portal Studio router list says for each box whether its customers see your page or
  the box's own (`pm` in the box's heartbeat), and whether its voucher designs are up to date.

Plans without the *Voucher designer* feature send no designs: those boxes keep printing their own slips.

## Files

| File | |
|---|---|
| `core/ehs_designs.py` | new — the designs file, sending (Link command `ehs_designs`, or a script through the tunnel), heartbeat |
| `core/agent.py` | `ehs_designs` command kind; heartbeat calls `ehs_designs.note_heartbeat` |
| `core/urls.py` | `p/ehs-files/<token>/voucher-designs.json` |
| `core/tasks.py` | `push_ehs_designs` |
| `core/views_studio.py` | design changes reach boxes; router list shows a box's state |
| `templates/core/studio/portal_list.html` | box line in the router list |
| `core/tests/test_ehs_designs.py` | new — 10 tests |

## Apply

```
git apply taptap-easyhotspot-designs.patch
docker compose up -d --build
```

No migration. Boxes need EasyHotSpot with "Portal & voucher designs". An older box sends no `vd`, so TapTap never
sends it the designs file, and everything else works as before.
