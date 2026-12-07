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
