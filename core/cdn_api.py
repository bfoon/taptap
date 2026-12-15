"""TapTap CDN — the doors (core/cdn.py).

Boxes (signed like the fleet check-in: X-EHS-Signature, Ed25519 of sha256(body), with the key TapTap pinned for the
appliance id at its first check-in):

    POST /api/cdn/v1/sync      every 5 minutes: what the box lends and holds, what it delivered (tickets, receipts),
                               speeds it measured, public update files its cache holds → its month so far, the plan
                               (what to fetch, from where, with tickets and keys; what to drop) and the keys it needs.
    POST /api/cdn/v1/sources   a file the box doesn't have yet, for a customer waiting now → manifest, key, sources.

The box's updater (as root, over HTTPS, no secret):

    GET  /api/cdn/v1/release/<sha>        the fingerprint TapTap took of that release's archive.

Customers and players — any link to a CDN file:

    GET  /cdn/get/<oid>/<name>[?box=EHS-…]  → 302 to the customer's own box when it can serve it (with a ticket the
                                              box is paid for), else the best mirror or the origin.
    GET  /cdn/origin/<pk>/<name>?t=…        TapTap as origin for its own files and releases (ranges), for boxes only.

Partners (Authorization: Bearer cdnp_…):

    GET/POST /api/cdn/v1/partner/objects    list / publish {url, name, family, version, regions, days, priority}
    GET      /api/cdn/v1/partner/usage?month=YYYY-MM   GB delivered on the boxes and what it costs.
"""
import hashlib
import json
import os
import re
import secrets
import time
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import F, Q, Sum
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect, JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from . import cdn as N
from . import cdn_crypto as C
from . import cdn_pay as P
from .appliance import APPLIANCE_RE, Refused, _api
from .auth_security import client_ip
from .models_cdn import CdnDay, CdnNode, CdnObject, CdnProvider, CdnReplica, CdnTicket
from .models_fleet import EhsBox

MAX_BODY = 4 * 1024 * 1024
CLOCK_SKEW = 15 * 60
HEX64, HEX128 = re.compile(r'^[0-9a-f]{64}$'), re.compile(r'^[0-9a-f]{128}$')
SHA_RE = re.compile(r'^[0-9a-f]{7,40}$')


# ─────────────────────────── boxes ───────────────────────────
def _signed(request):
    """(box, data) of a request a known box signed, or Refused."""
    from .ehs_fleet import _verify
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    raw = request.body or b''
    if len(raw) > MAX_BODY:
        raise Refused(413, 'Too large.', 'too_large')
    try:
        data = json.loads(raw)
    except ValueError:
        raise Refused(400, 'Not JSON.', 'bad_json')
    if not isinstance(data, dict) or data.get('v') != 1:
        raise Refused(400, 'Unknown version.', 'bad_version')
    aid = str(data.get('aid') or '').strip().upper()
    sig = str(request.META.get('HTTP_X_EHS_SIGNATURE') or '').lower()
    if not APPLIANCE_RE.match(aid):
        raise Refused(400, 'Not an EasyHotSpot appliance id.', 'bad_appliance')
    box = EhsBox.objects.filter(appliance_id=aid).first()
    if box is None:
        raise Refused(404, 'TapTap does not know this box yet: it joins the CDN after its first check-in.', 'unknown_box')
    if not HEX128.match(sig) or not _verify(box.pub, raw, sig):
        raise Refused(403, 'Not signed by the key TapTap knows for this box.', 'bad_sig')
    try:
        ts = int(data.get('ts'))
    except (TypeError, ValueError):
        ts = 0
    if abs(time.time() - ts) > CLOCK_SKEW:
        raise Refused(400, "The box's clock is wrong.", 'clock', now=int(time.time()))
    return box, data


def _int(v, lo=0, hi=10 ** 15):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return lo


def _note_node(box, d, ip, now):
    node, made = CdnNode.objects.get_or_create(box=box)
    on = bool(d.get('on'))
    if on and not node.joined_at:
        node.joined_at = now
    node.on = on
    node.space_gb = _int(d.get('space_gb'), 0, 100000)
    node.used_bytes = _int(d.get('used'))
    node.free_bytes = _int(d.get('free'))
    node.port = _int(d.get('port'), 1, 65535) or 7480
    node.reachable = bool(d.get('reachable'))
    node.reach_how = str(d.get('reach') or '')[:20]
    ds = d.get('disks')
    node.disks = [{'gb': _int(x.get('gb'), 0, 10 ** 7), 'ssd': x.get('ssd') if x.get('ssd') in (True, False) else None,
                   'mbps': _int(x.get('mbps'), 0, 10 ** 6), 'status': str(x.get('status') or '')[:10],
                   'role': str(x.get('role') or '')[:4]}
                  for x in (ds if isinstance(ds, list) else [])[:16] if isinstance(x, dict)]
    # only an address on the internet: other boxes connect to it, and TapTap probes it
    node.public_ip = (N.on_internet(d.get('public_ip')) or N.on_internet(ip))[:64]
    url = str(d.get('serve_url') or '')
    node.serve_url = url[:200] if re.match(r'^https?://[A-Za-z0-9.\-]+(:\d+)?$', url) else ''
    node.peers = bool(d.get('peers', True))
    node.quiet = bool(d.get('quiet'))
    node.busy = _int(d.get('busy'), 0, 100)
    node.fill_mbps = _int(d.get('fill_mbps'), 0, 100000)
    node.serve_mbps = _int(d.get('serve_mbps'), 0, 100000)
    node.serving = _int(d.get('serving'), 0, 1000)
    node.payout = 'wave' if d.get('payout') == 'wave' else 'credit'
    wave = re.sub(r'[^\d+]', '', str(d.get('wave_number') or ''))[:20]
    node.wave_number = wave if re.match(r'^\+\d{8,15}$', wave) else ''
    node.wave_name = str(d.get('wave_name') or '')[:120]
    node.version = str(d.get('version') or '')[:40]
    node.last_sync = now
    node.syncs += 1
    node.save()
    return node


def _note_holdings(node, have, filling, dropped, now):
    objs = {o.oid: o for o in CdnObject.objects.filter(oid__in=list(set(have) | set(filling))[:5000])}
    for oid in have:
        o = objs.get(oid)
        if o is None:
            continue
        r, _ = CdnReplica.objects.get_or_create(node=node, obj=o)
        if r.state != 'ready':
            r.state, r.have, r.ready_at = 'ready', N.C.pieces(o.size, o.chunk), now
            r.save()
    for oid, n in filling.items():
        o = objs.get(oid)
        if o is None:
            continue
        r, _ = CdnReplica.objects.get_or_create(node=node, obj=o)
        if r.state != 'filling' or not r.started_at:
            r.started_at = now
        r.state, r.have = 'filling', _int(n, 0, 10 ** 7)
        r.save()
    gone = set(dropped) | ({r.obj.oid for r in node.replicas.filter(state='ready').select_related('obj')} - set(have))
    if gone:
        node.replicas.filter(obj__oid__in=list(gone)).update(state='dropped')


@_api
def api_sync(request):
    box, data = _signed(request)
    now = timezone.now()
    ip = client_ip(request)
    d = data.get('node') if isinstance(data.get('node'), dict) else {}
    node = _note_node(box, d, ip, now)
    CdnDay.objects.get_or_create(node=node, day=timezone.localdate(now))
    CdnDay.objects.filter(node=node, day=timezone.localdate(now)).update(syncs=F('syncs') + 1)
    have = [o for o in (data.get('have') or []) if C.is_hex64(o)][:5000]
    filling = {k: v for k, v in (data.get('filling') or {}).items() if C.is_hex64(k)} \
        if isinstance(data.get('filling'), dict) else {}
    dropped = [o for o in (data.get('dropped') or []) if C.is_hex64(o)][:5000]
    _note_holdings(node, have, filling, dropped, now)
    served = N.count_served(node, data.get('served'), now) if isinstance(data.get('served'), dict) else 0
    peered = N.count_receipts(node, data.get('receipts'), now)
    N.learn(node, data.get('transfers'))
    found = N.take_candidates(node, data.get('candidates')) if node.on else 0
    p = N.plan(node, have, filling, now)
    return {'ok': True, 'now': int(time.time()), 'next': N.SYNC_EVERY, 'key': N.public_key(),
            'node': {'on': node.on, 'reachable': node.reachable, 'public_ip': node.public_ip, 'credit': str(node.credit),
                     'month': N.month_info(node, now), 'payouts': P.recent(node),
                     'counted': {'customers': served, 'boxes': peered, 'candidates': found}},
            'plan': p, 'keys': N.keys_for(have) if node.on else {}}


@_api
def api_sources(request):
    box, data = _signed(request)
    node = getattr(box, 'cdn', None)
    if node is None or not node.on:
        raise Refused(403, 'This box is not in the CDN.', 'not_in_cdn')
    obj = CdnObject.objects.filter(oid=str(data.get('oid') or ''), status='ready').first()
    if obj is None:
        raise Refused(404, 'No such file in the CDN.', 'unknown_object')
    k, _salt = N.file_key(obj)
    return {'ok': True, 'manifest': N.manifest(obj), 'key': C.b64(k), 'sources': N.sources(obj, node)}


def api_release(request, sha):
    """The fingerprint of an approved release's archive (the box's updater checks what the CDN brought against it)."""
    sha = (sha or '').lower()
    if not SHA_RE.match(sha):
        raise Http404
    obj = CdnObject.objects.filter(kind='release', version__startswith=sha, status='ready').order_by('-created_at').first()
    if obj is None:
        return JsonResponse({'error': 'TapTap has no fingerprint for this release.'}, status=404)
    return JsonResponse({'sha': obj.version, 'sha256': obj.oid, 'size': obj.size, 'name': obj.name})


# ─────────────────────────── customers ───────────────────────────
def _box_of(request):
    """The box a customer is behind: the one box in the CDN its address belongs to. Several boxes behind one address
    (shared by the ISP): the one the box's portal or app names (?box=) — else none, better the origin than a wrong box.
    A hint is only believed from that box's own address: a link with ?box= can never send someone elsewhere to a
    box's address (it is the box that says where it is), nor mint paid downloads for a box from outside it."""
    now = timezone.now()
    ip = client_ip(request)
    live = N.online(now).exclude(serve_url='').filter(Q(public_ip=ip) | Q(box__ip=ip))
    hint = (request.GET.get('box') or '').strip().upper()
    if hint and APPLIANCE_RE.match(hint):
        n = live.filter(box__appliance_id=hint).first()
        if n is not None:
            return n
    same = list(live.filter(public_ip=ip)[:2]) or list(live.filter(box__ip=ip)[:2])
    return same[0] if len(same) == 1 else None


def cdn_get(request, oid, name=''):
    obj = CdnObject.objects.filter(oid=oid, status='ready').first()
    if obj is None or (obj.expires_at and obj.expires_at <= timezone.now()):
        raise Http404('No such file.')
    CdnObject.objects.filter(pk=obj.pk).update(requests=F('requests') + 1)
    node = _box_of(request)
    if node is not None:
        tok, _tid = N.ticket('serve', obj, node, None, ip=client_ip(request))
        url = f'{node.serve_url}/cdn/o/{obj.oid}/{obj.name}?t={tok}'
        return HttpResponseRedirect(url)
    srcs = [s for s in N.origins(obj) if s['kind'] != 'taptap' or obj.kind != 'partner']
    if not srcs:
        raise Http404('Nowhere to get it from right now.')
    best = max(srcs, key=lambda s: s['mbps'] * N.WEIGHT[s['kind']])
    url = best['url'] + (('&' if '?' in best['url'] else '?') + 't=' + best['ticket'] if best.get('ticket') else '')
    return HttpResponseRedirect(url)


_RANGE = re.compile(r'^bytes=(\d*)-(\d*)$')


def cdn_origin(request, pk, name=''):
    """TapTap's own files and releases, to boxes with a ticket (ranges, so boxes fetch pieces in parallel)."""
    obj = CdnObject.objects.filter(pk=pk).exclude(file='').first()
    if obj is None or not N.check_ticket(request.GET.get('t') or '', 'origin', obj.oid) and \
            not N.check_ticket(request.GET.get('t') or '', 'serve', obj.oid):
        raise Http404
    f = obj.file.open('rb')
    size = obj.file.size
    m = _RANGE.match(request.META.get('HTTP_RANGE', ''))
    if not m:
        r = FileResponse(f, content_type=obj.content_type or 'application/octet-stream')
        r['Accept-Ranges'] = 'bytes'
        return r
    a, b = m.group(1), m.group(2)
    start, end = (int(a), int(b) if b else size - 1) if a else (max(0, size - int(b or 0)), size - 1)
    if start >= size or start > end:
        f.close()
        r = HttpResponse(status=416)
        r['Content-Range'] = f'bytes */{size}'
        return r
    end = min(end, size - 1)
    f.seek(start)

    def body(left=end - start + 1):
        try:
            while left > 0:
                data = f.read(min(1 << 16, left))
                if not data:
                    break
                left -= len(data)
                yield data
        finally:
            f.close()
    r = StreamingHttpResponse(body(), status=206, content_type=obj.content_type or 'application/octet-stream')
    r['Content-Range'] = f'bytes {start}-{end}/{size}'
    r['Content-Length'] = str(end - start + 1)
    r['Accept-Ranges'] = 'bytes'
    return r


# ─────────────────────────── partners ───────────────────────────
def new_partner_key(provider):
    key = 'cdnp_' + secrets.token_urlsafe(24)
    provider.api_key_hash = hashlib.sha256(key.encode()).hexdigest()
    provider.api_key_hint = key[-4:]
    provider.save(update_fields=['api_key_hash', 'api_key_hint'])
    return key


def _partner(request):
    auth = request.META.get('HTTP_AUTHORIZATION', '')
    key = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
    p = CdnProvider.objects.filter(api_key_hash=hashlib.sha256(key.encode()).hexdigest(), active=True,
                                   role='publisher').first() if key else None
    if p is None:
        raise Refused(401, 'Unknown or inactive partner key.', 'bad_key')
    return p


def _obj_json(o, gb=None):
    return {'id': o.pk, 'oid': o.oid, 'name': o.name, 'status': o.status, 'error': o.error, 'size': o.size,
            'family': o.family, 'version': o.version, 'regions': o.regions, 'requests': o.requests,
            'boxes': o.replicas.filter(state='ready').count(),
            'link': f'{N.site_url()}/cdn/get/{o.oid}/{o.name}' if o.oid else '',
            'expires': o.expires_at.isoformat() if o.expires_at else None, **({'gb': gb} if gb is not None else {})}


@csrf_exempt
def api_partner_objects(request):
    try:
        p = _partner(request)
        if request.method == 'GET':
            return JsonResponse({'objects': [_obj_json(o) for o in p.files.exclude(status='retired')[:500]]})
        if request.method != 'POST':
            raise Refused(405, 'GET or POST', 'method')
        try:
            d = json.loads(request.body or b'{}')
        except ValueError:
            raise Refused(400, 'Not JSON.', 'bad_json')
        url = str(d.get('url') or '')
        if not re.match(r'^https?://', url):
            raise Refused(400, 'url: where the file is (http or https).', 'bad_url')
        name = re.sub(r'[^A-Za-z0-9._-]+', '-', str(d.get('name') or os.path.basename(url.split('?')[0]) or 'file'))[:200]
        days = _int(d.get('days'), 0, 3650)
        regions = [str(r).upper()[:2] for r in (d.get('regions') or []) if isinstance(r, str)][:50] or p.regions
        o = CdnObject.objects.create(kind='partner', provider=p, name=name, origin=url[:1000],
                                     family=f'partner:{p.pk}:{str(d.get("family") or name)[:150]}',
                                     version=str(d.get('version') or '')[:80], regions=regions,
                                     priority=_int(d.get('priority'), 1, 90) if d.get('priority') else 30,
                                     expires_at=timezone.now() + timedelta(days=days) if days else None)
        return JsonResponse({'ok': True, 'object': _obj_json(o)}, status=201)
    except Refused as e:
        return JsonResponse({'error': e.message, 'code': e.code}, status=e.status)


@csrf_exempt
def api_partner_usage(request):
    try:
        p = _partner(request)
    except Refused as e:
        return JsonResponse({'error': e.message, 'code': e.code}, status=e.status)
    return JsonResponse(partner_usage(p, request.GET.get('month')))


def partner_usage(p, month=None):
    try:
        y, m = (int(x) for x in str(month or '').split('-'))
        start = date(y, m, 1)
    except ValueError:
        start = timezone.localdate().replace(day=1)
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    b = (CdnTicket.objects.filter(obj__provider=p, kind='serve', counted_at__date__gte=start, counted_at__date__lt=end)
         .aggregate(s=Sum('bytes'))['s'] or 0)
    gb = Decimal(b) / Decimal(N.GB)
    # what reached customers is billed; filling the boxes is TapTap's own cost
    return {'month': start.strftime('%Y-%m'), 'gb': str(gb.quantize(Decimal('0.01'))), 'price_per_gb': str(p.price_per_gb),
            'amount': str((gb * p.price_per_gb).quantize(Decimal('0.01'))), 'currency': p.currency}
