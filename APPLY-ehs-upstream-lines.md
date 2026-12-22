# TapTap update: an EasyHotSpot box's MikroTik lines, with each customer's line and port

**No migration.** This goes with the EasyHotSpot update of 22 Dec 2026 ("TapTap sees the MikroTik's lines").

## Why

Some customers connect through a MikroTik that an EasyHotSpot box manages, for example TapTap K. The box answers
their logins, but their traffic leaves through the MikroTik's own lines (ether1 and ether3, shared by load balancing
set up on the box). It never goes through the box's uplink.

TapTap only read the box's side. The box's Gateway control room showed one line, `enp0s31f6`, marked "out of use".
Customers on lines showed "0 of 86 placed". The Internet page said "Single WAN".

## What changed

`core/ehs_upstream.py` (new) takes the box's heartbeat field `ups`. Once a minute it carries the read of the
MikroTik that holds most of the box's online customers:

- **Tables:** the router's rows for the menus the line pages read. Only the needed fields are included, never a
  password. They are sent when they change, or every 5 minutes; TapTap keeps the last copy (`v` tells them apart).
- **Speeds:** each line's speed now.
- **People:** `ip: [line, port, connections, how]`.
- **Load balancing:** the box's method and weights.

For that box, while the read is under 5 minutes old:

- **`core/line_hub.py`** (`open_rows` / `quick_rows` → `upstream_rows`) reads the MikroTik's rows:
  - lines, states and speeds are the MikroTik's;
  - the shares are the ones designed on the box;
  - every customer is placed on the line and port the box saw;
  - the stage shows customers → box → MikroTik → lines.

  Moves and line changes are refused with a pointer to the box (MikroTik › router › Load balancing).
- **`core/wan_analysis.current_load_balancing`** returns the MikroTik's analysis, cached for each read. That covers
  the Internet page, topology, router page and live view.
- **`core/traffic.py`** counts the MikroTik's line counters for the traffic history.
- **`core/views_wan.py`**: the designer shows a banner and detects the MikroTik's lines. Apply answers 409 with the
  same pointer.

Other routers are untouched.

## Files

- `core/ehs_upstream.py`: new
- `core/agent.py`: heartbeat hook
- `core/line_hub.py`, `core/wan_analysis.py`, `core/traffic.py`, `core/views_wan.py`
- `templates/core/wan_designer.html`: banner and asset versions
- `templates/core/traffic.html`: asset versions
- `static/js/line-hub.js`: the MikroTik on the stage, the header text, the "Internet through" tile
- `static/js/line-board.js`: each customer's port, searchable
- `static/css/line-hub.css`
- `core/tests/test_ehs_upstream.py`: new

## After pulling

```bash
python manage.py collectstatic --noinput
# restart the web workers and Celery
python manage.py test core.tests.test_ehs_upstream core.tests.test_ehs_sync
```
