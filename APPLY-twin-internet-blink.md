# Router twins: a blink of the site's internet no longer switches TapTap K's copies on

## What happened

On 23 Dec 2026 the box's router page showed several customers on TapTap K as **Checked by: router**, for hours.
TapTap K had let them in by itself, not the box.

1. TapTap K holds the box's codes as switched-off copies. While they are off, every login goes to the box.
2. The site's internet blinked (or TapTap itself was away for a moment), so TapTap heard neither router.
3. When the line came back, TapTap K checked in first: it checks in every 10 s, the box every 20 s. TapTap counted
   the box as silent for 40 s and switched TapTap K's copies on, then off again a minute after the box answered.
4. Every phone that logged in during those minutes got a session TapTap K made itself. Switching a user off
   doesn't end its session, so those phones stayed "router" for hours.

## The fix (`core/twin_watch.py`)

* The box's silence only counts while TapTap can hear TapTap K (`box_silence`). If TapTap hears neither router,
  the cause is the line or TapTap, not the box. TapTap K's own watch script pings the box on the LAN and still takes
  over by itself when the box is really gone.
* After such a gap, the box's silence is counted from the moment TapTap K was heard again. A box that stays silent
  while TapTap K checks in is still handed over as before, after two of its check-ins (40 s).

The box update in the same delivery (`ehs-moved-to-box.zip`) logs the phones already on such sessions back in
through the box.

## Files

* `core/twin_watch.py`
* `core/tests/test_twin_watch.py`

No migration. Restart the web workers and Celery after pulling.
