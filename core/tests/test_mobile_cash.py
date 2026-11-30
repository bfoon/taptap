"""The mobile app: agents and their cash (same rules as the website's agent page) and the app's own reports."""
import json
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import Agent, Business, CashCollection, Voucher, VoucherBatch, VoucherPlan, VoucherSale
from core.models_mobile import MobileDevice, MobileReport
from core.models_team import TeamMember

API = '/api/mobile/v1/'


@override_settings(AUTH_EMAIL_OTP=False,
                   CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'mobcash'}})
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user('o@x.gm', 'o@x.gm', 'pw-123456', first_name='Awa')
        self.biz = Business.objects.create(user=self.owner, business_name='Kunda Net', owner_name='O', phone='7771234',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.plan = VoucherPlan.objects.create(business=self.biz, name='Day', price=25, duration_minutes=1440, max_devices=1, active=True)
        self.agent = Agent.objects.create(business=self.biz, name='Musa Shop', phone='3456789', commission_percent=0,
                                          commission_enabled=False)
        self.tokens = {}

    def staff(self, email, role, extra=()):
        u = User.objects.create_user(email, email, 'pw-123456', first_name=email.split('@')[0].title())
        TeamMember.objects.create(business=self.biz, user=u, is_active=True, role=role, extra_permissions=list(extra))
        return u

    def token(self, email='o@x.gm'):
        if email not in self.tokens:
            r = self.client.post(API + 'auth/login/', json.dumps({'email': email, 'password': 'pw-123456', 'device': 'Tecno Spark',
                                                                   'platform': 'android', 'app_version': '1.9.0'}),
                                 content_type='application/json')
            self.tokens[email] = json.loads(r.content)['token']
            self.client.cookies.clear()
        return self.tokens[email]

    def get(self, path, email='o@x.gm', **q):
        r = self.client.get(API + path, q, HTTP_AUTHORIZATION=f'Bearer {self.token(email)}')
        return r.status_code, json.loads(r.content)

    def post(self, path, body, email='o@x.gm'):
        r = self.client.post(API + path, json.dumps(body), content_type='application/json',
                             HTTP_AUTHORIZATION=f'Bearer {self.token(email)}')
        return r.status_code, json.loads(r.content)

    def batch(self, name, sold, total=4, days_ago=0):
        """A credit batch held by the agent: ``total`` vouchers at D25, ``sold`` of them sold."""
        b = VoucherBatch.objects.create(business=self.biz, name=name, plan=self.plan, quantity=total, agent=self.agent,
                                        settlement='credit', issued_at=timezone.now() - timedelta(days=days_ago))
        for i in range(total):
            v = Voucher.objects.create(business=self.biz, code=f'{name[:3].upper()}{i:05d}', plan_name='Day', price=25,
                                       duration_minutes=1440, batch=b, agent=self.agent,
                                       sold_at=timezone.now() if i < sold else None)
            if i < sold:
                VoucherSale.objects.create(business=self.biz, voucher=v, agent=self.agent, plan_name='Day', voucher_code=v.code,
                                           amount=25, commission=0)
        return b


class Rights(Base):
    def test_who_sees_and_who_collects(self):
        self.staff('fin@x.gm', 'finance')
        self.staff('view@x.gm', 'viewer')
        self.staff('stmt@x.gm', 'viewer', extra=['agents.view'])
        for email, see, collect in (('o@x.gm', True, True), ('fin@x.gm', True, True), ('view@x.gm', False, False),
                                    ('stmt@x.gm', True, False)):
            can = self.get('me/', email)[1]['can']
            self.assertEqual((can['agents'], can['collect_cash']), (see, collect), email)
        self.assertEqual(self.get('agents/', 'view@x.gm')[0], 403)
        self.assertEqual(self.get('agents/', 'stmt@x.gm')[0], 200)
        self.batch('Morning', sold=2)
        st, d = self.post(f'agents/{self.agent.pk}/collect/', {'amount': 10}, 'stmt@x.gm')
        self.assertEqual(st, 403)
        self.assertFalse(CashCollection.objects.exists())

    def test_another_business_agent_is_not_found(self):
        other = User.objects.create_user('x@x.gm', 'x@x.gm', 'pw-123456')
        ob = Business.objects.create(user=other, business_name='Other', owner_name='X', phone='1', trial_ends_at=timezone.now() + timedelta(days=9))
        oa = Agent.objects.create(business=ob, name='Not yours')
        self.assertEqual(self.get(f'agents/{oa.pk}/')[0], 404)
        self.assertEqual(self.post(f'agents/{oa.pk}/collect/', {'amount': 5})[0], 404)


class Collecting(Base):
    def test_list_detail_preview_collect_and_receipt(self):
        old = self.batch('Monday', sold=4, days_ago=3)       # D100 due
        new = self.batch('Friday', sold=2, days_ago=1)       # D50 due
        st, d = self.get('agents/')
        self.assertEqual(st, 200)
        row = d['agents'][0]
        self.assertEqual((row['name'], row['outstanding'], row['holding']), ('Musa Shop', 150.0, 2))
        self.assertTrue(row['slow'])                            # owes and never handed anything in
        self.assertTrue(d['can_collect'])
        st, d = self.get(f'agents/{self.agent.pk}/')
        self.assertEqual([b['name'] for b in d['batches']], ['Monday', 'Friday'])
        self.assertEqual(d['agent']['whatsapp'], '2203456789')
        # where D120 would go: the oldest batch first, then the next
        p = self.get(f'agents/{self.agent.pk}/', preview='120')[1]['preview']
        self.assertEqual([(r['batch'], r['amount'], r['clears']) for r in p['rows']], [('Monday', 100.0, True), ('Friday', 20.0, False)])
        self.assertEqual(p['after'], 30.0)
        st, d = self.post(f'agents/{self.agent.pk}/collect/', {'amount': '120', 'method': 'wave', 'key': 'k-1234567890'})
        self.assertEqual(st, 200, d)
        r = d['receipt']
        self.assertTrue(r['number'].startswith('CRC-'))
        self.assertEqual((r['amount'], r['before'], r['after'], r['method_label']), (120.0, 150.0, 30.0, 'Wave'))
        self.assertEqual([(a['batch'], a['amount'], a['result']) for a in r['allocations']],
                         [('Monday', 100.0, 'complete'), ('Friday', 20.0, 'partial')])
        self.assertIn('Musa Shop', r['text'])
        self.assertIn(r['number'], r['text'])
        # the same key again (a slow line sent it twice): the first receipt, no second collection
        st, d2 = self.post(f'agents/{self.agent.pk}/collect/', {'amount': '120', 'method': 'wave', 'key': 'k-1234567890'})
        self.assertEqual(st, 200)
        self.assertTrue(d2['repeat'])
        self.assertEqual(d2['receipt']['id'], r['id'])
        self.assertEqual(CashCollection.objects.count(), 1)
        # the collector's own day
        mine = self.get('agents/')[1]['mine_today']
        self.assertEqual((mine['total'], mine['count'], mine['by_method'][0]['label']), (120.0, 1, 'Wave'))
        self.assertEqual(self.get(f'collections/{r["id"]}/')[1]['receipt']['number'], r['number'])
        del old, new

    def test_limits_like_the_website(self):
        b = self.batch('Morning', sold=2)                       # D50 due
        st, d = self.post(f'agents/{self.agent.pk}/collect/', {'amount': 80})
        self.assertEqual(st, 400)
        self.assertIn('most currently owed', d['message'])
        st, d = self.post(f'agents/{self.agent.pk}/collect/', {'amount': 'abc'})
        self.assertEqual(st, 400)
        st, d = self.post(f'agents/{self.agent.pk}/collect/', {'amount': 30, 'batch': b.pk})
        self.assertEqual(st, 200)
        self.assertEqual(d['receipt']['scope'], 'batch')
        st, d = self.post(f'agents/{self.agent.pk}/collect/', {'amount': 30, 'batch': b.pk})
        self.assertEqual(st, 400)                                # only D20 left on that batch
        self.assertEqual(CashCollection.objects.get().amount, Decimal('30.00'))


@override_settings(AUTH_EMAIL_OTP=False,
                   CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'mobrep'}})
class Reports(Base):
    def test_reports_are_kept_once_and_shown_to_platform(self):
        crash = {'id': 'c-1', 'kind': 'crash', 'title': 'java.lang.SecurityException: Need BLUETOOTH_CONNECT',
                 'detail': 'java.lang.SecurityException\n  at com.twilio.audioswitch.Bluetooth.x(B.kt:12)', 'at': '2026-11-30T10:00:00Z',
                 'app': '1.9.0+11', 'os': 'Android 14', 'data': {'trail': [{'t': 1, 'm': 'call: live'}]}}
        call = {'id': 'k-1', 'kind': 'call', 'title': 'Voice call', 'data': {'end': 'lost', 'secs': 95, 'rtt': 180, 'loss': 2.5, 'path': 'relay'}}
        st, d = self.post('reports/', {'app': '1.9.0+11', 'reports': [crash, call, {'kind': 'nonsense'}]})
        self.assertEqual((st, d['kept'], d['skipped']), (200, 2, 1))
        st, d = self.post('reports/', {'reports': [crash]})
        self.assertEqual(d['kept'], 0)                           # same id from the same phone: kept once
        self.assertEqual(MobileReport.objects.count(), 2)
        r = MobileReport.objects.get(kind='crash')
        self.assertEqual((r.device_name, r.app_version, r.business_id), ('Tecno Spark', '1.9.0+11', self.biz.pk))
        self.assertEqual(MobileDevice.objects.get().app_version, '1.9.0+11')
        # Platform › Server › Phone app: superusers only
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get('/platform/server/app/').status_code, 403)
        boss = User.objects.create_superuser('root@x.gm', 'root@x.gm', 'pw-123456')
        self.client.force_login(boss)
        h = json.loads(self.client.get('/platform/server/app/', {'days': 7}).content)
        self.assertEqual(h['calls']['total'], 1)
        self.assertEqual(h['calls']['bad'], 1)
        self.assertEqual(h['crashes']['by_kind'], {'crash': 1})
        self.assertEqual(h['top'][0]['title'], crash['title'])
        one = json.loads(self.client.get(f'/platform/server/app/{r.pk}/').content)['report']
        self.assertIn('audioswitch', one['detail'])
        self.client.logout()
        self.assertEqual(self.client.get('/platform/server/app/').status_code, 302)

    def test_a_burst_of_crashes_reaches_the_server_banner(self):
        from core.views_mobile_reports import alerts
        self.assertEqual(alerts(), [])
        cache.clear()
        now = timezone.now().isoformat()
        self.post('reports/', {'reports': [{'id': f'n-{i}', 'kind': 'native', 'title': 'Native crash (signal 11)', 'at': now} for i in range(3)]})
        a = alerts()
        self.assertEqual(len(a), 1)
        self.assertEqual(a[0]['key'], 'app:crashes')
        self.assertIn('3 times', a[0]['title'])

