"""EasyHotSpot appliances: connect with email + password + emailed code, one account at a time,
release by the owner (from the appliance, the router page, or an emailed approval link)."""
import json
import re
from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import agent as link
from core.models import Business, Router, RouterAgent
from core.models_appliance import ApplianceClaim, ApplianceReleaseRequest

APP = 'EHS-ABCD-EFGH-2345-JKLM'


@override_settings(SITE_URL='https://taptap.test', EMAIL_CHECK_DOMAIN=False)
class ApplianceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user('awa@example.com', 'awa@example.com', 'S3cure-pass!')
        self.biz = Business.objects.create(user=self.owner, business_name='Kunda Net', owner_name='Awa', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.other = User.objects.create_user('lamin@example.com', 'lamin@example.com', 'An0ther-pass!')
        self.obiz = Business.objects.create(user=self.other, business_name='Bakau Wifi', owner_name='Lamin', phone='2',
                                            trial_ends_at=timezone.now() + timedelta(days=30))

    def post(self, url, data, **kw):
        return self.client.post(url, json.dumps(data), content_type='application/json', **kw)

    def code_from_mail(self):
        return re.search(r'\b(\d{6})\b', mail.outbox[-1].subject).group(1)

    def connect(self, email='awa@example.com', password='S3cure-pass!', name='Bakery tower'):
        from core.models import EmailOTP
        EmailOTP.objects.update(created_at=timezone.now() - timedelta(minutes=2))   # past the 60 s resend pause
        r = self.post('/api/appliance/v1/login', {'email': email, 'password': password, 'appliance_id': APP,
                                                   'router_name': name, 'hostname': 'ehs-box', 'version': '1.0.0'})
        if r.status_code != 200:
            return r
        return self.post('/api/appliance/v1/verify', {'challenge': r.json()['challenge'], 'code': self.code_from_mail(),
                                                       'appliance_id': APP})

    def test_connect_creates_one_router_with_a_link_token(self):
        r = self.post('/api/appliance/v1/login', {'email': 'awa@example.com', 'password': 'wrong', 'appliance_id': APP})
        self.assertEqual(r.status_code, 401)
        r = self.connect()
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertTrue(d['token'].startswith('ttl_'))
        router = Router.objects.get(pk=d['router_id'])
        self.assertEqual((router.business, router.name, router.connection_mode), (self.biz, 'Bakery tower', 'agent'))
        self.assertEqual(link.agent_for_token(d['token']).router, router)
        self.assertTrue(any('appliance connected' in m.subject for m in mail.outbox))
        # a second connection of the same appliance is refused — even to the same account
        r = self.post('/api/appliance/v1/login', {'email': 'awa@example.com', 'password': 'S3cure-pass!', 'appliance_id': APP})
        self.assertEqual((r.status_code, r.json()['code']), (409, 'claimed_same_account'))
        self.assertEqual(Router.objects.filter(business=self.biz).count(), 1)

    def test_wrong_code_and_bad_ids(self):
        r = self.post('/api/appliance/v1/login', {'email': 'awa@example.com', 'password': 'S3cure-pass!', 'appliance_id': 'nope'})
        self.assertEqual(r.status_code, 400)
        r = self.post('/api/appliance/v1/login', {'email': 'awa@example.com', 'password': 'S3cure-pass!', 'appliance_id': APP})
        ch = r.json()['challenge']
        r = self.post('/api/appliance/v1/verify', {'challenge': ch, 'code': '000000'})
        self.assertEqual((r.status_code, r.json()['code']), (400, 'bad_code'))
        self.assertFalse(Router.objects.exists())

    def test_disconnect_from_the_appliance_then_reconnect_reuses_the_router(self):
        d = self.connect().json()
        r = self.post('/api/appliance/v1/disconnect', {'appliance_id': APP}, HTTP_AUTHORIZATION=f'Bearer {d["token"]}')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(RouterAgent.objects.get(router_id=d['router_id']).revoked)
        self.assertIsNone(link.agent_for_token(d['token']))
        d2 = self.connect().json()
        self.assertEqual(d2['router_id'], d['router_id'])            # never duplicated
        self.assertTrue(d2['reused'])
        self.assertEqual(ApplianceClaim.objects.filter(status='active').count(), 1)

    def test_other_account_needs_owner_approval_by_email(self):
        d = self.connect().json()
        r = self.connect(email='lamin@example.com', password='An0ther-pass!')
        self.assertEqual((r.status_code, r.json()['code']), (409, 'claimed_other_account'))
        ticket = r.json()['release_ticket']
        mail.outbox.clear()
        r = self.post('/api/appliance/v1/release-request', {'release_ticket': ticket, 'note': 'I bought it'})
        self.assertEqual(r.status_code, 200, r.content)
        rid = r.json()['request_id']
        self.assertEqual(mail.outbox[0].to, ['awa@example.com'])
        url = re.search(r'https://taptap\.test(/appliance/release/[^/\s]+/)', mail.outbox[0].body).group(1)
        # the email link only shows the page: a mail scanner opening it changes nothing
        self.assertContains(self.client.get(url), 'Move this appliance?')
        self.assertEqual(self.client.get(f'/api/appliance/v1/status?appliance_id={APP}&request={rid}').json(),
                         {'claimed': True, 'release': 'pending'})
        self.client.post(url, {'decision': 'approve'})
        self.assertEqual(ApplianceReleaseRequest.objects.get(pk=rid).status, 'approved')
        self.assertTrue(RouterAgent.objects.get(router_id=d['router_id']).revoked)
        self.assertIn('approved', mail.outbox[-1].subject)
        self.assertEqual(self.client.get(f'/api/appliance/v1/status?appliance_id={APP}&request={rid}').json(),
                         {'claimed': False, 'release': 'approved'})
        r = self.connect(email='lamin@example.com', password='An0ther-pass!', name='Lamin box')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Router.objects.get(pk=r.json()['router_id']).business, self.obiz)
        self.assertContains(self.client.get(url), 'Approved')

    def test_owner_can_deny_and_release_from_router_page(self):
        d = self.connect().json()
        r = self.connect(email='lamin@example.com', password='An0ther-pass!')
        self.post('/api/appliance/v1/release-request', {'release_ticket': r.json()['release_ticket']})
        url = re.search(r'(/appliance/release/[^/\s]+/)', mail.outbox[-1].body).group(1)
        self.client.post(url, {'decision': 'deny'})
        self.assertTrue(ApplianceClaim.objects.filter(appliance_id=APP, status='active', business=self.biz).exists())
        self.assertIn('denied', mail.outbox[-1].subject)
        self.client.force_login(self.owner)
        r = self.client.get(f'/routers/{d["router_id"]}/link/')
        self.assertContains(r, 'Release appliance')
        self.client.post(f'/routers/{d["router_id"]}/link/action/', {'action': 'release_appliance'})
        self.assertFalse(ApplianceClaim.objects.filter(status='active').exists())

    def test_deleting_the_router_frees_the_appliance(self):
        d = self.connect().json()
        Router.objects.filter(pk=d['router_id']).delete()
        r = self.connect(email='lamin@example.com', password='An0ther-pass!')
        self.assertEqual(r.status_code, 200, r.content)
