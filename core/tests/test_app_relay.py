"""Public web apps of EasyHotSpot boxes: their addresses, the ticket for a box's line, visitors through a real relay on
127.0.0.1, the https door for APIs, and the platform's stop."""
import asyncio
import json
import os
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from core import agent as link
from core import app_relay as R
from core.ehs_mux import MuxError, Mux, parse, read_head
from core.management.commands.run_app_relay import AppRelay, take
from core.models import AppRelaySite, Business, Router

ENV = {'TAPTAP_RELAY_ENABLED': '1', 'TAPTAP_RELAY_HOST': 'relay.taptap.test', 'TAPTAP_APPS_PORTS': '42000-42001', 'TAPTAP_APPS_DOMAIN': ''}


@mock.patch.dict(os.environ, ENV)
class AppRelayApiTests(TestCase):
    def setUp(self):
        cache.clear()
        u = User.objects.create_user('awa@example.com', 'awa@example.com', 'S3cure-pass!')
        biz = Business.objects.create(user=u, business_name='Kunda Net', owner_name='Awa', phone='1', trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=biz, name='Box', ip_address='0.0.0.0')
        self.token, _ = link.new_token(self.router)

    def post(self, path, data, token=None):
        return self.client.post('/api/appliance/v1/app-relay/' + path, json.dumps(data), content_type='application/json',
                                HTTP_AUTHORIZATION=f'Bearer {token or self.token}')

    def sites(self, *apps, mode='site'):
        return self.post('sites', {'sites': [{'app': a, 'title': a, 'mode': mode} for a in apps]}).json()['sites']

    def test_addresses_are_stable_and_ports_come_back(self):
        self.assertEqual(self.post('sites', {'sites': []}, token='ttl_wrong').status_code, 401)
        a = self.sites('shop')[0]
        self.assertEqual(a['url'], 'http://relay.taptap.test:42000')
        slug = AppRelaySite.objects.get().slug
        self.assertRegex(slug, r'^shop-[0-9a-f]{6}$')
        self.assertTrue(a['api'].endswith(f'/gw/{slug}'))
        self.assertEqual(self.sites('shop', 'blog')[1]['url'], 'http://relay.taptap.test:42001')
        self.assertIn('No free port', self.sites('shop', 'blog', 'third')[2]['note'])
        self.sites('third')                                     # the others closed: a port is free again
        self.assertTrue(self.sites('third')[0]['url'])
        self.assertEqual(set(AppRelaySite.objects.filter(public=True).values_list('app', flat=True)), {'third'})
        self.assertEqual(self.sites('keys', mode='api')[0]['url'], '')
        self.assertEqual(self.sites('Bad name', '../x'), [])
        with mock.patch.dict(os.environ, {'TAPTAP_APPS_DOMAIN': 'apps.example'}):
            self.assertEqual(self.sites('shop')[0]['url'], f'https://{slug}.apps.example')

    def test_a_ticket_opens_one_line(self):
        self.assertIn('not running', self.post('open', {}).json()['error'])
        cache.set(R.BEAT, {'started': 0, 'lines': []}, 30)
        t = self.post('open', {}).json()
        self.assertEqual((t['host'], t['port'], len(t['key'])), ('relay.taptap.test', 42100, 64))
        self.assertEqual(take(t['ticket'])['router'], self.router.pk)
        self.assertIsNone(take(t['ticket']), 'only once')
        self.assertIsNone(take('nonsense'))

    def test_an_unpaid_box_waits(self):
        with mock.patch('core.ehs_store.relay_allowed', return_value=(False, 'Subscribe')):
            self.assertEqual(self.post('sites', {'sites': [{'app': 'shop', 'mode': 'site'}]}).status_code, 402)
            self.assertEqual(self.post('sites', {'sites': []}).status_code, 200, 'closing always works')
            self.assertEqual(self.post('open', {}).status_code, 402)

    def test_the_platform_stops_one(self):
        self.sites('shop')
        s = AppRelaySite.objects.get()
        url = '/platform/app-relay/'
        self.client.force_login(self.router.business.user)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(User.objects.create_superuser('root@example.com', 'root@example.com', 'S3cure-pass!'))
        self.assertContains(self.client.get(url), 'Kunda Net')
        self.client.post(url, {'site': s.pk, 'do': 'block', 'why': 'phishing'})
        a = self.sites('shop')[0]
        self.assertEqual((a['url'], a['api']), ('', ''))
        self.assertIn('phishing', a['note'])
        self.assertEqual(self.client_class().get(f'/gw/{s.slug}/').status_code, 404)
        with mock.patch.dict(os.environ, {'TAPTAP_APPS_DOMAIN': 'apps.taptap.example'}), self.settings(SITE_URL='https://taptap.example'):
            self.assertContains(self.client.get(url), 'Use a separate domain')

    def test_the_https_door_is_for_programs(self):
        self.sites('shop')
        slug = AppRelaySite.objects.get().slug
        asked = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                asked.append((self.path, dict(self.headers), self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(201)
                for k, v in (('Content-Type', 'text/html'), ('Set-Cookie', 'sessionid=evil'), ('X-Odd', '1'), ('Content-Length', '8')):
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(b'<script>')

            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.client.cookies['sessionid'] = 'mine'
        with mock.patch.dict(os.environ, {'TAPTAP_APP_RELAY_INTERNAL': f'127.0.0.1:{srv.server_address[1]}'}):
            for _ in range(6):                                  # more than its slots: each one is given back
                r = self.client.post(f'/gw/{slug}/data/orders/?a=b%20c', b'{"n": 1}', content_type='application/json', HTTP_AUTHORIZATION='Bearer ehk_x')
                self.assertEqual((r.status_code, b''.join(r.streaming_content)), (201, b'<script>'))
                r.close()
        self.assertEqual((r['Content-Security-Policy'], r['X-Content-Type-Options']), ('sandbox', 'nosniff'))
        self.assertNotIn('Set-Cookie', r.headers)
        self.assertNotIn('X-Odd', r.headers)
        path, h, body = asked[0]
        self.assertEqual((path, body, h['Host'], h['Authorization']), ('/_ehs/data/orders/?a=b%20c', b'{"n": 1}', f'{slug}.ehs.internal', 'Bearer ehk_x'))
        self.assertNotIn('Cookie', h, "TapTap's own sign-in never reaches a box")
        with mock.patch.dict(os.environ, {'TAPTAP_APP_RELAY_INTERNAL': '127.0.0.1:1'}):
            self.assertEqual(self.client.get(f'/gw/{slug}/').status_code, 502)
        self.assertEqual(self.client.get('/gw/nobody-123456/').status_code, 404)


class RelayTests(SimpleTestCase):
    """A real relay, a box at the other end of the line, visitors over sockets."""

    def test_a_visit(self):
        async def main():
            relay, key = AppRelay('apps.example', bind='127.0.0.1'), 'cd' * 32

            async def give(t):
                return {'key': key, 'router': 5} if t == 'good-ticket-1' else None
            relay.take = give
            a, b = await relay.start(0, 0, '127.0.0.1')
            line, door = a.sockets[0].getsockname()[1], b.sockets[0].getsockname()[1]
            await relay.update([{'id': 1, 'slug': 'shop-1', 'app': 'shop', 'router': 5, 'mode': 'site', 'port': None}])

            async def visit(host='shop-1.apps.example', extra=''):
                r, w = await asyncio.open_connection('127.0.0.1', door)
                w.write(f'GET /hello HTTP/1.1\r\nHost: {host}\r\nX-Real-IP: 41.0.0.9\r\nX-Forwarded-For: 1.1.1.1\r\n{extra}\r\n'.encode())
                out = await asyncio.wait_for(r.read(-1), 5)
                w.close()
                return out
            self.assertIn(b'503', await visit())
            seen = []

            async def serve(s):
                head, _ = await read_head(s.read)
                seen.append((s.info, parse(head)))
                await s.write(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nhello')
                await s.end()
                await asyncio.sleep(0.2)
            r, w = await asyncio.open_connection('127.0.0.1', line)
            w.write(b'EHS1 good-ticket-1\n')
            t = asyncio.ensure_future(Mux(r, w, bytes.fromhex(key), b'box', on_open=serve).run())
            await asyncio.sleep(0.2)
            self.assertTrue((await visit()).endswith(b'hello'))
            info, (method, target, _, headers) = seen[0]
            self.assertEqual((info, method, target), ({'app': 'shop', 'ip': '41.0.0.9'}, 'GET', '/hello'))
            self.assertEqual([v for n, v in headers if n == 'X-Forwarded-For'], ['41.0.0.9'])
            self.assertIn(b'404', await visit('shop-1.ehs.internal'))
            self.assertIn(b'404', await visit('shop-1.other.example'))
            self.assertEqual(relay.stats[1]['visits'], 1)
            await relay.update([])
            self.assertIn(b'404', await visit())
            t.cancel()
            a.close()
            b.close()
        asyncio.run(main())

    def test_odd_requests_are_refused(self):
        for head in (b'GET / HTTP/1.1\r\nHost: a\r\nHost: b', b'GET / HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2', b'GET / HTTP/1.1\r\n folded: x',
                     b'GET /a b HTTP/1.1\r\nHost: a', b'GET / HTTP/2\r\nHost: a', b'GET / HTTP/1.1\r\nContent-Length: 1\r\nTransfer-Encoding: chunked'):
            with self.assertRaises(MuxError, msg=head):
                parse(head)
