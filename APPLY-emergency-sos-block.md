# TapTap update — the Emergency SOS block in Portal Studio

**No migration. Works with the EasyHotSpot update of the same day (the EHS SOS app). With an older box, or a router
without a box, the block simply does not show on the live page.**

## What you get

- **Portal Studio → + Add block → Emergency SOS.** It sits next to the Call button and the Advert, and works on the
  login, after-login and status pages.
- **Three looks:**
  - **Card**: a round, pulsing SOS button, the emergency numbers (a tap calls them, no Wi-Fi needed), **Get the SOS
    app** and **Open the web app**;
  - **Slim bar**: one line with the SOS button and the app;
  - **Floating button**: an SOS button in a corner that opens the card. When the Call button is in the same corner,
    the second one sits above the first.
- **Live alerts.** With *While an alert is on, show it across the top of the page* ticked, everyone who opens the
  Wi-Fi page sees a red bar when a neighbour presses SOS: what happened, where, and "Tap for details and to answer".
  It arrives within about 12 seconds: the page reads the box's tiny pulse file and asks for details only when it
  changed.
- **A new design in the gallery: "Safe Community"**, with the voucher box, the SOS card and the prices.
- **Help → "Add the Emergency SOS button to your login page"**, a step-by-step guide.

The block is always emergency red, whatever the theme, so people recognise it at a glance.

## How it works with the box

- The EasyHotSpot box puts its SOS details into the page before it draws (`window.EHS_SOS`): the place, the
  numbers, whether the Android app is on the box, and the alert that is on.
- The block marks the page (`<html data-ehs-sos="button alert">`). The box then hides its own floating SOS button
  and banner, so there is only one of each.
- **On a MikroTik behind a box**, enter the box address in the block (for example `http://10.5.50.1`) and add it to
  the router's walled garden. The page then asks the box (`/sos/api/portal`, `/sos/pulse`; the box allows any page
  to ask).
- **Nowhere to send people** (TapTap's own hosted page, a router without a box): the block is not shown. In the
  editor's preview it shows example numbers and an example alert.

## Files

- `static/studio/portal-render.js`: the block, its styles, the live wiring (`wireSos`), and floating blocks that
  stack in a shared corner.
- `static/studio/portal-editor.js`: the block in the palette, with its settings.
- `core/studio_presets.py`: the **Safe Community** design.
- `core/help_guides.py`: the guide.
- `templates/core/studio/portal_editor.html`, `portal_public.html`, `portal_list.html`: new cache versions, so
  browsers load the new renderer.
- `core/tests/test_portal_sos.py`: the tests.

## After pulling

```bash
python manage.py collectstatic --noinput   # the renderer and the editor changed
python manage.py test core.tests.test_portal_sos
```

Pages already on routers keep their old copy until you press **Put on all routers** (or save a design that is the
default). Do that after adding the block.
