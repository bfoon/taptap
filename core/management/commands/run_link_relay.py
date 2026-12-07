"""Runs the EasyHotSpot Link relay: keeps one UDP port pair open per LinkRelayPair row (core/link_relay.py).

    docker compose -f docker-compose.yml -f docker-compose.relay.yml up -d --build

Every 5 seconds it opens/closes port pairs to match the database and writes what it sees back — traffic,
the addresses the phone and the box last sent from, refused packets — plus a heartbeat (LinkRelayStatus)
that Platform → Link relay shows.
"""
import asyncio
import logging
import os

from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from core.ehs_relay import Relay
from core.link_relay import enabled, port_range
from core.models import LinkRelayPair, LinkRelayStatus

log = logging.getLogger('taptap.relay')


def _wanted():
    close_old_connections()
    return {str(p.pk): (p.phone_port, p.box_port) for p in LinkRelayPair.objects.all()}


def _addr(a):
    return f'{a[0]}:{a[1]}' if a else ''


def _save(stats, status):
    close_old_connections()
    now = timezone.now()
    for pk, s in stats.items():
        fields = {'bytes_to_box': s['rx'], 'bytes_to_phone': s['tx'], 'dropped': s['dropped'],
                  'phone_seen': s['phone'], 'box_seen': s['box']}
        if s['moved']:
            fields['last_traffic_at'] = now
        LinkRelayPair.objects.filter(pk=pk).update(**fields)
    LinkRelayStatus.objects.update_or_create(pk=1, defaults=dict(status, heartbeat_at=now))


class Command(BaseCommand):
    help = 'Run the EasyHotSpot Link relay (phone ↔ box WireGuard packets).'

    def handle(self, *args, **opts):
        if not enabled():
            self.stdout.write(self.style.WARNING('TAPTAP_RELAY_ENABLED is off. Set it to 1 in the relay deployment.'))
            return
        kbps = int(os.getenv('TAPTAP_RELAY_KBPS', '20000'))
        self.stdout.write(self.style.SUCCESS(f"TapTap Link relay on UDP {'-'.join(map(str, port_range()))}"))
        asyncio.run(self.loop(kbps))

    async def loop(self, kbps):
        relay = Relay(os.getenv('TAPTAP_RELAY_BIND', '0.0.0.0'), port_range(), kbps)
        started = timezone.now()
        seen = {}
        while True:
            try:
                wanted = await sync_to_async(_wanted)()
                await relay.sync(wanted)
                stats = {}
                for key, p in relay.pairs.items():
                    moved = (p.rx, p.tx) != seen.get(key)
                    seen[key] = (p.rx, p.tx)
                    stats[key] = {'rx': p.rx, 'tx': p.tx, 'dropped': p.dropped, 'moved': moved,
                                  'phone': _addr(p.phone_addr), 'box': _addr(p.box_addr)}
                # pairs the database wants but the relay could not open (port taken by something else)
                errors = [f'pair {k}: udp/{a}-{b} could not be opened' for k, (a, b) in wanted.items()
                          if k not in relay.pairs][:20]
                status = {'started_at': started, 'ports': '-'.join(map(str, port_range())), 'kbps': kbps,
                          'pairs_open': len(relay.pairs), 'bind_errors': errors,
                          'bytes_total': sum(p.rx + p.tx for p in relay.pairs.values()),
                          'dropped_total': sum(p.dropped for p in relay.pairs.values())}
                await sync_to_async(_save)(stats, status)
            except Exception:
                log.exception('relay pass failed')
            await asyncio.sleep(5)
