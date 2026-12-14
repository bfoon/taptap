"""EasyHotSpot Link relay on TapTap.

EasyHotSpot boxes connected to TapTap ask here for a UDP port pair for each paired phone (their TapTap
token is the credential — nothing else to set up). `manage.py run_link_relay` (docker-compose.relay.yml)
opens the ports and copies WireGuard packets between the phone and the box. WireGuard is end to end, so
TapTap never sees what the phone and the box say to each other.

    POST /api/appliance/v1/link-relay/alloc     {"device": "phone-…"}   Authorization: Bearer ttl_…
    POST /api/appliance/v1/link-relay/release   {"device": "phone-…"}
    POST /api/appliance/v1/link-relay/health
"""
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


def _agent(request):
    auth = request.META.get('HTTP_AUTHORIZATION', '')
    token = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
    agent = link.agent_for_token(token)
    if not agent:
        raise Refused(401, 'This appliance is not connected to TapTap (token unknown or revoked).', 'bad_token')
    if not enabled() or not public_host():
        raise Refused(503, 'The TapTap relay is not switched on on this server.', 'relay_off')
    return agent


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
    agent = _agent(request)
    device = _device(_body(request))
    from .ehs_store import relay_allowed
    ok, why = relay_allowed(agent.router, device)       # a paid module's relay waits for its subscription
    if not ok:
        raise Refused(402, why, 'subscription')
    p = allocate(agent.router, device)
    return {'host': public_host(), 'phone_port': p.phone_port, 'box_port': p.box_port}


@_api
def api_release(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    agent = _agent(request)
    n, _ = LinkRelayPair.objects.filter(router=agent.router, device=_device(_body(request))).delete()
    return {'released': bool(n)}


@_api
def api_health(request):
    agent = _agent(request)
    return {'ok': True, 'host': public_host(), 'pairs': LinkRelayPair.objects.filter(router=agent.router).count()}
