"""EasyHotSpot boxes keep TapTap's clock: TapTap is in charge of the time of its vouchers and members on the box,
and corrects it; the box is in charge only while TapTap is out of reach.

RouterOS has only limit-uptime, so TapTap writes time the router's way: the counter it last saw + time left × device
slots — a safety net for a router that loses contact (core/router_time.py). A box turned that back into an end date
with its own counter: an old counter made members' ends days too early ("expired" while TapTap still gave them time)
and device slots made others too late. A box can keep the real end, so TapTap sends it with every write of a user
(fields no RouterOS has: a MikroTik never gets them):

* ``ehs-ends=<unix seconds>`` — the end of a started voucher or of a member; 0 = no end.
* ``ehs-time=<seconds>`` — a voucher not started yet: its time from the first login; 0 = no time limit.

TapTap corrects
---------------
* At every check-in the box sends ``tme``: the ends it keeps for TapTap's customers online now and for those it
  refused for time a moment ago (``name=unix seconds``, 0 = no end, ``?`` = not known). Any that differ from TapTap's
  by more than a minute and a half get TapTap's end at once (``ehs_times``: only the time changes on the box).
* Every read of the box's user table (a sync) compares ``ehs-ends`` the same way.
* A code TapTap has not seen start yet, but the box has (its first login was there), is left to the box: TapTap
  learns the start from the box's sessions and then sends its own end.

Frozen vouchers and codes TapTap does not own (made on a router or on the box itself) are never touched.
"""
import logging
import re

from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

KIND = 'ehs_times'
CLOCK_KINDS = ('hotspot_users', 'hotspot_users_heal', 'hotspot_users_limit', 'hotspot_users_time', 'hotspot_users_plan',
               'hotspot_user_extend', 'hotspot_user_set', 'member_passwords')
SEND_MAX = 30
TOLERANCE_S = 90
BOX_GAP = 60
ITEM_GAP = 300
BOX_KEY = 'tt:ehs:clock:{}'
ITEM_KEY = 'tt:ehs:clock:{}:{}'
NAME = re.compile(r'^[^\s,="\\$]{1,120}$')


def owned(v):
    from .router_time import platform_owned
    return platform_owned(v) and not v.deleted_at and not getattr(v, 'frozen_at', None)


def fields_for(v, plan=None, now=None):
    """TapTap's time for this voucher or member, as the box keeps it: {'ehs-ends': n} / {'ehs-time': n} / {}."""
    from .router_time import remaining_s
    if not owned(v):
        return {}
    if v.expires_at:
        return {'ehs-ends': int(v.expires_at.timestamp())}
    now = now or timezone.now()
    rem = remaining_s(v, plan, now)
    if rem is None:
        return {'ehs-ends': 0} if v.used_at else {'ehs-time': 0}
    if not v.used_at:
        return {'ehs-time': int(rem)}
    return {'ehs-ends': int(v.used_at.timestamp() + int(v.duration_minutes or 0) * 60)}


def _plans(business):
    return {p.name.lower(): p for p in business.plans.all()}


def _vouchers(router, names):
    from .models import Voucher
    if not names:
        return {}
    q = Q()
    for n in names:
        q |= Q(code__iexact=n)
    return {v.code.lower(): v for v in Voucher.objects.filter(business=router.business, deleted_at__isnull=True)
            .filter(q)}


def clock_lines(cmd):
    """Lines after a write of users, for an EasyHotSpot box only: TapTap's end (or time) of each one it owns."""
    from .ehs_designs import is_box
    router = cmd.router
    if cmd.kind not in CLOCK_KINDS or not is_box(router):
        return []
    p = cmd.params or {}
    names = [str(u.get('n')) for u in p.get('users', []) if isinstance(u, dict) and u.get('n')]
    if p.get('name'):
        names.append(str(p['name']))
    names = [n for n in dict.fromkeys(names) if NAME.match(n)][:80]
    found = _vouchers(router, names)
    plans = _plans(router.business) if found else {}
    lines = []
    for n in names:
        v = found.get(n.lower())
        if v is None:
            continue
        kv = fields_for(v, plans.get((v.plan_name or '').lower()))
        if kv:
            lines.append(f':do {{ /ip hotspot user set [find name={_q(n)}] '
                         + ' '.join(f'{k}={x}' for k, x in kv.items()) + ' } on-error={}')
    return lines


def _q(value):
    from .agent import rs
    return rs(value)


def _parse(raw):
    out = {}
    for part in str(raw or '').split(','):
        name, _, val = part.strip().partition('=')
        name, val = name.strip(), val.strip()
        if not name or not NAME.match(name) or name.lower() in {k.lower() for k in out}:
            continue
        if val == '?':
            out[name] = None
        elif val.isdigit():
            out[name] = int(val)
    return out


def corrections(router, box_ends, now=None):
    """[{'n': name, 'e'|'t': value}] where the box's time differs from TapTap's."""
    now = now or timezone.now()
    found = _vouchers(router, list(box_ends))
    plans = _plans(router.business) if found else {}
    out = []
    for name, have in box_ends.items():
        v = found.get(name.lower())
        if v is None or (v.router_id and v.router_id != router.pk and not v.is_member):
            continue
        want = fields_for(v, plans.get((v.plan_name or '').lower()), now)
        if 'ehs-ends' in want:
            e = want['ehs-ends']
            if have is None or (e == 0) != (have == 0) or (e and abs(have - e) > TOLERANCE_S):
                out.append({'n': name, 'e': e, 'id': v.pk})
        elif 'ehs-time' in want and have is None:
            out.append({'n': name, 't': want['ehs-time'], 'id': v.pk})
        # 'ehs-time' with an end on the box: it started there first — TapTap learns the start, then sends its end
    return out


def _send(router, fixes, why, chunks=1):
    """Queue the corrections: one command at a time from check-ins; a sync's whole table in up to `chunks`."""
    from .agent import queue
    from .models import AgentCommand
    fixes = [f for f in fixes if not cache.get(ITEM_KEY.format(router.pk, f['id']))][:SEND_MAX * chunks]
    if not fixes:
        return 0
    if chunks == 1 and AgentCommand.objects.filter(router=router, kind=KIND, status__in=('queued', 'sent')).exists():
        return 0
    for i in range(0, len(fixes), SEND_MAX):
        part = fixes[i:i + SEND_MAX]
        queue(router, KIND, {'users': [{k: f[k] for k in ('n', 'e', 't') if k in f} for f in part]},
              label=f"TapTap's time for {len(part)} customer(s) on the EasyHotSpot box ({why})", minutes=30)
    for f in fixes:
        cache.set(ITEM_KEY.format(router.pk, f['id']), 1, ITEM_GAP)
    logger.info('%s: corrected the time of %d customer(s) on the EasyHotSpot box (%s)', router, len(fixes), why)
    return len(fixes)


def note_heartbeat(router, data, now=None):
    """From core.agent.handle_poll: the box's ``tme``."""
    box_ends = _parse((data or {}).get('tme'))
    if not box_ends or not cache.add(BOX_KEY.format(router.pk), 1, BOX_GAP):
        return 0
    return _send(router, corrections(router, box_ends, now), 'check-in')


def correct_rows(router, rows, now=None):
    """From the box's user table (a sync): rows with ehs-ends."""
    from .ehs_designs import is_box
    if not is_box(router):
        return 0
    box_ends = {}
    for r in rows or []:
        name, val = str(r.get('name') or ''), str(r.get('ehs-ends') or '').strip()
        if name and NAME.match(name) and val.isdigit():
            box_ends[name] = int(val)
    if not box_ends:
        return 0
    return _send(router, corrections(router, box_ends, now), 'sync', chunks=10)


def validate(params):
    users = (params or {}).get('users') or []
    ok = isinstance(users, list) and 1 <= len(users) <= SEND_MAX and all(
        isinstance(u, dict) and NAME.match(str(u.get('n', '')))
        and (('e' in u) != ('t' in u)) and str(u.get('e', u.get('t', ''))).isdigit() for u in users)
    if not ok:
        raise ValueError('Invalid time list.')


def body(params, rs):
    """RouterOS lines: only TapTap's time of each user (one the box does not have is skipped)."""
    lines = []
    for u in (params or {}).get('users', [])[:SEND_MAX]:
        kv = f'ehs-ends={int(u["e"])}' if 'e' in u else f'ehs-time={int(u["t"])}'
        lines.append(f':do {{ /ip hotspot user set [find name={rs(u["n"])}] {kv} }} on-error={{}}')
    return '; '.join(lines) or ':nothing'
