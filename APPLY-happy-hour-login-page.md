# Happy hour on the login page — free Wi-Fi for everyone connected, one tap

Bonanza › **Free Wi-Fi & happy hours** can now put a happy hour straight on the routers' own login pages. While it
is on, every phone that opens the login page sees a card above the code box:

> 🎉 Happy hour · ends in 41:12
> **Happy hour — free Wi-Fi for everyone**
> 52 minutes free · up to 2 Mbps · 37 places left
> [ Get free Wi-Fi now ]

One tap and the phone is online. Nobody types a code. Before a happy hour starts (up to 12 hours ahead), the card
says when it starts ("⏰ Coming up · in 2:14:05 — Starts today at 18:00"), so people come back for it.

## Setting it up

* **Now:** Bonanza › Free Wi-Fi › **Happy hour now**. Pick how long, the speed and, if you want, how many phones,
  then press Start. It is live straight away.
* **Every day / on chosen days:** use the **Happy hour on the login page** recipe (18:00–19:00, 2 Mbps), or open any
  free drop that gives codes to everyone and switch on **On the login page**. Set the days and times under *When*.
* **The limits are all optional:**
  * *Speed per phone*: Mbps down and up. Leave them empty for full speed.
  * *Time per phone*: how long each phone gets. With "End with the happy hour" on, it stops at the end of the window.
  * *How many phones*: the limit on codes. The card shows the places left, then "All the free places are taken".
  * *One per phone*: the same phone tapping again gets its own code back. This works even when it changes its MAC.
  * No limits: leave everything empty.
* **One router or all of them:** choose the router on the drop. With no router chosen, the happy hour shows on every
  router's login page.
* The drop page now also shows **bought afterwards**: phones that took free time and bought a paid voucher within
  7 days.

## How it works

* `core/happy_hour.py` adds `/p/<page>/happy/`, which the login page asks for the card (status) and for the tap
  (claim). The router the page is on is signed into the page's address (`?r=`), so a page can't ask for another router.
* A tap makes a normal price-0 free-drop voucher with the drop's rules and its speed (`Voucher.rate_limit`, which
  becomes a `taptap-1-device-…` profile with that rate-limit). The page then puts the code in the voucher box and
  logs in the usual way: the ready check, the wait for the router, and the self-heal.
* **EasyHotSpot box + standby MikroTik (TapTap K):** when the page's router only stands by for a box (its TapTap copies
  are off while the box answers its logins), the free code is made on the **box**. The box answers K's RADIUS and
  gives the speed and the time. No box update is needed.
* Login pages on routers pick up the new card when their page is re-installed. This happens by itself (the renderer
  changed). To do it at once: Portal Studio › Install on router.

## Files

* `core/happy_hour.py` (new), `core/apps.py` (installs it)
* `core/models_free_drop.py`, `core/migrations/0168_free_drop_happy_hour_login.py`: `on_login_page`, `down_kbps`,
  `up_kbps`
* `core/free_drop.py`: speed on the free codes, and the router to make them on
* `core/views_free_drop.py`: the form fields, the recipe and "bought afterwards"
* `core/views_studio.py`: `happyUrl` for hosted and router pages
* `static/studio/portal-render.js`: the card. The templates load it as `?v=17`.
* `static/free_drop/free.css` (`?v=2`), `templates/core/bonanza/free_edit.html`, `free_list.html`, `free_people.html`
* `templates/core/studio/portal_public.html`, `portal_list.html`, `portal_editor.html`
* `core/tests/test_happy_hour.py` (new)

## After pulling

```
python manage.py migrate core
python manage.py collectstatic --noinput
```
Restart the web workers.
