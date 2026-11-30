# TapTap update — Phone app 1.9: calls that do not crash, and cash from agents

**Built on the backups update. One migration (`0143_mobile_reports`).** The app is built by GitHub Actions as before.

## Why the app crashed during calls — and what changed

| What happened | Fix |
|---|---|
| Hanging up disposed the video views while their tracks were still being torn down — a known native crash in WebRTC | The views let go of their streams first, then tracks stop, then the connection closes; the views are disposed last (`lib/calls/call_engine.dart`) |
| The connection was closed but never disposed: every call left a native connection (and its threads) behind | `close()` + `dispose()`, and anything created after a hang-up (a quick cancel) is closed again |
| Code ran on a connection that was already gone (a track or a poll arriving after the end) | Every step checks the call is still on; connection calls are guarded |
| Switching to another app mid-call: Android cut the microphone and could stop the app | An "ongoing call" notification with **Hang up**, backed by a phone-call + microphone foreground service (`lib/calls/call_service.dart`) |
| A call answered in the app while the phone's own call screen was also ringing kept ringing, then showed "missed" | That ringing is stopped — without telling TapTap "declined" |
| Unpinned plugins: every build could pick up a different call stack | `flutter_webrtc 1.7.0` and `flutter_callkit_incoming 3.1.6` pinned; each build keeps its `pubspec.lock` next to the APK |
| Bluetooth headsets on Android 12+ | "Nearby devices" is asked once, only when a Bluetooth headset is connected |

**Why we'll know next time:** the app now reports to Platform › Server › **Phone app**: Java/Kotlin crashes with
their stack trace, Android's own records of native crashes, freezes and kills, any call the app never finished (with
the last steps it took), and how every call went. Three crashes in an hour put a warning on the server banner and in
the alert email.

## Also new in the app

* **Agents & cash** (More → Agents & cash, or **Collect** on Today): who owes what, most first, with a ring for how
  much each agent usually hands in and a flag for agents who have not handed anything in for two weeks.
  * One agent: balance, the batches still to hand in, recent collections and their receipts, call / WhatsApp.
  * **Collect**: type the amount and see where it goes before you confirm (oldest batch first, exactly like the
    website), **hold to confirm**, then send the receipt to the agent on WhatsApp.
  * **Your bag today**: what you collected today, by method — the cash you should have on you tonight.
  * Same rules as the website: seeing agents needs an agent or finance right; collecting needs **Collect cash from
    agents**. The Finance role has both. A slow line can never record the same cash twice.
* Signal bars on the call screen, and Wi-Fi ↔ mobile data reconnects at once.

## Install

Server:

    cd /opt/taptap
    git apply taptap-phone-app-1.9.patch     # or copy the files from the zip
    docker compose build web worker live
    docker compose up -d
    docker compose exec web python manage.py migrate

App: push to GitHub (main) — the **TapTap mobile app** action builds and publishes `TapTap-<run>.apk` (version 1.9.0,
build 11). The iPhone build (manual) now needs iOS 15; `tool/configure_platforms.py` sets it.

## Check it

1. Install the new APK, make a call, press Home during the call: the ongoing-call notification shows; the other side
   still hears you; **Hang up** in the notification ends the call.
2. Platform › Server › **Phone app**: the call appears a moment after it ends (length, round trip, path).
3. More → **Agents & cash** → an agent → **Collect cash**: type an amount, check "Where it goes", hold the button,
   send the receipt. The website's agent page shows the same collection and receipt number.
