"""EasyHotSpot boxes: members log in on every router, the way they do on TapTap's own.

A box answers logins for the MikroTiks it manages (RADIUS), and a MikroTik's login page — TapTap's too — sends the
password hashed with a one-time challenge (CHAP). Only the password itself can check that. A box used to keep a
member's password only as a one-way hash, so members who logged in through a router were refused. Boxes with the
member-logins update keep the password encrypted with every password TapTap sends them (core/agent.py rows carry
``pw``). Members a box got before that have only the hash; the box lists them in its TapTap Link heartbeat:

* ``mfx`` — members the box wants in full: ones it brought in from a router's users, ones whose copy on a router
  has another password, and ones it refused a moment ago. TapTap sends each member's whole state in one
  ``hotspot_users`` command (20 at a time) — password, plan, time, on or off — with its exact end (core/ehs_clock.py).
* ``mpw`` — usernames, comma separated (at most 40 at a time), of TapTap members whose password the box has only
  hashed. TapTap sends their passwords again in small ``member_passwords`` commands (20 at a time) — the same passwords its own
  routers and the box's twin use (``Voucher.login_password``). Only the password changes on the box: time, plan and
  devices stay as they are.

Names TapTap does not know as members of this business are ignored. One command per box at a time, at most one
every two minutes, and the same member at most every ten minutes — a box that cannot take a password never gets
it in a loop. A MikroTik never sends ``mpw``: nothing changes for it.
"""
import logging
import re

from django.core.cache import cache
from django.db.models import Q

logger = logging.getLogger(__name__)

KIND = 'member_passwords'
MAX = 40                         # names the box may list
SEND_MAX = 20                    # passwords in one command (a small TapTap Link check-in)
BOX_GAP = 120                    # seconds between two commands for one box
MEMBER_GAP = 600                 # seconds before the same member's password is sent to that box again
BOX_KEY = 'tt:ehs:mpw:{}'
MEMBER_KEY = 'tt:ehs:mpw:{}:{}'
NAME = re.compile(r'^[^\s,"\\$]{1,120}$')


def names_of(data):
    raw = str((data or {}).get('mpw') or '').strip()
    if not raw:
        return []
    out = []
    for n in raw.split(','):
        n = n.strip()
        if n and NAME.match(n) and n.lower() not in {x.lower() for x in out}:
            out.append(n)
    return out[:MAX]


def rows_for(router, names):
    """[{'n': the box's name, 'pw': TapTap's password}] for the names that are this business's members."""
    from .models import Voucher
    if not names:
        return []
    q = Q()
    for n in names:
        q |= Q(code__iexact=n)
    found = {v.code.lower(): v for v in Voucher.objects.filter(business=router.business, login_type='member',
                                                                 deleted_at__isnull=True).filter(q)}
    rows = []
    for n in names:
        v = found.get(n.lower())
        if v is not None and v.login_password:
            rows.append({'n': n, 'pw': str(v.login_password)[:64], 'id': v.pk})
    return rows


def note_heartbeat(router, data):
    """From core.agent.handle_poll. Number of members whose passwords (or whole state) were queued for the box."""
    try:
        full = note_full(router, data)
    except Exception:
        logger.info('member refresh for %s', router, exc_info=True)
        full = 0
    return full + _passwords(router, data)


def _passwords(router, data):
    names = names_of(data)
    if not names:
        return 0
    from .models import AgentCommand
    if AgentCommand.objects.filter(router=router, kind=KIND, status__in=('queued', 'sent')).exists():
        return 0
    rows = [r for r in rows_for(router, names) if not cache.get(MEMBER_KEY.format(router.pk, r['id']))][:SEND_MAX]
    if not rows or not cache.add(BOX_KEY.format(router.pk), 1, BOX_GAP):
        return 0
    from .agent import queue
    queue(router, KIND, {'users': [{'n': r['n'], 'pw': r['pw']} for r in rows]},
          label=f"Members' passwords for the EasyHotSpot box ({len(rows)}) — so they log in on every router",
          minutes=30)
    for r in rows:
        cache.set(MEMBER_KEY.format(router.pk, r['id']), 1, MEMBER_GAP)
    logger.info('%s: sent %d member password(s) the EasyHotSpot box asked for', router, len(rows))
    return len(rows)


FULL_GAP = 120                   # seconds between two full member sends to one box
FULL_MEMBER_GAP = 600
FULL_KEY = 'tt:ehs:mfx:{}'
FULL_MEMBER_KEY = 'tt:ehs:mfx:{}:{}'
FULL_MAX = 20


def full_rows(router, names):
    """Each member's whole state, as TapTap's own routers get it (core/member_router_alignment.desired): the user
    rows and their profiles for one hotspot_users command."""
    from .member_router_alignment import desired
    from .models import Voucher
    if not names:
        return [], []
    q = Q()
    for n in names:
        q |= Q(code__iexact=n)
    found = {v.code.lower(): v for v in Voucher.objects.filter(business=router.business, login_type='member',
                                                                 deleted_at__isnull=True).filter(q)}
    users, profiles, seen = [], [], set()
    for n in names:
        v = found.get(n.lower())
        if v is None:
            continue
        try:
            w = desired(v)
        except Exception:
            logger.info('member %s: no desired state', v.code, exc_info=True)
            continue
        users.append({'n': n, 'prof': w['profile'], 'lim': w['limit'], 'dis': w['disabled'], 'pw': w['password'],
                      'c': f"TapTap member {v.code}" + (f" · {v.customer_name}" if v.customer_name else ''), 'id': v.pk})
        if w['profile'] not in seen:
            seen.add(w['profile'])
            profiles.append({'name': w['profile'], 'shared': w['shared'], 'rate': w['rate']})
    return users, profiles


def note_full(router, data):
    """``mfx``: members the box wants in full — brought in from a router, with two passwords, or refused a moment
    ago. TapTap sends each one's password, plan, time and on/off (and its exact end: core/ehs_clock.py)."""
    raw = str((data or {}).get('mfx') or '').strip()
    if not raw:
        return 0
    names = names_of({'mpw': raw})[:FULL_MAX]
    if not names or not cache.add(FULL_KEY.format(router.pk), 1, FULL_GAP):
        return 0
    users, profiles = full_rows(router, names)
    users = [u for u in users if cache.add(FULL_MEMBER_KEY.format(router.pk, u['id']), 1, FULL_MEMBER_GAP)]
    if not users:
        return 0
    from .agent import queue
    from .sticky import profile_values
    queue(router, 'hotspot_users', {'users': [{k: v for k, v in u.items() if k != 'id'} for u in users],
                                    'profiles': [p for p in profiles if any(u['prof'] == p['name'] for u in users)],
                                    'sticky': profile_values(router.business)},
          label=f"Members as TapTap has them, for the EasyHotSpot box ({len(users)})", minutes=30)
    logger.info('%s: sent %d member(s) in full that the EasyHotSpot box asked for', router, len(users))
    return len(users)


def validate(params):
    users = (params or {}).get('users') or []
    if not isinstance(users, list) or not 1 <= len(users) <= SEND_MAX or not all(
            isinstance(u, dict) and NAME.match(str(u.get('n', ''))) and 0 < len(str(u.get('pw', ''))) <= 64
            for u in users):
        raise ValueError('Invalid member password list.')


def body(params, rs):
    """RouterOS lines: only the password of each user changes (a user the box does not have is skipped)."""
    return '; '.join(f':do {{ /ip hotspot user set [find name={rs(u["n"])}] password={rs(u["pw"])} }} on-error={{}}'
                     for u in (params or {}).get('users', [])[:SEND_MAX]) or ':nothing'
