"""The public side of boxes' web apps (core/app_relay.py): visitors come in here, and go down the line their box holds.

    docker compose -f docker-compose.yml -f docker-compose.relay.yml up -d --build

Three doors: the boxes' lines (TAPTAP_APPS_TUNNEL_PORT), one for this server's nginx and TapTap itself (8091, by host
name), and a port per app when there is no apps domain. One visitor connection carries one request: the relay writes
who asks into it (X-Forwarded-For …), so nobody can pretend to be somebody else further down the same connection."""
import asyncio
import json
import logging
import os
import time

from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand

from core.ehs_mux import MuxError, Mux, build, get, parse, pipe, read_head, without

log = logging.getLogger('taptap.apprelay')
FORWARDED = ('X-Forwarded-For', 'X-Forwarded-Host', 'X-Forwarded-Proto', 'X-Forwarded-Port', 'X-Real-IP', 'Forwarded', 'X-EHS-Public',
             'X-EHS-Wake', 'Proxy-Connection', 'Keep-Alive')
PER_SITE, PER_IP = 100, 30


def page(status, title, text, html):
    if html:
        body = (f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{title}</title>'
                '<body style="font:16px/1.5 system-ui;display:grid;place-items:center;min-height:90vh;text-align:center;color:#1b2a22">'
                f'<div><h1 style="font-size:1.3rem">{title}</h1><p>{text}</p></div>').encode()
        kind = 'text/html; charset=utf-8'
    else:
        body, kind = json.dumps({'error': f'{title}. {text}'}).encode(), 'application/json'
    return (f'HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n').encode() + body


class AppRelay:
    def __init__(self, domain='', bind='0.0.0.0'):
        self.domain, self.bind = domain, bind
        self.sites, self.ports = {}, {}                 # slug → site; port → slug
        self.lines, self.listeners = {}, {}             # router → Mux; port → server
        self.busy, self.ips = {}, {}
        self.stats, self.running = {}, {}               # running: slug → {stream}
        self.take = None                                # ticket → {"key", "router"} (async)

    # ─── what is public
    async def update(self, sites):
        old, self.sites = self.sites, {s['slug']: s for s in sites}
        for slug in old:
            if slug not in self.sites:
                for st in list(self.running.get(slug, ())):
                    await st.close()
        want = {s['port']: s['slug'] for s in sites if s['port'] and s['mode'] == 'site' and not self.domain}
        for p in [p for p in self.listeners if p not in want]:
            self.listeners.pop(p).close()
        self.ports = want
        for p in want:
            if p not in self.listeners:
                try:
                    self.listeners[p] = await asyncio.start_server(lambda r, w, p=p: self.visitor(r, w, port=p), self.bind, p)
                except OSError as e:
                    log.warning('port %s: %s', p, e)

    # ─── the boxes
    async def box(self, reader, writer):
        try:
            first = await asyncio.wait_for(reader.readline(), 10)
            word, _, ticket = first.decode('ascii', 'replace').strip().partition(' ')
            t = await self.take(ticket) if word == 'EHS1' and 10 < len(ticket) < 80 else None
        except (asyncio.TimeoutError, OSError, ValueError):
            t = None
        if not t:
            writer.close()
            return
        mux = Mux(reader, writer, bytes.fromhex(t['key']), b'relay')
        before, self.lines[t['router']] = self.lines.get(t['router']), mux
        if before:
            await before.close()                        # the box started a new line: the old one is dead or doubled
        try:
            await mux.run()
        except MuxError as e:
            log.warning('line of router %s: %s', t['router'], e)
        finally:
            if self.lines.get(t['router']) is mux:
                del self.lines[t['router']]

    # ─── the visitors
    def _site(self, headers, port):
        if port:
            return self.sites.get(self.ports.get(port, ''))
        host = get(headers, 'Host').rsplit(':', 1)[0].lower()
        slug, _, rest = host.partition('.')
        return self.sites.get(slug) if rest and rest in (self.domain, 'ehs.internal') else None

    async def visitor(self, reader, writer, port=0):
        ip = (writer.get_extra_info('peername') or ('',))[0]
        html, slug = False, ''
        try:
            head, rest = await read_head(lambda: reader.read(16384))
            method, target, version, headers = parse(head)
            html = method == 'GET' and 'text/html' in get(headers, 'Accept')
            s = self._site(headers, port)
            if not port:                                # only this server's nginx and TapTap itself come this way
                ip = (get(headers, 'X-Real-IP') or get(headers, 'X-Forwarded-For').rsplit(',', 1)[-1]).strip()[:45] or ip
            if s is None or not target.startswith('/'):
                return await self._end(writer, page('404 Not Found', 'Nothing here', 'This address is not public.', html))
            api = target.split('?')[0].split('/')[1] == '_ehs'
            if s['mode'] != 'site' and not api:
                return await self._end(writer, page('404 Not Found', 'Nothing here', 'This address is only for programs.', html))
            inside = get(headers, 'Host').lower().endswith('.ehs.internal')
            if inside and not api:                      # TapTap's own https door: never an app's page
                return await self._end(writer, page('404 Not Found', 'Nothing here', 'Only the API is here.', html))
            mux = self.lines.get(s['router'])
            if mux is None or mux.closed:
                return await self._end(writer, page('503 Service Unavailable', 'The box is offline', 'Please try again in a minute.', html))
            if self.busy.get(s['slug'], 0) >= PER_SITE or self.ips.get(ip, 0) >= PER_IP:
                return await self._end(writer, page('429 Too Many Requests', 'Too many at once', 'Please try again in a moment.', html))
            slug = s['slug']
            self.busy[slug] = self.busy.get(slug, 0) + 1
            self.ips[ip] = self.ips.get(ip, 0) + 1
            try:
                proto = 'http' if port else get(headers, 'X-Forwarded-Proto') or 'https'
                proto = proto if proto in ('http', 'https') else 'https'
                up = 'upgrade' in get(headers, 'Connection').lower() and get(headers, 'Upgrade')
                headers = without(headers, *FORWARDED, 'Connection', *([] if up else ['Upgrade'])) + [
                    ('Connection', 'Upgrade' if up else 'close'), ('X-Forwarded-For', ip), ('X-Forwarded-Proto', proto),
                    ('X-Forwarded-Host', get(headers, 'Host'))]
                stream = await mux.open({'app': s['app'], 'ip': ip})
                self.running.setdefault(slug, set()).add(stream)
                st = self.stats.setdefault(s['id'], {'visits': 0, 'in': 0, 'out': 0})
                st['visits'] += 1
                try:
                    counted = _Counted(stream, st)
                    await counted.write(build(method, target, version, headers) + rest)
                    await pipe(counted, reader, writer, 'back')
                finally:
                    self.running[slug].discard(stream)
                    await stream.close()
            finally:
                self.busy[slug] -= 1
                self.ips[ip] -= 1
                if self.ips[ip] <= 0:
                    self.ips.pop(ip, None)
        except MuxError:
            if not slug:
                await self._end(writer, page('400 Bad Request', 'Not understood', 'This request is not valid.', False))
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()

    async def _end(self, writer, data):
        try:
            writer.write(data)
            await writer.drain()
        except OSError:
            pass

    async def start(self, tunnel, http, http_bind='0.0.0.0'):
        a = await asyncio.start_server(self.box, self.bind, tunnel)
        b = await asyncio.start_server(self.visitor, http_bind, http)
        return a, b


class _Counted:
    """A stream that counts what passes."""

    def __init__(self, stream, st):
        self.stream, self.st = stream, st

    @property
    def closed(self):
        return self.stream.closed

    async def read(self):
        b = await self.stream.read()
        self.st['out'] += len(b)
        return b

    async def write(self, b):
        self.st['in'] += len(b)
        await self.stream.write(b)

    async def end(self):
        await self.stream.end()


def _wanted():
    from django.db import close_old_connections

    from core.models import AppRelaySite
    close_old_connections()
    return [{'id': s.pk, 'slug': s.slug, 'app': s.app, 'router': s.router_id, 'mode': s.mode, 'port': s.port}
            for s in AppRelaySite.objects.filter(public=True, blocked=False)]


def _save(stats, lines, started):
    from django.core.cache import cache
    from django.db.models import F
    from django.utils import timezone

    from core.app_relay import BEAT
    from core.models import AppRelaySite
    for pk, s in stats.items():
        AppRelaySite.objects.filter(pk=pk).update(visits=F('visits') + s['visits'], bytes_in=F('bytes_in') + s['in'],
                                                  bytes_out=F('bytes_out') + s['out'], last_visit_at=timezone.now())
    cache.set(BEAT, {'at': time.time(), 'started': started, 'lines': lines}, 30)


def take(ticket):
    from django.core.cache import cache

    from core.app_relay import TICKET
    key = TICKET.format(ticket)
    t = cache.get(key)
    return t if t and cache.add(key + ':used', 1, 120) and cache.delete(key) is not None else None


class Command(BaseCommand):
    help = "Bring visitors to the boxes' public web apps."

    def handle(self, *args, **opts):
        from core.app_relay import domain, tunnel_port
        from core.link_relay import enabled
        if not enabled():
            self.stdout.write(self.style.WARNING('TAPTAP_RELAY_ENABLED is off.'))
            return
        self.stdout.write(self.style.SUCCESS(f'TapTap app relay: boxes on TCP {tunnel_port()}, '
                                             + (f'apps on *.{domain()}' if domain() else 'one port per app')))
        try:
            asyncio.run(self.loop(domain(), tunnel_port()))
        except KeyboardInterrupt:
            pass

    async def loop(self, domain, tunnel):
        relay = AppRelay(domain)
        relay.take = sync_to_async(take, thread_sensitive=True)
        keep = await relay.start(tunnel, int(os.getenv('TAPTAP_APPS_LISTEN', '8091')))
        started = time.time()
        while keep:
            try:
                await relay.update(await sync_to_async(_wanted, thread_sensitive=True)())
                stats, relay.stats = relay.stats, {}
                await sync_to_async(_save, thread_sensitive=True)(stats, sorted(relay.lines), started)
            except Exception:                           # noqa: BLE001 — the database blinks: keep serving, look again
                log.exception('app relay round')
            await asyncio.sleep(3)
