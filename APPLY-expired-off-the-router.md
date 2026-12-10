# TapTap update — expired vouchers leave the router at once · sync no longer jumps back to "waiting"

Built on master (8fc2deb). **No migration.** No new Python or app packages.

## 1. The sync showed progress, then went back to "Waiting for TapTap Link"

**Cause.** There were two ways this happened:

* **A second copy of the sync task.** The sync task runs "acks late". After a worker restart, or with a long
  queue, Celery hands the same task out again. That second copy did not check the job: it set a running sync, or
  even a finished one, back to *Background worker started*. Then it cancelled the tables already on their way and
  showed *Waiting for TapTap Link — collecting RouterOS inventory* at 5 %. The sync then started over, and it
  could happen again on the next restart.
* **Tunnel fallback.** A sync over TapTap Tunnel that dropped half-way, for example at 40 %, fell back to TapTap
  Link and restarted at 5 % "Waiting for TapTap Link".

**Fix** (`core/tasks.py`, `core/agent_inventory.py`):

* The task now claims the job: only a *queued* job is started. A second copy of the task exits and changes
  nothing.
* Progress only moves forward. A tunnel drop keeps what already arrived and says *The tunnel dropped — finishing
  the sync through TapTap Link*.
* The Link phase now says what is happening: *Sent to <router> — it uploads its tables at its next TapTap Link
  check-ins (0/N arrived)*.

## 2. Expired vouchers still had sessions on the router

**Causes**

* **Two commands, wrong gap.** An expired session was fixed with two separate commands, *disconnect* and then
  *disable*. They could reach the router in different check-ins. In between, a phone with a login cookie signed
  straight back in. Disabling a user does not end a live session, so the expired voucher stayed online.
* **Removal stuck at "queued".** An expired voucher was kept on the router (switched off) for the archive retention,
  7 days by default. A Link removal whose command expired stayed *queued* for ever and was never tried again.
* **Different spelling.** A session under a different spelling of the code (`abc123` for `ABC123`) was never
  matched.
* **Archived codes came back as Active.** An archived router-made code that someone re-typed in WinBox came back
  as *Active* after a full sync.

**What happens now when a voucher's time runs out** (`core/expiry_purge.py`, run from the expiry sweep):

1. **On the router, in one command and in this order:**
   1. Switch the user off.
   2. End its sessions and delete its cookies.
   3. Free its phones. A phone already signed in with a *new* voucher is left alone.
   4. Delete the user.

   This uses TapTap Link, or one API connection for Direct API and Tunnel routers.
2. **In TapTap:**
   * Its devices are written into the voucher history first: MAC, model, first and last seen, and whether the
     device lock was permanent.
   * The devices are then taken off the voucher: the device lock and MACs are cleared.
   * Its live sessions, open session incidents and per-device speed lanes are cleared.
3. **Archive.** Once the router confirms, the voucher is **Archived**. It is kept with its sale and full history.
4. **Retry.** A removal the router never confirmed is sent again. It no longer stays "queued" for ever.

**Add time** on an archived voucher sends it to the router again with TapTap's time, so the clock does not restart.

**Members are not deleted.** They are renewed under the same username, so they keep their router account (switched
off) and their devices. The retention setting under *Settings › Expired voucher cleanup* now applies to members only.
The wording there is updated.

**Other fixes**

* Fixing an expired or disabled session is now **one** ordered command (TapTap Link). On Direct API the user is
  switched off first, then its sessions and devices are released.
* Codes in sessions are matched whatever the spelling.
* An archived voucher stays archived when a session or a full sync sees it.

## Apply

    cd /opt/taptap && git pull && docker compose up -d --build web worker live

## Tests

`core/tests/test_expiry_purge.py` has 15 new tests. The voucher, expiry, sync and Link suites pass (544 tests). The
full suite (1391 tests) has 2 failures, in `test_community` and `test_mobile_cash`. They fail the same way on
master without this change.
