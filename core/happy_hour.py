"""Happy hour on the login page: free Wi-Fi for everyone connected, one tap (Bonanza › Free Wi-Fi).

A Free Wi-Fi drop that gives codes to everyone who asks (core/free_drop.py) can also show on the routers' own login
pages (``FreeDrop.on_login_page``). While its window is open the page shows a card — "Happy hour: free Wi-Fi for
everyone", a countdown to the end, the places left, the time and speed each phone gets — and one button. A tap asks
TapTap for this phone's free code under the drop's rules (one per device, the limit, the time per device, cut at
the end of the window, the speed cap), TapTap makes it on the router that answers this page's logins, and the page
logs the phone in with it as soon as the router has it. Nobody types anything. The same phone tapping again (it
dropped off, its browser was closed) gets its own code back and is online again. Before a happy hour the card says
when it starts, so people come back.

Which router makes the code: the drop's own router when it has one; else the router the page is installed on. When
that router only stands by for an EasyHotSpot box (core/router_twin.py: its copies switched off while the box
answers — TapTap K and its box), the code is made on the box: the box answers that router's logins (RADIUS) and
carries the happy hour out there, with the speed and the time, even while TapTap is out of reach.

The router a page is on is signed into the page's address (``r=``), so a page cannot ask for another router.
"""
from __future__ import annotations

import logging

from django.core import signing
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from . import free_drop as fd
from .models_free_drop import FreeDrop

logger = logging.getLogger('taptap.happyhour')

SALT = 'taptap.happy-hour.router'
SOON_HOURS = 12                    # a happy hour starting within this is announced on the page
TITLE = 'Happy hour — free Wi-Fi for everyone'


# ─────────────────────────────── which router ───────────────────────────────

def router_token(router):
    return signing.dumps({'r': router.pk, 'b': router.business_id}, salt=SALT, compress=True) if router else ''


def router_from(token, business):
    try:
        d = signing.loads(str(token or ''), salt=SALT)
    except signing.BadSignature:
        return None
    if d.get('b') != business.pk:
        return None
    return business.routers.filter(pk=d.get('r')).first()


def answering(router):
    """The router that answers this router's logins: an EasyHotSpot box it stands by for, else itself."""
    if router is None:
        return None
    try:
        from .models_router_twin import RouterTwin
        t = RouterTwin.objects.select_related('primary').filter(standby=router, paused=False).first()
    except Exception:
        t = None
    if t is not None and t.copies_on is not True and t.primary is not None:
        return t.primary                     # its copies are off: the box (primary) answers the logins
    return router


def issuing_router(drop, page_router):
    return drop.router or answering(page_router) or fd._router(drop)


def _covers(drop, page_router):
    """A drop for one router shows on that router's pages (and its standby's); a drop for none shows everywhere."""
    if drop.router_id is None or page_router is None:
        return True
    return drop.router_id in (page_router.pk, getattr(answering(page_router), 'pk', None))


def drops_for(business, page_router=None):
    return [d for d in FreeDrop.objects.filter(business=business, kind='claim', status='live', on_login_page=True)
            .exclude(pick='draw').select_related('router').order_by('-created_at')[:10] if _covers(d, page_router)]


def live_drop(business, page_router=None, now=None):
    return next((d for d in drops_for(business, page_router) if fd.is_open(d, now)), None)


def soon_drop(business, page_router=None, now=None):
    now = now or timezone.now()
    best = None
    for d in drops_for(business, page_router):
        nxt = fd.next_window(d, now)
        if nxt and (nxt - now).total_seconds() <= SOON_HOURS * 3600 and (best is None or nxt < best[1]):
            best = (d, nxt)
    return best


# ─────────────────────────────── what the page shows ───────────────────────────────

def _mine(drop, device, mac, now=None):
    period = fd._period_qs(drop, now).filter(status='won', voucher__isnull=False)
    c = period.filter(device_key=device).first() if device else None
    if c is None and mac:
        c = period.filter(mac=mac).first()
    return c


def status(business, page_router=None, device='', mac='', now=None):
    now = now or timezone.now()
    d = live_drop(business, page_router, now)
    if d is None:
        soon = soon_drop(business, page_router, now)
        if soon is None:
            return {'live': False}
        d, at = soon
        local = timezone.localtime(at)
        today = local.date() == timezone.localtime(now).date()
        when = ('today at ' if today else local.strftime('%A at ')) + local.strftime('%H:%M')
        return {'live': False, 'soon': True, 'title': d.headline or TITLE, 'color': d.theme_color,
                'starts_in': int((at - now).total_seconds()),
                'text': f'Starts {when} — {fd.minutes_text(d.minutes)} free for every phone.'}
    end = (fd.current_window(d, now) or (None, None))[1]
    left = fd.left(d, now)
    mine = _mine(d, device, mac, now) if d.one_per_device else None
    bits = [fd.minutes_text(fd.code_minutes(d, now)) + ' free']
    if fd.speed_text(d):
        bits.append(f'up to {fd.speed_text(d)}')
    if left is not None:
        bits.append(f'{left} place' + ('' if left == 1 else 's') + ' left')
    return {'live': True, 'id': d.pk, 'title': d.headline or TITLE, 'text': (d.message or '')[:200], 'color': d.theme_color,
            'ends_in': int((end - now).total_seconds()) if end else None, 'left': left, 'facts': ' · '.join(bits),
            'mine': mine is not None, 'full': left == 0 and mine is None,
            'button': 'Back online — your free time' if mine is not None else 'Get free Wi-Fi now'}


def claim(business, page_router=None, device='', ip='', mac='', now=None):
    """→ (voucher, message) for this phone, or raises fd.FreeDropError (all gone, closed…)."""
    now = now or timezone.now()
    d = live_drop(business, page_router, now)
    if d is None:
        soon = soon_drop(business, page_router, now)
        if soon is not None:
            raise fd.FreeDropError(f'The happy hour starts at {timezone.localtime(soon[1]):%H:%M}. Come back then!')
        raise fd.FreeDropError('The happy hour is over. Thank you for coming — see you at the next one!')
    c = fd.claim(d, device=device, ip=ip, mac=mac, now=now, router=issuing_router(d, page_router))
    if c.status != 'won' or not c.voucher_id:
        raise fd.FreeDropError('No free code for this phone this time.')
    return c.voucher, f'Your free {fd.minutes_text(c.minutes)} — welcome!'


# ─────────────────────────────── the page's endpoint ───────────────────────────────

def _device(data, request):
    fp = ''.join(ch for ch in str(data.get('fp') or '') if ch.isalnum())[:64]
    if fp:
        import hashlib
        return hashlib.sha256(('fp:' + fp).encode()).hexdigest()[:64]
    return fd.device_key(request)


@csrf_exempt
def portal_happy(request, slug):
    """``{a: "status" | "claim", mac, ip, fp}`` from a login page (router-served: another origin)."""
    from .voucher_ready import _client_ip, _cors, _json, _page, _throttled, make_ready, token_for
    if request.method == 'OPTIONS':
        return _cors(HttpResponse(status=204))
    page = _page(slug)
    data = _json(request) if request.method == 'POST' else None
    if page is None or data is None:
        return _cors(JsonResponse({'live': False}))
    business = page.business
    router = router_from(request.GET.get('r') or data.get('r'), business)
    mac = fd.clean_mac(data.get('mac'))
    device = _device(data, request)
    ip = _client_ip(request)[:64]
    if data.get('a') != 'claim':
        key = f'tt:happy:st:{business.pk}:{getattr(router, "pk", 0)}:{device}'
        out = cache.get(key)
        if out is None:
            out = status(business, router, device, mac)
            cache.set(key, out, 10)
        return _cors(JsonResponse(out))
    if _throttled(f'tt:happy:ip:{ip}', 8, 60) or _throttled(f'tt:happy:dev:{device}', 4, 60):
        return _cors(JsonResponse({'ok': False, 'message': 'Too many tries. Wait a minute.'}))
    try:
        v, message = claim(business, router, device=device, ip=ip, mac=mac)
    except fd.FreeDropError as exc:
        return _cors(JsonResponse({'ok': False, 'message': str(exc)}))
    except Exception:
        logger.exception('happy hour claim on %s', slug)
        return _cors(JsonResponse({'ok': False, 'message': 'Something went wrong. Try again in a moment.'}))
    cache.delete(f'tt:happy:st:{business.pk}:{getattr(router, "pk", 0)}:{device}')
    try:
        r = make_ready(v)
    except Exception:
        logger.info('happy hour: ready check for %s', v.code, exc_info=True)
        r = {'ready': True, 'wait': 0}
    return _cors(JsonResponse({'ok': True, 'code': v.code, 'ready_token': token_for(v), 'ready': bool(r.get('ready', True)),
                               'wait': int(r.get('wait') or 0), 'message': message}))


# ─────────────────────────────── the owner ───────────────────────────────

def start_now(business, user=None, minutes=60, down_kbps=2048, limit=None, now=None):
    """A happy hour on the login page from this moment (Bonanza › Free Wi-Fi › Happy hour now)."""
    from .views_free_drop import _slug
    now = now or timezone.now()
    minutes = max(5, min(24 * 60, int(minutes or 60)))
    local = timezone.localtime(now)
    d = FreeDrop.objects.create(
        business=business, slug=_slug(), created_by=user, name=f'Happy hour {local:%d %b %H:%M}', kind='claim',
        headline=TITLE, pick='all', audience='everyone', minutes=minutes, limit=limit or None, one_per_device=True,
        end_with_window=True, on_login_page=True, down_kbps=max(0, int(down_kbps or 0)),
        up_kbps=max(0, int(down_kbps or 0)) // 2, starts_at=now, ends_at=now + timezone.timedelta(minutes=minutes),
        status='live', message='One free time per phone. Enjoy!')
    fd._log(d, f'Happy hour started now for {fd.minutes_text(minutes)} on the login page', user)
    return d


def happy_now(request):
    from django.contrib import messages
    from django.shortcuts import redirect
    from .views_free_drop import _b, _int, _mbps
    if request.method != 'POST' or not request.user.is_authenticated:
        return redirect('free_drops')
    business = _b(request)
    if not business.routers.exists():
        messages.error(request, 'Add a router first — free Wi-Fi needs a router to work on.')
        return redirect('free_drops')
    lim = (request.POST.get('limit') or '').strip()
    d = start_now(business, request.user, minutes=_int(request.POST.get('minutes'), 60, 5, 1440),
                  down_kbps=_mbps(request.POST.get('down_mbps')), limit=_int(lim, None, 1, 100000) if lim else None)
    messages.success(request, f'{d.name} is live: everyone on the Wi-Fi sees it on the login page until '
                              f'{timezone.localtime(d.ends_at):%H:%M}. Routers with an older login page get the new one '
                              'by themselves (Portal Studio › Install on router to do it now).')
    return redirect('free_drop_edit', pk=d.pk)


def conversions(drop, days=7):
    """Phones that took free time and later bought a paid voucher (by their MAC on it), within ``days``."""
    from datetime import timedelta
    from .models import VoucherDeviceBinding
    n = 0
    for c in drop.claims.filter(status='won').exclude(mac='').only('mac', 'created_at')[:2000]:
        if VoucherDeviceBinding.objects.filter(
                business=drop.business, current_mac=c.mac, voucher__price__gt=0, voucher__deleted_at__isnull=True,
                voucher__created_at__gt=c.created_at, voucher__created_at__lte=c.created_at + timedelta(days=days)).exists():
            n += 1
    return n


def page_ctx(page, base, router=None):
    """The login page's address for happy hours (router pages carry their router, signed)."""
    if not base or page.kind != 'login':
        return ''
    tok = router_token(router)
    return f'{base}/p/{page.slug}/happy/' + (f'?r={tok}' if tok else '')


def install():
    import dataclasses
    from django.contrib.auth.decorators import login_required
    from django.urls import path
    from django.views.decorators.http import require_POST
    from . import features, middleware, permissions, team, urls
    names = {getattr(x, 'name', None) for x in urls.urlpatterns}
    if 'portal_happy' not in names:
        urls.urlpatterns.append(path('p/<slug:slug>/happy/', portal_happy, name='portal_happy'))
    if 'happy_hour_now' not in names:
        urls.urlpatterns.append(path('bonanza/free/happy-now/', login_required(require_POST(happy_now)), name='happy_hour_now'))
    permissions.MEMBER_ALLOWED.add('portal_happy')
    team.PLATFORM_OPEN.add('portal_happy')
    middleware.SubscriptionAccessMiddleware.ALLOWED.add('portal_happy')
    permissions.URL_PERMS['happy_hour_now'] = 'vouchers.manage'
    try:
        f = features.FEATURES.get('bonanza')
        if f is not None and 'happy_hour_now' not in f.urls:
            features.FEATURES['bonanza'] = dataclasses.replace(f, urls=f.urls | {'happy_hour_now'})
    except Exception:
        logger.debug('happy hour feature gate', exc_info=True)
