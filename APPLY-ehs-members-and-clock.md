# TapTap update — members log in through the EasyHotSpot box, and TapTap keeps the time there

**No migration. Goes with the EasyHotSpot update of 22 Dec 2026 (members log in everywhere, TapTap keeps the time).**

## Why

- **Members could not connect.** A MikroTik login page (TapTap's too) scrambles the password with a one-time key
  (CHAP). The box answers TapTap K's logins (RADIUS) and kept members' passwords only as a one-way hash, which cannot
  check a scrambled password: every member was refused with *Wrong username or password*. Members that first came
  to the box as codes were also refused with *This voucher ended*.
- **Members' time said "ended" while TapTap still gave them time.** TapTap writes time the RouterOS way:
  limit-uptime = the counter TapTap last saw + time left × device slots. The box turned that into an end date with
  its own counter. When TapTap's copy of the counter was old, the end came days too early.

## What changed

- **Members' passwords again** (`core/ehs_members.py`). The updated box keeps members' passwords encrypted. Its
  heartbeat lists TapTap members it still has only hashed (`mpw`). TapTap sends their passwords again: the command
  `member_passwords` changes only the password, 20 per command, one command at a time, at most every 2 minutes per
  box and every 10 minutes per member.
- **TapTap's clock on the box** (`core/ehs_clock.py`). Every write of users to an EasyHotSpot box now also carries
  the exact time of each voucher and member that TapTap owns. A MikroTik never gets these fields.
  - `ehs-ends=<unix seconds>`: the end of a member or of a voucher in use; 0 means no end.
  - `ehs-time=<seconds>`: a voucher not used yet; its time starts at the first login.

  The kinds are hotspot_users, heal, limit, time, plan, extend, set, and member_passwords. Frozen vouchers are not
  sent, and nor are codes made on a router or on the box.
- **TapTap corrects.** The box's heartbeat has `tme`: the ends it keeps for TapTap customers online now and for
  anyone refused for time a moment ago. Any end more than 90 s off is put right at once with `ehs_times`, which
  changes only the time. A read of the box's user table does the same for every row with `ehs-ends`, up to 300 per
  sync. A code TapTap has not seen start yet, but the box has, is left to the box: TapTap learns the start from the
  sessions and then sends its own end.
- Both new commands travel with the voucher work, so customers go first.

## Files

- `core/ehs_members.py`, `core/ehs_clock.py`: new
- `core/agent.py`: the two commands (`SAFE_KINDS`, `VOUCHER_KINDS`, bodies, checks), clock lines in
  `command_body`, the two heartbeat hooks in `handle_poll`
- `core/agent_inventory.py`: `correct_rows` after a read of the box's user table
- `core/tests/test_ehs_members.py`, `core/tests/test_ehs_clock.py`: new

## After pulling

```bash
# restart the web workers, the Celery workers and beat
python manage.py test core.tests.test_ehs_members core.tests.test_ehs_clock core.tests.test_ehs_sync
```
