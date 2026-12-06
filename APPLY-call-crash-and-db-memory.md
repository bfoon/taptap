# Call crash, delete "Details" crash, db memory warning (Dec 6 2026)

## What was wrong

1. **App closed during calls** (Android tombstone: SIGABRT on `signaling_thread`, `webrtc/sdk/android/src/jni/jvm.cc, line 81`, `Check failed: false`).
   That abort is WebRTC's reaction to a **Java exception thrown on its signalling thread**. The exception itself goes to
   the log, which the report did not carry. The likely cause in our code: when the other side's tracks arrived, the
   call engine asked the connection for its transceivers (`getTransceivers()`) while the flutter_webrtc plugin was
   doing the same on the signalling thread (it does so for every new track). Android's `PeerConnection.getTransceivers()`
   throws away the previous list on every call, so the two collided. A disposed transceiver used there throws, and
   WebRTC aborts the app.
2. **App closed after deleting vouchers** when **Details** was tapped on the message: the message outlives the voucher /
   batch screen that closes after the delete, and Details opened a dialog from that closed screen.
3. **db container "Critical" at 721 MB of 768 MB**: Docker counts the file cache Postgres reads its tables through as
   used memory. The kernel gives that back whenever memory is needed, so it is not a danger, but the monitor raised an
   alarm about it.

## What changed

- `mobile/lib/calls/call_engine.dart` — a track that arrives is placed by the receiver it came on (`_slotOf`); the
  connection is never asked for its transceivers while it may be announcing tracks (the callee's early tracks wait
  until its transceivers are known). At hang-up, any statistics read still running is waited for, handlers are
  detached, and the connection gets 400 ms between `close()` and `dispose()`.
- `mobile/lib/screens/voucher_delete.dart` — **Details** opens from the app's navigator (`navigatorKey`).
- `mobile/tool/configure_platforms.py` (MainActivity) — a native crash now reads the whole tombstone (3 MB at most,
  not 96 KB) and puts the app-log lines that name the error first. `mobile/lib/app/health.dart` puts the Java error in
  the report's title (`nativeCause`), e.g. *Native crash (signal 6) in libjingle_peerconnection_so.so:
  IllegalStateException: …*. If a call ever stops the app again, Platform › Server › Phone app shows the exact
  exception.
- `tools/hostmon/agent.py` — per container: `mem_cache` (active file cache) and `mem_held` (what its processes hold).
  The memory warning (≥ 90 %) is judged on `mem_held`. `static/js/server-monitor.js` draws the cache lighter in the bar
  and writes "· 300 MB cache".
- `docker-compose.yml` — Postgres: `jit=off`, `autovacuum_work_mem=32MB`, `shared_buffers=128MB` (its default), all
  can be changed in `.env` (`DB_JIT`, `DB_AUTOVACUUM_WORK_MEM`, `DB_SHARED_BUFFERS`).
- Phone app **1.13.1+16**.

## Apply on the server

```sh
git pull
docker compose build web worker vouchers live monitor
docker compose up -d           # recreates what changed; Postgres restarts with its new settings (a few seconds —
                               # best at a quiet time)
docker compose ps              # db and monitor: healthy
```

If the db is still above 90 % of its limit **without** its cache after this, give it more room in `.env`
(`DB_MEM_LIMIT=1024m`) and `docker compose up -d db`.

## Phone app

Build 1.13.1 as usual (GitHub Actions). `configure_platforms.py` runs in the build, so MainActivity picks up the
better crash reports by itself.
