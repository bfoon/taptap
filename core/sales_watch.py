"""Sales watch — a router selling clearly less than it usually does at this time of day.

"Usually" is the median of the same hours on each of the last 7 days (a holiday or one big day does not move it),
counted only on days the router already existed. A router that usually sells fewer than ``min_usual`` vouchers in
that window is not judged (too few to tell a drop from chance).

Used by the business alert rule ``sales_drop`` (core/business_alerts.py → bell, phones, email) and by the phone's
Today page, which shows a band for each router that fell — with what TapTap can see that may explain it.
"""
from __future__ import annotations

import statistics
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Count, Sum
from django.utils import timezone

HOURS, DROP, MIN_USUAL, DAYS = 3, 50, 3, 7
CACHE_SECONDS = 300


def _counts(business, start, end, router_ids=None):
    qs = business.sales.filter(sold_at__gte=start, sold_at__lt=end, router__isnull=False)
    if router_ids:
        qs = qs.filter(router_id__in=router_ids)
    return {r['router_id']: (r['n'], float(r['v'] or 0)) for r in qs.values('router_id').annotate(n=Count('id'), v=Sum('amount'))}


def _int(v, default, lo, hi):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def settings_of(params):
    p = params or {}
    return {'hours': _int(p.get('hours'), HOURS, 1, 24), 'drop': _int(p.get('drop'), DROP, 10, 100),
            'min_usual': _int(p.get('min_usual'), MIN_USUAL, 1, 1000), 'router': _int(p.get('router'), 0, 0, 10 ** 9)}


def drops(business, params=None, now=None):
    """Routers whose sales in the last N hours fell at least ``drop`` % below their usual for those hours."""
    s = settings_of(params)
    now = now or timezone.now()
    key = f'tt:sw:{business.pk}:{s["hours"]}:{s["drop"]}:{s["min_usual"]}:{s["router"]}'
    hit = cache.get(key)
    if hit is not None:
        return hit
    routers = list(business.routers.all())
    if s['router']:
        routers = [r for r in routers if r.pk == s['router']]
    if not routers:
        cache.set(key, [], CACHE_SECONDS)
        return []
    ids = [r.pk for r in routers]
    span = timedelta(hours=s['hours'])
    cur = _counts(business, now - span, now, ids)
    past = [(now - timedelta(days=d), _counts(business, now - timedelta(days=d) - span, now - timedelta(days=d), ids))
            for d in range(1, DAYS + 1)]
    out = []
    for r in routers:
        days = [c for start, c in past if not r.created_at or r.created_at <= start - span]
        if len(days) < 3:
            continue                         # too new to know what is usual
        usual = statistics.median([c.get(r.pk, (0, 0))[0] for c in days])
        if usual < s['min_usual']:
            continue
        money = statistics.median([c.get(r.pk, (0, 0))[1] for c in days])
        n, v = cur.get(r.pk, (0, 0.0))
        if n > usual * (1 - s['drop'] / 100):
            continue
        pct = round(100 - n * 100 / usual) if usual else 0
        out.append({'router_id': r.pk, 'router': r.name, 'now': n, 'now_amount': round(v, 2), 'usual': usual,
                    'usual_amount': round(money, 2), 'pct': pct, 'hours': s['hours'],
                    'rate_now': round(n / s['hours'], 1), 'rate_usual': round(usual / s['hours'], 1),
                    'why': reasons(business, r, now)})
    out.sort(key=lambda x: -x['pct'])
    cache.set(key, out, CACHE_SECONDS)
    return out


def _users_online(router_id):
    snap = cache.get(f'tt:tr:users:{router_id}') or {}
    users = snap.get('users') or {}
    return len([u for u in users if not str(u).upper().startswith('BYPASS:')]) if snap else None


def reasons(business, r, now=None):
    """What TapTap can see that may explain a router selling less — most likely first."""
    now = now or timezone.now()
    out = []
    if r.status != 'Online':
        try:
            from .uptime_guard import down_since
            since = down_since(r.pk)
        except Exception:
            since = None
        when = f' since {timezone.localtime(since):%H:%M}' if since else ''
        out.append(f'{r.name} is offline{when} — customers cannot log in. Check its power and internet.')
    online = _users_online(r.pk)
    if r.status == 'Online' and online == 0:
        out.append('Nobody is connected to it right now — check the Wi-Fi (power of the access points, the antenna).')
    try:
        stock = business.vouchers.filter(router=r, status='active', sold_at__isnull=True, used_at__isnull=True,
                                         frozen_at__isnull=True, agent__isnull=True).exclude(login_type='member').count()
        had = business.vouchers.filter(router=r).exists()
        if had and stock == 0:
            out.append('No unsold vouchers are left for it in the shop — generate more (agents may still hold some).')
    except Exception:
        pass
    try:
        from .line_speed import MIN_MAIN_MBPS
        t = r.net_tests.filter(kind='wanspeed', status='done', created_at__gte=now - timedelta(days=1)).order_by('-created_at').first()
        if t and (t.result or {}).get('mbps') is not None and t.result['mbps'] < MIN_MAIN_MBPS:
            out.append(f'Its internet is slow: {t.target} tested {t.result["mbps"]} Mbit/s today — customers give up and leave.')
    except Exception:
        pass
    if r.status == 'Online' and online:
        out.append(f'{online} people are online on it, so the Wi-Fi works — check the login page, the prices and your sellers there.')
    return out[:3]


def describe(d, currency=''):
    """One line for a router that fell."""
    money = f' ({currency}{d["now_amount"]:,.0f} vs {currency}{d["usual_amount"]:,.0f})' if d.get('usual_amount') else ''
    return (f'{d["router"]}: {d["now"]} sale{"s" if d["now"] != 1 else ""} in the last {d["hours"]} h, usually {d["usual"]:g} '
            f'at this time (−{d["pct"]}%){money}.')
