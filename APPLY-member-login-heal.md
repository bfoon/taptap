# TapTap update: members are told the truth at login, and get in

**No migration. No EasyHotSpot update needed.**

## Why

On some phones a member (bfoon1 and others) typed the username and password, the router refused the login and the
page came back saying **"Fixed. Type your password and tap the button again."** The member typed it again and got
the same message. After four tries the page went blank.

The page said "Fixed" for every refused member login, whatever the router said and whether or not anything had
changed. Three causes could not be fixed that way:

1. **The plan's devices never reached the router.** TapTap Link only created a missing profile. A profile the router
   already had kept its old `shared-users` for good. On TapTap K, `taptap-unlimited-member-plan-6` (amadou,
   abdou.rahim, mamabanja, abdou.salam, cherno, korka, korka2, rahim, 123456) and `taptap-member-plan-8` have no
   `shared-users` in the export, which is the RouterOS default of **1 device**. If those plans allow more in TapTap,
   a member's second phone got "no more sessions are allowed for user".
2. **The same phone under a new MAC address.** Phones change their Wi-Fi address. The router kept the old, silent
   session for up to the keep-alive time (2 h for member profiles), so the phone was refused as an extra device.
   TapTap never removes a member's session by itself (member shield), so nothing cleared it.
3. **A wrong password.** The page never checked the password before the router, so it could not tell a wrong
   password from a TapTap problem. It said "Fixed" to someone who had simply typed the password wrong.

## What changed

### `core/member_heal.py` (new): the member heal

`core/voucher_ready.heal()` hands members to this module. Vouchers keep their own heal.

- **Password proof.** The page sends `md5(salt + typed password)` with a fresh salt, never the password itself.
  If the proof is wrong, the page says *"That password is not right for bfoon1…"* and nothing goes to the router.
- **Right password, router refused it.** The router had an old copy: an old password, switched off, or a used-up
  time counter. TapTap sends the member again, and the page waits until the router has it. Then it **logs in by
  itself**, and the member does not retype the password. The message says what was wrong, for example *"The Wi-Fi
  had an old password for you. Your password has been sent to it — connecting…"*.
- **"No more sessions"**:
  - If the router's profile allows fewer devices than the plan, TapTap corrects it and the page logs in.
  - If this phone's own old connection is still there (same device ID or MAC, old address, moving no data), TapTap
    removes that one session and the page logs in. It passes the member shield with `force`, because the member is
    at the login page, offline. A busy other device is never touched.
  - If the account really is in use on all its devices, the page says on how many, and which (*"bfoon1 is already
    online on 1 device (Tecno Spark) — the most your plan allows."*). It offers **Sign out my other device and
    connect here**. Only a member whose password proof is right can use it.
- **The same refusal again after two fixes.** The page shows what the router said, in plain words, with "Ask the
  shop to check your account". It never says "Fixed" a third time.
- Every cause is written to the member's history (reason "Member login").
- If a box refused the member through RADIUS (for example *"Your account is already online on 2 device(s)."*), the
  page shows the box's own sentence, and it counts as "devices full".

### `core/agent.py`

- **`hotspot_users`** (every member push, the box's `mfx` sends, and batches) also raises `shared-users` on an
  existing profile to the plan's devices. This covers Member Plan profiles (`taptap-member-plan-N`,
  `taptap-unlimited-member-plan-N`) and `taptap-unlimited-N-device(s)`, which uses the number in its name. The line
  only **raises** the number and never lowers it, and it is wrapped in `on-error`. Voucher plan profiles and
  speed limits are not touched.
- **New command `hotspot_member_free`**: removes every session and login cookie of one member except this phone's
  MAC. It is used only for "Sign out my other device", and the user and MAC are checked when it is queued. Boxes get
  one `hotspot_kick` per MAC instead.

### `static/studio/portal-render.js` (page version 15)

- Members keep their count of fixes for the account, not for each tap, so retyping no longer starts the loop again.
- **The password stays on the phone only for the automatic retry after a refusal.** It is in this browser tab
  only, for 3 minutes at most, and erased the moment the page reads it. Any page that is not the login page also
  erases it. TapTap only ever gets the salted proof.
- The page never goes blank: with no answer from TapTap, it shows the router's refusal in plain words.

Router-served login pages carry this script inside them. TapTap K gets the new page by itself at the next portal
refresh, because the page version changes. You can also use **Portal Studio → Install on router**.

## Files

- `core/member_heal.py` (new)
- `core/voucher_ready.py`
- `core/agent.py`
- `static/studio/portal-render.js`
- `templates/core/studio/portal_public.html`, `portal_list.html`, `portal_editor.html` (`?v=15`)
- `core/tests/test_member_heal.py` (new), `core/tests/test_portal_sos.py`

## After pulling

```bash
# restart the web workers and Celery
python manage.py test core.tests.test_member_heal core.tests.test_voucher_ready core.tests.test_portal_sos
```

On TapTap K, check the member plans' devices in TapTap (**Members → Plans**). The next push of any member on that
plan raises the router's profile to match. To do it right away, open the plan and save it again: every member on it
is sent to the router.
