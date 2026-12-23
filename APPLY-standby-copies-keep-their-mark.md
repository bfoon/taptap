# TapTap update: standby copies keep their mark, members get all their devices

**No migration.** This goes with the EasyHotSpot update of 23 Dec 2026, "Members and codes get all their devices on
the MikroTik", which fixes the main cause.

## Why

On TapTap K, bfoon1 (15 devices) could use the phone but not the Windows desktop. The Windows login page just came
back. K showed:

- **bfoon1's own user on K was switched off** (`disabled=yes`), with its old comment `TapTap member bfoon1 ·
  Baboucarr Foon`, without the `(twin)` mark. So K asked the box (RADIUS), and the phone's session is marked **R**.
- **The box's answer did not say how many devices.** K then used its default user profile, which allows one device.
  That is fixed on the box: it now sends the plan's devices (Port-Limit).

TapTap had two ways to switch off a user that is K's own and never switch it on again:

1. **A standby copy landing on an existing user.** `hotspot_users` updates an existing user without touching its
   comment, so the copy switched the user off but left out the `(twin)` mark. At a take-over K switches on only
   users marked `(twin)`, so this one stayed off, even when K had to carry the customers.
2. **The take-over's "stay off" list** switched off users by name only. A name in that list that was also one of
   K's own users was switched off for good. The Direct API way already touched only `(twin)` users.

## What changed

- `core/agent.py`: a `hotspot_users` row whose comment ends in `(twin)` also sets the comment when the user is
  already on the router. Other users keep their comments as before.
- `core/twin_watch.py`: the take-over's "stay off" list switches off only `(twin)` copies of those names, the same
  as over the API.
- `core/member_heal.py`: when the router says "no more sessions" but TapTap sees free device places (bfoon1: online
  on 1 of 15), the login page no longer says the account is in use on all its devices. TapTap sends the member
  again and the page logs in by itself. If the router still refuses after two tries, the page says *"You are online
  on 1 of your 15 devices, so this device should get in. Ask the shop to check the Wi-Fi."*
- Tests: `core/tests/test_member_heal.py`, `core/tests/test_twin_watch.py`.

## After pulling

```bash
# restart the web workers and Celery
python manage.py test core.tests.test_member_heal core.tests.test_twin_watch core.tests.test_router_twin
```

bfoon1 on K can stay switched off while the box answers: that is the standby design, and with the box update the
box lets all 15 devices in. The next time TapTap sends its standby copy of bfoon1 to K, the user gets the `(twin)`
mark, so K switches it on if the box goes silent.
