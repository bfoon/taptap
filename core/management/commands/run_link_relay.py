"""Runs the EasyHotSpot Link relay: keeps one UDP port pair open per LinkRelayPair row (core/link_relay.py).

    docker compose -f docker-compose.yml -f docker-compose.relay.yml up -d --build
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
from core.models import LinkRelayPair

log = logging.getLogger('taptap.relay')


def _wanted():
    close_old_connections()
    return {str(p.pk): (p.phone_port, p.box_port) for p in LinkRelayPair.objects.all()}


def _save_stats(stats):
    close_old_connections()
    now = timezone.now()
    for pk, (rx, tx, last) in stats.items():
        LinkRelayPair.objects.filter(pk=pk).update(bytes_to_box=rx, bytes_to_phone=tx,
                                                  **({'last_traffic_at': now} if last else {}))


class Command(BaseCommand):
    help = 'Run the EasyHotSpot Link relay (phone ↔ box WireGuard packets).'

    def handle(self, *args, **opts):
        if not enabled():
            self.stdout.write(self.style.WARNING('TAPTAP_RELAY_ENABLED is off. Set it to 1 in the relay deployment.'))
            return
        kbps = int(os.getenv('TAPTAP_RELAY_KBPS', '20000'))
        self.stdout.write(self.style.SUCCESS(f'TapTap Link relay on UDP {"-".join(map(str, port_range()))}'))
        asyncio.run(self.loop(kbps))

    async def loop(self, kbps):
        relay = Relay(os.getenv('TAPTAP_RELAY_BIND', '0.0.0.0'), port_range(), kbps)
        seen = {}
        while True:
            try:
                await relay.sync(await sync_to_async(_wanted)())
                stats = {}
                for key, p in relay.pairs.items():
                    moved = (p.rx, p.tx) != seen.get(key)
                    seen[key] = (p.rx, p.tx)
                    stats[key] = (p.rx, p.tx, moved)
                await sync_to_async(_save_stats)(stats)
            except Exception:                         # the relay must keep running
                log.exception('relay pass failed')
            await asyncio.sleep(5)
