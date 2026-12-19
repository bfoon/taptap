"""EasyHotSpot Link relay on TapTap: boxes get stable UDP port pairs with their TapTap token."""
import asyncio
import json
import os
import struct
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from core import agent as link
from core.ehs_relay import Relay
from core.models import Business, Router, LinkRelayPair

ENV = {'TAPTAP_RELAY_ENABLED': '1', 'TAPTAP_RELAY_HOST': 'relay.taptap.test', 'TAPTAP_RELAY_PORTS': '41000-41010'}


@mock.patch.dict(os.environ, ENV)
class LinkRelayTests(TestCase):
    def setUp(self):
        u = User.objects.create_user('awa@example.com', 'awa@example.com', 'S3cure-pass!')
        biz = Business.objects.create(user=u, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=biz, name='Box', ip_address='0.0.0.0')
        self.token, _ = link.new_token(self.router)

    def post(self, path, data, token=None):
        return self.client.post('/api/appliance/v1/link-relay/' + path, json.dumps(data), content_type='application/json',
                                HTTP_AUTHORIZATION=f'Bearer {token or self.token}')

    def test_alloc_is_stable_and_needs_the_token(self):
        self.assertEqual(self.post('alloc', {'device': 'phone-1'}, token='ttl_wrong').status_code, 401)
        a = self.post('alloc', {'device': 'phone-1'}).json()
        self.assertEqual((a['host'], a['phone_port'], a['box_port']), ('relay.taptap.test', 41000, 41001))
        self.assertEqual(self.post('alloc', {'device': 'phone-1'}).json()['phone_port'], 41000)
        self.assertEqual(self.post('alloc', {'device': 'phone-2'}).json()['phone_port'], 41002)
        self.assertEqual(self.post('health', {}).json()['pairs'], 2)
        self.assertTrue(self.post('release', {'device': 'phone-1'}).json()['released'])
        self.assertEqual(LinkRelayPair.objects.count(), 1)

    def test_health_says_what_the_relay_has_seen(self):
        """So the box can tell its owner why a phone does not connect: the program down, the box not keeping its
        side open, or the phone never arriving."""
        from core.models import LinkRelayStatus
        self.post('alloc', {'device': 'phone-7'})
        h = self.post('health', {}).json()
        self.assertFalse(h['program']['running'])                                  # never reported
        self.assertEqual(h['detail'][0]['device'], 'phone-7')
        self.assertEqual((h['detail'][0]['box_seen'], h['detail'][0]['phone_seen']), ('', ''))
        LinkRelayStatus.objects.update_or_create(pk=1, defaults={'heartbeat_at': timezone.now(), 'ports': '41000-41999'})
        LinkRelayPair.objects.update(box_seen='179.64.95.180:51821', bytes_to_phone=148)
        h = self.post('health', {}).json()
        self.assertTrue(h['program']['running'])
        self.assertEqual(h['detail'][0]['box_seen'], '179.64.95.180:51821')

    def test_a_box_without_a_working_token_proves_itself_with_its_fleet_key(self):
        """TapTap K, 18 Dec 2026: the MikroTik's own TapTap script claimed the router, the box's Link token was
        cancelled, and its phone app could not get relay ports — the box's signed fleet identity is enough."""
        import time
        from core.models_appliance import ApplianceClaim
        from core.models_fleet import EhsBox
        from core.tests.test_ehs_fleet import AID, Box
        box = Box()

        def signed(path, device='phone-7', key=box, **over):
            body = {'device': device, 'aid': AID, 'pub': box.pub, 'ts': int(time.time()), **over}
            raw = key.raw(body)
            return self.client.post('/api/appliance/v1/link-relay/' + path, raw, content_type='application/json',
                                    HTTP_X_EHS_SIGNATURE=key.sign(raw), HTTP_AUTHORIZATION='Bearer ttl_cancelled')
        self.assertEqual(signed('alloc').json()['code'], 'unknown_box')            # never checked in
        ehs = EhsBox.objects.create(appliance_id=AID, pub=box.pub, last_seen=timezone.now())
        self.assertEqual(signed('alloc').json()['code'], 'unclaimed')              # nobody's box: no ports
        ApplianceClaim.objects.create(appliance_id=AID, business=self.router.business, router=self.router)
        a = signed('alloc').json()
        self.assertEqual((a['host'], a['phone_port'], a['box_port']), ('relay.taptap.test', 41000, 41001))
        self.assertEqual(LinkRelayPair.objects.get().router, self.router)
        self.assertEqual(signed('alloc', key=Box()).status_code, 403)              # another key: refused
        self.assertEqual(signed('alloc', ts=1).json()['code'], 'clock')            # an old request replayed
        self.assertEqual(signed('health').json()['pairs'], 1)
        self.assertTrue(signed('release').json()['released'])
        ApplianceClaim.objects.all().delete()
        EhsBox.objects.filter(pk=ehs.pk).update(router=self.router)                # linked through its old token
        self.assertEqual(signed('alloc').status_code, 200)

    def test_off_unless_enabled(self):
        with mock.patch.dict(os.environ, {'TAPTAP_RELAY_ENABLED': '0'}):
            self.assertEqual(self.post('alloc', {'device': 'phone-1'}).status_code, 503)

    def test_relay_copies_only_wireguard(self):
        hs = struct.pack('<I', 1) + b'\x11' * 144

        async def run():
            relay = Relay('127.0.0.1', (41100, 41110))
            await relay.sync({'1': (41100, 41101)})
            loop = asyncio.get_running_loop()
            got = []

            class P(asyncio.DatagramProtocol):
                def datagram_received(self, d, a):
                    got.append(d)
            box, _ = await loop.create_datagram_endpoint(P, local_addr=('127.0.0.1', 0))
            phone, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=('127.0.0.1', 0))
            box.sendto(struct.pack('<I', 4) + b'\0' * 28, ('127.0.0.1', 41101))
            await asyncio.sleep(0.05)
            phone.sendto(b'not wireguard' * 20, ('127.0.0.1', 41100))
            phone.sendto(hs, ('127.0.0.1', 41100))
            await asyncio.sleep(0.1)
            self.assertEqual(got, [hs])
            box.close()
            phone.close()
            await relay.sync({})
            self.assertEqual(relay.pairs, {})
        asyncio.run(run())
