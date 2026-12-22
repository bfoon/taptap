"""How update traffic travelled (TapTap K, 21 Dec 2026: 46.8 GB of "Google Play & Android" on two Starlinks): plain web
is what an EasyHotSpot box's update cache can keep, secure web and QUIC are not — Google Play and App Store apps come
encrypted. The router's connection table gives protocol and port, so TapTap counts each way."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.cdn_report import cdns, updates
from core.models import AppUsage, Business, DeviceAppUsage, Router
from core.traffic import ingest_connections, transport

DNS = {'142.250.1.1': 'r3---sn-4g5e6nsz.gvt1.com', '142.250.1.2': 'redirector.gvt1.com',
       '17.253.1.1': 'appldnld.apple.com'}
MB = 1 << 20


def conn(cid, proto, dst, down, up=1000):
    return {'.id': cid, 'src-address': '10.5.50.11:5000', 'dst-address': dst, 'protocol': proto,
            'orig-bytes': str(up), 'repl-bytes': str(down)}


class UpdateTransportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user('owner@x.gm', 'owner@x.gm', 'pw-123456')
        self.biz = Business.objects.create(user=self.owner, business_name='Kerr Sering', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=self.biz, name='TapTap K', ip_address='10.0.0.1', username='a',
                                            password='p')
        now = timezone.now()
        ingest_connections(self.router, [conn('*0', 'tcp', '1.1.1.1:443', 5000)], DNS, now)      # the baseline
        ingest_connections(self.router, [
            conn('*1', 'tcp', '142.250.1.1:443', 9 * MB),                     # a Play Store app: secure web
            conn('*2', 'udp', '142.250.1.1:443', 6 * MB),                     # …and over QUIC
            conn('*3', 'tcp', '142.250.1.2:80', 1 * MB),                      # Chrome over plain web
            conn('*4', 'tcp', '17.253.1.1:80', 2 * MB),                       # an iPhone update over plain web
        ], DNS, now + timedelta(minutes=1))

    def test_each_way_is_counted(self):
        self.assertEqual((transport('tcp', 80), transport('tcp', 443), transport('udp', 443), transport('udp', 53)),
                         (0, 1, 2, None))
        g = AppUsage.objects.get(router=self.router, app='Google Play & Android')
        self.assertEqual((g.plain, g.secure, g.quic), (1 * MB + 1000, 9 * MB + 1000, 6 * MB + 1000))
        a = AppUsage.objects.get(router=self.router, app='Apple updates & iCloud')
        self.assertEqual((a.plain, a.secure, a.quic), (2 * MB + 1000, 0, 0))
        d = DeviceAppUsage.objects.get(router=self.router, app='Google Play & Android')
        self.assertEqual(d.plain + d.secure + d.quic, g.plain + g.secure + g.quic)

    def test_what_a_cache_could_keep(self):
        qs = AppUsage.objects.filter(router=self.router)
        u = updates(qs)
        self.assertEqual(u['plain'], 3 * MB + 2000)
        self.assertEqual(u['secure'] + u['quic'], 15 * MB + 2000)
        self.assertEqual(u['measured'], u['bytes'])
        self.assertEqual(u['apps'][0]['name'], 'Google Play & Android')
        google = next(c for c in cdns(qs) if c['name'] == 'Google Cloud CDN')
        self.assertEqual((google['plain'], google['quic']), (1 * MB + 1000, 6 * MB + 1000))
        self.assertEqual(google['services'][0]['secure'], 9 * MB + 1000)

    def test_hours_before_it_was_counted_are_not_guessed(self):
        AppUsage.objects.all().delete()
        AppUsage.objects.create(business=self.biz, router=self.router, hour=timezone.now(), app='Google Play & Android',
                                category='Updates & downloads', domain='gvt1.com', via='Google Cloud CDN', download=40 * MB)
        u = updates(AppUsage.objects.all())
        self.assertEqual((u['bytes'], u['measured'], u['plain']), (40 * MB, 0, 0))

    def test_the_traffic_page_gets_it(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse('traffic_cdn') + '?period=24h')
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d['updates']['plain'], 3 * MB + 2000)
        self.assertIn('plain', d['cdns'][0])
