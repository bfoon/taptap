# TapTap update — a standby whose copies were left on is asked again

**No migration. Goes with the EasyHotSpot update of 22 Dec 2026 (RADIUS entry switched off).**

## Why

At TapTap K's first check-in after the standby update, TapTap asked it to switch its copies of the box's vouchers off.
TapTap K refused: its RADIUS entry for the box was switched off, so switching the copies off would have locked
everyone out. TapTap marked the copies *on* and never asked again. So even after the entry was switched back on,
TapTap K kept logging customers in by itself, and the box saw none of them.

## What changed

- While a standby rests with its copies left on, TapTap asks again **every 10 minutes**. The router still checks
  first that it asks RADIUS, so asking again never locks anyone out.
- A retry counts the copies as off only once the router says so. The card goes on saying *switched on* until then.
- The amber card says why: **TapTap K logs customers in by itself**, with the router's reason and what to do (switch
  its RADIUS entry for the box on: on the box, MikroTik routers › TapTap K › Connect).
- When the router confirms *off*, the reason is cleared.

## Files

- `core/twin_watch.py`: `RETRY_OFF`, the retry in `evaluate()`, `arm(confirm=True)`, `why` in `state()`
- `core/router_twin.py`: the router's *off* answer sets the copies off and clears the reason
- `templates/core/routers.html`: the reason on the standby card
- `core/tests/test_twin_watch.py`: `test_copies_left_on_are_asked_off_again_once_radius_is_on`

## After pulling

```bash
python manage.py collectstatic --noinput
# restart the Celery workers and beat
python manage.py test core.tests.test_twin_watch
```
