"""EasyHotSpot Link relay on TapTap.

EasyHotSpot boxes connected to TapTap ask here for a UDP port pair for each paired phone (their TapTap
token is the credential — nothing else to set up). `manage.py run_link_relay` (docker-compose.relay.yml)
opens the ports and copies WireGuard packets between the phone and the box. WireGuard is end to end, so
TapTap never sees what the phone and the box say to each other.

    POST /api/appliance/v1/link-relay/alloc     {"device": "phone-…"}   Authorization: Bearer ttl_…
    POST /api/appliance/v1/link-relay/release   {"device": "phone-…"}
    POST /api/appliance/v1/link-relay/health

A box without a working Link token (no Link, or the token cancelled because the MikroTik's own TapTap script claimed
that router) proves itself instead with its fleet key — the Ed25519 key its check-in is signed with, pinned at its
first check-in (core/ehs_fleet.py):

    body {"device", "aid": "EHS-…", "pub": "<hex>", "ts": <epoch>}   X-EHS-Signature: <Ed25519 of sha256(body)>

It must be claimed by a business (the router of its claim, or the router TapTap linked it to) to get ports.
"""
import json
import os
import re

from django.db import IntegrityError, transaction

from . import agent as link
from .appliance import Refused, _api, _body
from .models import LinkRelayPair

MAX_PER_ROUTER = 50


def enabled():
    return os.getenv('TAPTAP_RELAY_ENABLED', '0') == '1'


def public_host():
    return os.getenv('TAPTAP_RELAY_HOST') or os.getenv('TAPTAP_WG_ENDPOINT', '')


def port_range():
    lo, _, hi = os.getenv('TAPTAP_RELAY_PORTS', '40000-40999').partition('-')
    return int(lo), int(hi)


def _router(request):
    """The TapTap router this box speaks for: by its Link token, or by its fleet signature."""
    auth = request.META.get('HTTP_AUTHORIZATION', '')
    token = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
    agent = link.agent_for_token(token) if token else None
    if agent:
        router = agent.router
    elif request.META.get('HTTP_X_EHS_SIGNATURE'):
        router = _fleet_router(request)
    else:
        raise Refused(401, 'This appliance is not connected to TapTap (token unknown or revoked).', 'bad_token')
    if not enabled() or not public_host():
        raise Refused(503, 'The TapTap relay is not switched on on this server.', 'relay_off')
    return router


def _fleet_router(request):
    import time
    from .ehs_fleet import APPLIANCE_RE, CLOCK_SKEW, HEX128, _claimed_router, _verify
    from .models_fleet import EhsBox
    raw = request.body or b''
    try:
        data = json.loads(raw)
    except ValueError:
        raise Refused(400, 'Not JSON.', 'bad_json')
    aid = str(data.get('aid') or '').strip().upper() if isinstance(data, dict) else ''
    sig = str(request.META.get('HTTP_X_EHS_SIGNATURE') or '').lower()
    if not APPLIANCE_RE.match(aid) or not HEX128.match(sig):
        raise Refused(400, 'This does not look like an EasyHotSpot appliance.', 'bad_appliance')
    box = EhsBox.objects.filter(appliance_id=aid).first()
    if box is None or not box.pub:
        raise Refused(401, 'TapTap does not know this box yet: switch its TapTap check-in on and wait a minute.',
                      'unknown_box')
    if str(data.get('pub') or '').lower() != box.pub or not _verify(box.pub, raw, sig):
        raise Refused(403, 'Not signed with the key TapTap knows for this box.', 'bad_sig')
    try:
        ts = int(data.get('ts'))
    except (TypeError, ValueError):
        ts = 0
    if abs(time.time() - ts) > CLOCK_SKEW:
        raise Refused(400, "The box's clock is wrong.", 'clock')
    router = _claimed_router(aid) or box.router
    if router is None:
        raise Refused(409, 'This box is not claimed by a TapTap business yet: claim it in TapTap first.', 'unclaimed')
    return router


def _device(data):
    d = str(data.get('device') or '')
    if not re.match(r'^[A-Za-z0-9_.:-]{1,64}$', d):
        raise Refused(400, 'device missing', 'bad_device')
    return d


def allocate(router, device):
    pair = LinkRelayPair.objects.filter(router=router, device=device).first()
    if pair:
        pair.save(update_fields=['refreshed_at'])
        return pair
    if LinkRelayPair.objects.filter(router=router).count() >= MAX_PER_ROUTER:
        raise Refused(429, 'Too many phones for this appliance.', 'too_many')
    lo, hi = port_range()
    for _ in range(3):
        used = set(LinkRelayPair.objects.values_list('phone_port', flat=True)) | \
            set(LinkRelayPair.objects.values_list('box_port', flat=True))
        a = next((p for p in range(lo, hi, 2) if p not in used and p + 1 not in used), None)
        if a is None:
            raise Refused(503, 'The relay is full.', 'full')
        try:
            with transaction.atomic():
                return LinkRelayPair.objects.create(router=router, device=device, phone_port=a, box_port=a + 1)
        except IntegrityError:          # two boxes asked at the same moment: try the next pair
            continue
    raise Refused(503, 'Try again.', 'busy')


@_api
def api_alloc(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    router = _router(request)
    device = _device(_body(request))
    from .ehs_store import relay_allowed
    ok, why = relay_allowed(router, device)             # a paid module's relay waits for its subscription
    if not ok:
        raise Refused(402, why, 'subscription')
    p = allocate(router, device)
    return {'host': public_host(), 'phone_port': p.phone_port, 'box_port': p.box_port}


@_api
def api_release(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    router = _router(request)
    n, _ = LinkRelayPair.objects.filter(router=router, device=_device(_body(request))).delete()
    return {'released': bool(n)}


@_api
def api_health(request):
    """The relay as the box needs it to tell its owner what is wrong: is the relay program running here, and for
    each of its phones what the relay has seen — the box keeping its side open (box_seen), the phone arriving
    (phone_seen), packets moving. Addresses are the box's own and its phones' as the relay saw them."""
    from django.utils import timezone

    from .models import LinkRelayStatus
    router = _router(request)
    st = LinkRelayStatus.objects.filter(pk=1).first()
    beat = st.heartbeat_at if st else None
    age = int((timezone.now() - beat).total_seconds()) if beat else None
    rows = []
    for p in LinkRelayPair.objects.filter(router=router).order_by('device'):
        rows.append({'device': p.device, 'phone_port': p.phone_port, 'box_port': p.box_port,
                     'phone_seen': p.phone_seen, 'box_seen': p.box_seen, 'to_box': p.bytes_to_box,
                     'to_phone': p.bytes_to_phone, 'dropped': p.dropped,
                     'last_traffic': p.last_traffic_at.isoformat() if p.last_traffic_at else ''})
    return {'ok': True, 'host': public_host(), 'pairs': len(rows), 'detail': rows,
            'program': {'running': age is not None and age < 60, 'heartbeat_age': age,
                        'ports': st.ports if st else '', 'pairs_open': st.pairs_open if st else 0,
                        'bind_errors': (st.bind_errors or [])[:5] if st else []}}
