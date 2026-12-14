"""Home + Roam family plans — roaming data anywhere, home without limits.

Why: members share their username and password, and the login is then used everywhere your Wi-Fi reaches — every
friend on it is a voucher not sold. The Wi-Fi router lock (core/member_wifi_lock.py) stops that by refusing every
login away from the member's own router, but a family also goes out: to the shop, to school, to the market.

A Member Plan with a **roaming rule** gives the family both:

* **Home** — sessions through the member's own Wi-Fi router (the places of their Wi-Fi router lock) are unlimited,
  as before. The router is learned at the first login from a router (never from a phone's random MAC).
* **Roaming data** — ``roam_mb`` MB per period (each paid period, month, week or day) that the family may use
  anywhere else on your Wi-Fi. TapTap counts the data of every away session from the router's own counters.
* **Away at once** — optionally, only N devices may be online away from home at the same time, so one login cannot
  be used by strangers in five places at once while data is left.
* **Used up** — away devices are disconnected (with their login cookie) and the login page tells them to use a
  voucher, exactly like any other customer. The **home share** of the plan's devices (50 % by default) keeps working,
  at home only; the devices chosen on the member page (or else the ones online first) stay on.
* **Top-ups** — staff can add roaming data at any time (booked in Finance as a sale when money was collected).

Nothing changes on the routers: TapTap enforces it on Direct API, Tunnel and TapTap Link routers alike, like the
Wi-Fi router lock. A member whose Wi-Fi router lock was switched off by staff is left out (no roaming limit).

Behind a home router that does NAT, every phone at home shows up as ONE connection (the router's), so the home
share only limits devices where homes are bridged (phones seen one by one, home recognised by IP range).
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, time, timedelta, timezone as dt_timezone

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from .device_lock import norm_mac

logger = logging.getLogger('taptap.family_roam')

MB = 1024 ** 2
STRIKES_TO_KICK = 2       # readings in a row before a session is removed (never on a single glimpse)
KICK_EVERY = 20           # seconds: one MAC is removed again at most this often
HISTORY_EVERY = 900       # seconds: one refusal per member, MAC and reason is written to the history at most this often
LIVE_TTL = 180            # seconds the live home/away picture of a member is kept for the login page
WINDOW_TTL = 60           # seconds a member's current period is cached
MAX_MB = 10_000_000       # 10 TB: anything above is a typing mistake
REASONS = {
    'used': 'Roaming data used up',
    'busy': 'Too many devices away from home',
    'home': 'Home devices all in use',
}


class RoamError(ValueError):
    """A problem the person can fix; the message is shown as is."""


# ─────────────────────────── small helpers ───────────────────────────
def size_text(n):
    """Bytes → '512 MB' / '2.31 GB'."""
    n = max(0, int(n or 0))
    if n >= 1024 ** 3:
        return f'{n / 1024 ** 3:.2f} GB'.replace('.00 GB', ' GB')
    return f'{round(n / MB)} MB'


def mb_text(mb):
    mb = int(mb or 0)
    if mb >= 1024 and mb % 1024 == 0:
        return f'{mb // 1024} GB'
    if mb >= 1024:
        return f'{mb / 1024:.1f} GB'
    return f'{mb} MB'


def _int(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _sid(s):
    return str(s.get('id') or s.get('.id') or '')


def _uptime(s):
    try:
        from .sync import _routeros_seconds
        return int(_routeros_seconds(s.get('uptime')) or 0)
    except Exception:
        return 0


def parse_mb(amount, unit='MB'):
    """'1.5', 'GB' → 1536. Raises RoamError."""
    try:
        x = float(str(amount or '').strip().replace(',', '.'))
    except ValueError:
        raise RoamError('Type the roaming data as a number, e.g. 500 MB or 2 GB.')
    if x < 0:
        raise RoamError('Roaming data cannot be negative.')
    mb = int(round(x * (1024 if str(unit or '').upper() == 'GB' else 1)))
    if mb > MAX_MB:
        raise RoamError('That is more roaming data than any plan needs — check the number.')
    return mb


def router_like(mac):
    """Could this MAC be a home router? Never a phone's random (private) MAC; a router maker's MAC is."""
    from .net_vendors import MIXED_BRANDS, ROUTER_BRANDS, brand_of, is_random_mac
    mac = norm_mac(mac)
    if not mac or is_random_mac(mac):
        return False
    return brand_of(mac) in (ROUTER_BRANDS | MIXED_BRANDS)


# ─────────────────────────── who is governed, and by which rule ───────────────────────────
def rules_for(members):
    """{member pk: PlanRoamRule} for members whose Member Plan has a roaming rule switched on.
    A member whose Wi-Fi router lock was switched off by staff is left out (they may log in anywhere)."""
    from .models import MemberWifiLock, PlanRoamRule
    from .models_member_plans import MemberPlanAssignment
    ids = [v.pk for v in members if getattr(v, 'login_type', '') == 'member' and v.pk]
    if not ids:
        return {}
    plan_of = dict(MemberPlanAssignment.objects.filter(member_id__in=ids).values_list('member_id', 'plan_id'))
    if not plan_of:
        return {}
    rules = {r.plan_id: r for r in PlanRoamRule.objects.filter(plan_id__in=set(plan_of.values()), enabled=True)}
    if not rules:
        return {}
    off = set(MemberWifiLock.objects.filter(member_id__in=list(plan_of), enabled=False).values_list('member_id', flat=True))
    return {mid: rules[pid] for mid, pid in plan_of.items() if pid in rules and mid not in off}


def governs(voucher):
    """The roaming rule that applies to this member, or None."""
    if getattr(voucher, 'login_type', '') != 'member':
        return None
    return rules_for([voucher]).get(voucher.pk)


def home_places(members):
    """{member pk: [MemberWifiPlace]} — the routers that are home (an enabled Wi-Fi router lock's places)."""
    from .models import MemberWifiLock
    out = {}
    for lk in MemberWifiLock.objects.filter(member__in=list(members), enabled=True).prefetch_related('places'):
        out[lk.member_id] = list(lk.places.all())
    return out


def is_home(places, mac, ip):
    from .member_wifi_lock import place_matches
    return any(place_matches(p, mac, ip) for p in places or ())


def home_keep(rule, member):
    """Devices that keep working at home once the roaming data is used up (at least one: the home router)."""
    n = max(1, int(getattr(member, 'max_devices', 1) or 1))
    share = max(0, min(100, int(rule.home_share or 0)))
    return max(1, math.ceil(n * share / 100))


# ─────────────────────────── periods ───────────────────────────
def _plan_period(member, now):
    """(start, resets_at) of the member's current paid period. Periods start at renewals — or where the old period
    ended, for a member who renewed early — so a pause or a clock repair never resets the roaming data."""
    from .models_member_plans import MemberRenewal
    starts = []
    for renewed, old in MemberRenewal.objects.filter(member=member).values_list('renewed_at', 'old_expires_at')[:24]:
        starts.append(max(renewed, old) if old else renewed)
    past = [s for s in starts if s <= now]
    future = [s for s in starts if s > now]
    start = max(past) if past else (member.used_at or member.created_at or now)
    if future:
        return start, min(future)
    from .voucher_history import ends_at
    return start, ends_at(member)


def window(rule, member, now=None):
    """(start, period_key, resets_at) of the roaming period that is running now."""
    now = now or timezone.now()
    ck = f'fr:win:{member.pk}:{rule.period}'
    hit = cache.get(ck)
    if hit and hit[0] <= now and (hit[2] is None or now < hit[2]):
        return hit
    local = timezone.localtime(now)
    tz = timezone.get_current_timezone()
    if rule.period == 'day':
        start = timezone.make_aware(datetime.combine(local.date(), time.min), tz)
        out = (start, f'd{local:%Y%m%d}', start + timedelta(days=1))
    elif rule.period == 'week':
        monday = local.date() - timedelta(days=local.weekday())
        start = timezone.make_aware(datetime.combine(monday, time.min), tz)
        out = (start, f'w{monday:%Y%m%d}', start + timedelta(days=7))
    elif rule.period == 'month':
        first = local.date().replace(day=1)
        nxt = (first + timedelta(days=32)).replace(day=1)
        out = (timezone.make_aware(datetime.combine(first, time.min), tz), f'm{first:%Y%m}',
               timezone.make_aware(datetime.combine(nxt, time.min), tz))
    else:
        start, resets = _plan_period(member, now)
        out = (start, f'p{start.astimezone(dt_timezone.utc):%Y%m%d%H%M}', resets)
    cache.set(ck, out, WINDOW_TTL)
    return out


def forget_window(member):
    cache.delete_many([f'fr:win:{member.pk}:{p}' for p in ('plan', 'month', 'week', 'day')])


# ─────────────────────────── usage & state ───────────────────────────
def _row(member, rule, now, create=True):
    from .models import MemberRoamUsage
    start, key, _ = window(rule, member, now)
    row = MemberRoamUsage.objects.filter(member=member, period_key=key).first()
    if row or not create:
        return row
    try:
        with transaction.atomic():
            return MemberRoamUsage.objects.create(business_id=member.business_id, member=member, period_key=key, period_start=start)
    except IntegrityError:
        return MemberRoamUsage.objects.filter(member=member, period_key=key).first()


def _state(member, rule, row, now):
    start, key, resets = window(rule, member, now)
    topup = int(row.topup_mb if row else 0)
    allow = (int(rule.roam_mb or 0) + topup) * MB
    away = int(row.away_bytes if row else 0)
    home = int(row.home_bytes if row else 0)
    used_up = away >= allow
    return {'rule': rule, 'row': row, 'allow': allow, 'allow_text': size_text(allow), 'away': away, 'home': home,
            'away_text': size_text(away), 'home_text': size_text(home), 'left': max(0, allow - away),
            'left_text': size_text(max(0, allow - away)), 'pct': min(100, round(away * 100 / allow)) if allow else 100,
            'used_up': used_up, 'keep': home_keep(rule, member), 'away_at_once': int(rule.away_at_once or 0),
            'start': start, 'resets': resets, 'topup_mb': topup, 'period': rule.get_period_display(),
            'used_up_at': row.used_up_at if row else None}


def status(member, now=None, rule=None):
    """Everything the member page, the member portal and the login page need, or None when no roaming rule applies."""
    rule = rule or governs(member)
    if rule is None:
        return None
    now = now or timezone.now()
    st = _state(member, rule, _row(member, rule, now, create=False), now)
    places = home_places([member]).get(member.pk, [])
    from .models import MemberWifiLock
    lk = MemberWifiLock.objects.filter(member=member).first()
    from .member_wifi_lock import describe
    st.update({'places': places, 'learning': bool(lk and lk.enabled and lk.learn and not places),
               'home_name': describe(lk) if lk and places else 'their home router',
               'live': cache.get(f'fr:live:{member.pk}') or {}})
    return st


def _transitions(member, rule, row, now):
    """Roaming data just went past the warning step, or ran out: note it once."""
    from .models import MemberRoamUsage
    from .voucher_history import record
    st = _state(member, rule, row, now)
    if st['used_up'] and not row.used_up_at:
        MemberRoamUsage.objects.filter(pk=row.pk, used_up_at__isnull=True).update(used_up_at=now)
        row.used_up_at = now
        record(member, 'note', source='auto', reason=REASONS['used'],
               text=f'{st["allow_text"]} of roaming data used up — away from home it stops (use a voucher); '
                    f'{st["keep"]} device{"s" if st["keep"] != 1 else ""} keep{"s" if st["keep"] == 1 else ""} working at home')
        try:
            from .live import push_event
            push_event(member.business_id, f'{member.code}: roaming data used up — away devices stop, home keeps working')
        except Exception:
            pass
    elif (not st['used_up'] and not row.warned_at and rule.warn_at and st['allow']
          and st['away'] * 100 >= st['allow'] * min(99, int(rule.warn_at))):
        MemberRoamUsage.objects.filter(pk=row.pk, warned_at__isnull=True).update(warned_at=now)
        row.warned_at = now
        record(member, 'note', source='auto', reason='Roaming data almost used',
               text=f'{st["pct"]} % of the roaming data used — {st["left_text"]} left until {_when(st["resets"])}')
    return st


def _when(dt):
    return f'{timezone.localtime(dt):%d %b %H:%M}' if dt else 'the next renewal'


def meter(router, rows, rules, places, now=None):
    """Count the data of each governed member's sessions since the last reading, at home or away.
    rows = [(voucher, session_row)]. Returns {member pk: state}."""
    from .models import MemberRoamUsage
    now = now or timezone.now()
    key = f'fr:bytes:{router.pk}'
    prev = cache.get(key)
    first = prev is None                     # nothing to compare with yet: start counting from this reading
    prev = prev or {}
    gap = max(0.0, now.timestamp() - float(prev.get('_at') or now.timestamp()))
    cur, per, members = {'_at': now.timestamp()}, {}, {}
    for v, s in rows:
        rule = rules.get(v.pk)
        if rule is None:
            continue
        members[v.pk] = v
        sid = _sid(s) or f'{norm_mac(s.get("mac-address"))}'
        total = _int(s.get('bytes-in')) + _int(s.get('bytes-out'))
        cur[sid] = (v.pk, total)
        p = prev.get(sid)
        if p and p[0] == v.pk and total >= p[1]:
            delta = total - p[1]
        elif first or _uptime(s) > gap + 60:
            delta = 0                         # it was online before TapTap watched it (restart, rule just switched on)
        else:
            delta = total                     # a session that began since the last reading: all it moved is new
        if delta <= 0:
            continue
        side = 1 if is_home(places.get(v.pk), norm_mac(s.get('mac-address')), str(s.get('address') or '').strip()) else 0
        per.setdefault(v.pk, [0, 0])[side] += delta
    cache.set(key, cur, 3600)
    if not members:
        return {}
    keys = {pk: window(rules[pk], v, now)[1] for pk, v in members.items()}
    rows_by = {(r.member_id, r.period_key): r for r in MemberRoamUsage.objects.filter(member_id__in=list(members))
               .filter(period_key__in=set(keys.values()))}
    out = {}
    for pk, v in members.items():
        rule = rules[pk]
        row = rows_by.get((pk, keys[pk]))
        away, home = per.get(pk, (0, 0))
        if row is None:
            row = _row(v, rule, now)
        if away or home:
            MemberRoamUsage.objects.filter(pk=row.pk).update(away_bytes=F('away_bytes') + away, home_bytes=F('home_bytes') + home)
            row.away_bytes += away
            row.home_bytes += home
            out[pk] = _transitions(v, rule, row, now)
        else:
            out[pk] = _state(v, rule, row, now)
    return out


# ─────────────────────────── live sync ───────────────────────────
def _kick(router, v, mac, ip, reason, svc=None):
    """Strike, then remove one session (and its login cookie). True when removed now."""
    if not mac:
        return False
    key = f'fr:strike:{v.pk}:{mac}'
    strikes = (cache.get(key) or 0) + 1
    cache.set(key, strikes, 300)
    if strikes < STRIKES_TO_KICK or cache.get(f'fr:kick:{v.pk}:{mac}'):
        return False
    from .device_lock import remove_session
    remove_session(router, v, mac, svc=svc, label=f'Remove {mac} from {v.code} ({REASONS[reason].lower()})')
    cache.set(f'fr:kick:{v.pk}:{mac}', 1, KICK_EVERY)
    cache.delete(key)
    hk = f'fr:hist:{v.pk}:{mac}:{reason}'
    if not cache.get(hk):
        cache.set(hk, 1, HISTORY_EVERY)
        from .voucher_history import record
        where = {'used': 'away from home after the roaming data ran out',
                 'busy': 'away from home while the most devices allowed away at once were already online',
                 'home': 'at home beyond the devices kept on after the roaming data ran out'}[reason]
        record(v, 'enforced', source='auto', reason=REASONS[reason], text=f'{mac} / {ip or "?"} disconnected — online {where}')
    return True


def _clear(v, mac):
    cache.delete(f'fr:strike:{v.pk}:{mac}')


def _kept_macs(v):
    """MACs of the device slots chosen to stay on at home (member page / member portal)."""
    from .models import MemberRoamSetting
    s = MemberRoamSetting.objects.filter(member=v).first()
    slots = {int(x) for x in (s.home_slots if s else []) if str(x).isdigit()}
    if not slots:
        return set()
    macs = set()
    for cur, prev in v.device_bindings.filter(slot_no__in=slots).values_list('current_mac', 'previous_mac'):
        macs.update(m for m in (norm_mac(cur), norm_mac(prev)) if m)
    return macs


def enforce(router, voucher_rows, svc=None, now=None):
    """Live sync: meter every governed member's sessions, then hold them to their roaming rule.
    voucher_rows = [(voucher, session_row)] of valid sessions. Returns how many sessions were removed. Never raises."""
    import time as _t
    from .device_lock import is_live, note_activity
    rows = [(v, s) for v, s in voucher_rows if getattr(v, 'login_type', '') == 'member']
    if not rows:
        return 0
    now = now or timezone.now()
    try:
        members = list({v.pk: v for v, _ in rows}.values())
        rules = rules_for(members)
        if not rules:
            return 0
        rows = [(v, s) for v, s in rows if v.pk in rules]
        places = home_places([v for v in members if v.pk in rules])
        states = meter(router, rows, rules, places, now)
    except Exception:
        logger.exception('family roaming on %s', router)
        return 0
    ts = _t.time()
    by_member = {}
    for v, s in rows:
        mac = norm_mac(s.get('mac-address'))
        if mac:
            note_activity(router.pk, mac, _int(s.get('bytes-in')) + _int(s.get('bytes-out')), ts)
        by_member.setdefault(v.pk, (v, []))[1].append(s)
    kicked = 0
    for pk, (v, sessions) in by_member.items():
        st = states.get(pk)
        if st is None or v.status != 'active' or v.frozen_at:
            continue
        try:
            home, away = [], []
            for s in sessions:
                mac, ip = norm_mac(s.get('mac-address')), str(s.get('address') or '').strip()
                (home if is_home(places.get(pk), mac, ip) else away).append((s, mac, ip))
            live_home = [(s, m, i) for s, m, i in home if m and is_live(router.pk, m, ts)]
            live_away = [(s, m, i) for s, m, i in away if m and is_live(router.pk, m, ts)]
            cache.set(f'fr:live:{pk}', {'home': [m for _, m, _ in live_home], 'away': [m for _, m, _ in live_away],
                                        'at': ts}, LIVE_TTL)
            if st['used_up']:
                for s, mac, ip in away:
                    if _kick(router, v, mac, ip, 'used', svc=svc):
                        kicked += 1
                kept = _kept_macs(v)
                order = sorted(live_home, key=lambda x: (x[1] not in kept, -_uptime(x[0])))
                for s, mac, ip in order[:st['keep']]:
                    _clear(v, mac)
                for s, mac, ip in order[st['keep']:]:
                    if _kick(router, v, mac, ip, 'home', svc=svc):
                        kicked += 1
                continue
            for s, mac, _ in home:
                _clear(v, mac)
            cap = st['away_at_once']
            order = sorted(live_away, key=lambda x: -_uptime(x[0]))       # the devices that were out first stay
            keep = order if not cap else order[:cap]
            for s, mac, _ in keep:
                _clear(v, mac)
            for s, mac, ip in (order[cap:] if cap else []):
                if _kick(router, v, mac, ip, 'busy', svc=svc):
                    kicked += 1
        except Exception:
            logger.exception('family roaming %s on %s', v.code, router)
    return kicked


# ─────────────────────────── login page ───────────────────────────
def portal_block(voucher, mac='', ip=''):
    """The login page's answer for a governed member, or None when the login may go on. Never raises."""
    try:
        rule = governs(voucher)
        if rule is None:
            return None
        st = status(voucher, rule=rule)
        mac = norm_mac(mac)
        live = st['live']
        biz = voucher.business
        base = {'success': False, 'blocked': True, 'code': voucher.code, 'can_accept': False,
                'contact': getattr(biz, 'support_phone', '') or biz.phone or '', 'buy': True}
        if is_home(st['places'], mac, ip):
            others = [m for m in live.get('home', []) if m != mac]
            if st['used_up'] and len(others) >= st['keep']:
                return {**base, 'kind': 'roam_home', 'buy': False, 'title': 'Home devices are all in use',
                        'message': f'{voucher.code} has used its roaming data, so {st["keep"]} device'
                                   f'{"s" if st["keep"] != 1 else ""} can be online — at home. One is free again when '
                                   'another device logs out.',
                        'keep': f'Roaming data comes back {_when(st["resets"])}.'}
            return None
        if st['learning'] and router_like(mac):
            return None                     # probably their home router: learned at the next reading
        if st['used_up']:
            return {**base, 'kind': 'roam_used', 'title': 'Roaming data used up',
                    'message': f'{voucher.code} has used its {st["allow_text"]} of roaming data. It keeps working at home'
                               f'{" (" + st["home_name"] + ")" if st["places"] else ""}. Here, use a voucher — or ask '
                               f'{biz.business_name} to add roaming data.',
                    'keep': f'Roaming data comes back {_when(st["resets"])}.'}
        cap = st['away_at_once']
        others = [m for m in live.get('away', []) if m != mac]
        if cap and len(others) >= cap:
            return {**base, 'kind': 'roam_busy', 'title': 'Your family is already out and about',
                    'message': f'{len(others)} device{"s" if len(others) != 1 else ""} of {voucher.code} '
                               f'{"are" if len(others) != 1 else "is"} already online away from home — the most this '
                               'membership allows at once. Log one out, or use a voucher here.',
                    'keep': f'{st["left_text"]} of roaming data left.'}
        return None
    except Exception:
        logger.exception('family roaming portal check for %s', getattr(voucher, 'code', ''))
        return None                          # the rule must never stop a login because of a fault of its own


# ─────────────────────────── changes by staff ───────────────────────────
def save_plan_rule(plan, data, user=None):
    """Members › Wi-Fi router lock › Home + Roam: switch the rule on or off and set its numbers."""
    from .models import PlanRoamRule
    enabled = bool(data.get('roam_on'))
    mb = parse_mb(data.get('roam_amount') or 0, data.get('roam_unit') or 'MB')
    period = data.get('roam_period') if data.get('roam_period') in ('plan', 'month', 'week', 'day') else 'plan'
    try:
        share = int(data.get('home_share') if data.get('home_share') not in (None, '') else 50)
        at_once = int(data.get('away_at_once') or 0)
        warn = int(data.get('warn_at') if data.get('warn_at') not in (None, '') else 80)
    except (TypeError, ValueError):
        raise RoamError('Use whole numbers for the home share, the devices away at once and the warning.')
    if not 0 <= share <= 100:
        raise RoamError('The home share is a percentage from 0 to 100.')
    if not 0 <= warn <= 100:
        raise RoamError('The warning is a percentage from 0 to 100.')
    if not 0 <= at_once <= max(1, int(plan.max_devices or 1)):
        raise RoamError(f'{plan.name} has {plan.max_devices} device{"s" if plan.max_devices != 1 else ""}: '
                        f'allow at most that many away at once (0 = no limit).')
    if enabled and not mb:
        raise RoamError('Give the plan some roaming data (e.g. 1 GB), or switch the rule off to keep members at home only.')
    rule, _ = PlanRoamRule.objects.update_or_create(plan=plan, defaults={
        'enabled': enabled, 'roam_mb': mb, 'period': period, 'home_share': share, 'away_at_once': at_once, 'warn_at': warn,
        'updated_by': user if getattr(user, 'is_authenticated', False) else None})
    added = ensure_learning(plan) if enabled else 0
    return rule, added


def ensure_learning(plan):
    """Members of a Home + Roam plan without a Wi-Fi router lock get a learning one (their home router)."""
    from .models import MemberWifiLock
    from .models_member_plans import MemberPlanAssignment
    have = set(MemberWifiLock.objects.filter(member__member_plan_assignment__plan=plan).values_list('member_id', flat=True))
    added = 0
    for a in MemberPlanAssignment.objects.filter(plan=plan).exclude(member_id__in=have).select_related('member'):
        m = a.member
        if m.login_type != 'member' or m.deleted_at:
            continue
        try:
            with transaction.atomic():
                MemberWifiLock.objects.create(member=m, business_id=m.business_id, enabled=True, learn=True, match='mac',
                                              max_places=1, from_plan=True)
            added += 1
        except IntegrityError:
            pass
    return added


def top_up(member, amount_mb, *, paid=None, method='cash', reference='', user=None, now=None):
    """Add roaming data to the member's current period. With ``paid`` > 0 the money is booked in Finance."""
    from decimal import Decimal, InvalidOperation
    from .models import MemberRoamUsage, VoucherSale
    from .voucher_history import record
    rule = governs(member)
    if rule is None:
        raise RoamError(f'{member.code} is not on a Home + Roam plan.')
    mb = int(amount_mb or 0)
    if mb <= 0:
        raise RoamError('Add at least 1 MB of roaming data.')
    try:
        money = Decimal(str(paid or '0').replace(',', '')).quantize(Decimal('0.01'))
    except InvalidOperation:
        raise RoamError('Type the amount collected as a number, or leave it empty.')
    if money < 0:
        raise RoamError('The amount collected cannot be negative.')
    now = now or timezone.now()
    sale = None
    with transaction.atomic():
        row = _row(member, rule, now)
        MemberRoamUsage.objects.filter(pk=row.pk).update(topup_mb=F('topup_mb') + mb)
        row.refresh_from_db()
        st = _state(member, rule, row, now)
        if not st['used_up'] and row.used_up_at:
            MemberRoamUsage.objects.filter(pk=row.pk).update(used_up_at=None)
        if st['away'] * 100 < st['allow'] * min(99, int(rule.warn_at or 80)):
            MemberRoamUsage.objects.filter(pk=row.pk).update(warned_at=None)
        if money > 0:
            from .finance import record_sale
            cur = member.business.currency or 'D'
            sale = record_sale(member.business, None, plan_name=f'Roaming data {mb_text(mb)}', amount=money, method=method or 'cash',
                               customer_name=member.customer_name, customer_phone=member.customer_phone,
                               reference=(reference or '')[:120], user=user,
                               notes=f'Member {member.code}: roaming data top-up {mb_text(mb)} · amount collected {cur}{money:,.2f}')
            if sale is not None:
                VoucherSale.objects.filter(pk=sale.pk).update(voucher_code=member.code)
    record(member, 'note', user=user, reason='Roaming data added',
           text=f'+{mb_text(mb)} of roaming data this period' + (f' · {member.business.currency or "D"}{money:,.2f} collected' if money > 0 else ''))
    return st, sale


def set_home_slots(member, slots, user=None):
    """Which device slots stay on at home once the roaming data is used up ([] = automatic)."""
    from .models import MemberRoamSetting
    from .voucher_history import record
    keep = home_keep(governs(member) or _AnyRule, member)
    picked = sorted({int(x) for x in slots if str(x).strip().isdigit()})
    valid = set(member.device_bindings.values_list('slot_no', flat=True))
    picked = [x for x in picked if x in valid]
    if len(picked) > keep:
        raise RoamError(f'{member.code} keeps {keep} device{"s" if keep != 1 else ""} at home — pick at most that many.')
    MemberRoamSetting.objects.update_or_create(member=member, defaults={
        'home_slots': picked, 'updated_by': user if getattr(user, 'is_authenticated', False) else None})
    record(member, 'device', user=user, text=('Devices kept at home when the roaming data runs out: slot '
                                              + ', '.join(str(x) for x in picked)) if picked else
           'Devices kept at home when the roaming data runs out: automatic (the ones online first)')
    return picked


class _AnyRule:
    home_share = 50


def home_slots(member):
    from .models import MemberRoamSetting
    s = MemberRoamSetting.objects.filter(member=member).first()
    return [int(x) for x in (s.home_slots if s else []) if str(x).isdigit()]


def page_data(member):
    """The member page's Home + Roam card, or None when the member's plan has no roaming rule."""
    st = status(member)
    if st is None:
        return None
    chosen = set(home_slots(member))
    st['bindings'] = [{'b': b, 'kept': b.slot_no in chosen} for b in member.device_bindings.order_by('slot_no')]
    st['chosen'] = sorted(chosen)
    st['history'] = list(member.roam_usage.all()[:6])
    for h in st['history']:
        h.allow_mb = int(st['rule'].roam_mb or 0) + int(h.topup_mb or 0)
        h.away_text, h.home_text = size_text(h.away_bytes), size_text(h.home_bytes)
    return st


def overview(business, now=None):
    """Members › Wi-Fi router lock › Home + Roam: every member on a roaming plan with this period's numbers."""
    from .models import PlanRoamRule, Voucher
    from .models_member_plans import MemberPlanAssignment
    now = now or timezone.now()
    rules = {r.plan_id: r for r in PlanRoamRule.objects.filter(plan__business=business, enabled=True)}
    if not rules:
        return {'members': [], 'used_up': 0, 'roaming': 0, 'away_total': '0 MB', 'no_home': 0}
    ids = dict(MemberPlanAssignment.objects.filter(plan_id__in=list(rules)).values_list('member_id', 'plan_id'))
    members = list(Voucher.objects.filter(pk__in=list(ids), login_type='member', deleted_at__isnull=True, status='active'))
    applies = rules_for(members)
    homes = home_places(members)
    out = []
    for m in members:
        rule = applies.get(m.pk)
        if rule is None:
            continue
        st = _state(m, rule, _row(m, rule, now, create=False), now)
        st['v'], st['home_known'] = m, bool(homes.get(m.pk))
        out.append(st)
    out.sort(key=lambda s: (-s['pct'], -s['away']))
    return {'members': out, 'used_up': sum(1 for s in out if s['used_up']), 'no_home': sum(1 for s in out if not s['home_known']),
            'roaming': sum(1 for s in out if s['away']), 'away_total': size_text(sum(s['away'] for s in out))}
