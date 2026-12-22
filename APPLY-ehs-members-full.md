# TapTap update: EasyHotSpot boxes ask for members in full

**No migration.** This goes with the EasyHotSpot update of 22 Dec 2026, "Members on the MikroTik log in, and come
in with their IP bindings".

## Why

Members on TapTap K (njatteh, jallow, lamin, abdoufoon and others) were refused, and the login page came back.

The box found a copy of the member's name before the member:

- TapTap's standby copy on K, `TapTap member njatteh (twin)`, which is switched off while the box answers.
- A code that the box's **Bring in** made from that copy.

The box now picks the member every time and brings members and IP bindings in from the router. It asks TapTap for
each member it is unsure of.

## What changed

`core/ehs_members.py` takes a new heartbeat field, `mfx`. It lists members the box wants in full:

- members it brought in from a router;
- members whose router copy has another password;
- members it refused a moment ago.

TapTap sends each member's whole state, as its own routers get it (`member_router_alignment.desired`). That is the
password, profile, time limit, on or off, and the comment `TapTap member <code> · <name>`. It goes in one
`hotspot_users` command of up to 20 members, which also carries each member's exact end (`ehs-ends`,
`core/ehs_clock.py`).

- At most one send every 2 minutes for each box, and once every 10 minutes for each member.
- Names that are not members of the business are ignored.
- A MikroTik never sends `mfx`.

## Files

- `core/ehs_members.py`
- `core/tests/test_ehs_members.py`

## After pulling

```bash
# restart the web workers and Celery
python manage.py test core.tests.test_ehs_members
```
