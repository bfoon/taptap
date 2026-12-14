"""EasyHotSpot modules, subscriptions and approved updates (core/ehs_store.py): the catalogue fills itself from the
boxes, paid modules are ordered on the box and paid with Wave (webhook) or by hand (staff confirm), the relay refuses an
unpaid box, and boxes install only releases TapTap approved — ring by ring, paused by itself when installs fail."""
import hashlib
import hmac
import io
import json
import os
import time
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import ehs_fleet as F
from core import ehs_store as S
from core.models import Business, Router
from core.models_fleet import EhsBox, EhsModule, EhsModuleOrder, EhsRelease, EhsReleaseReport
from core.tests.test_ehs_fleet import AID, CACHE, GAMBIA, HEAD, Box

MODS = [{'key': 'hotspot', 'label': 'Hotspot & vouchers', 'icon': 'bi-wifi', 'desc': 'Captive portal.', 'on': True},
        {'key': 'cctv', 'label': 'CCTV & video recorder', 'icon': 'bi-camera-video', 'on': True},
        {'key': 'link', 'label': 'Phone app & secure tunnel', 'icon': 'bi-phone', 'on': True},
        {'key': 'team', 'label': 'Boxes together', 'icon': 'bi-diagram-2', 'on': False}]


def commit(sha, title, minutes_ago):
    when = (timezone.now() - timedelta(minutes=minutes_ago)).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {'sha': sha, 'commit': {'message': title, 'committer': {'date': when}, 'author': {'name': 'bfoon'}}}


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.box = Box()
        mock.patch.object(F, 'newest', return_value=HEAD).start()
        mock.patch.object(F, 'PER_MINUTE', 1000).start()
        mock.patch.dict(os.environ, {'IP_GEO_ONLINE': '0', 'GEOIP_CITY_DB': '', 'IPINFO_TOKEN': ''}).start()
        self.boss = User.objects.create_superuser('boss', 'boss@taptap.test', 'S3cure-pass!')

    def tearDown(self):
        mock.patch.stopall()

    def checkin(self, box=None, **kw):
        box = box or self.box
        kw.setdefault('mods', MODS)
        raw = box.raw(box.body(**kw))
        r = self.client.post('/api/fleet/v1/checkin', raw, content_type='application/json',
                             HTTP_X_EHS_SIGNATURE=box.sign(raw), REMOTE_ADDR=GAMBIA)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def paid(self, key, **kw):
        m = EhsModule.objects.get(key=key)
        for k, v in dict({'access': 'paid', 'monthly': Decimal('500'), 'yearly': Decimal('5000'),
                          'paid_since': timezone.now()}, **kw).items():
            setattr(m, k, v)
        m.save()
        return m


@override_settings(CACHES=CACHE, SITE_URL='https://taptap.test')
class ModuleTests(Base):
    def test_modules_join_the_catalogue_as_included_and_run(self):
        d = self.checkin()
        keys = set(EhsModule.objects.values_list('key', flat=True))
        self.assertTrue({'hotspot', 'cctv', 'link', 'team', 'shell_tools', 'shell_root'} <= keys)
        lic = d['license']
        self.assertEqual(lic['modules']['cctv']['state'], 'on')            # included: nothing changes for anyone
        self.assertTrue(lic['modules']['cctv']['use'] and lic['modules']['link']['relay'])
        self.assertEqual(lic['shell'], 'basic')                            # the terminal levels are sold
        self.assertEqual(lic['modules']['shell_root']['access'], 'paid')
        b = EhsBox.objects.get()
        self.assertEqual(b.modules_on, ['cctv', 'hotspot', 'link'])
        self.assertIn('cctv', b.first_used)
        self.assertTrue(EhsModule.objects.get(key='link').uses_relay)

    def test_a_paid_module_ordered_paid_by_hand_and_confirmed(self):
        self.checkin()
        self.paid('cctv', free_until=None)
        lic = self.checkin()['license']['modules']['cctv']
        self.assertEqual((lic['state'], lic['use']), ('unpaid', False))       # locked
        self.assertEqual(lic['price'], {'month': '500', 'year': '5000', 'currency': 'GMD'})
        d = self.checkin(orders=[{'id': 'o-1', 'module': 'cctv', 'period': 'month', 'method': 'qmoney',
                                  'reference': 'QM-778', 'amount': '1', 'by': 'admin'}])
        o = EhsModuleOrder.objects.get()
        self.assertEqual((o.status, o.amount, o.currency, o.reference), ('pending', Decimal('500'), 'GMD', 'QM-778'))
        self.assertEqual(d['orders'][0]['status'], 'pending')
        self.assertEqual(d['next'], 60)                                       # quick check-ins while it waits
        self.assertIn('QM-778', mail.outbox[-1].body)                         # the team is told
        self.checkin(orders=[{'id': 'o-1', 'module': 'cctv', 'period': 'month', 'method': 'qmoney'}])
        self.assertEqual(EhsModuleOrder.objects.count(), 1)                   # sent again: once
        self.client.force_login(self.boss)
        r = self.client.post('/platform/boxes/orders/', {'id': o.pk, 'action': 'confirm'})
        self.assertEqual(r.status_code, 302)
        lic = self.checkin()['license']['modules']['cctv']
        self.assertEqual((lic['state'], lic['use']), ('paid', True))
        until = timezone.datetime.fromisoformat(lic['until'])
        self.assertAlmostEqual((until - timezone.now()).days, 29, delta=1)
        # a year more, paid before the month ended: runs on from the end
        self.checkin(orders=[{'id': 'o-2', 'module': 'cctv', 'period': 'year', 'method': 'cash', 'reference': 'R1'}])
        o2 = EhsModuleOrder.objects.get(box_ref='o-2')
        self.assertEqual(o2.amount, Decimal('5000'))
        S.activate(o2, self.boss)
        self.assertEqual(o2.starts_at, until)
        # the month ends: grace days, then locked again
        with mock.patch('django.utils.timezone.now', return_value=o2.ends_at + timedelta(days=3)):
            e = S.entry(EhsBox.objects.get(), EhsModule.objects.get(key='cctv'), timezone.now())
        self.assertEqual((e['state'], e['use']), ('grace', True))
        with mock.patch('django.utils.timezone.now', return_value=o2.ends_at + timedelta(days=8)):
            e = S.entry(EhsBox.objects.get(), EhsModule.objects.get(key='cctv'), timezone.now())
        self.assertEqual((e['state'], e['use']), ('unpaid', False))

    def test_reject_and_cancel(self):
        self.checkin()
        self.paid('cctv')
        self.checkin(orders=[{'id': 'o-1', 'module': 'cctv', 'period': 'month', 'method': 'afrimoney'},
                             {'id': 'o-2', 'module': 'cctv', 'period': 'month', 'method': 'cash'}])
        o1, o2 = EhsModuleOrder.objects.get(box_ref='o-1'), EhsModuleOrder.objects.get(box_ref='o-2')
        self.client.force_login(self.boss)
        self.client.post('/platform/boxes/orders/', {'id': o1.pk, 'action': 'reject', 'why': 'No such payment'})
        d = self.checkin(orders=[{'id': 'o-2', 'cancel': True}])
        st = {o['id']: (o['status'], o['note']) for o in d['orders']}
        self.assertEqual(st['o-1'], ('rejected', 'No such payment'))
        self.assertEqual(st['o-2'][0], 'cancelled')
        o = self.checkin(orders=[{'id': 'o-3', 'module': 'hotspot', 'period': 'month'}])['orders'][0]
        self.assertEqual((o['id'], o['status']), ('o-3', 'rejected'))            # included: nothing to pay

    def test_a_free_trial_once(self):
        self.checkin()
        self.paid('cctv', trial_days=7)
        self.assertEqual(self.checkin()['license']['modules']['cctv']['trial'], 7)
        d = self.checkin(orders=[{'id': 't-1', 'module': 'cctv', 'period': 'trial'}])
        self.assertEqual((d['license']['modules']['cctv']['state'], d['license']['modules']['cctv']['trial']), ('trial', 0))
        d = self.checkin(orders=[{'id': 't-2', 'module': 'cctv', 'period': 'trial'}])
        self.assertEqual({o['id']: o['status'] for o in d['orders']}['t-2'], 'rejected')

    def test_earlier_users_keep_it_free_until_the_date(self):
        self.checkin()                                    # the box uses cctv before it became paid
        self.paid('cctv', free_until=timezone.now() + timedelta(days=30))
        e = self.checkin()['license']['modules']['cctv']
        self.assertEqual((e['state'], e['use']), ('on', True))
        other = Box('EHS-ZZZZ-YYYY-2345-XXXX')
        e2 = self.checkin(box=other)['license']['modules']['cctv']       # a box that starts using it now pays
        self.assertEqual(e2['state'], 'unpaid')

    def test_switches_per_box_and_terminal_levels(self):
        self.checkin()
        b = EhsBox.objects.get()
        self.client.force_login(self.boss)
        self.client.post(f'/platform/boxes/{b.pk}/', {'action': 'module', 'key': 'hotspot', 'value': 'off'})
        self.client.post(f'/platform/boxes/{b.pk}/', {'action': 'gift', 'key': 'shell_tools', 'days': '30'})
        lic = self.checkin()['license']
        self.assertEqual((lic['modules']['hotspot']['state'], lic['modules']['hotspot']['use']), ('off', False))
        self.assertEqual(lic['shell'], 'tools')
        self.client.post(f'/platform/boxes/{b.pk}/', {'action': 'module', 'key': 'shell_root', 'value': 'free'})
        self.assertEqual(self.checkin()['license']['shell'], 'root')
        self.client.post(f'/platform/boxes/{b.pk}/', {'action': 'module', 'key': 'hotspot', 'value': ''})
        self.assertEqual(self.checkin()['license']['modules']['hotspot']['state'], 'on')

    def test_the_relay_waits_for_the_subscription(self):
        biz = Business.objects.create(user=User.objects.create_user('kunda'), business_name='Kunda Net', owner_name='Awa',
                                      phone='1', trial_ends_at=timezone.now() + timedelta(days=30))
        router = Router.objects.create(business=biz, name='Kunda tower', ip_address='', connection_mode='agent')
        self.checkin()
        EhsBox.objects.update(router=router)
        self.assertEqual(S.relay_allowed(router, 'phone-1'), (True, ''))
        self.paid('link', unpaid='local')
        lic = self.checkin()['license']['modules']['link']
        self.assertEqual((lic['use'], lic['relay']), (True, False))          # works on the box, no relay
        ok, why = S.relay_allowed(router, 'phone-1')
        self.assertFalse(ok)
        self.assertIn('needs a subscription', why)
        self.assertEqual(S.relay_allowed(router, 'team-ab12cd'), (True, ''))   # Boxes together: still included
        S.gift(EhsBox.objects.get(), EhsModule.objects.get(key='link'), 30, self.boss)
        self.assertEqual(S.relay_allowed(router, 'phone-1'), (True, ''))


@override_settings(CACHES=CACHE, SITE_URL='https://taptap.test')
class WaveTests(Base):
    def setUp(self):
        super().setUp()
        from core.online_buy import WaveProvider
        for name, val in (('api_key', 'wave_sn_prod_x'), ('iso_currency', 'GMD'), ('request_signing_secret', ''),
                          ('webhook_secret', 'whsec_test')):
            mock.patch.object(WaveProvider, name, new_callable=mock.PropertyMock, return_value=val).start()

    def hook(self, ref, amount='500', currency='GMD', status='succeeded'):
        body = json.dumps({'id': 'evt_1', 'type': 'checkout.session.completed', 'data': {
            'id': 'cos-1', 'client_reference': ref, 'amount': amount, 'currency': currency,
            'payment_status': status, 'checkout_status': 'complete', 'transaction_id': 'TWAVE1'}}).encode()
        ts = str(int(time.time()))
        sig = hmac.new(b'whsec_test', ts.encode() + body, hashlib.sha256).hexdigest()
        return self.client.post('/api/online-buy/webhook/wave/', body, content_type='application/json',
                                HTTP_WAVE_SIGNATURE=f't={ts},v1={sig}')

    def test_wave_checkout_and_webhook_turn_it_on(self):
        self.checkin()
        self.paid('cctv')
        resp = mock.MagicMock()
        resp.__enter__.return_value = io.BytesIO(json.dumps({'id': 'cos-1', 'wave_launch_url': 'https://pay.wave.com/c/cos-1'}).encode())
        with mock.patch('urllib.request.urlopen', return_value=resp) as up:
            d = self.checkin(orders=[{'id': 'w-1', 'module': 'cctv', 'period': 'month', 'method': 'wave'}])
        sent = json.loads(up.call_args[0][0].data)
        self.assertEqual((sent['amount'], sent['currency'], sent['client_reference'][:5]), ('500', 'GMD', 'EHSM-'))
        o = EhsModuleOrder.objects.get()
        self.assertEqual(o.pay_url, 'https://pay.wave.com/c/cos-1')
        self.assertEqual(self.checkin()['orders'][0]['pay_url'], 'https://pay.wave.com/c/cos-1')
        self.assertEqual(self.hook(o.ref, amount='400').status_code, 200)          # too little: kept, checked by hand
        o.refresh_from_db()
        self.assertEqual(o.status, 'pending')
        self.assertIn('check by hand', o.note)
        self.assertEqual(self.hook(o.ref).json()['status'], 'paid')
        self.assertEqual(self.hook(o.ref).json()['status'], 'paid')              # Wave retries: once
        self.assertEqual(self.checkin()['license']['modules']['cctv']['state'], 'paid')
        self.assertEqual(self.client.get(f'/ehs/order/{o.ref}/').status_code, 200)
        self.assertEqual(self.hook('EHSM-NOPE00').status_code, 400)

    def test_wave_down_says_pay_another_way(self):
        self.checkin()
        self.paid('cctv')
        with mock.patch('urllib.request.urlopen', side_effect=OSError('timed out')):
            d = self.checkin(orders=[{'id': 'w-1', 'module': 'cctv', 'period': 'month', 'method': 'wave'}])
        o = EhsModuleOrder.objects.get()
        self.assertIn('Pay another way', o.note)
        self.assertEqual(o.status, 'pending')


@override_settings(CACHES=CACHE, SITE_URL='https://taptap.test')
class ReleaseTests(Base):
    A, B, C = 'a' * 40, 'c' * 40, 'd' * 40

    def test_first_sight_approves_the_baseline_then_everything_waits(self):
        S.record_commits([commit(self.A, 'Faster portal', 60)])
        a = EhsRelease.objects.get(sha=self.A)
        self.assertEqual((a.status, a.ring), ('approved', 'all'))
        S.record_commits([commit(self.B, '[hotfix] Voucher crash', 5), commit(self.A, 'Faster portal', 60)])
        b = EhsRelease.objects.get(sha=self.B)
        self.assertEqual((b.status, b.kind), ('new', 'hotfix'))
        d = self.checkin(upd={'state': 'current', 'commit': self.A, 'checked': '2026-12-14T02:00:00Z'})
        self.assertEqual(d['updates']['target']['sha'], self.A)
        self.assertEqual(d['updates']['reviewing']['sha'], self.B)
        self.assertEqual(EhsBox.objects.get().verdict, 'current')        # judged against what it may install

    def test_rings_test_then_early_then_everyone(self):
        S.record_commits([commit(self.A, 'Base', 60)])
        S.record_commits([commit(self.B, 'New hotspot pages', 5)])
        b = EhsRelease.objects.get(sha=self.B)
        tester, normal = Box('EHS-TEST-AAAA-2345-BBBB'), self.box
        self.checkin(box=tester)
        self.checkin(box=normal)
        EhsBox.objects.filter(appliance_id='EHS-TEST-AAAA-2345-BBBB').update(ring='test')
        self.client.force_login(self.boss)
        self.client.post(f'/platform/boxes/releases/{self.B}/', {'action': 'approve', 'ring': 'test', 'kind': 'update',
                                                                 'notes': 'New pages', 'early_percent': '10'})
        self.assertEqual(self.checkin(box=tester)['updates']['target']['sha'], self.B)
        self.assertEqual(self.checkin(box=normal)['updates']['target']['sha'], self.A)
        self.client.post(f'/platform/boxes/releases/{self.B}/', {'action': 'approve', 'ring': 'early', 'early_percent': '100'})
        self.assertEqual(self.checkin(box=normal)['updates']['target']['sha'], self.B)
        self.client.post(f'/platform/boxes/releases/{self.B}/', {'action': 'approve', 'ring': 'all', 'kind': 'hotfix'})
        t = self.checkin(box=normal)['updates']['target']
        self.assertEqual((t['sha'], t['kind'], t['urgent'], t['notes']), (self.B, 'hotfix', True, 'New pages'))
        # a box already ahead (a developer's) is left alone
        S.record_commits([commit(self.C, 'Work in progress', 1)])
        d = self.checkin(box=normal, upd={'state': 'current', 'commit': self.C})
        self.assertIsNone(d['updates']['target'])

    def test_failed_installs_pause_the_rollout(self):
        S.record_commits([commit(self.A, 'Base', 60)])
        S.record_commits([commit(self.B, 'Risky', 5)])
        S.decide(EhsRelease.objects.get(sha=self.B), self.boss, 'approve', ring='all')
        boxes = [Box(f'EHS-BOX{"ABC"[i]}-AAAA-2345-BBBB') for i in range(3)]
        with self.captureOnCommitCallbacks(execute=True):
            for i, bx in enumerate(boxes[:2]):
                self.checkin(box=bx, upd={'state': 'failed', 'commit': self.A, 'last': {
                    'action': 'install', 'sha': self.B, 'state': 'rolled_back' if i else 'failed', 'error': 'migrate failed'}})
        b = EhsRelease.objects.get(sha=self.B)
        self.assertEqual(b.status, 'paused')
        self.assertIn('2 boxes could not install it', b.paused_reason)
        self.assertIn('rollout paused', mail.outbox[-1].subject)
        self.assertEqual(EhsReleaseReport.objects.count(), 2)
        self.assertEqual(self.checkin(box=boxes[2])['updates']['target']['sha'], self.A)   # nobody else starts it
        S.decide(b, self.boss, 'recall')
        self.assertIn(self.B, self.checkin(box=boxes[2])['updates']['recalled'])

    def test_kinds_suggested_from_message_and_files(self):
        self.assertEqual(S.suggest('[security] Close admin XSS'), 'security')
        self.assertEqual(S.suggest('Fix typo', ['docs/manual/02-hotspot.md', 'templates/x.html']), 'patch')
        self.assertEqual(S.suggest('Talk', ['apps/talk/migrations/0009_x.py', 'apps/talk/views.py']), 'update')
        s = S.summarize([{'filename': 'apps/talk/migrations/0009_x.py'}, {'filename': 'agent/core.py'},
                         {'filename': 'requirements.txt'}])
        self.assertEqual((s['count'], s['migrations'], s['system'], s['packages']), (3, 1, True, True))


@override_settings(CACHES=CACHE, SITE_URL='https://taptap.test')
class PageTests(Base):
    def test_pages_for_the_platform_only(self):
        self.checkin()
        S.record_commits([commit('a' * 40, 'Base', 60), commit('c' * 40, 'Next', 5)])
        self.paid('cctv', country_prices={'SN': {'monthly': '5000', 'yearly': '', 'currency': 'XOF'}})
        self.checkin(orders=[{'id': 'o-1', 'module': 'cctv', 'period': 'month', 'method': 'cash'}])
        b = EhsBox.objects.get()
        agent = User.objects.create_user('agent', 'a@taptap.test', 'x')
        for user, code in ((agent, 403), (self.boss, 200)):
            self.client.force_login(user)
            for url in ('/platform/boxes/modules/', '/platform/boxes/orders/', '/platform/boxes/releases/',
                        f'/platform/boxes/releases/{"c" * 40}/'):
                r = self.client.get(url)
                self.assertEqual(r.status_code if code == 200 else min(r.status_code, 403), code, url)
        r = self.client.get(f'/platform/boxes/{b.pk}/')
        self.assertContains(r, 'CCTV &amp; video recorder')
        self.assertContains(r, 'Gets approved updates')
        self.assertContains(self.client.get('/platform/boxes/releases/'), 'Waiting for review')
        r = self.client.post('/platform/boxes/modules/', {'key': 'team', 'access': 'paid', 'monthly': '300', 'yearly': '',
                                                          'currency': 'gmd', 'unpaid': 'local', 'trial_days': '14',
                                                          'grace_days': '5', 'country_prices': 'SN 2000 - XOF\nbad line'})
        t = EhsModule.objects.get(key='team')
        self.assertEqual((t.access, t.monthly, t.yearly, t.currency, t.trial_days), ('paid', Decimal('300'), None, 'GMD', 14))
        self.assertEqual(t.country_prices, {'SN': {'monthly': '2000', 'yearly': '', 'currency': 'XOF'}})
        self.assertIsNotNone(t.free_until)                 # earlier users keep it 30 days by default
        b.geo_cc = 'SN'
        self.assertEqual(S.price(EhsModule.objects.get(key='cctv'), b)['currency'], 'XOF')
