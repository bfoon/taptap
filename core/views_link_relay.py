"""Platform → Link relay: is the EasyHotSpot phone relay alive, how full is it, who is using it.

The relay process (manage.py run_link_relay, the link-relay container) writes a heartbeat and per-pair
counters every 5 seconds; this page reads them.  Staff can release a pair (the phone gets new ports the
next time the box refreshes its tunnel).
"""
import socket
from datetime import timedelta

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .link_relay import enabled, port_range, public_host
from .models import LinkRelayPair, LinkRelayStatus
from .views_platform import audit, superuser_required

LIVE = timedelta(minutes=2)       # WireGuard keepalives arrive every 25 s while a phone is connected
STALE = timedelta(seconds=30)     # the relay writes every 5 s


def _resolve(host):
    if not host:
        return ''
    try:
        socket.setdefaulttimeout(2)
        return socket.gethostbyname(host.split(':')[0])
    except OSError:
        return ''
    finally:
        socket.setdefaulttimeout(None)


def snapshot():
    now = timezone.now()
    st = LinkRelayStatus.objects.filter(pk=1).first()
    lo, hi = port_range()
    capacity = max(0, (hi - lo + 1) // 2)
    pairs = list(LinkRelayPair.objects.select_related('router__business').order_by('-last_traffic_at', '-created_at'))
    rows = []
    for p in pairs:
        if p.last_traffic_at and now - p.last_traffic_at < LIVE:
            state = 'live'
        elif p.last_traffic_at:
            state = 'idle'
        else:
            state = 'waiting'
        rows.append({
            'id': p.pk, 'state': state, 'device': p.device,
            'router': p.router.name, 'router_id': p.router_id,
            'business': p.router.business.business_name if p.router.business_id else '',
            'business_id': p.router.business_id,
            'phone_port': p.phone_port, 'box_port': p.box_port,
            'phone_seen': p.phone_seen, 'box_seen': p.box_seen,
            'to_box': p.bytes_to_box, 'to_phone': p.bytes_to_phone, 'dropped': p.dropped,
            'last': p.last_traffic_at.isoformat() if p.last_traffic_at else None,
            'created': p.created_at.isoformat(),
        })
    beat = st.heartbeat_at if st else None
    if not enabled():
        health = 'off'
    elif not beat:
        health = 'never'
    elif now - beat > STALE:
        health = 'stale'
    elif st.bind_errors:
        health = 'warn'
    else:
        health = 'ok'
    return {
        'now': now.isoformat(),
        'health': health,
        'enabled': enabled(),
        'host': public_host(), 'ports': f'{lo}-{hi}', 'capacity': capacity,
        'heartbeat': beat.isoformat() if beat else None,
        'heartbeat_age': int((now - beat).total_seconds()) if beat else None,
        'started': st.started_at.isoformat() if st and st.started_at else None,
        'kbps': st.kbps if st else 0,
        'open': st.pairs_open if st else 0,
        'errors': st.bind_errors if st else [],
        'bytes_total': st.bytes_total if st else 0,
        'dropped_total': st.dropped_total if st else 0,
        'pairs': rows,
        'counts': {'total': len(rows), 'live': sum(r['state'] == 'live' for r in rows),
                   'waiting': sum(r['state'] == 'waiting' for r in rows),
                   'boxes': len({r['router_id'] for r in rows})},
    }


@superuser_required
def link_relay(request):
    snap = snapshot()
    host = snap['host']
    resolved = _resolve(host)
    return render(request, 'core/platform/link_relay.html', {'snap': snap, 'resolved': resolved,
                                                            'host_is_ip': host.replace('.', '').isdigit()})


@superuser_required
def link_relay_api(request):
    return JsonResponse(snapshot())


@superuser_required
@require_POST
def link_relay_release(request, pk):
    p = get_object_or_404(LinkRelayPair.objects.select_related('router__business'), pk=pk)
    audit(request, p.router.business, 'link-relay.release',
          f'{p.router.name} · {p.device} · udp/{p.phone_port}-{p.box_port}')
    p.delete()
    return JsonResponse({'ok': True})
