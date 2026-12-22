"""EasyHotSpot boxes: members log in on every router, the way they do on TapTap's own.

A box answers logins for the MikroTiks it manages (RADIUS), and a MikroTik's login page — TapTap's too — sends the
password hashed with a one-time challenge (CHAP). Only the password itself can check that. A box used to keep a
member's password only as a one-way hash, so members who logged in through a router were refused. Boxes with the
member-logins update keep the password encrypted with every password TapTap sends them (core/agent.py rows carry
``pw``). Members a box got before that have only the hash; the box lists them in its TapTap Link heartbeat:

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
    """From core.agent.handle_poll. Number of members whose passwords were queued for the box."""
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
