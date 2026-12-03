# TapTap phone app 1.10 — delete vouchers and batches, and calls that stay up

**Server + app. No migration.** Built on the Postgres row-lock hotfix.

## 1 · Deleting on the phone, the website's way

Same rules, same code (`core/voucher_bin.py`): only unused vouchers go to the bin, a reason is required, a sale on a
deleted voucher leaves finance (kept with it in the bin), the codes come off their routers (at once on Direct API /
Tunnel, queued on TapTap Link) and are never issued again, and nothing in the bin comes back. Needs the
**Delete vouchers** right (`vouchers.manage`), as on the website.

| In the app | What happens |
|---|---|
| **Hold a voucher** in Vouchers (or in a batch) | Choosing starts: tick more, or **All unused**; used vouchers show a lock. **Delete** at the bottom |
| **Hold a batch** in Batches · bin icon on a batch's page | **Delete batch…** — its unused vouchers go; used ones keep the batch |
| Voucher page → **Delete** | The same sheet |
| Before anything is deleted | The sheet says what will happen: how many go, which stay and why, the money taken out of finance, each router and how it is told. Then the reason (quick choices). 20 or more, or any sold voucher: **hold** the button |
| **Bin** icon at the top of Vouchers | Read-only bin: who, when, why; ✓ removed / ⟳ queued / ⚠ not yet for each code's router; sales taken out |

New API (`core/views_mobile_bin.py`): `GET/POST /api/mobile/v1/vouchers/delete/` (preview / delete selected, up to
1000), `GET/POST /api/mobile/v1/batches/<id>/delete/`, `GET /api/mobile/v1/bin/`. Voucher and batch rows now say
what can be deleted (`deletable`). The preview comes from `voucher_bin.delete_preview` — the same rule the delete
uses.

## 2 · Calls: why the app still closed, and what changed

| Cause found | Fix |
|---|---|
| **The "ongoing call" service could be stopped before Android had started it** — a call that ended at once (no microphone, caller already gone, a quick cancel) sent "stop" right behind "start". Android then closes the app (*startForegroundService() did not then call startForeground()*). | Your outgoing calls, and calls answered inside the app, now use TapTap's own small service (`TapTapCallService`, written into `MainActivity.kt` by `tool/configure_platforms.py`). It starts only once the microphone is on, with a plain start, and makes itself a foreground service at once. Start and stop reach it in order, so they can never cross. If Android refuses, it simply doesn't show. |
| The phone-call plugin (3.1.6) also registered each of those calls as a phone call with Android's Telecom, which then took over the call audio alongside WebRTC | Not used for those calls any more. The plugin stays for ringing the phone and its own Answer screen. After an answer there, its service is stopped only after it has had time to start (6 s). |
| **The cheek pressed End**: the screen stayed on at the ear | The screen goes dark while a voice call on the earpiece is held to the ear (proximity), and lights up when the phone is taken away |
| Answering on the phone's call screen while the in-app ringing screen was up: the ringing screen's "ring stopped" check closed the **top** screen — the call just answered | Each call screen now closes only itself |
| A native crash's report did not say where | Android 12+: the crash's tombstone is read, and the report title names the library (e.g. *Native crash (signal 11) in libjingle_peerconnection_so.so*). Every other way the app stopped during a call is reported too (swiped away, killed, …). Pressing End is now logged as "end pressed", so a press can be told from a drop. |

After the next problem call, open **Platform › Server monitor › Phone app** to see what the phone reported.

## Install

    cd /opt/taptap
    git apply taptap-phone-app-1.10.patch          # or copy the files from the zip
    docker compose build web
    docker compose up -d web

Then build the app as usual (GitHub → Actions → mobile-app, or locally):

    cd mobile
    flutter create --org gm.easysolutions --project-name taptap_app --platforms android,ios .
    python3 tool/configure_platforms.py      # adds TapTapCallService to the manifest and MainActivity.kt
    flutter build apk --release

Version **1.10.0+12**. Phones on 1.9 keep working with the new server; deleting several vouchers needs 1.10.

## Check it

1. Vouchers → hold a voucher → tick two more → **Delete**: the sheet lists what will happen. Give a reason, confirm.
   The bin icon shows them, with each code's router removal.
2. Batches → hold a batch → **Delete batch…**: used vouchers stay; the batch stays with them.
3. Call someone, hold the phone to your ear: the screen goes dark; take it away: it lights up.
4. Call and cancel at once, several times: the app stays open, and the "TapTap call" notification comes and goes.
