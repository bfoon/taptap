"""Internet lines in the TapTap mobile app — /api/mobile/v1/routers/<id>/lines/…  (core/line_speed.py)

    GET  routers/<id>/lines/              every line: live speed, tested speed, main / backup, may it be main, advice,
                                          TapTap ↔ router                                   network.manage | vouchers.support
    GET  routers/<id>/lines/?ping=1       answers at once (the phone times it: phone → TapTap)
    POST routers/<id>/lines/              action=test  what=all|line|reach [interface]     network.manage
                                          action=main  interface=<line>                    (manual: that line becomes main)
                                          action=auto  [retest_hours=0|6|12|24]            (TapTap keeps the fastest main)
                                          action=manual                                     (stop Automatic, change nothing)
    GET  routers/<id>/lines/live/         each line's speed now + tests running (every few seconds)
    GET  routers/<id>/lines/tests/?ids=   how the tests just started are going
    GET  routers/<id>/lines/main/?interface=   what making that line main would do, or why it cannot be

The same code as the website's Internet lines page, so the phone can never do more than the web.
"""
from __future__ import annotations

import logging

from django.http import JsonResponse
from django.utils import timezone

from . import line_speed as ls
from .views_mobile import _body, _err, _perms, _signed_in, clean
from .views_mobile_routers import MANAGE, VIEW, _need

logger = logging.getLogger('taptap.mobile')


def _router(request, pk, perms=VIEW):
    b, refused = _need(request, perms)
    if refused:
        return None, refused
    r = b.routers.select_related('business').filter(pk=pk).first()
    if r is None:
        return None, _err('That router is not in this business (it may have been moved).', 404)
    return r, None


def _safe(fn):
    def inner(request, *a, **kw):
        try:
            return fn(request, *a, **kw)
        except (ls.SpeedError, ls.lh.HubError) as exc:
            return _err(str(exc)[:400], 400)
        except Exception as exc:  # noqa: BLE001 — shown on the phone, logged in full
            logger.exception('mobile lines %s', fn.__name__)
            return _err(f'TapTap hit an error here ({type(exc).__name__}). The details are in the server log.', 500)
    inner.__name__ = fn.__name__
    inner.__doc__ = fn.__doc__
    return inner


@_signed_in
@_safe
def lines(request, pk):
    if request.GET.get('ping'):
        return JsonResponse({'ok': True, 'at': timezone.now().isoformat()})
    if request.method == 'POST':
        r, refused = _router(request, pk, MANAGE)
        if refused:
            return refused
        return JsonResponse(clean(ls.act(r, request.user, _body(request))))
    r, refused = _router(request, pk)
    if refused:
        return refused
    out = ls.view(r, live=True)
    out['can'] = {'manage': 'network.manage' in _perms(request)}
    return JsonResponse(clean(out))


@_signed_in
@_safe
def lines_live(request, pk):
    r, refused = _router(request, pk)
    if refused:
        return refused
    return JsonResponse(clean(ls.live(r)))


@_signed_in
@_safe
def lines_tests(request, pk):
    r, refused = _router(request, pk)
    if refused:
        return refused
    return JsonResponse(clean({'ok': True, 'tests': ls.poll(r, request.GET.get('ids', '').split(','))}))


@_signed_in
@_safe
def lines_main(request, pk):
    r, refused = _router(request, pk, MANAGE)
    if refused:
        return refused
    return JsonResponse(clean(ls.preview(r, str(request.GET.get('interface') or '').strip())))


# ─────────────────────────────── the Today page's attention bands ───────────────────────────────

def attention(b, perms, now=None):
    """Bands for the top of the phone's Today page: routers that are down, routers selling less than usual.
    [{kind, level, title, text, advice: [..], router_id}]"""
    now = now or timezone.now()
    out = []
    if set(VIEW) & perms:
        try:
            from .router_schedules import expected_down
        except Exception:
            expected_down = lambda _pk: False      # noqa: E731
        from .uptime_guard import down_since
        from django.core.cache import cache
        for r in b.routers.select_related('agent').order_by('name'):
            if r.status in ('Online', 'Not connected') or not r.status:
                continue
            planned = False
            try:
                planned = bool(expected_down(r.pk))
            except Exception:
                planned = False
            since = down_since(r.pk) or r.last_watch_at
            mins = int((now - since).total_seconds() // 60) if since else None
            took = ('' if mins is None else f' for {mins} min' if mins < 90 else f' for {mins // 60} h {mins % 60} min')
            if r.status == 'Rebooting' or planned:
                out.append({'kind': 'router_restart', 'level': 'info', 'router_id': r.pk,
                            'title': f'{r.name} is restarting', 'text': 'Usually back in 1–2 minutes.', 'advice': []})
                continue
            link = r.connection_mode == 'agent'
            advice = ['Check that it has power (lights on).',
                      ('Then its internet line: with every line down it cannot reach TapTap. ' if link else
                       'Then its internet line and the road to TapTap (Tunnel / port forward). ')
                      + 'Internet lines › Internet Doctor shows which line is down once it is back.']
            why = (cache.get(f'tt:up:down:{r.pk}') or {}).get('why') or ''
            if why:
                advice.insert(0, f'Last reason: {str(why)[:160]}')
            out.append({'kind': 'router_down', 'level': 'danger', 'router_id': r.pk, 'title': f'{r.name} is offline',
                        'text': f'TapTap cannot reach it{took}' + (f' (since {timezone.localtime(since):%H:%M})' if since and mins and mins < 1440 else '')
                                + '. Customers on it cannot log in or buy.', 'advice': advice})
    if {'sales.daily', 'reports.view'} & perms:
        try:
            from .sales_watch import describe, drops
            rule = b.event_rules.filter(kind='sales_drop').order_by('-enabled', 'pk').first()
            if rule is None or rule.enabled:
                for d in drops(b, rule.params if rule else None, now):
                    if any(x['router_id'] == d['router_id'] and x['kind'] == 'router_down' for x in out):
                        continue                 # it is down: that band already says why it sells nothing
                    out.append({'kind': 'sales_drop', 'level': 'warning', 'router_id': d['router_id'],
                                'title': f'Sales fell on {d["router"]}', 'text': describe(d, b.currency or ''),
                                'advice': d.get('why') or [], 'pct': d['pct'], 'now': d['now'], 'usual': d['usual'],
                                'rate_now': d['rate_now'], 'rate_usual': d['rate_usual']})
        except Exception:
            logger.exception('sales watch band for business %s', b.pk)
    return out[:6]
