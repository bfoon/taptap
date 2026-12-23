"""Happy hour on the login page: one tap, free Wi-Fi for everyone connected (core/happy_hour.py)."""
import json
from datetime import time, timedelta

from django.core.cache import cache
from django.utils import timezone

from core import happy_hour as hh
from core.models import Router, RouterAgent, Voucher, VoucherDeviceBinding
from core.models_free_drop import FreeDrop
from core.tests.test_voucher_ready import Base

MAC = 'AA:BB:CC:00:00:01'


class HappyBase(Base):
    def drop(self, **kw):
        d = dict(business=self.biz, name='Happy hour', slug=kw.pop('slug', 'happy001'), status='live', kind='claim',
                 pick='all', minutes=60, on_login_page=True, end_with_window=True, down_kbps=2048, up_kbps=1024,
                 starts_at=timezone.now() - timedelta(minutes=5), ends_at=timezone.now() + timedelta(minutes=55))
        d.update(kw)
        return FreeDrop.objects.create(**d)

    def happy(self, a='status', router=None, **extra):
        q = f'?r={hh.router_token(router)}' if router else ''
        body = {'a': a, 'mac': MAC, 'fp': extra.pop('fp', 'phoneA'), **extra}
        r = self.client.post(f'/p/{self.page.slug}/happy/{q}', json.dumps(body), content_type='text/plain')
        self.assertEqual(r['Access-Control-Allow-Origin'], '*')
        return r.json()


class LoginPage(HappyBase):
    def test_nothing_without_a_happy_hour(self):
        self.assertEqual(self.happy(), {'live': False})

    def test_the_card_counts_down_and_says_what_each_phone_gets(self):
        self.drop(limit=40)
        st = self.happy(router=self.router)
        self.assertTrue(st['live'])
        self.assertEqual(st['title'], hh.TITLE)
        self.assertRegex(st['facts'], r'^5[45] minutes free')           # cut at the end of the window
        self.assertIn('up to 2 Mbps', st['facts'])
        self.assertIn('40 places left', st['facts'])
        self.assertTrue(3000 < st['ends_in'] <= 3300)
        self.assertEqual(st['button'], 'Get free Wi-Fi now')

    def test_one_tap_gives_this_phone_its_code_on_the_router_with_the_speed_cap(self):
        self.drop()
        r = self.happy('claim', router=self.router)
        self.assertTrue(r['ok'], r)
        v = Voucher.objects.get(code=r['code'])
        self.assertEqual((v.price, v.router_id, v.rate_limit), (0, self.router.pk, '1024k/2048k'))
        self.assertTrue(54 <= v.duration_minutes <= 55)
        self.assertTrue(r['ready_token'])
        again = self.happy('claim', router=self.router)                 # the same phone: the same code back
        self.assertEqual(again['code'], r['code'])
        st = self.happy(router=self.router)
        self.assertTrue(st['mine'])
        self.assertEqual(st['button'], 'Back online — your free time')

    def test_the_places_run_out(self):
        self.drop(limit=1)
        self.assertTrue(self.happy('claim', fp='phoneA')['ok'])
        cache.clear()
        r = self.happy('claim', fp='phoneB', mac='AA:BB:CC:00:00:02')
        self.assertFalse(r['ok'])
        self.assertIn('All the free codes have been given', r['message'])
        self.assertTrue(self.happy(fp='phoneB', mac='AA:BB:CC:00:00:02')['full'])

    def test_before_it_starts_the_page_says_when(self):
        now = timezone.localtime()
        start = (now + timedelta(hours=2)).replace(second=0, microsecond=0)
        self.drop(starts_at=None, ends_at=None, daily_from=start.time(), daily_to=(start + timedelta(hours=1)).time())
        st = self.happy()
        self.assertFalse(st['live'])
        self.assertTrue(st['soon'])
        self.assertIn('Starts', st['text'])
        self.assertTrue(7000 < st['starts_in'] <= 7200)
        r = self.happy('claim')
        self.assertFalse(r['ok'])
        self.assertIn(f'starts at {start:%H:%M}', r['message'])

    def test_drops_not_for_the_login_page_or_draws_stay_off_it(self):
        self.drop(on_login_page=False)
        self.drop(slug='happy002', pick='draw')
        self.assertEqual(self.happy(), {'live': False})

    def test_a_drop_for_another_router_is_not_on_this_routers_page(self):
        other = Router.objects.create(business=self.biz, name='Other', ip_address='10.9.9.9', username='u', password='p')
        self.drop(router=other)
        self.assertEqual(self.happy(router=self.router), {'live': False})
        self.assertTrue(self.happy(router=other)['live'])

    def test_a_page_cannot_claim_for_another_businesss_router(self):
        from core.models import Business
        from django.contrib.auth.models import User
        b2 = Business.objects.create(user=User.objects.create_user('x2', password='x'), business_name='B2', owner_name='O',
                                     phone='2', trial_ends_at=timezone.now() + timedelta(days=7))
        r2 = Router.objects.create(business=b2, name='R2', ip_address='10.2.2.2', username='u', password='p')
        self.assertIsNone(hh.router_from(hh.router_token(r2), self.biz))


class TheBoxAnswers(HappyBase):
    """TapTap K stands by for its EasyHotSpot box (copies off, the box answers its logins): the free code is made on
    the box, which carries the happy hour out on K."""
    def test_the_code_is_made_on_the_box_that_answers_the_router(self):
        from core.models_router_twin import RouterTwin
        box = Router.objects.create(business=self.biz, name='Kerrserign box', ip_address='', connection_mode='agent')
        RouterAgent.objects.create(router=box, token_hash='b' * 64, last_seen_at=timezone.now(), enrolled_at=timezone.now(),
                                   script_version=8, ros_version='7.15.3 (stable)')
        RouterTwin.objects.create(business=self.biz, primary=box, standby=self.router, copies_on=False)
        self.drop()
        r = self.happy('claim', router=self.router)
        self.assertEqual(Voucher.objects.get(code=r['code']).router_id, box.pk)
        self.assertTrue(self.happy(router=self.router)['mine'])


class Owner(HappyBase):
    def test_happy_hour_now(self):
        self.client.force_login(self.user)
        r = self.client.post('/bonanza/free/happy-now/', {'minutes': '30', 'down_mbps': '1', 'limit': ''})
        self.assertEqual(r.status_code, 302)
        d = FreeDrop.objects.get()
        self.assertEqual((d.status, d.pick, d.on_login_page, d.minutes, d.down_kbps, d.up_kbps, d.limit),
                         ('live', 'all', True, 30, 1024, 512, None))
        self.assertTrue(self.happy()['live'])

    def test_the_form_keeps_the_login_page_options(self):
        self.client.force_login(self.user)
        r = self.client.post('/bonanza/free/new/', {'name': 'Friday', 'kind': 'claim', 'pick': 'all', 'audience': 'everyone',
                                                    'hours': '1', 'mins': '0', 'max_devices': '1', 'when': 'daily',
                                                    'daily_from': '18:00', 'daily_to': '19:00', 'on_login_page': 'on',
                                                    'down_mbps': '2', 'up_mbps': '', 'status': 'live', 'one_per_device': 'on'})
        self.assertEqual(r.status_code, 302)
        d = FreeDrop.objects.get()
        self.assertEqual((d.on_login_page, d.down_kbps, d.up_kbps), (True, 2048, 2048))
        page = self.client.get(f'/bonanza/free/{d.pk}/')
        self.assertContains(page, 'On the login page')
        self.assertContains(page, 'bought afterwards')

    def test_the_recipe_fills_the_login_page_options(self):
        self.client.force_login(self.user)
        r = self.client.get('/bonanza/free/new/?recipe=loginhappy')
        html = r.content.decode()
        self.assertRegex(html, r'name="on_login_page" id="olp" checked')
        self.assertIn('name="down_mbps" value="2"', html)
        self.assertIn('name="up_mbps" value="1"', html)
        self.assertContains(self.client.get('/bonanza/free/'), 'Happy hour now')

    def test_bought_afterwards(self):
        d = self.drop()
        r = self.happy('claim')
        paid = Voucher.objects.create(business=self.biz, router=self.router, code='PAID9', plan_name='Day', price=25,
                                      duration_minutes=1440)
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=paid, slot_no=1, current_mac=MAC)
        self.assertTrue(r['ok'])
        self.assertEqual(hh.conversions(d), 1)


class RouterPage(HappyBase):
    def test_the_router_page_carries_its_signed_router(self):
        from core.views_studio import _export_html
        html = _export_html(self.page, base='https://tt.example', router=self.router)
        self.assertIn('/p/b-login/happy/?r=', html)
