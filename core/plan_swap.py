"""Change the plan of a whole batch, or of single vouchers — the batch page, a voucher's page.

The batch page's old "Swap profile" moved only the router profile: the vouchers kept their plan, time, devices and
price in TapTap, and kept the old time limit on the router — so "another plan's profile" gave customers the new
speed for the old time. On an EasyHotSpot box (where a profile *is* a plan) the box even moved them to the new plan
while TapTap still showed the old one. This is the real change, with the same rules as the box
(EasyHotSpot apps/hotspot/services/plan_swap.py):

* **Not used yet**: the new plan fully — its length, devices and profile; and its price while not sold (unless the
  prices are kept). A sold voucher keeps the price it was sold at.
* **In use** — your choice:
    - ``stay`` (the batch's default): left on their plan, as sold;
    - ``keep``: moved, with the time they have left (they get the new plan's devices, never fewer than now);
    - ``fresh``: moved, the new plan counted from their first login.
  One the new plan would leave with no time is left on its plan: nobody is cut off by a plan change.
* **Never**: expired, archived, deleted, paused (frozen) vouchers, members, and vouchers of a sealed plan.

On the routers: TapTap's own vouchers are sent again (their new profile and time); vouchers made on the router or on
an EasyHotSpot box are moved onto the new plan's profile in one ``hotspot_users_plan`` command per 20 codes (a box
is also told the price and how a code in use moves). Each change is a PlanSwap: ``undo`` puts back those nothing
else changed since.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger('taptap.plan_swap')
LIVE = ('active', 'disabled')
IN_USE = ('stay', 'keep', 'fresh')
CHUNK = 20
UNDO_DAYS = 30
SKIP_WORDS = {'same': 'already on that plan', 'gone': 'expired, archived or deleted', 'member': 'members (they have Member Plans)',
              'frozen': 'paused — unpause them first', 'sealed': 'on a sealed plan — sold exactly as they are',
              'in_use_stays': 'in use — left on their plan',
              'would_end': 'in use, and the new plan would leave them no time — left on their plan'}


class SwapError(ValueError):
    pass


def human(secs):
    if secs is None:
        return 'no time limit'
    secs = max(0, int(secs))
    if not secs:
        return 'no time left'
    d, h, m = secs // 86400, secs % 86400 // 3600, secs % 3600 // 60
    return f'{d}d {h}h' if d else (f'{h}h {m:02d}m' if h else f'{max(1, m)}m')


def plan_card(p):
    if p is None:
        return None
    return {'id': p.pk, 'name': p.name, 'price': f'{p.price:.2f}', 'time': p.duration_text or 'no time limit',
            'devices': p.max_devices, 'speed': p.speed_limit or 'plan speed', 'profile': p.mikrotik_profile_name or p.name}


def choices(business, exclude=None):
    """Voucher plans a voucher can move to: not in the bin, not locked for new vouchers."""
    from .voucher_plan_lock import is_closed
    qs = business.plans.all().order_by('price', 'name')
    return [p for p in qs if (exclude is None or p.pk != exclude.pk) and not is_closed(p)]


# ─────────────────────────────── who is what ───────────────────────────────

def kind(v):
    """unused · in_use · gone · member · frozen"""
    if v.deleted_at or v.status not in LIVE:
        return 'gone'
    if getattr(v, 'login_type', '') == 'member':
        return 'member'
    if v.frozen_at:
        return 'frozen'
    return 'in_use' if (v.used_at or v.expires_at) else 'unused'


def _left(v, now):
    from .router_time import remaining_s
    return remaining_s(v, None, now)


def _snap(v):
    return {'plan_name': v.plan_name, 'price': f'{v.price:.2f}', 'duration_minutes': v.duration_minutes,
            'max_devices': v.max_devices, 'router_profile': v.router_profile, 'sold': bool(v.sold_at),
            'expires_at': v.expires_at.isoformat() if v.expires_at else None, 'code': v.code}


FIELDS = ('plan_name', 'duration_minutes', 'max_devices', 'expires_at', 'price', 'router_profile')


def change(v, dst, in_use='stay', reprice=True, now=None, sealed=frozenset()):
    """Move one voucher onto dst in memory. → (moved, why not); v untouched when it doesn't move."""
    from copy import copy
    now = now or timezone.now()
    k = kind(v)
    if (v.plan_name or '').lower() == dst.name.lower():
        return False, 'same'
    if k in ('gone', 'member', 'frozen'):
        return False, k
    if (v.plan_name or '').lower() in sealed:
        return False, 'sealed'
    if k == 'in_use' and in_use == 'stay':
        return False, 'in_use_stays'
    w = copy(v)
    w.plan_name, w.router_profile = dst.name, ''           # the new plan's own profile
    if k == 'unused':
        w.duration_minutes, w.max_devices = dst.duration_minutes, dst.max_devices
    else:
        w.max_devices = max(int(v.max_devices or 1), int(dst.max_devices or 1))   # nobody is cut off
        if in_use == 'fresh':
            w.duration_minutes = dst.duration_minutes
            start = v.used_at or (v.expires_at - timedelta(minutes=int(v.duration_minutes or 0)) if v.expires_at else None)
            w.expires_at = (start + timedelta(minutes=int(dst.duration_minutes))) if (start and dst.duration_minutes) else None
            left = _left(w, now)
            if left is not None and left <= 0:
                return False, 'would_end'
        else:                                               # keep: the end, or the length from the start, stays
            pass
    if not v.sold_at and reprice:
        w.price = dst.price
    for f in FIELDS:
        setattr(v, f, getattr(w, f))
    return True, ''


def _sealed(business, vouchers):
    from .voucher_plan_lock import check_edit
    names = {(v.plan_name or '').lower() for v in vouchers}
    out = set()
    for p in business.plans.filter(name__in={v.plan_name for v in vouchers}):
        try:
            check_edit(p)
        except ValueError:
            out.add(p.name.lower())
    return out & names


# ─────────────────────────────── preview ───────────────────────────────

def preview(business, vouchers, dst, in_use='stay', reprice=True, now=None):
    from copy import copy
    now = now or timezone.now()
    vouchers = list(vouchers)
    sealed = _sealed(business, vouchers)
    out = {'to': plan_card(dst), 'moved': 0, 'unused': 0, 'in_use': 0, 'repriced': 0, 'skipped': {}, 'samples': [],
           'value_before': 0.0, 'value_after': 0.0, 'routers': [], 'router_made': 0}
    froms, routers = set(), set()
    for v in vouchers:
        w = copy(v)
        before_left, before_price = _left(v, now), v.price
        ok, why = change(w, dst, in_use, reprice, now, sealed)
        if not v.sold_at and kind(v) in ('unused', 'in_use'):
            out['value_before'] += float(before_price)
            out['value_after'] += float(w.price if ok else before_price)
        if not ok:
            out['skipped'][why] = out['skipped'].get(why, 0) + 1
            continue
        froms.add(v.plan_name)
        out['moved'] += 1
        k = kind(v)
        out[k] += 1
        out['repriced'] += 1 if w.price != before_price else 0
        out['router_made'] += 1 if v.source != 'taptap' else 0
        if v.router_id:
            routers.add(v.router.name)
        if k == 'in_use' and len(out['samples']) < 8:
            out['samples'].append({'code': v.code, 'now': human(before_left), 'after': human(_left(w, now))})
    out['from'] = sorted(froms)
    out['routers'] = sorted(routers)
    out['skipped_words'] = [{'why': k, 'n': n, 'text': SKIP_WORDS.get(k, k)} for k, n in out['skipped'].items()]
    out['value_before'], out['value_after'] = round(out['value_before'], 2), round(out['value_after'], 2)
    return out


# ─────────────────────────────── the routers ───────────────────────────────

def _to_routers(vouchers, dst, user=None, modes=None):
    """Send the moved vouchers to their routers. → [{'router', 'text', 'ok'}]"""
    from .durations import router_limit
    from .ehs_designs import is_box
    from .utils import voucher_profile
    from .voucher_history import channel
    from .voucher_push import push_vouchers
    out = []
    taptap = [v for v in vouchers if v.source == 'taptap' and v.router_id]
    if taptap:
        for router in {v.router for v in taptap}:
            if channel(router) == 'TapTap Link':
                _refresh_queued(router, [v for v in taptap if v.router_id == router.pk])
        for r, msg in push_vouchers(taptap, user).items():
            out.append({'router': r.name, 'text': msg, 'ok': True})
    by_router = {}
    for v in vouchers:
        if v.source != 'taptap' and v.router_id:
            by_router.setdefault(v.router, []).append(v)
    for router, vs in by_router.items():
        box = is_box(router)
        prof, shared, rate = voucher_profile(vs[0], dst)
        users = []
        for v in vs:
            u = {'n': v.code}
            unused = not (v.used_at or v.expires_at)
            if box:
                if not v.sold_at:
                    u['price'] = f'{v.price:.2f}'
                if not unused:
                    u['mode'] = (modes or {}).get(v.pk) or 'keep'
            elif unused:
                u['lim'] = router_limit(v, dst)          # a MikroTik: the plan's time on the user
            users.append(u)
        try:
            if channel(router) == 'TapTap Link':
                from .linkops import send
                for i in range(0, len(users), CHUNK):
                    send(router, 'hotspot_users_plan', {'profile': {'name': prof, 'shared': int(shared or 1), 'rate': rate or ''},
                                                       'users': users[i:i + CHUNK], 'box': box},
                         label=f'Move {len(users[i:i + CHUNK])} voucher(s) to plan {dst.name}', user=user, minutes=60 * 24)
                out.append({'router': router.name, 'ok': True,
                            'text': f'{len(users)} voucher(s) move to {dst.name} at {router.name}\'s next check-in'})
            else:
                _api(router, prof, shared, rate, users, box)
                out.append({'router': router.name, 'ok': True, 'text': f'{len(users)} voucher(s) moved on {router.name}'})
        except Exception as exc:
            logger.info('plan change: %s not reached', router.name, exc_info=True)
            out.append({'router': router.name, 'ok': False, 'text': f'{router.name}: {exc} — the next sync sends it'})
    return out


def _refresh_queued(router, vouchers):
    """A send of these vouchers still waiting in the Link queue carries their old plan, and TapTap holds new sends
    back while one waits: give the waiting rows the new plan, so the router never gets the old one last."""
    from .models import AgentCommand
    from .voucher_fastlane import user_row
    by_code = {v.code.upper(): v for v in vouchers}
    plans = {p.name.lower(): p for p in router.business.plans.all()}
    for cmd in AgentCommand.objects.filter(router=router, kind='hotspot_users', status='queued'):
        p = dict(cmd.params or {})
        if p.get('member_upsert'):
            continue
        users, profiles, touched = list(p.get('users') or []), {x.get('name'): x for x in p.get('profiles') or []}, False
        for i, u in enumerate(users):
            v = by_code.get(str(u.get('n', '')).upper())
            if v is None:
                continue
            users[i], prof = user_row(v, plans.get((v.plan_name or '').lower()))
            profiles[prof['name']] = prof
            touched = True
        if touched:
            p['users'], p['profiles'] = users, list(profiles.values())
            AgentCommand.objects.filter(pk=cmd.pk, status='queued').update(params=p)


def _api(router, prof, shared, rate, users, box):
    from .mikrotik import MikroTikService
    from .models import RouterHotspotUser
    with MikroTikService(router) as svc:
        svc.ensure_hotspot_profile(prof, shared, rate)
        res = svc.resource('/ip/hotspot/user')
        ids = {str(r.get('name', '')).upper(): r.get('id') for r in res.get()}
        for u in users:
            rid = ids.get(u['n'].upper())
            if not rid:
                continue
            fields = {'profile': prof}
            if u.get('lim'):
                fields['limit-uptime'] = u['lim']
            if box and u.get('price'):
                fields['ehs-price'] = u['price']
            if box and u.get('mode'):
                fields['ehs-plan-mode'] = u['mode']
            res.set(id=rid, **fields)
    RouterHotspotUser.objects.filter(router=router, username__in=[u['n'] for u in users]).update(profile=prof)


# ─────────────────────────────── doing it ───────────────────────────────

def apply(business, vouchers, dst, user=None, in_use='stay', reprice=True, batch=None, now=None):
    """Change the plan. → PlanSwap. Raises SwapError when nothing would move."""
    from .models import PlanSwap, Voucher, VoucherBatch
    from .voucher_history import record
    from .voucher_plan_lock import is_closed, message
    if in_use not in IN_USE:
        raise SwapError('Choose what happens to the vouchers in use.')
    if dst is None or dst.business_id != business.pk:
        raise SwapError('Choose a plan of this business.')
    if is_closed(dst):
        raise SwapError(message(dst))
    now = now or timezone.now()
    vouchers = list(vouchers)
    sealed = _sealed(business, vouchers)
    counts = {'moved': 0, 'unused': 0, 'in_use': 0, 'repriced': 0, 'skipped': {}}
    before, moved, modes, froms = {}, [], {}, set()
    label = ''
    if getattr(user, 'is_authenticated', False):
        label = (user.get_full_name() or user.get_username())[:150]
    with transaction.atomic():
        for v in vouchers:
            snap, k = _snap(v), kind(v)
            ok, why = change(v, dst, in_use, reprice, now, sealed)
            if not ok:
                counts['skipped'][why] = counts['skipped'].get(why, 0) + 1
                continue
            Voucher.objects.filter(pk=v.pk).update(**{f: getattr(v, f) for f in FIELDS})
            before[str(v.pk)] = snap
            froms.add(snap['plan_name'])
            counts['moved'] += 1
            counts[k] += 1
            if f'{v.price:.2f}' != snap['price']:
                counts['repriced'] += 1
            if k == 'in_use':
                modes[v.pk] = in_use
            record(v, 'note', user=user, text=f'Plan changed: {snap["plan_name"]} → {dst.name}'
                   + (f' · price {snap["price"]} → {v.price:.2f}' if f'{v.price:.2f}' != snap['price'] else '')
                   + ({'keep': ' — in use: time left kept', 'fresh': " — in use: the new plan's time from the first login"}
                      .get(in_use, '') if k == 'in_use' else ''))
            moved.append(v)
        if not moved:
            words = ', '.join(f'{n} {SKIP_WORDS.get(w, w)}' for w, n in counts['skipped'].items()) or 'no vouchers'
            raise SwapError(f'Nothing to move: {words}.')
        batch_before = {}
        if batch is not None:
            batch_before = {'plan': batch.plan_id, 'plan_name': batch.plan.name if batch.plan else ''}
            VoucherBatch.objects.filter(pk=batch.pk).update(plan=dst)
            batch.plan = dst
        sw = PlanSwap.objects.create(
            business=business, batch=batch if batch is not None else (moved[0].batch if len(moved) == 1 else None),
            voucher=moved[0] if batch is None and len(moved) == 1 else None, to_plan=dst, to_name=dst.name,
            from_name=' + '.join(sorted(froms))[:255], in_use=in_use, reprice=reprice, counts=counts, before=before,
            batch_before=batch_before, created_by=user if getattr(user, 'is_authenticated', False) else None,
            created_by_label=label)
    sw.routers = _to_routers(moved, dst, user, modes)
    PlanSwap.objects.filter(pk=sw.pk).update(routers=sw.routers)
    from .utils import log
    log(business, 'Plan Changed', f'{len(moved)} voucher(s) → {dst.name}' + (f' (batch {batch.name})' if batch is not None else ''))
    return sw


# ─────────────────────────────── undo ───────────────────────────────

def can_undo(sw, now=None):
    from .models import PlanSwap
    now = now or timezone.now()
    if sw.undone_at:
        return False, 'already undone'
    if now - sw.created_at > timedelta(days=UNDO_DAYS):
        return False, f'older than {UNDO_DAYS} days'
    later = PlanSwap.objects.filter(business=sw.business_id, created_at__gt=sw.created_at, undone_at__isnull=True)
    if sw.batch_id and later.filter(batch_id=sw.batch_id).exists():
        return False, 'this batch changed plan again since — undo that first'
    if sw.voucher_id and later.filter(voucher_id=sw.voucher_id).exists():
        return False, 'this voucher changed plan again since — undo that first'
    return True, ''


def undo(sw, user=None, now=None):
    """Put back the vouchers still on the plan this change gave them. → how many came back."""
    from .models import Voucher, VoucherBatch
    from .voucher_history import record
    ok, why = can_undo(sw, now)
    if not ok:
        raise SwapError(f"Can't undo: {why}.")
    back = []
    with transaction.atomic():
        for v in Voucher.objects.filter(pk__in=[int(k) for k in sw.before]).select_related('router'):
            b = sw.before[str(v.pk)]
            if (v.plan_name or '').lower() != sw.to_name.lower() or kind(v) in ('gone', 'member', 'frozen'):
                continue
            v.plan_name, v.duration_minutes, v.max_devices = b['plan_name'], b['duration_minutes'], b['max_devices']
            v.router_profile = b.get('router_profile') or ''
            from datetime import datetime
            if b.get('expires_at'):
                v.expires_at = datetime.fromisoformat(b['expires_at'])
            if not v.sold_at:                              # sold since: it keeps the price it was sold at
                v.price = Decimal(b['price'])
            Voucher.objects.filter(pk=v.pk).update(**{f: getattr(v, f) for f in FIELDS})
            record(v, 'note', user=user, text=f'Plan change undone: back to {b["plan_name"]}')
            back.append(v)
        if sw.batch_id and sw.batch_before.get('plan') and sw.batch and sw.batch.plan_id == sw.to_plan_id:
            VoucherBatch.objects.filter(pk=sw.batch_id).update(plan_id=sw.batch_before['plan'])
        sw.undone_at, sw.undone_by = timezone.now(), user if getattr(user, 'is_authenticated', False) else None
        sw.counts = {**(sw.counts or {}), 'undone': len(back)}
        sw.save(update_fields=['undone_at', 'undone_by', 'counts'])
    by_plan = {}
    for v in back:
        by_plan.setdefault(v.plan_name, []).append(v)
    for name, vs in by_plan.items():
        p = sw.business.plans.filter(name__iexact=name).first()
        if p is not None:
            _to_routers(vs, p, user, {v.pk: 'keep' for v in vs if v.used_at or v.expires_at})
    return len(back)


def history(batch=None, voucher=None, limit=8):
    from .models import PlanSwap
    q = PlanSwap.objects.select_related('created_by')
    if batch is not None:
        q = q.filter(batch=batch)
    if voucher is not None:
        q = q.filter(business=voucher.business_id, before__has_key=str(voucher.pk))
    out = []
    for sw in q[:limit]:
        ok, why = can_undo(sw)
        out.append({'sw': sw, 'can_undo': ok, 'why': why})
    return out
