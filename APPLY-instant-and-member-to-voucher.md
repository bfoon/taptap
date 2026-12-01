# TapTap update — instant saves, and "Change to a normal voucher" for members

**Built on the repeat-attackers update. One migration (`0144_member_conversions`).**

## 1 · Saving never waits for a router

Creating or editing a voucher or a member now answers at once, on the website and in the phone app. The router
change is sent by the **vouchers** worker straight after the save, and the page shows it arrive.

| Before | Now |
|---|---|
| Create one voucher / member: the page connected to the router and pushed it, then the fast lane pushed it **again** | Saved → fast lane sends it once; the page says “ready — the customer can connect now. It is on its way to *router*.” |
| Disable · enable · add time · sign out · reset devices · new password · new profile · new code · pause / unpause: the page waited for the RouterOS API (up to its timeout when the router was slow or offline) | The step is queued for the voucher and the page answers at once. Steps of one voucher always run **in the order they were made**, and the fast lane's send waits behind them, so “add time” can never be counted twice |
| The history line said what the router answered | It first says “Sending to the router now”, then is **corrected** with the router's real answer |
| No way to see if the router took it | A live badge on the voucher page, the member page, the voucher card and the “created” card: ⟳ *Sending to hAP…* → ✓ *On hAP · switch off on the router done in 0.8 s* (or ⚠ with the router's error, while TapTap keeps trying) |

A save that fails (an error page) cancels its router steps. Scheduled tasks and scripts still run router steps
directly, exactly as before. TapTap Link routers were already queued and behave as before.

**Stale code removed:** the duplicate synchronous `push_one` after creating a voucher, a member, an agent's free
internet, a plan change, “Send again” and “Fix all”; the old *Catalog › Edit member* page (its link now opens the
member page, where everything is); `_push_after_commit` (twice) and the `push_one` monkeypatches that only existed
for those calls; unused imports in the touched modules.

## 2 · Change a member to a normal voucher (and back)

Member page → **Change to a normal voucher** (needs *Create vouchers*). The member is **suspended**, and its login
carries on as a normal voucher:

* same username — the password becomes the username, like every voucher code (`awa.j` / `awa.j`)
* same plan time, devices and speed; the time left does not change; sales, history and devices stay on it
* the router gets password = username and an ordinary voucher profile with the same devices and speed
  (a Member Plan's profile is for members only)
* suspended and kept for later: the Member Plan link, expiry reminders, member-portal sign-ins (signed out), planned
  pauses (cancelled)
* the login page: the **Voucher** box takes the username; the **Member** box takes username + username, and a member
  who types their old password is told “this account is now a voucher”
* usernames with small letters: tick **Make codes case-sensitive** in the confirmation so the offline login page
  does not turn them into CAPITALS

You type the username to confirm. The voucher page then shows **Was member awa.j … Restore as member**: its own
password, Member Plan and reminders come back (choose another plan if the old one was deleted or locked). The
Members page lists every member that is suspended this way.

## Install

    cd /opt/taptap
    git apply taptap-instant-and-member-to-voucher.patch     # or copy the files from the zip
    docker compose build web worker vouchers live
    docker compose up -d
    docker compose exec web python manage.py migrate

Copying from the zip instead of the patch: also delete `templates/core/catalog_member_edit.html` (no longer used).

The router steps run on the **vouchers** worker (`instant_router_task`); if it is down they run in a background
thread of the web process, so nothing is lost.

## Check it

1. A voucher on a Direct API router → **Disable**: the page comes back at once; the badge turns from ⟳ to ✓ and the
   history line shows the router's answer.
2. Create a member: “Member … is ready … on its way to …”; the badge on the card turns ✓.
3. A member → **Change to a normal voucher** → type the username → confirm. On the router (`/ip hotspot user`) the
   user has password = username and a `taptap-…-device(s)` profile. Sign in on the login page with the username.
4. Voucher page → **Restore as member**: the old password works again.
