"""Public web apps: a box's web app gets an address on the internet through TapTap, without a port opened on the box.

    POST /api/appliance/v1/app-relay/sites   {"sites": [{"app", "title", "mode"}]}  the whole list, each time
         → {"sites": [{"app", "url", "api", "note"}]}
    POST /api/appliance/v1/app-relay/open    → {"host", "port", "ticket", "key"}    for one line (core/ehs_mux.py)

The same credential as the phone relay (the box's Link token or its fleet signature: core/link_relay.py) and the same
subscription. ``manage.py run_app_relay`` (docker-compose.relay.yml) holds the boxes' lines and brings visitors to them:

* with TAPTAP_APPS_DOMAIN: https://<slug>.<domain>/ (this server's nginx passes *.<domain> on);
* without: http://<relay host>:<its own port>/ ;
* always: <TapTap>/gw/<slug>/… over TapTap's own https — the app's *API* only, for programs (``door`` below). An app's
  pages are never shown there: they would run on TapTap's own address, next to its sign-in."""
import hashlib
import http.client
import os
import re
import secrets
import threading

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.http import JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt

from . import agent as link
from .appliance import Refused, _api, _body
from .link_relay import _router, public_host
from .models import AppRelaySite

APP = re.compile(r'^[a-z][a-z0-9-]{1,30}$')
MAX_SITES = 20
TICKET, BEAT = 'apprelay:ticket:{}', 'apprelay:beat'
INTERNAL = 'ehs.internal'          # the name the https door asks the relay for: <slug>.ehs.internal


def domain():
    return os.getenv('TAPTAP_APPS_DOMAIN', '').strip().strip('.').lower()


def port_range():
    lo, _, hi = os.getenv('TAPTAP_APPS_PORTS', '42000-42099').partition('-')
    return range(int(lo), int(hi or lo) + 1)


def tunnel_port():
    return int(os.getenv('TAPTAP_APPS_TUNNEL_PORT', '42100'))


def site_url(s):
    if s.mode != 'site':
        return ''
    if domain():
        return f'https://{s.slug}.{domain()}'
    return f'http://{public_host()}:{s.port}' if s.port else ''


def api_url(s, request=None):
    return f'{link.base_url(request)}/gw/{s.slug}'


def _slug(router, app):
    tail = hashlib.sha256(f'{settings.SECRET_KEY}|app-relay|{router.pk}'.encode()).hexdigest()[:6]
    return f'{app}-{tail}'


def _allowed(router):
    from .ehs_store import relay_allowed
    ok, why = relay_allowed(router, 'apps')
    if not ok:
        raise Refused(402, why, 'subscription')


def _give_port(s):
    """Its own port, kept while the row lives."""
    if s.port or domain():
        return
    for _ in range(4):
        used = set(AppRelaySite.objects.exclude(port=None).values_list('port', flat=True))
        p = next((x for x in port_range() if x not in used), None)
        if p is None:                       # an address nobody uses now is given to someone who does
            old = AppRelaySite.objects.filter(public=False).exclude(port=None).order_by('last_visit_at').first()
            if old is None:
                return
            AppRelaySite.objects.filter(pk=old.pk).update(port=None)
            continue
        try:
            with transaction.atomic():
                AppRelaySite.objects.filter(pk=s.pk).update(port=p)
            s.port = p
            return
        except IntegrityError:
            continue


@_api
def api_sites(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    router = _router(request)
    want = {}
    for x in (_body(request).get('sites') or [])[:MAX_SITES]:
        app = str(x.get('app') or '') if isinstance(x, dict) else ''
        if APP.match(app) and x.get('mode') in ('site', 'api'):
            want[app] = (str(x.get('title') or app)[:80], x['mode'])
    if want:
        _allowed(router)
    AppRelaySite.objects.filter(router=router, public=True).exclude(app__in=want).update(public=False)
    out = []
    for app, (title, mode) in want.items():
        s, _ = AppRelaySite.objects.update_or_create(router=router, app=app, defaults={
            'title': title, 'mode': mode, 'public': True, 'slug': _slug(router, app)})
        if mode == 'site':
            _give_port(s)
        note = (f'TapTap has blocked this address: {s.blocked_why or "ask TapTap support"}.' if s.blocked else
                '' if mode == 'api' or site_url(s) else 'No free port is left on this TapTap server: only the API is public.')
        out.append({'app': app, 'url': '' if s.blocked else site_url(s), 'api': '' if s.blocked else api_url(s, request), 'note': note})
    return {'sites': out}


@_api
def api_open(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    router = _router(request)
    _allowed(router)
    if not cache.get(BEAT):
        raise Refused(503, "TapTap's app relay is not running: start docker-compose.relay.yml again (service app-relay).", 'relay_down')
    ticket, key = secrets.token_urlsafe(24), secrets.token_hex(32)
    cache.set(TICKET.format(ticket), {'key': key, 'router': router.pk}, 60)
    return {'host': public_host(), 'port': tunnel_port(), 'ticket': ticket, 'key': key}


# ─────────────────────────── https on TapTap's own address, for APIs only ───────────────────────────
DROP_IN = {'host', 'cookie', 'connection', 'content-length', 'transfer-encoding', 'upgrade', 'keep-alive', 'te', 'trailer',
           'x-real-ip', 'x-forwarded-for', 'x-forwarded-host', 'x-forwarded-proto', 'x-forwarded-port', 'forwarded', 'expect', 'accept-encoding'}
KEEP_OUT = {'content-type', 'content-length', 'content-range', 'accept-ranges', 'etag', 'last-modified', 'retry-after', 'www-authenticate',
            'access-control-allow-origin', 'access-control-allow-methods', 'access-control-allow-headers', 'access-control-max-age',
            'vary', 'content-disposition', 'content-encoding'}
MAX_BODY = 64 * 1024 * 1024
_slots = threading.BoundedSemaphore(int(os.getenv('TAPTAP_GW_THREADS', '4')))      # of each web worker's 8 threads


def _relay():
    host, _, port = os.getenv('TAPTAP_APP_RELAY_INTERNAL', 'app-relay:8091').partition(':')
    return http.client.HTTPConnection(host, int(port or 8091), timeout=100)


@csrf_exempt
def door(request, slug, rest=''):
    """<TapTap>/gw/<slug>/… → the box's /gw/<app>/… . No cookies either way and never a page: whatever a box answers
    here can not act as TapTap in anybody's browser."""
    if not AppRelaySite.objects.filter(slug=slug, public=True, blocked=False).exists():
        return JsonResponse({'error': 'Nothing is public here.'}, status=404)
    if int(request.META.get('CONTENT_LENGTH') or 0) > MAX_BODY:
        return JsonResponse({'error': 'At most 64 MB.'}, status=413)
    if not _slots.acquire(timeout=5):
        return JsonResponse({'error': 'Busy: try again in a moment.'}, status=503, headers={'Retry-After': '2'})
    conn = None
    try:
        from .auth_security import client_ip
        path = '/_ehs' + request.get_full_path()[len(f'/gw/{slug}'):]
        headers = {k: v for k, v in request.headers.items() if k.lower() not in DROP_IN}
        headers.update({'Host': f'{slug}.{INTERNAL}', 'X-Real-IP': client_ip(request) or '', 'X-Forwarded-Proto': 'https', 'Connection': 'close'})
        conn = _relay()
        conn.request(request.method, path, body=request.body or None, headers=headers)
        r = conn.getresponse()
    except (OSError, http.client.HTTPException):
        _slots.release()
        if conn:
            conn.close()
        return JsonResponse({'error': 'The box does not answer at the moment.'}, status=502)
    except Exception:
        _slots.release()
        raise

    def parts():
        while True:
            b = r.read(32768)
            if not b:
                return
            yield b

    class Once:                             # closed by Django in every case: read to the end, or the caller left
        done = False

        def close(self):
            if not self.done:
                self.done = True
                conn.close()
                _slots.release()
    resp = StreamingHttpResponse(parts(), status=r.status)
    resp._resource_closers.append(Once().close)
    del resp.headers['Content-Type']
    for k, v in r.getheaders():
        if k.lower() in KEEP_OUT:
            resp.headers[k] = v
    resp.headers['Content-Security-Policy'] = 'sandbox'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'no-store'
    return resp

