"""Platform-only accounts: they reach the platform and nothing else, only their areas, and never a way into a business
that its owner did not open. Staff pages keep everybody on the platform, also a superuser with a business."""
import re
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import get_resolver
from django.utils import timezone

from core import chat, support_access
from core import platform_staff as P
from core.models import Business
from core.models_chat import SupportAgent
from core.models_team import PlatformAudit, PlatformStaff, TeamMember

PW = 'S3cure-pass!'


class Browser(Client):
    def __init__(self, *a, **k):
        super().__init__(*a, **{'HTTP_ACCEPT': 'text/html', **k})


class Boot(TestCase):
    client_class = Browser

    def setUp(self):
        cache.clear()
        self.boss = User.objects.create_superuser('boss@taptap.test', 'boss@taptap.test', PW)
        self.mine = self.business('boss-shop', self.boss, days=30)
        self.awa = User.objects.create_user('awa@example.com', 'awa@example.com', PW)
        self.biz = self.business('Kunda Net', self.awa, days=30)

    def business(self, name, user, days):
        return Business.objects.create(user=user, business_name=name, owner_name='O', phone='1', trial_ends_at=timezone.now() + timedelta(days=days))

    def staff(self, role='support', areas=(), email='musa@taptap.test'):
        r = P.create(email, 'Musa Jallow', role, list(areas), '', self.boss)
        r.user.set_password(PW)
        r.user.save()
        self.client.force_login(r.user)
        return r


class AccountTests(Boot):
    def test_made_invited_and_the_person_chooses_the_password(self):
        self.client.force_login(self.boss)
        with mock.patch('core.views_platform_staff.settings') as s:
            s.PASSWORD_RESET_TIMEOUT = 259200
            r = self.client.post('/platform/accounts/', {'action': 'add', 'email': 'Musa@TapTap.test', 'name': 'Musa Jallow', 'role': 'support'}, follow=True)
        link = re.search(r'value="http://testserver(/welcome/[^"]+)"', r.content.decode()).group(1)
        self.assertIn(link, mail.outbox[-1].body)
        self.assertNotIn(link, self.client.get('/platform/accounts/').content.decode(), 'shown once')
        self.assertTrue(SupportAgent.objects.get(user__email='musa@taptap.test').active)
        self.client.logout()
        self.assertContains(self.client.get(link), 'Welcome, Musa')
        self.client.post(link, {'new_password1': PW, 'new_password2': PW})
        self.assertEqual(self.client.get(link).status_code, 404, 'works once')
        self.assertTrue(User.objects.get(email='musa@taptap.test').check_password(PW))

    def test_a_login_of_a_business_is_refused(self):
        for u in (self.awa, self.boss):
            with self.assertRaises(P.StaffError):
                P.create(u.email, 'X', 'support', [], '', self.boss)
        t = User.objects.create_user('t@x.test', 't@x.test', PW)
        TeamMember.objects.create(business=self.biz, user=t, role='admin')
        with self.assertRaises(P.StaffError):
            P.create('t@x.test', 'X', 'support', [], '', self.boss)
        with self.assertRaises(P.StaffError):
            P.create('n@x.test', 'X', 'custom', [], '', self.boss)

    def test_only_superusers_make_them(self):
        self.staff('custom', P.AREAS)
        r = self.client.post('/platform/accounts/', {'action': 'add', 'email': 'n@x.test', 'name': 'N', 'role': 'support'})
        self.assertFalse(User.objects.filter(email='n@x.test').exists())
        self.assertEqual(self.client.get('/platform/accounts/').status_code, 403, r)

    def test_paused_removed_and_new_link_end_it_at_once(self):
        r = self.staff()
        self.assertEqual(self.client.get('/platform/businesses/').status_code, 200)
        boss = self.client_class()
        boss.force_login(self.boss)
        boss.post('/platform/accounts/', {'action': 'pause', 'id': r.pk})
        self.assertNotEqual(self.client.get('/platform/businesses/').status_code, 200)
        self.assertFalse(chat.is_agent(User.objects.get(pk=r.user_id)))
        boss.post('/platform/accounts/', {'action': 'resume', 'id': r.pk})
        self.client.force_login(r.user)
        self.assertEqual(self.client.get('/platform/businesses/').status_code, 200)
        boss.post('/platform/accounts/', {'action': 'link', 'id': r.pk})
        self.assertRedirects(self.client.get('/platform/businesses/'), '/login/?next=/platform/businesses/', fetch_redirect_response=False)
        boss.post('/platform/accounts/', {'action': 'remove', 'id': r.pk})
        self.assertFalse(PlatformStaff.objects.exists())
        self.assertFalse(User.objects.get(pk=r.user_id).is_active)


class GateTests(Boot):
    def test_every_page_of_the_business_side_leads_back_to_the_platform(self):
        self.staff()
        for path in ('/', '/dashboard/', '/vouchers/', '/routers/', '/settings/', '/team/', '/finance/', '/support/', '/subscription/', '/community/'):
            r = self.client.get(path)
            self.assertIn(r.status_code, (302, 404), path)
            if r.status_code == 302:
                self.assertEqual(r['Location'], '/platform/inbox/', path)
        self.assertEqual(self.client.get('/vouchers/', HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 403)

    def test_the_phone_app_is_for_businesses(self):
        r = self.staff()
        got = self.client_class().post('/api/mobile/v1/auth/login/', {'email': r.user.email, 'password': PW}, content_type='application/json')
        self.assertEqual(got.status_code, 403)
        self.assertIn('platform account', got.json()['message'])

    def test_a_membership_given_later_opens_no_business(self):
        r = self.staff()
        TeamMember.objects.create(business=self.biz, user=r.user, role='admin')
        self.assertEqual(self.client.get('/vouchers/')['Location'], '/platform/inbox/')

    def test_each_role_opens_its_areas_only(self):
        pages = {'platform_overview': '/platform/', 'platform_businesses': '/platform/businesses/', 'platform_subscriptions': '/platform/subscriptions/',
                 'platform_audit': '/platform/audit/', 'platform_boxes': '/platform/boxes/', 'platform_pricing': '/platform/pricing/',
                 'platform_support_team': '/platform/support-team/', 'platform_accounts': '/platform/accounts/', 'platform_inbox': '/platform/inbox/',
                 'platform_account': '/platform/account/', 'platform_wave': '/platform/wave/', 'platform_link_relay': '/platform/link-relay/',
                 'platform_app_relay': '/platform/app-relay/', 'platform_business': f'/platform/businesses/{self.biz.pk}/'}
        for role in ('support', 'senior', 'billing', 'network', 'marketing', 'viewer'):
            r = self.staff(role, email=f'{role}@taptap.test')
            for name, path in pages.items():
                got = self.client.get(path)
                want = P.allowed(r.user, name)
                self.assertEqual(got.status_code == 200, want, f'{role} {path} {got.status_code}')
                if want:
                    self.assertNotContains(got, 'href="/dashboard/"')

    def test_a_page_nobody_decided_about_is_closed(self):
        r = self.staff('custom', P.AREAS)
        names = {str(k) for k in get_resolver().reverse_dict if isinstance(k, str) and k.startswith('platform_')}
        self.assertGreater(len(names), 40)
        self.assertFalse(P.allowed(r.user, 'platform_something_new'))
        self.assertEqual(set(P.URLS) - names, set(), 'the list names real pages')
        for closed in ('platform_pricing', 'platform_accounts', 'platform_support_team', 'platform_disk_clean', 'platform_backup_create', 'platform_ehs_orders'):
            self.assertFalse(P.allowed(r.user, closed), closed)

    def test_what_they_may_do_to_a_business(self):
        act = f'/platform/businesses/{self.biz.pk}/action/'
        r = self.staff('support')
        self.client.post(act, {'action': 'note', 'note': 'called'})
        self.assertTrue(PlatformAudit.objects.filter(actor=r.user, action='Support note').exists())
        before = self.biz.trial_ends_at
        for bad in ('extend_trial', 'extend_paid', 'record_payment', 'suspend', 'toggle_unlimited', 'reset_owner_password', 'change_owner_email', 'nonsense'):
            self.client.post(act, {'action': bad, 'days': 30, 'email': 'me@evil.test', 'amount': 5, 'plan': 'x'})
        self.biz.refresh_from_db()
        self.awa.refresh_from_db()
        self.assertEqual((self.biz.trial_ends_at, self.biz.is_unlimited, self.awa.email, self.awa.is_active, self.awa.check_password(PW)),
                         (before, False, 'awa@example.com', True, True))
        self.staff('custom', P.AREAS, email='all@taptap.test')
        for bad in ('toggle_unlimited', 'reset_owner_password', 'change_owner_email'):
            self.client.post(act, {'action': bad, 'email': 'me@evil.test'})
        self.awa.refresh_from_db()
        self.assertEqual((self.awa.email, self.awa.check_password(PW)), ('awa@example.com', True), 'never a way in without the owner')
        page = self.client.get(f'/platform/businesses/{self.biz.pk}/').content.decode()
        self.assertNotIn('reset_owner_password', page)

    def test_into_a_business_only_with_the_owners_yes(self):
        r = self.staff('support')
        act = f'/platform/businesses/{self.biz.pk}/action/'
        self.client.post(act, {'action': 'view_as', 'note': 'help with routers'})
        self.assertEqual(self.client.get('/vouchers/')['Location'], '/platform/inbox/')
        token = support_access._load(PlatformAudit.objects.get(action=support_access.ACTION_REQUESTED).details)['token']
        self.approve(token)
        self.assertRedirects(self.client.post(act, {'action': 'view_as'}), '/dashboard/', fetch_redirect_response=False)
        self.assertEqual(self.client.get('/vouchers/').status_code, 200)
        self.client.post('/team/', {'action': 'add', 'email': 'mine@evil.test', 'name': 'X', 'role': 'admin'})
        self.assertFalse(User.objects.filter(email='mine@evil.test').exists(), 'no lasting login for itself')
        self.client.post('/platform/view-as/stop/')
        self.assertEqual(self.client.get('/vouchers/')['Location'], '/platform/inbox/')
        self.staff('billing', email='bill@taptap.test')
        self.client.post(act, {'action': 'view_as'})
        self.assertEqual(PlatformAudit.objects.filter(action=support_access.ACTION_REQUESTED).count(), 1, 'billing may not even ask')
        self.assertTrue(r.active)

    def approve(self, token):
        support_access.owner_decide(mock.Mock(user=self.awa, META={}), self.biz, token, 'approve')


class StayTests(Boot):
    """The superuser who has a business too."""
    def test_inbox_and_account_stay_on_the_platform(self):
        self.client.force_login(self.boss)
        page = self.client.get('/platform/').content.decode()
        self.assertIn('href="/platform/inbox/"', page)
        self.assertIn('href="/platform/account/"', page)
        side = page.split('<aside')[1].split('</aside>')[0]
        self.assertNotIn('/account/password/', side)
        self.assertNotIn('"/chat/"', side)
        self.assertNotIn('/manage/', side, 'Account Management of the own business was put into this menu')
        self.assertIn('/platform/accounts/', side)
        self.assertIn('/manage/', self.client.get('/dashboard/').content.decode())
        for path in ('/platform/inbox/', '/platform/account/'):
            r = self.client.get(path)
            self.assertTemplateUsed(r, 'core/platform/base.html')
            self.assertContains(r, 'data-scope="platform"')
        r = self.client.post('/platform/account/', {'action': 'password', 'old_password': PW, 'new_password1': 'An0ther-pass!', 'new_password2': 'An0ther-pass!'})
        self.assertRedirects(r, '/platform/account/')
        self.assertTemplateUsed(self.client.get('/chat/'), 'core/base.html')

    def test_the_platform_chat_has_no_rooms_of_the_own_business(self):
        chat.post(chat.team_thread(self.mine), self.boss, 'team')
        chat.post(chat.support_thread(self.biz), self.awa, 'help')
        self.client.force_login(self.boss)
        kinds = {t['kind'] for t in self.client.get('/chat/state/?since=-1', HTTP_X_TT_SCOPE='platform').json()['threads']}
        self.assertEqual(kinds, {'support'})
        self.assertIn('team', {t['kind'] for t in self.client.get('/chat/state/?since=-1').json()['threads']})
        self.client.force_login(self.awa)
        rows = self.client.get('/chat/state/?since=-1', HTTP_X_TT_SCOPE='platform').json()['threads']
        self.assertEqual({t['id'] for t in rows if t['kind'] == 'support'} - {chat.support_thread(self.biz).pk}, set(), 'the header gives nobody more')

    def test_an_unpaid_business_does_not_close_the_platform(self):
        shut = mock.patch.object(Business, 'has_access', new_callable=mock.PropertyMock, return_value=False)
        shut.start()
        self.addCleanup(shut.stop)
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get('/platform/businesses/').status_code, 200)
        self.assertEqual(self.client.get('/platform/inbox/').status_code, 200)
        self.assertEqual(self.client.get('/vouchers/').status_code, 302)

    def test_platform_people_without_a_business(self):
        self.staff()
        self.assertRedirects(self.client.get('/chat/'), '/platform/inbox/')
        self.assertRedirects(self.client.get('/account/password/'), '/platform/account/')
        self.assertRedirects(self.client.get('/account/devices/'), '/platform/account/')

    def test_an_agent_with_a_business_is_as_before(self):
        SupportAgent.objects.create(user=self.awa)
        self.client.force_login(self.awa)
        self.assertEqual(self.client.get('/platform/boxes/').status_code, 200)
        self.assertEqual(self.client.get('/platform/businesses/').status_code, 403)
        self.assertEqual(self.client.get('/vouchers/').status_code, 200)
