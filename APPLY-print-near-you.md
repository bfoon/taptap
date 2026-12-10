# Print near you (EasyHotSpot) — the Portal Studio block and the GPS helper

Works with EasyHotSpot's "Print near you" (hosted printers on an EasyHotSpot box).

What it adds
- **Portal Studio › Add a block › Print near you.** A card (or a plain button) on the voucher page. On an
  EasyHotSpot box leave its address empty: the box serves `/print/find/` itself. On a MikroTik behind a box,
  enter the box's address, e.g. `http://10.5.50.1/print/find/`.
  Pages already on routers are re-installed by themselves, as after any change to the page renderer.
- **`/p/gps/`** — a small secure page. Phones only share GPS with https pages and the box's portal is http, so the
  box's "Use my GPS" button comes here and the phone is sent straight back to the box with its position in the
  URL fragment (never sent to TapTap, nothing stored). `back` may only be a private address, so it can't be used
  to redirect people elsewhere.

Files
- `core/print_gps.py` (new), `core/urls.py` (one route, before `p/<slug>/`)
- `static/studio/portal-render.js`, `static/studio/portal-editor.js` (the block), cache versions in
  `templates/core/studio/portal_editor.html` and `portal_public.html`
- `core/tests/test_print_near_you.py`

Install
    git am --3way patches/taptap/3-print-near-you.patch      (or copy the files)
    docker compose build web worker && docker compose up -d --force-recreate web worker
No migration. For the GPS helper to work before a customer has logged in, your TapTap address must be in the
hotspot's walled garden (it already is where Online sales are used).
