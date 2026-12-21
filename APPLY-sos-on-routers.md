# TapTap update — the Emergency SOS block on MikroTik login pages

**No migration. Goes with the EasyHotSpot update of the same day.**

## What was wrong

The block showed in Portal Studio's preview but not on the real login page of a router:

- **A MikroTik the box runs, showing the box's portal live**: the box served the page without its SOS details (fixed
  on the box).
- **A MikroTik showing a copy of the box's portal**: the page runs on the router and did not know where the box was.
- **A router without a box**: there was nothing to show, so the block hid itself.

## What changed in TapTap

- The block finds the box through `window.EHS_SOS_BASE`, which the box now writes into the copies it puts on its
  routers. Its own **Box address** still wins.
- **New field: "Numbers to call where no box answers"** (e.g. `Police 117, Ambulance 116, Fire 118`). On a router
  with no box, or when the box cannot be reached, the block shows these numbers and SOS calls the first one (a phone
  call needs no Wi-Fi). It also works on TapTap's own hosted page. Left empty, the block stays hidden there, as
  before. A box whose owner switched the SOS off is respected: nothing shows.
- The help guide explains both cases.

## Files

- `static/studio/portal-render.js` (block, `sosFallback`, `phoneOnly`)
- `static/studio/portal-editor.js` (the new field and note)
- `templates/core/studio/portal_editor.html`, `portal_public.html`, `portal_list.html` (cache versions: render v14,
  editor v12)
- `core/help_guides.py`
- `core/tests/test_portal_sos.py`

## After pulling

```bash
python manage.py collectstatic --noinput
python manage.py test core.tests.test_portal_sos
```

Then press **Put on all routers** once. The renderer changed, so routers re-install automatically at the next
check, but this does it now.
