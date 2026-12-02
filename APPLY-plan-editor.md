# TapTap update — edit a plan right where its settings are

**Built on the instant-saves update. One migration (`0145_plan_changes`).**

## What you get

On a plan's page, **Plan settings → Edit** turns the settings into fields where they are:

* **Price** (or **Free plan**), **Duration** (with 1 hour · 1 day · 1 week · 30 days · Unlimited), **Devices per
  voucher** (− / +), **Speed limit** per device (None · 1M · 2M · 5M · 10M, or type e.g. `512k/2M`), **Data limit**,
  **On sale**, and the **Name** while nothing uses it yet.
* While you type, TapTap shows **exactly what saving will do** before you save. It checks with the same rules the
  save uses and writes nothing. For example:
  * “Price D120 → D150”
  * “1 unsold voucher with no price gets D150”
  * ☐ “Also re-price 3 unsold vouchers still at the old price”
  * “6 active vouchers allow 2 devices each, from their next sign-in”
  * “Router profile 7-DAYS on Shop, hAP gets 2 devices · 5M/5M”

  A wrong value is pointed at in red, with the reason.
* **Save**: the page comes back at once. The routers are updated in the background, and a strip shows each
  router's answer (✓ Updated / ⟳ Queued / ⚠ Not reachable). If a router did not take it, a **Send again** button
  appears.
* **Recent changes**: who changed what, when (before → after) and what it did, with **Put back**. Put back fills the
  editor with the earlier values; you review them and save.
* Esc cancels, Ctrl+Enter saves, and leaving with unsaved changes asks first. If someone else saved the plan while
  you were editing, TapTap tells you and does not overwrite their change. After an error, the editor opens again
  with what you typed.

## The rules (the same for the plan page and the Plans list's Edit)

| Change | What happens |
|---|---|
| Price / Free | Marked “set in TapTap” (a router sync never overwrites it). Unsold vouchers still at 0 get it; other unsold ones only if you tick re-price. Sold vouchers and past sales never change |
| Duration | New vouchers get it; unused vouchers only if you tick it (and they are re-sent). Running vouchers keep their end time. For a plan that came from a router it is read-only: its length is the router profile's |
| Devices / speed | Active vouchers allow the new devices. On every router that has the plan's profile, its `shared-users` / `rate-limit` is set — one call per router. Clearing the speed really clears it. An unlimited plan's vouchers move to the matching `taptap-unlimited-…` profile. For a plan that came from a router, this is what makes the change stay at the next sync |
| Shared profile | If another plan uses the same router profile, TapTap warns you and leaves the router alone |
| Data limit | Shown on cards and login pages (the router does not count data) |
| On sale | Off: Generate, agents and the login pages stop offering it; vouchers already made keep working |
| Sealed plan | Cannot be edited (as before) |

**Stale code removed:** the separate *Catalog › Edit plan* page has been removed; its link and address now open the
plan's page with the editor open. It skipped the “sealed” check and made you wait for the routers. The Plans list's
quick editor now uses the same rules as the plan page; until now it had its own copy of them.

## Install

    cd /opt/taptap
    git apply taptap-plan-editor.patch          # or copy the files from the zip
    docker compose build web worker vouchers live
    docker compose up -d
    docker compose exec web python manage.py migrate

Copying from the zip instead of the patch: also delete `templates/core/catalog_plan_edit.html`.

The router updates run on the **vouchers** worker (`plan_rollout_task`). TapTap Link routers get a new command,
`hotspot_profile_set`, which is checked before it is queued.

## Check it

1. Open a plan → **Edit** → change the price and devices: the preview lists what will happen. Tick “re-price” if
   you want it, then **Save**.
2. The strip under *Plan settings* shows each router taking the new profile. On the router, `/ip hotspot user
   profile print` shows the new `shared-users` / `rate-limit`.
3. **Recent changes** shows your edit; **Put back** fills the old values in.
