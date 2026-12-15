"""TapTap CDN: boxes lend space and quiet hours; TapTap fingerprints every file at its origin, routes every request to
the fastest source, counts only deliveries it can prove, and pays boxes by tier (core/cdn.py)."""
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import tempfile
import threading
import time
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from core import cdn as N
from core import cdn_crypto as C
from core import cdn_pay as P
from core.models_cdn import (CdnCandidate, CdnDay, CdnNode, CdnObject, CdnPath, CdnPayout, CdnProvider, CdnReplica,
                             CdnSettings, CdnTicket)
from core.models_fleet import EhsBox, EhsModule, EhsModuleOrder

CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'cdn'}}
MEDIA = tempfile.mkdtemp(prefix='tt-cdn-media-')


class Box:
    def __init__(self, aid):
        self.aid, self.key = aid, Ed25519PrivateKey.generate()

    @property
    def pub(self):
        return self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()

    def sign(self, raw):
        return self.key.sign(hashlib.sha256(raw).digest()).hex()

    def receipt(self, claims):
        return C.sign(self.key, claims)


class Origin:
    """An origin web server (the vendor, a partner) — with byte ranges."""

    def __init__(self, files):
        self.files, self.hits = dict(files), []
        origin = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                origin.hits.append(self.path)
                data = origin.files.get(self.path)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                rng = self.headers.get('Range')
                if rng:
                    a, b = rng.split('=')[1].split('-')
                    a, b = int(a), min(int(b or len(data) - 1), len(data) - 1)
                    self.send_response(206)
                    self.send_header('Content-Range', f'bytes {a}-{b}/{len(data)}')
                    data = data[a:b + 1]
                else:
                    self.send_response(200)
                self.send_header('Content-Type', 'application/octet-stream')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.srv.server_address[1]}'

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def data_of(n, seed=1):
    out, x = bytearray(), seed
    while len(out) < n:
        x = (x * 1103515245 + 12345) & 0x7fffffff
        out += x.to_bytes(4, 'big')
    return bytes(out[:n])


@override_settings(CACHES=CACHE, SITE_URL='https://taptap.test', MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        self.boxes = {}

    def box(self, aid, city='Serrekunda', isp='Gamtel', cc='GM', ip='197.255.192.10', node=None):
        b = Box(aid)
        eb = EhsBox.objects.create(appliance_id=aid, pub=b.pub, name=aid[-4:], last_seen=timezone.now(), ip=ip,
                                   geo_city=city, geo_isp=isp, geo_cc=cc, geo_country='Gambia')
        b.ehs = eb
        if node is not None:
            defaults = dict(on=True, space_gb=100, reachable=True, public_ip=ip, port=7480, quiet=True,
                            last_sync=timezone.now(), joined_at=timezone.now() - timedelta(days=60),
                            serve_url='http://login.wifi')
            defaults.update(node)
            b.node = CdnNode.objects.create(box=eb, **defaults)
        self.boxes[aid] = b
        return b

    def sync(self, b, **kw):
        body = {'v': 1, 'aid': b.aid, 'pub': b.pub, 'ts': int(time.time()),
                'node': {'on': True, 'space_gb': 100, 'used': 0, 'free': 10 ** 11, 'port': 7480, 'reachable': True,
                         'reach': 'upnp', 'serve_url': 'http://login.wifi', 'peers': True, 'quiet': True, 'busy': 5,
                         'payout': 'credit', 'version': 'abc'}}
        for k, v in kw.items():
            if k == 'node':
                body['node'].update(v)
            else:
                body[k] = v
        raw = json.dumps(body).encode()
        return self.client.post('/api/cdn/v1/sync', raw, content_type='application/json',
                                HTTP_X_EHS_SIGNATURE=b.sign(raw), REMOTE_ADDR=b.ehs.ip)

    def ready(self, data, name='ehs-talk.apk', kind='taptap', priority=50, **kw):
        o = CdnObject(kind=kind, name=name, priority=priority, **kw)
        o.file.save(name, SimpleUploadedFile(name, data), save=False)
        o.save()
        return N.fingerprint(o)


class FormatTests(Base):
    def test_pieces_are_the_same_on_every_box_and_checked(self):
        k, salt = C.new_key()
        a = C.seal(k, salt, 3, b'hello')
        self.assertEqual(a, C.seal(k, salt, 3, b'hello'), 'same bytes everywhere: boxes pass pieces as they are')
        self.assertEqual(C.unseal(k, salt, 3, a), b'hello')
        self.assertIsNone(C.unseal(k, salt, 4, a), 'a piece swapped for another is refused')
        self.assertIsNone(C.unseal(os.urandom(32), salt, 3, a))

    def test_tickets_and_manifests_are_signed_by_taptap(self):
        o = self.ready(data_of(3 * C.CHUNK + 5))
        tok, tid = N.ticket('origin', o, row=False)
        self.assertEqual(N.check_ticket(tok, 'origin', o.oid)['i'], tid)
        self.assertIsNone(N.check_ticket(tok, 'serve', o.oid), 'a ticket is only good for what it says')
        self.assertIsNone(N.check_ticket(tok[:-3] + 'AAA', 'origin', o.oid))
        old, _ = N.ticket('origin', o, ttl=-5, row=False)
        self.assertIsNone(N.check_ticket(old, 'origin', o.oid), 'expired')
        m = N.manifest(o)
        self.assertTrue(C.manifest_ok(N.public_key(), m))
        self.assertFalse(C.manifest_ok(N.public_key(), {**m, 'size': m['size'] + 1}))


class FingerprintTests(Base):
    def test_taptap_files_are_fingerprinted_where_taptap_keeps_them(self):
        data = data_of(2 * C.CHUNK + 1234)
        o = self.ready(data)
        self.assertEqual(o.status, 'ready')
        self.assertEqual(o.oid, hashlib.sha256(data).hexdigest())
        self.assertEqual(o.size, len(data))
        k, salt = N.file_key(o)
        pieces = [data[i:i + C.CHUNK] for i in range(0, len(data), C.CHUNK)]
        self.assertEqual(C.split(o.plain), [C.sha(p) for p in pieces])
        self.assertEqual(C.split(o.cipher), [C.sha(C.seal(k, salt, i, p)) for i, p in enumerate(pieces)])
        self.assertNotIn(C.b64(k), o.key, 'the file key is kept encrypted')

    def test_from_an_origin_and_a_newer_version_replaces_the_older(self):
        org = Origin({'/v1.apk': data_of(C.CHUNK + 7, 1), '/v2.apk': data_of(C.CHUNK + 9, 2)})
        self.addCleanup(org.close)
        v1 = N.fingerprint(CdnObject.objects.create(kind='app', name='app.apk', family='talk', version='1',
                                                    origin=org.base + '/v1.apk'))
        v2 = N.fingerprint(CdnObject.objects.create(kind='app', name='app.apk', family='talk', version='2',
                                                    origin=org.base + '/v2.apk'))
        self.assertEqual(v2.status, 'ready')
        v1.refresh_from_db()
        self.assertEqual(v1.status, 'retired')
        bad = N.fingerprint(CdnObject.objects.create(name='x', origin=org.base + '/missing'))
        self.assertEqual(bad.status, 'failed')

    def test_a_public_update_is_shared_only_when_it_is_byte_for_byte_the_vendors(self):
        update = data_of(3 * C.CHUNK + 77, 5)
        org = Origin({'/d/msdownload/kb5040442.cab': update})
        self.addCleanup(org.close)
        host = org.base.split('//')[1]
        good = CdnCandidate.objects.create(sha256=hashlib.sha256(update).hexdigest(), key='windows/d/msdownload/kb5040442.cab',
                                           host=host, path='/d/msdownload/kb5040442.cab', size=len(update),
                                           plain=''.join(C.sha(update[i:i + C.CHUNK]) for i in range(0, len(update), C.CHUNK)),
                                           reporters=['EHS-AAAA-AAAA-AAAA-AAAA'])
        with mock.patch.object(N, 'ALLOW_PRIVATE', False):
            N.verify_candidate(good)                # the test vendor is on 127.0.0.1: never fetched for real
        self.assertEqual(good.status, 'failed')
        self.assertIn('not on the internet', good.error)
        self.assertFalse(CdnObject.objects.filter(kind='public').exists())
        with mock.patch.object(N, 'ALLOW_PRIVATE', True):
            N.verify_candidate(good)
        self.assertEqual(good.status, 'verified')
        self.assertEqual(good.obj.kind, 'public')
        self.assertEqual(good.obj.oid, good.sha256)
        self.assertEqual(good.obj.meta['host'], host)
        tampered = CdnCandidate.objects.create(sha256='0' * 64, key='windows/d/msdownload/kb5040442.cab', host=host,
                                               path='/d/msdownload/kb5040442.cab', size=len(update))
        with mock.patch.object(N, 'ALLOW_PRIVATE', True):
            N.verify_candidate(tampered)
        self.assertEqual(tampered.status, 'mismatch')
        self.assertIn('Not the same as the origin', tampered.error)


class SyncTests(Base):
    def test_a_box_joins_and_gets_its_plan_and_keys_but_only_signed(self):
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA')
        o = self.ready(data_of(C.CHUNK * 2), priority=100)
        r = self.sync(a)
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d['key'], N.public_key())
        node = CdnNode.objects.get(box=a.ehs)
        self.assertTrue(node.on and node.reachable and node.joined_at)
        fetch = d['plan']['fetch']
        self.assertEqual([f['manifest']['oid'] for f in fetch], [o.oid])
        self.assertTrue(C.manifest_ok(d['key'], fetch[0]['manifest']))
        src = fetch[0]['sources']
        self.assertEqual(src[-1]['kind'], 'taptap')
        self.assertIn('/cdn/origin/', src[-1]['url'])
        self.assertTrue(N.check_ticket(src[-1]['ticket'], 'origin', o.oid))
        d = self.sync(a, have=[o.oid]).json()
        self.assertEqual(d['plan']['fetch'], [])
        self.assertEqual(set(d['keys']), {o.oid})
        self.assertEqual(CdnReplica.objects.get(node=node, obj=o).state, 'ready')
        raw = json.dumps({'v': 1, 'aid': a.aid, 'ts': int(time.time())}).encode()
        r = self.client.post('/api/cdn/v1/sync', raw, content_type='application/json',
                             HTTP_X_EHS_SIGNATURE=Box(a.aid).sign(raw))
        self.assertEqual(r.status_code, 403)
        stranger = Box('EHS-ZZZZ-ZZZZ-ZZZZ-ZZZZ')
        raw = json.dumps({'v': 1, 'aid': stranger.aid, 'ts': int(time.time())}).encode()
        r = self.client.post('/api/cdn/v1/sync', raw, content_type='application/json', HTTP_X_EHS_SIGNATURE=stranger.sign(raw))
        self.assertEqual(r.status_code, 404)

    def test_a_box_can_never_point_taptap_or_other_boxes_inside_a_private_network(self):
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', ip='197.255.3.3')
        self.sync(a, node={'public_ip': '192.168.88.1'})
        self.assertEqual(CdnNode.objects.get(box=a.ehs).public_ip, '197.255.3.3', 'the address it came from instead')
        self.sync(a, node={'public_ip': '169.254.169.254'})
        self.assertEqual(CdnNode.objects.get(box=a.ehs).public_ip, '197.255.3.3')
        self.sync(a, node={'public_ip': '41.223.4.5'})
        self.assertEqual(CdnNode.objects.get(box=a.ehs).public_ip, '41.223.4.5')
        inside = self.box('EHS-IIII-IIII-IIII-IIII', ip='10.8.0.2')
        self.sync(inside, node={'public_ip': '127.0.0.1'})
        node = CdnNode.objects.get(box=inside.ehs)
        self.assertEqual(node.public_ip, '')
        self.assertFalse(N.probe(node), 'never probed')
        sha = '1' * 64
        for host in ('localhost', '127.0.0.1', '10.0.0.5', '169.254.169.254', 'redis', 'web\\x', 'a.b?c'):
            self.sync(a, candidates=[{'sha256': sha, 'key': 'k/' + host, 'host': host, 'path': '/x.cab',
                                      'size': N.MIN_PUBLIC}])
        self.assertFalse(CdnCandidate.objects.exists())
        with mock.patch.object(N.socket, 'getaddrinfo', return_value=[(2, 1, 6, '', ('10.1.2.3', 0))]):
            self.assertFalse(N.public_host('updates.example.com'), 'a name that leads inside is refused too')
            with self.assertRaises(N.Refused):
                N._open('http://updates.example.com/x.cab', outside=True)
        with mock.patch.object(N.socket, 'getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 0))]):
            self.assertTrue(N.public_host('updates.example.com'))

    def test_nothing_new_while_the_box_is_busy_and_a_box_that_leaves_drops_everything(self):
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA')
        o = self.ready(data_of(C.CHUNK))
        self.assertEqual(self.sync(a, node={'quiet': False, 'busy': 80}).json()['plan']['fetch'], [])
        d = self.sync(a, node={'on': False}, have=[o.oid]).json()
        self.assertEqual(d['plan']['drop'], [o.oid])
        self.assertEqual(d['keys'], {})

    def test_what_does_not_fit_waits_but_every_box_keeps_the_must_haves(self):
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA')
        big = self.ready(data_of(3 * C.CHUNK, 3), name='movie.mp4', priority=40)
        must = self.ready(data_of(2 * C.CHUNK, 4), name='release.tgz', priority=100)
        with mock.patch.object(N, 'GB', C.CHUNK):           # lend "4 MiB"
            d = self.sync(a, node={'space_gb': 4}, have=[big.oid]).json()
        self.assertEqual([f['manifest']['oid'] for f in d['plan']['fetch']], [must.oid])
        self.assertEqual(d['plan']['drop'], [big.oid], 'the movie makes room for the release')


class RoutingTests(Base):
    def setUp(self):
        super().setUp()
        self.o = self.ready(data_of(C.CHUNK * 4))
        self.dst = self.box('EHS-DDDD-DDDD-DDDD-DDDD', ip='197.255.1.1', node=dict())
        self.near = self.box('EHS-NNNN-NNNN-NNNN-NNNN', ip='197.255.1.2', node=dict())
        self.far = self.box('EHS-FFFF-FFFF-FFFF-FFFF', city='Dakar', isp='Orange', cc='SN', ip='41.82.0.1', node=dict())
        for b in (self.near, self.far):
            CdnReplica.objects.create(node=b.node, obj=self.o, state='ready')

    def test_the_box_next_door_first_then_far_boxes_and_the_origin_last(self):
        src = N.sources(self.o, self.dst.node)
        self.assertEqual([s.get('aid', s['kind']) for s in src], [self.near.aid, 'taptap', self.far.aid],
                         'a box abroad (1.5 Mbit/s expected) only after the origin, still a source to spread over')
        self.assertEqual(src[0]['near'], 'city')
        t = CdnTicket.objects.get(tid=N.check_ticket(src[0]['ticket'], 'fill', self.o.oid)['i'])
        self.assertEqual((t.node, t.to_node), (self.near.node, self.dst.node))

    def test_what_boxes_measured_wins_over_where_they_are(self):
        CdnPath.objects.create(src=self.near.node, dst=self.dst.node, mbps=0.8, samples=5)
        CdnPath.objects.create(src=self.far.node, dst=self.dst.node, mbps=40, samples=5)
        self.assertEqual(N.sources(self.o, self.dst.node, dry=True)[0]['aid'], self.far.aid)
        N.learn(self.dst.node, [{'kind': 'box', 'aid': self.near.aid, 'bytes': 50 * 10 ** 6, 'secs': 4, 'ok': True}] * 6)
        self.assertEqual(N.sources(self.o, self.dst.node, dry=True)[0]['aid'], self.near.aid, '100 Mbit/s measured now')

    def test_a_busy_box_or_one_that_does_not_serve_others_is_left_alone(self):
        CdnNode.objects.filter(pk=self.near.node.pk).update(quiet=False, busy=95)
        self.assertEqual([s.get('aid', s['kind']) for s in N.sources(self.o, self.dst.node, dry=True)],
                         ['taptap', self.far.aid], 'its own customers first: the busy box is not asked')
        CdnNode.objects.filter(pk=self.near.node.pk).update(quiet=False, busy=40)
        self.assertEqual(N.sources(self.o, self.dst.node, dry=True)[0]['aid'], self.near.aid, 'a bit busy: still the best')
        CdnNode.objects.filter(pk=self.far.node.pk).update(peers=False)
        CdnNode.objects.filter(pk=self.near.node.pk).update(reachable=False)
        self.assertEqual([s['kind'] for s in N.sources(self.o, self.dst.node, dry=True)], ['taptap'])

    def test_a_mirror_is_a_source_when_no_box_has_it(self):
        CdnReplica.objects.all().delete()
        CdnProvider.objects.create(name='Bunny', role='mirror', url_template='https://tt.b-cdn.net/{oid}/{name}')
        src = N.sources(self.o, self.dst.node, dry=True)
        self.assertEqual([s['kind'] for s in src], ['mirror', 'taptap'])
        self.assertEqual(src[0]['url'], f'https://tt.b-cdn.net/{self.o.oid}/{self.o.name}')


class CustomerTests(Base):
    def setUp(self):
        super().setUp()
        self.o = self.ready(data_of(C.CHUNK + 10))
        self.a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', ip='197.255.9.9', node=dict(serve_url='http://login.kunda'))

    def test_a_customer_behind_a_box_is_sent_to_it_and_the_box_is_paid_for_it(self):
        r = self.client.get(f'/cdn/get/{self.o.oid}/{self.o.name}', REMOTE_ADDR='197.255.9.9')
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r['Location'].startswith(f'http://login.kunda/cdn/o/{self.o.oid}/{self.o.name}?t='))
        claims = N.check_ticket(r['Location'].split('t=')[1], 'serve', self.o.oid)
        self.assertEqual(claims['f'], self.a.aid)
        self.assertEqual(self.sync(self.a, served={claims['i']: self.o.size}).status_code, 200)
        self.sync(self.a, served={claims['i']: self.o.size, 'made-up-ticket': 10 ** 9})
        self.sync(self.a, served={claims['i']: self.o.size * 9})
        day = CdnDay.objects.get(node=self.a.node)
        self.assertEqual(day.customer_bytes, int(self.o.size * Decimal('1.10')),
                         'counted once, at most 1.1 × the file; made-up tickets count nothing')

    def test_elsewhere_or_when_unsure_the_origin(self):
        r = self.client.get(f'/cdn/get/{self.o.oid}/x', REMOTE_ADDR='8.8.8.8')
        self.assertIn('/cdn/origin/', r['Location'])
        self.box('EHS-BBBB-BBBB-BBBB-BBBB', ip='197.255.9.9', node=dict(serve_url='http://login.other'))
        r = self.client.get(f'/cdn/get/{self.o.oid}/x', REMOTE_ADDR='197.255.9.9')
        self.assertIn('/cdn/origin/', r['Location'], 'two boxes behind one ISP address: never guess')
        r = self.client.get(f'/cdn/get/{self.o.oid}/x?box=EHS-BBBB-BBBB-BBBB-BBBB', REMOTE_ADDR='197.255.9.9')
        self.assertTrue(r['Location'].startswith('http://login.other/cdn/o/'), 'the app or portal names its box')
        r = self.client.get(f'/cdn/get/{self.o.oid}/x?box=EHS-BBBB-BBBB-BBBB-BBBB', REMOTE_ADDR='8.8.8.8')
        self.assertIn('/cdn/origin/', r['Location'], "from outside the box a hint sends no one to the box's address")
        self.assertFalse(CdnTicket.objects.filter(kind='serve', ip='8.8.8.8', node__isnull=False).exists(),
                         'and mints no paid download for it')

    def test_a_box_is_paid_for_its_customers_copies_not_for_a_script(self):
        toks = []
        for _ in range(3):
            r = self.client.get(f'/cdn/get/{self.o.oid}/{self.o.name}', REMOTE_ADDR='197.255.9.9')
            toks.append(N.check_ticket(r['Location'].split('t=')[1], 'serve', self.o.oid)['i'])
        with mock.patch.object(N, 'PAID_COPIES_PER_DAY', 2):
            self.sync(self.a, served={t: self.o.size for t in toks})
        self.assertEqual(CdnDay.objects.get(node=self.a.node).customer_bytes, 2 * self.o.size)
        self.assertEqual(sum(CdnTicket.objects.filter(kind='serve').values_list('bytes', flat=True)), 2 * self.o.size,
                         'what a partner is billed is what the box was paid for')

    def test_taptap_as_origin_serves_ranges_with_a_ticket_only(self):
        tok, _ = N.ticket('origin', self.o, row=False)
        r = self.client.get(f'/cdn/origin/{self.o.pk}/{self.o.name}?t={tok}', HTTP_RANGE=f'bytes={C.CHUNK}-')
        self.assertEqual(r.status_code, 206)
        body = b''.join(r.streaming_content)
        with self.o.file.open('rb') as f:
            self.assertEqual(body, f.read()[C.CHUNK:])
        self.assertEqual(self.client.get(f'/cdn/origin/{self.o.pk}/{self.o.name}').status_code, 404)


class ReceiptTests(Base):
    def test_box_to_box_is_paid_on_the_receiving_boxs_signature(self):
        o = self.ready(data_of(C.CHUNK * 2))
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', ip='197.255.1.2', node=dict())
        b = self.box('EHS-BBBB-BBBB-BBBB-BBBB', ip='197.255.1.3', node=dict())
        CdnReplica.objects.create(node=a.node, obj=o, state='ready')
        src = N.sources(o, b.node)[0]
        tid = N.check_ticket(src['ticket'], 'fill', o.oid)['i']
        claims = {'k': 'rcpt', 'i': tid, 'f': a.aid, 't': b.aid, 'o': o.oid, 'b': o.size}
        forged = Box(b.aid).receipt(claims)
        self.sync(a, receipts=[forged])
        self.assertEqual(CdnDay.objects.get(node=a.node).peer_bytes, 0, 'a receipt B did not sign counts nothing')
        good = b.receipt(claims)
        self.sync(a, receipts=[good])
        self.sync(b, receipts=[good])
        self.assertEqual(CdnDay.objects.get(node=a.node).peer_bytes, o.size, 'once, whoever brings it')
        self.assertEqual(CdnDay.objects.get(node=b.node).fill_bytes, o.size)


class PayTests(Base):
    def days(self, node, month, gb, syncs_per_day=N.SYNCS_PER_DAY):
        last = (month.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        d = month
        while d <= last:
            CdnDay.objects.create(node=node, day=d, syncs=syncs_per_day,
                                  customer_bytes=int(gb * N.GB / (last.day)) if d != last else
                                  int(gb * N.GB) - int(gb * N.GB / last.day) * (last.day - 1))
            d += timedelta(days=1)

    def test_paid_by_tier_when_there_most_of_the_month(self):
        month = date(2026, 11, 1)
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', node=dict(payout='credit'))
        b = self.box('EHS-BBBB-BBBB-BBBB-BBBB', node=dict(payout='wave', wave_number='+2207001234'))
        c = self.box('EHS-CCCC-CCCC-CCCC-CCCC', node=dict())
        self.days(a.node, month, 63)                       # tier 50 GB → 750
        self.days(b.node, month, 220, syncs_per_day=N.SYNCS_PER_DAY // 2)   # there half the month
        self.days(c.node, month, 4)
        made = {p.node_id: p for p in P.close_month(month)}
        self.assertEqual((made[a.node.pk].tier_gb, made[a.node.pk].fee, made[a.node.pk].status), (50, Decimal('750'), 'pending'))
        self.assertEqual(made[b.node.pk].status, 'skipped')
        self.assertIn('50 % of the month', made[b.node.pk].note)
        self.assertEqual(made[c.node.pk].status, 'skipped')
        self.assertEqual(P.close_month(month), [], 'a month closes once')
        admin = User.objects.create_superuser('boss', 'b@t.t', 'pw')
        self.assertIn('750', P.approve(made[a.node.pk], admin))
        a.node.refresh_from_db()
        self.assertEqual(a.node.credit, Decimal('750'))

    def test_wave_goes_through_taptaps_payouts_when_the_box_has_a_business(self):
        from core.models import Business
        biz = Business.objects.create(user=User.objects.create_user('kunda'), business_name='Kunda Net',
                                      owner_name='Awa', phone='+2207001234', trial_ends_at=timezone.now())
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', node=dict(payout='wave', wave_number='+2207001234'))
        EhsBox.objects.filter(pk=a.ehs.pk).update(business=biz)
        p = CdnPayout.objects.create(node=a.node, month=date(2026, 11, 1), fee=Decimal('1500'), method='wave')
        with mock.patch('core.market_wave.send_payout') as send:
            with self.captureOnCommitCallbacks(execute=True):
                msg = P.approve(p, User.objects.create_superuser('boss', 'b@t.t', 'pw'))
        p.refresh_from_db()
        self.assertEqual(p.status, 'sent')
        self.assertEqual((p.market_payout.mobile, p.market_payout.amount, p.market_payout.reason),
                         ('+2207001234', Decimal('1500'), 'TapTap CDN'))
        send.assert_called_once_with(p.market_payout.pk)
        self.assertIn('Sent by Wave', msg)

    def test_credit_pays_the_boxs_module_orders(self):
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', node=dict(payout='credit', credit=Decimal('900')))
        m = EhsModule.objects.create(key='vault', label='Backups', access='paid', monthly=Decimal('500'))
        o1 = EhsModuleOrder.objects.create(ref='R1', box=a.ehs, module=m, amount=Decimal('500'), method='qmoney')
        o2 = EhsModuleOrder.objects.create(ref='R2', box=a.ehs, module=m, amount=Decimal('500'), method='qmoney')
        N.pay_orders_with_credit(a.ehs, [o1, o2])
        o1.refresh_from_db()
        o2.refresh_from_db()
        a.node.refresh_from_db()
        self.assertEqual((o1.status, o1.method), ('paid', 'cdn'))
        self.assertEqual(o2.status, 'pending', 'not enough credit left for the second')
        self.assertEqual(a.node.credit, Decimal('400'))

    def test_the_box_sees_its_month_so_far(self):
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', node=dict())
        CdnDay.objects.create(node=a.node, day=timezone.localdate(), syncs=999, customer_bytes=12 * N.GB,
                              peer_bytes=3 * N.GB)
        m = self.sync(a).json()['node']['month']
        self.assertEqual((m['gb'], m['customers_gb'], m['boxes_gb']), (15.0, 12.0, 3.0))
        self.assertEqual(m['tier'], {'gb': 10, 'fee': 250})
        self.assertEqual(m['next'], {'gb': 50, 'fee': 750})


class PaySwitchTests(PayTests):
    """TapTap decides whether boxes are paid — all of them, or box by box — and nothing delivered is lost."""

    def test_payments_off_counts_every_month_and_any_of_it_can_be_paid_later(self):
        st = CdnSettings.get()
        st.pay_on, st.unpaid_note = False, 'The CDN is in its free first month — your deliveries are counted.'
        st.save()
        month = date(2026, 11, 1)
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', node=dict(payout='credit'))
        self.days(a.node, month, 63)
        p = P.close_month(month)[0]
        self.assertEqual((p.status, p.fee, p.tier_gb), ('unpaid', Decimal('750'), 50), 'what it would earn, kept')
        self.assertIn('free first month', p.note)
        CdnDay.objects.create(node=a.node, day=timezone.localdate(), syncs=999, customer_bytes=12 * N.GB)
        m = self.sync(a).json()['node']['month']
        self.assertEqual((m['paid'], m['why']), (False, st.unpaid_note), 'the box tells its owner')
        admin = User.objects.create_superuser('boss', 'b@t.t', 'pw')
        self.assertIn('750', P.pay_anyway(p, admin))
        a.node.refresh_from_db()
        self.assertEqual(a.node.credit, Decimal('750'))
        self.assertEqual(P.pay_anyway(p, admin), 'Nothing to pay.', 'paid once')

    def test_box_by_box_always_never_and_a_bonus(self):
        month = date(2026, 11, 1)
        own = self.box('EHS-OOOO-OOOO-OOOO-OOOO', node=dict(pay_mode='off', pay_note="TapTap's own box"))
        far = self.box('EHS-FFFF-FFFF-FFFF-FFFF', node=dict(pay_mode='on', bonus_pct=20))
        usual = self.box('EHS-UUUU-UUUU-UUUU-UUUU', node=dict())
        for b in (own, far, usual):
            self.days(b.node, month, 63)
        st = CdnSettings.get()
        st.pay_on = False
        st.save()
        made = {p.node_id: p for p in P.close_month(month)}
        self.assertEqual((made[own.node.pk].status, made[own.node.pk].note), ('unpaid', "TapTap's own box"))
        self.assertEqual((made[far.node.pk].status, made[far.node.pk].fee), ('pending', Decimal('900.00')),
                         'always paid, with its 20 % — even while payments are off')
        self.assertIn('+ 20 %', made[far.node.pk].note)
        self.assertEqual(made[usual.node.pk].status, 'unpaid')
        CdnPayout.objects.all().delete()
        st.pay_on, st.pay_from = True, date(2026, 12, 1)
        st.save()
        made = {p.node_id: p for p in P.close_month(month)}
        self.assertEqual(made[usual.node.pk].status, 'unpaid', 'before the first paid month')
        self.assertIn('December 2026', made[usual.node.pk].note)
        self.assertEqual(made[own.node.pk].status, 'unpaid', 'never paid stays never paid')

    def test_the_staff_page_switches_payments_and_pays_a_month_later(self):
        admin = User.objects.create_superuser('boss', 'b@t.t', 'pw')
        self.client.force_login(admin)
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', node=dict(payout='credit'))
        r = self.client.post('/platform/boxes/cdn/?t=settings', {'action': 'payments', 'unpaid_note': 'Free trial'},
                             follow=True)
        self.assertContains(r, 'Payments are off')
        self.assertContains(r, 'Payments for the CDN are off.')
        st = CdnSettings.get()
        self.assertEqual((st.pay_on, st.unpaid_note), (False, 'Free trial'))
        self.days(a.node, date(2026, 11, 1), 63)
        P.close_month(date(2026, 11, 1))
        r = self.client.post('/platform/boxes/cdn/?t=settings', {'action': 'payments', 'pay_on': 'on'}, follow=True)
        self.assertContains(r, '1 month counted while payments were off (750.00 GMD) can be paid from Payouts')
        r = self.client.get('/platform/boxes/cdn/?t=payouts')
        self.assertContains(r, 'Pay November 2026')
        self.assertContains(r, 'Counted, not paid')
        self.client.post('/platform/boxes/cdn/?t=payouts', {'action': 'pay_unpaid', 'month': '2026-11'})
        a.node.refresh_from_db()
        self.assertEqual(a.node.credit, Decimal('750'))
        self.client.post('/platform/boxes/cdn/?t=boxes', {'action': 'node_pay', 'id': a.node.pk, 'pay_mode': 'off',
                                                           'bonus_pct': '15', 'pay_note': 'Test box'})
        a.node.refresh_from_db()
        self.assertEqual((a.node.pay_mode, a.node.bonus_pct, a.node.pay_note), ('off', 15, 'Test box'))
        r = self.client.get('/platform/boxes/cdn/?t=boxes')
        self.assertContains(r, 'not paid')
        self.assertContains(r, '+15 %')
        staff = User.objects.create_user('staff', 's@t.t', 'pw', is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.post('/platform/boxes/cdn/?t=boxes', {'action': 'node_pay', 'id': a.node.pk,
                                                                           'pay_mode': 'on'}).status_code, 403)

    def test_a_box_says_which_disks_it_lends(self):
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA')
        self.sync(a, node={'disks': [{'gb': 100, 'ssd': True, 'mbps': 480, 'status': 'ok', 'role': 'hot'},
                                     {'gb': 900, 'ssd': 'yes', 'mbps': 'x', 'status': 'ok' * 20}, 'junk']})
        self.assertEqual(CdnNode.objects.get(box=a.ehs).disks,
                         [{'gb': 100, 'ssd': True, 'mbps': 480, 'status': 'ok', 'role': 'hot'},
                          {'gb': 900, 'ssd': None, 'mbps': 0, 'status': 'okokokokok', 'role': ''}])


class PartnerTests(Base):
    def test_a_partner_publishes_and_sees_what_it_owes(self):
        from core.cdn_api import new_partner_key
        p = CdnProvider.objects.create(name='Afrika Films', role='publisher', price_per_gb=Decimal('20'))
        key = new_partner_key(p)
        org = Origin({'/films/ep1.mp4': data_of(2 * C.CHUNK + 1, 9)})
        self.addCleanup(org.close)
        r = self.client.post('/api/cdn/v1/partner/objects', json.dumps({'url': org.base + '/films/ep1.mp4', 'regions': ['GM'],
                                                                      'days': 30}),
                             content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {key}')
        self.assertEqual(r.status_code, 201, r.content)
        o = CdnObject.objects.get(pk=r.json()['object']['id'])
        self.assertEqual((o.kind, o.provider, o.regions, o.name), ('partner', p, ['GM'], 'ep1.mp4'))
        with mock.patch.object(N, 'ALLOW_PRIVATE', False):
            N.housekeeping()
        o.refresh_from_db()
        self.assertEqual(o.status, 'failed', "a partner's address inside a private network is never fetched")
        self.assertIn('not on the internet', o.error)
        CdnObject.objects.filter(pk=o.pk).update(status='new', error='')
        with mock.patch.object(N, 'ALLOW_PRIVATE', True):     # the test partner is on 127.0.0.1
            N.housekeeping()
        o.refresh_from_db()
        self.assertEqual(o.status, 'ready')
        self.assertEqual(self.client.get('/api/cdn/v1/partner/objects', HTTP_AUTHORIZATION='Bearer nope').status_code, 401)
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', node=dict())
        tok, tid = N.ticket('serve', o, a.node)
        N.count_served(a.node, {tid: o.size})
        u = self.client.get('/api/cdn/v1/partner/usage', HTTP_AUTHORIZATION=f'Bearer {key}').json()
        self.assertEqual(Decimal(u['amount']), (Decimal(o.size) / N.GB * 20).quantize(Decimal('0.01')))
        self.assertEqual(CdnDay.objects.get(node=a.node).partner_bytes, o.size)


class SeedTests(Base):
    def test_a_new_file_crosses_the_internet_once_per_town_then_goes_box_to_box(self):
        o = self.ready(data_of(C.CHUNK * 3, 6), priority=60)
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', ip='197.255.1.1')
        b = self.box('EHS-BBBB-BBBB-BBBB-BBBB', ip='197.255.1.2')
        c = self.box('EHS-CCCC-CCCC-CCCC-CCCC', ip='197.255.1.3')
        dakar = self.box('EHS-DDDD-DDDD-DDDD-DDDD', city='Dakar', isp='Orange', cc='SN', ip='41.82.0.1')
        fetch = self.sync(a).json()['plan']['fetch']
        self.assertEqual([f['manifest']['oid'] for f in fetch], [o.oid], 'the first box of the town brings it')
        self.assertEqual(fetch[0]['sources'][0]['kind'], 'taptap')
        self.assertEqual(self.sync(b).json()['plan']['fetch'], [], 'the next waits for it')
        self.assertEqual(self.sync(c).json()['plan']['fetch'], [])
        self.assertEqual(len(self.sync(dakar).json()['plan']['fetch']), 1, 'another town has its own seed')
        CdnReplica.objects.filter(obj=o, node__box=dakar.ehs).delete()      # as if dakar's sync had not been seen yet
        self.assertEqual(self.sync(dakar).json()['plan']['fetch'][0]['manifest']['oid'], o.oid, 'the seed stays the seed')
        dakar2 = self.box('EHS-EEEE-EEEE-EEEE-EEEE', city='Dakar', isp='Orange', cc='SN', ip='41.82.0.2')
        CdnReplica.objects.filter(obj=o, node__box=dakar.ehs).delete()
        self.assertEqual(self.sync(dakar2).json()['plan']['fetch'], [],
                         "two boxes syncing at the same moment: the town's claim makes only one the seed")
        self.sync(a, filling={o.oid: 2})
        self.assertEqual(self.sync(b).json()['plan']['fetch'], [], 'still on its way')
        self.sync(a, have=[o.oid])
        fetch = self.sync(b).json()['plan']['fetch']
        self.assertEqual(fetch[0]['sources'][0]['aid'], a.aid, 'now from the box in town')
        self.assertEqual(fetch[0]['sources'][-1]['kind'], 'taptap', 'the origin only stands in')
        self.assertEqual(len(self.sync(c).json()['plan']['fetch']), 1, 'every box of the town may fetch it now')

    def test_a_seed_that_cannot_help_or_takes_too_long_holds_no_one_back(self):
        o = self.ready(data_of(C.CHUNK * 2, 7), priority=60)
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', ip='197.255.1.1')
        b = self.box('EHS-BBBB-BBBB-BBBB-BBBB', ip='197.255.1.2')
        self.sync(a, node={'reachable': False})                     # behind its operator's NAT: fills only itself
        self.assertEqual(len(self.sync(b).json()['plan']['fetch']), 1)
        CdnReplica.objects.filter(obj=o).delete()
        self.sync(a)
        CdnReplica.objects.filter(obj=o, node__box=a.ehs).update(started_at=timezone.now() - N.SEED_WAIT - timedelta(minutes=1))
        self.assertEqual(len(self.sync(b).json()['plan']['fetch']), 1, 'a seed this slow no longer counts')


class ReleaseTests(Base):
    def test_every_approved_release_is_on_the_cdn_and_the_updater_can_check_it(self):
        from core.models_fleet import EhsRelease
        sha = 'c' * 40
        EhsRelease.objects.create(sha=sha, status='approved', approved_at=timezone.now())
        archive = data_of(C.CHUNK + 99, 7)
        org = Origin({f'/bfoon/EasyHotSpot_Network/tar.gz/{sha}': archive})
        self.addCleanup(org.close)
        N.ensure_releases()
        o = CdnObject.objects.get(kind='release')
        self.assertEqual((o.priority, o.version), (100, sha))
        o.origin = org.base + f'/bfoon/EasyHotSpot_Network/tar.gz/{sha}'
        o.save()
        N.fingerprint(o)
        self.assertTrue(o.file, 'kept by TapTap: the origin for the boxes, with ranges')
        r = self.client.get(f'/api/cdn/v1/release/{sha[:10]}').json()
        self.assertEqual((r['sha256'], r['size']), (hashlib.sha256(archive).hexdigest(), len(archive)))
        self.assertEqual(self.client.get('/api/cdn/v1/release/' + 'd' * 40).status_code, 404)


class PageTests(Base):
    def test_every_tab_for_superusers_money_for_them_only(self):
        admin = User.objects.create_superuser('boss', 'b@t.t', 'pw')
        self.client.force_login(admin)
        o = self.ready(data_of(C.CHUNK))
        a = self.box('EHS-AAAA-AAAA-AAAA-AAAA', node=dict())
        CdnReplica.objects.create(node=a.node, obj=o, state='ready')
        b = self.box('EHS-BBBB-BBBB-BBBB-BBBB', ip='197.255.1.3', node=dict())
        for t in ('overview', 'boxes', 'files', 'public', 'payouts', 'partners', 'settings'):
            r = self.client.get(f'/platform/boxes/cdn/?t={t}')
            self.assertEqual(r.status_code, 200, t)
        r = self.client.get(f'/platform/boxes/cdn/?t=overview&obj={o.pk}&node={b.node.pk}')
        self.assertContains(r, f'Box {a.aid}')
        self.assertEqual(CdnTicket.objects.count(), 0, 'the route tester makes no tickets')
        r = self.client.post('/platform/boxes/cdn/?t=settings', {'action': 'settings', 'tiers': '5 100\n100 2000',
                                                                 'currency': 'gmd', 'availability': '85',
                                                                 'min_space_gb': '10', 'customer_cap': '1.2'})
        self.assertEqual(CdnSettings.get().tiers, [{'gb': 5, 'fee': 100}, {'gb': 100, 'fee': 2000}])
        r = self.client.post('/platform/boxes/cdn/?t=files', {'action': 'publish', 'file': SimpleUploadedFile('a.apk', b'x' * 50),
                                                              'priority': '100'}, follow=True)
        self.assertContains(r, 'is in the CDN')
        self.assertEqual(CdnObject.objects.filter(name='a.apk', status='new').count(), 1)
