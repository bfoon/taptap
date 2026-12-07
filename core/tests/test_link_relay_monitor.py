from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from unittest import mock

from core.management.commands.run_link_relay import _save
from core.models import Business, LinkRelayPair, LinkRelayStatus, Router


@override_settings(SECURE_SSL_REDIRECT=False)
class LinkRelayMonitorTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_superuser('staff', 'staff@example.com', 'pw')
        owner = User.objects.create_user('owner', 'o@example.com', 'pw')
        biz = Business.objects.create(user=owner, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=biz, name='Office box', ip_address='10.0.0.1')
        self.pair = LinkRelayPair.objects.create(router=self.router, device='phone-1', phone_port=40000, box_port=40001)
        self.client.force_login(self.staff)

    def test_relay_loop_writes_heartbeat_and_counters(self):
        _save({str(self.pair.pk): {'rx': 1500, 'tx': 900, 'dropped': 3, 'moved': True,
                                   'phone': '41.223.1.9:51515', 'box': '197.255.3.4:51821'}},
              {'started_at': timezone.now(), 'ports': '40000-40999', 'kbps': 20000, 'pairs_open': 1,
               'bind_errors': [], 'bytes_total': 2400, 'dropped_total': 3})
        self.pair.refresh_from_db()
        self.assertEqual((self.pair.bytes_to_box, self.pair.dropped, self.pair.phone_seen), (1500, 3, '41.223.1.9:51515'))
        self.assertIsNotNone(self.pair.last_traffic_at)
        self.assertEqual(LinkRelayStatus.get().pairs_open, 1)

    @mock.patch.dict('os.environ', {'TAPTAP_RELAY_ENABLED': '1', 'TAPTAP_RELAY_HOST': '203.0.113.10'})
    def test_page_and_api(self):
        LinkRelayStatus.objects.create(pk=1, heartbeat_at=timezone.now(), pairs_open=1, ports='40000-40999')
        LinkRelayPair.objects.filter(pk=self.pair.pk).update(last_traffic_at=timezone.now())
        self.assertContains(self.client.get('/platform/link-relay/'), 'Link relay')
        d = self.client.get('/platform/link-relay/api/').json()
        self.assertEqual(d['health'], 'ok')
        self.assertEqual(d['counts']['live'], 1)
        self.assertEqual(d['pairs'][0]['business'], 'Kunda Net')

    @mock.patch.dict('os.environ', {'TAPTAP_RELAY_ENABLED': '1', 'TAPTAP_RELAY_HOST': '203.0.113.10'})
    def test_stale_heartbeat_is_reported(self):
        LinkRelayStatus.objects.create(pk=1, heartbeat_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(self.client.get('/platform/link-relay/api/').json()['health'], 'stale')

    def test_release_and_staff_only(self):
        self.client.post(f'/platform/link-relay/{self.pair.pk}/release/')
        self.assertFalse(LinkRelayPair.objects.exists())
        self.client.logout()
        self.client.force_login(User.objects.get(username='owner'))
        self.assertEqual(self.client.get('/platform/link-relay/api/').status_code, 403)
