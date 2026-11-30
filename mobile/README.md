# TapTap app (Flutter)

For the business owner and the team. Signs in with the same email and password as TapTap on the web.

| Tab | What it does |
|---|---|
| **Today** (first page) | Live daily sales: the day's total, pace against your usual day, hour by hour, last 7 days, plans, sellers, payment methods, latest sales. Swipe for other days. A new sale pops up with a buzz. Cards for open complaints, unread messages and missed customer calls (call back in one tap). |
| **Vouchers** | Every voucher, like the website's Vouchers page: tabs (In stock · Sold · Used · Frozen · Disabled / expired), search by code, serial, customer or batch (`C*` wildcards work), plan filter. Open one to see its time left, devices, sale, router and full history, send the code by **WhatsApp / SMS**, and — as your role allows — **add time, enable, disable, reset devices** or **delete** it (to the bin, with a reason). **Batches** shows how many are left in each. **New** makes a batch (plan, how many, router, agent on credit or paid upfront, code format) or one voucher for a customer (optional own code, paid now). |
| **Complaints** | Vouchers customers sent from the Wi-Fi page, one case per voucher, hottest first: what TapTap found, **Fix it**, close with a note, reopen, call / WhatsApp the customer, or let Fit sort them. |
| **Chat** | Team room, direct messages and TapTap support — photos, typing, who is online, and calls. Long-press a message (or swipe it right) to **reply**; long-press your own to **edit** it or **delete it for everyone** within 1 hour of sending. The website chat has the same (hover a message). |
| **Calls** | Voice (and camera) calls with the team — the same call system as the website, so phone ↔ web ↔ Wi-Fi-page customers all work. Speaker, mute, camera, flip, reconnect on a dropped line. If the owner picked you to answer **customer calls** (Portal Studio → Calls from your Wi-Fi pages), they ring this phone too. |
| **Fit** | Your AI — the very same Fit as on the web, so it can do exactly what it may do for you there (same tools, permissions, “Allowed” groups and confirmations). Voice input, charts, action cards with Run / Dismiss, “Brief me”. |
| **More** | Customer-call log, **Notifications** (what pops up on this phone, a test, what is still missing), switch business, phones signed in (sign one out), sign out. |

What a person sees follows their TapTap role: a *View only* person gets Today, Chat and More; Vouchers, Complaints and Fit appear when the role and the subscription include them. Inside Vouchers the buttons follow the same four rights as the website: *See vouchers* (list, details), *Generate* (New), *Voucher support* (add time, enable, disable, reset devices) and *Manage vouchers* (delete).

---

## 1. Build it

Needs Flutter 3.24 or newer (`flutter --version`).

```bash
cd mobile
flutter create --org gm.easysolutions --project-name taptap_app --platforms android,ios .
python3 tool/configure_platforms.py      # microphone, camera, notifications, background calls (safe to re-run)
flutter pub get
flutter run                              # a real phone: calls need a microphone
```

`flutter create .` only adds the missing android/ and ios/ folders — it does not touch `lib/` or `pubspec.yaml`.

On first start, tap **Using your own TapTap server?** if your TapTap is not at `https://taptapnetwork.com`.

Release builds: `flutter build apk --release` (or `appbundle`) and `flutter build ipa`.

Build with **Java 21** (the one Android Studio ships; `flutter doctor -v` shows which Java Flutter uses, and
`flutter config --jdk-dir <path>` picks another). Current Flutter makes android/ with Gradle 9 and Android Gradle
Plugin 9, whose lint needs Java 21: on Java 17 a release build stops in `lintVitalAnalyzeRelease` with
`NoSuchMethodError: java.util.List.removeLast()`. `tool/configure_platforms.py` also turns that release lint off.

### Build on GitHub (no Flutter on your computer)

The workflow `.github/workflows/mobile-app.yml` builds the app on every push that touches `mobile/`:

1. Push the repo (with `.github/workflows/mobile-app.yml` and `mobile/`) to GitHub.
2. Open **Actions → TapTap mobile app**; when the run is green, download **TapTap-android-N** from *Artifacts* —
   it holds `TapTap-N.apk`, ready to install on Android (allow "install unknown apps" once).
3. iPhone: **Run workflow** → tick *Also build iPhone* for an unsigned build (a compile check; sign it in Xcode).

Optional repository secrets (Settings → Secrets and variables → Actions):

| Secret | What it does |
|---|---|
| `GOOGLE_SERVICES_JSON` | Paste the whole `google-services.json` from Firebase → push + ringing when the app is closed |
| `TAPTAP_SERVER` | Your TapTap address (e.g. `https://taptapnetwork.com`) — the address the app starts with |

The release APK is signed with the build's debug key: fine for installing on your team's phones. For the Play Store,
add your own signing key (Flutter's *Build and release an Android app* guide).

If a run fails, open the failed step and paste the red lines — the *Analyze* step lists every problem in the code
even when the build continues.

## 2. Ringing when the app is closed (optional — Firebase)

Without this the app works fully while it is open (it checks every few seconds, like the website). With it, calls
show the phone's own incoming-call screen even when TapTap is closed, and these arrive as notifications that **pop up
on the screen**:

| Kind | Who gets it | Android channel |
|---|---|---|
| Chat messages | everyone in the conversation (not the sender, not if muted) | Chat messages |
| Customer complaints | people who can see customer reports | Customer complaints |
| Missed customer calls | the people picked to answer calls from the Wi-Fi pages | Missed customer calls |
| Business alerts | every bell alert that asks for a pop-up — your rules on the website's Alerts page (*Stock below 20 vouchers*, *Router offline*, agents…) to the people whose role covers it, and **Track** alerts to the person tracking | Business alerts |
| Vouchers made by the team | the owner and people who manage vouchers, when someone else makes vouchers (website or app) | Vouchers made by the team |

Each phone chooses its own kinds under **More → Notifications**, which also shows what is still missing (the phone's
permission, this app build's Firebase file, the server's key) and sends a test. While TapTap is open, notifications
pop up inside the app instead (tap to open, swipe up to dismiss). Quiet hours on an alert rule keep the phone quiet too.

**Why they pop up:** Android only shows a notification on top of the screen when its channel has *high* importance.
`tool/configure_platforms.py` writes the five channels above into `MainActivity.kt` at high importance (and makes
*Business alerts* the default for anything else). People can still tune each one in the phone's settings —
More → Notifications → *Pop-up, sound and lock screen* opens them.

1. Create a Firebase project (free) at console.firebase.google.com and add an Android app with package
   `gm.easysolutions.taptap_app` and an iOS app with the same bundle id.
2. Easiest: `dart pub global activate flutterfire_cli` then `flutterfire configure` in `mobile/` — it downloads
   `google-services.json` / `GoogleService-Info.plist` and wires the Gradle plugin. (The app calls
   `Firebase.initializeApp()` and reads those files; the generated `firebase_options.dart` is not needed.)
3. **iPhone:** in Xcode → Runner → Signing & Capabilities add *Push Notifications* and *Background Modes* (Voice over IP,
   Remote notifications, Audio). Upload your APNs key in Firebase → Project settings → Cloud Messaging.
4. **Server:** Firebase → Project settings → Service accounts → *Generate new private key*. Put the file on the
   server and add to TapTap's `.env`:
   ```
   FCM_SERVICE_ACCOUNT=/app/secrets/firebase-taptap.json
   ```
   (or paste the JSON itself as the value), then restart `web` and `worker`.

Android 14+: the first time, allow *full-screen notifications* for TapTap when asked, so calls can show over the lock
screen.

### When notifications do not arrive: Check delivery

**More → Notifications → Check delivery** sends one real test from your server through Google back to the phone and
lights up each stop on the way, with the fix where it stops:

| Stop | When it stops there |
|---|---|
| Your TapTap server can send | `FCM_SERVICE_ACCOUNT` missing on the server |
| This copy of the app can receive | the APK was built without the `GOOGLE_SERVICES_JSON` secret |
| TapTap has this phone's push address | Google gave no address: no Google Play services (newer Huawei), Google blocked on that internet, or a wrong `google-services.json` |
| Same Firebase project on both ends | the app and the server key come from different Firebase projects — Google refuses every push |
| Google accepted a test push | Google's own answer, in plain words (revoked key, wrong server clock, FCM API switched off…) |
| It arrived on this phone | timed round trip; nothing within 25 s usually means Google's push port (5228) is blocked or data saver is on |
| This phone shows TapTap notifications | notifications off for TapTap, or single kinds switched off in the phone's settings |
| It also arrives while TapTap is closed | the battery saver (and *Auto-start* on Tecno, Infinix, itel, Xiaomi) |

On the server, `python manage.py push_doctor` walks the same road for every signed-in phone (`--check` asks Google about
each phone's address without showing anything, `--send email` sends a real test). Each phone's last push result is kept
and shown on its Notifications screen.

**One app window, done right:** MainActivity uses `launchMode="singleTask"`. Do not change it to `singleInstance`:
Android then cancels every screen the app opens for an answer — the *Allow notifications?* prompt could never be
answered, so fresh installs on Android 13+ never showed a single push, and the chat photo picker came back empty.

**Battery saver (important on Tecno, Infinix, itel, Xiaomi, Oppo, Samsung…):** these phones stop apps in the background,
and then no call rings and no notification arrives until TapTap is opened. After sign-in the app asks once to *run in
the background*; More → Notifications shows it as a check with an **Allow** button. On some phones also turn on
*Auto-start* for TapTap in the phone's settings.

### Sounds

* Incoming call while the app is open: the phone's own ringtone (looped) and a buzz, until you answer or decline.
* Calling someone: the phone's ringback ("tuu… tuu…") tone until they answer.
* Played natively by `MainActivity` (no extra package). On iPhone the in-app ring only buzzes; the call screen rings.
* A notification while the app is open: the in-app pop-up plays the phone's notification sound; chat messages do too
  when push is not set up.
* When the app is closed the phone's own call screen and the notification channels make the sound.

### Slow internet

Calls are built to survive a weak line: every signalling step (accept, offer, answer, hang-up) is tried again instead of
ending the call, the app waits for the TURN relay path, and a first connection that fails is retried with fresh paths
for up to ~55 s before it gives up (the website and the Wi-Fi page call do the same). For calls that must work on any
network — mobile data ↔ hotspot Wi-Fi especially — run the TURN relay (`docker compose --profile turn up -d turn`, see
`docker-compose.yml`) and set `CHAT_TURN_URLS` / `CHAT_TURN_SECRET`.

## 3. How it talks to TapTap

* Sign-in: `POST /api/mobile/v1/auth/login/` (+ `/auth/verify/` when the email code is on) → a token kept in the
  phone's secure storage. TapTap stores only its hash; signing out, a password change or "Sign out" on another phone
  ends it.
* App data: `/api/mobile/v1/` — `me`, `home`, `sales`, `complaints`, `customer-calls`, `devices`, `push`, `business`,
  `notifications` (this phone's kinds + test).
* Vouchers: `/api/mobile/v1/vouchers/` (list), `vouchers/<id>/` (detail; POST disable · enable · add_time · reset_devices ·
  delete), `vouchers/new/` (form data; POST a batch or a single voucher), `batches/` — server: `core/views_mobile_vouchers.py`.
  A batch is made by `core/voucher_make.py`, the same code as the website's Generate page.
* Routers: `/api/mobile/v1/routers/` (each MikroTik on its own card), `routers/<id>/` (who is online, its own activity;
  POST sync · test · kick · reboot), `routers/<id>/move/` (preview; POST moves it to another business) — server:
  `core/views_mobile_routers.py`, moving: `core/router_move.py`.
* Quick sell: `vouchers/new/` with `kind=single`, `paid=true` — one paid voucher on one router, the code shown large
  with WhatsApp / SMS.
* Chat, calls and Fit: the website's own `/chat/…`, `/chat/call/…` and `/fit/…` endpoints, with the token.
* Agents & cash: `/api/mobile/v1/agents/` (who owes what, your bag today), `agents/<id>/` (balance, batches,
  collections; `?preview=<amount>` shows where it would go), `agents/<id>/collect/` (POST, with a `key` so a retry never
  records twice), `collections/<id>/` (a receipt) — server: `core/views_mobile_cash.py`, the same code as the website's
  agent page (`core/cash_collections.py`). Seeing needs an agent or finance right; collecting needs
  "Collect cash from agents" (`finance.collect`).
* The app's health: `POST /api/mobile/v1/reports/` — crashes, Android's exit records, calls the app never finished
  and how each call went (`lib/app/health.dart` → `core/views_mobile_reports.py` → Platform › Server › Phone app).

### Calls that do not crash (`lib/calls/`)

* `call_engine.dart` checks after every `await` that the call is still on; on hang-up the video views drop their
  streams first, then tracks stop, then the connection is closed **and disposed**; the views are disposed last.
* `call_service.dart`: an "ongoing call" notification with Hang up (a foreground service of type phone call +
  microphone), so Android keeps the microphone while you use another app. A call answered in the app also stops the
  phone's own ringing for it, without telling TapTap "declined".
* Every 2 s while live: round trip, lost audio, relay or direct → signal bars; a change of Wi-Fi / mobile data
  reconnects at once (ICE restart).
* `flutter_webrtc` and `flutter_callkit_incoming` are pinned to exact versions in `pubspec.yaml`: upgrade on purpose
  and test a call. Each GitHub build also keeps the `pubspec.lock` it used next to the APK.

### Saved on the phone (offline-first)

Every page TapTap sends is kept in the phone's own database (SQLite, `lib/data/`), per server · person · business.
A screen draws what the phone has **at once** — no spinner, also with no internet — and then brings it up to date:

* **ETag / 304** (`core/mobile_sync.py`): each GET carries the ETag of the saved copy; when nothing changed TapTap
  answers an empty 304 and nothing is downloaded. Only requests from the app are touched — the website is unchanged.
* **The pulse** `GET /api/mobile/v1/sync/`: while the app is open it asks every 20 s for a few tiny stamps (sales
  today, customer reports, Wi-Fi page calls, vouchers & batches, who-am-I) and pulls only the pages whose stamp moved —
  plus any page older than its own refresh time. Open screens update by themselves when something new lands.
* **Pushes** that arrive while the app is open (a complaint, a missed call, vouchers) pull their page at once.
* **Chat**: conversations with new messages are saved ahead with `?peek=1` (they stay unread until you open them),
  and messages from the regular chat check are added to the saved conversations — a chat opens instantly.
* **Start-up**: the app opens straight into the last business with its saved pages; TapTap confirms the sign-in right
  after (a phone signed out elsewhere is signed out here too).
* **Offline**: a thin strip above the tabs says the phone cannot reach TapTap; the screens keep showing what is saved.
  Anything that changes something (sell, fix, send) still goes to TapTap — the platform stays the source of truth.
* **Privacy**: signing out (or being signed out) wipes everything saved; a new sign-in starts from a clean phone.
  At most 400 pages per business are kept, none older than 21 days.

## Files

```
lib/main.dart                 app start, theme from the business brand colour
lib/app/api.dart              HTTP + token
lib/app/state.dart            who is signed in, chat + ring polling
lib/app/health.dart           crash / call reports to TapTap (trail, call marker, Android exit records)
lib/app/version.dart          the app's version (= pubspec.yaml)
lib/calls/call_service.dart   the ongoing-call notification + Bluetooth permission
lib/screens/agents_screen.dart agents & cash: list, agent, collect (hold to confirm), receipts
lib/data/local_db.dart        the phone's own database (SQLite): saved pages per account and business
lib/data/store.dart           saved pages for the screens: peek (instant), fetch (ETag / 304), change events
lib/data/sync_engine.dart     the background sync while the app is open: pulse, refresh times, pushes, chats ahead
lib/widgets/offline_strip.dart the "Offline — showing what this phone saved" strip
lib/screens/today_screen.dart daily sales (first page)
lib/screens/sales_detail_screen.dart   one plan / one seller
lib/screens/complaints_screen.dart
lib/screens/vouchers_screen.dart      vouchers + batches lists
lib/screens/voucher_detail_screen.dart one voucher: time, devices, sale, history, actions, WhatsApp / SMS
lib/screens/new_vouchers_screen.dart  make a batch or one voucher; the codes afterwards
lib/screens/notifications_screen.dart what this phone gets, what is missing, test
lib/screens/routers_screen.dart       Routers: All + one tab per MikroTik; people online, kick, sync, test, reboot
lib/screens/router_move_sheet.dart    move a router to another business (preview, confirm by name)
lib/screens/router_schedules_screen.dart restart / shut down on a timetable: next up, skip next, pause, history, run now
lib/screens/quick_sell.dart           Quick sell: plan → Sell → big code, WhatsApp / SMS, next customer
lib/widgets/quick_actions.dart        Quick sell · New batch · Routers on the Today page
lib/widgets/voucher_widgets.dart      voucher row, batch card, state colours
lib/widgets/push_banner.dart          the pop-up while the app is open
lib/screens/chat_screens.dart
lib/screens/fit_screen.dart
lib/screens/more_screen.dart
lib/screens/shell.dart        tabs, incoming calls, notification taps
lib/calls/call_engine.dart    WebRTC — same protocol as static/js/chat-call.js
lib/calls/call_screen.dart    in-call + incoming-call screens
lib/push/push.dart            Firebase + native call screen (flutter_callkit_incoming), battery-saver check
lib/app/sounds.dart           ringtone, ringback and notification sounds while the app is open (native, MainActivity)
tool/configure_platforms.py   Android / iOS permissions, Android notification channels, launch mode and release-build
                              keep rules after `flutter create`
tool/brand/                   the TapTap app icon (Android launcher/adaptive/round, notification icon, iPhone 1024) —
                              configure_platforms.py copies it in and names the app "TapTap"
assets/brand/                 the mark for the splash and sign-in screens
```
