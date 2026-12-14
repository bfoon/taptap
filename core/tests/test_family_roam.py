"""Home + Roam family plans: roaming data anywhere, home without limits (core/family_roam.py)."""
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import family_roam as fr
from core import member_wifi_lock as wl
from core.models import (Business, MemberRoamSetting, MemberRoamUsage, MemberWifiLock, MemberWifiPlace, PlanRoamRule, PortalPage,
                         Router, Voucher, VoucherDeviceBinding, VoucherEvent, VoucherSale)
from core.models_member_plans import MemberPlan, MemberPlanAssignment, MemberRenewal

HOME = '1C:3B:F3:12:AB:7E'       # the family's home router (TP-Link, does NAT: the whole house is this one MAC)
PHONE = '6A:11:22:33:44:55'      # a family phone away from home (random MAC)
PHONE2 = '6A:11:22:33:44:66'
PHONE3 = '6A:11:22:33:44:77'
MB = 1024 ** 2


class FakeRes:
    def __init__(self, rows):
        self.rows, self.removed = rows, []

    def get(self, **kw):
        return [r for r in self.rows if all(r.get(k) == v for k, v in kw.items())]

    def remove(self, id):
        self.removed.append(id)


class FakeSvc:
    def __init__(self, active, cookies=()):
        self.res = {'/ip/hotspot/active': FakeRes(list(active)), '/ip/hotspot/cookie': FakeRes(list(cookies))}

    def resource(self, path):
        return self.res[path]


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'family-roam-tests'}})
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.u = User.objects.create_user('owner', 'o@x.gm', 'pw-123456')
        self.biz = Business.objects.create(user=self.u, business_name='Kunda Net', owner_name='Awa', phone='7000000',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=self.biz, name='Main', ip_address='10.0.0.1', username='a', password='p')
        self.family = MemberPlan.objects.create(business=self.biz, name='Family', price=700, duration_minutes=43200, max_devices=4)
        self.rule = PlanRoamRule.objects.create(plan=self.family, roam_mb=100, home_share=50)
        self.awa = self.member('awa.k')
        self.svc = None

    def member(self, code, plan=None):
        plan = plan or self.family
        m = Voucher.objects.create(business=self.biz, router=self.router, code=code, password='secret1', login_type='member',
                                   plan_name=plan.name, router_profile=plan.router_profile_name, source='taptap', price=plan.price,
                                   max_devices=plan.max_devices, status='active', used_at=timezone.now(),
                                   expires_at=timezone.now() + timedelta(days=20), customer_name='Awa K', customer_phone='7111111')
        MemberPlanAssignment.objects.create(member=m, plan=plan)
        return m

    def home(self, v, mac=HOME, ip='', match='mac'):
        lk = MemberWifiLock.objects.create(member=v, business=self.biz, match=match)
        MemberWifiPlace.objects.create(lock=lk, mac=mac, ip=ip, label='Awa’s house')
        return lk

    def s(self, v, mac, mb=0, sid='*1', ip='10.5.50.20', uptime='1h'):
        n = int(mb * MB)
        return {'.id': sid, 'id': sid, 'user': v.code, 'mac-address': mac, 'address': ip, 'bytes-in': str(n // 2),
                'bytes-out': str(n - n // 2), 'uptime': uptime}

    def sync(self, rows, times=1):
        svc = FakeSvc([dict(s) for _, s in rows], [{'id': 'c-' + s['id'], 'user': v.code, 'mac-address': s['mac-address']}
                                                   for v, s in rows])
        n = 0
        for _ in range(times):
            wl.enforce(self.router, rows, svc=svc)
            n += fr.enforce(self.router, rows, svc=svc)
        self.svc = svc
        return n

    def removed(self):
        return self.svc.res['/ip/hotspot/active'].removed

    def usage(self, v=None):
        return MemberRoamUsage.objects.get(member=v or self.awa)


class Metering(Base):
    def test_home_is_free_away_counts(self):
        self.home(self.awa)
        self.sync([(self.awa, self.s(self.awa, HOME, 0, '*1')), (self.awa, self.s(self.awa, PHONE, 0, '*2'))])
        self.sync([(self.awa, self.s(self.awa, HOME, 300, '*1')), (self.awa, self.s(self.awa, PHONE, 30, '*2'))])
        u = self.usage()
        self.assertEqual((u.home_bytes, u.away_bytes), (300 * MB, 30 * MB))
        self.sync([(self.awa, self.s(self.awa, HOME, 310, '*1')), (self.awa, self.s(self.awa, PHONE, 40, '*2')),
                   (self.awa, self.s(self.awa, PHONE2, 5, '*3', uptime='20s'))])
        u.refresh_from_db()
        self.assertEqual(u.away_bytes, 45 * MB, 'a session that just began counts everything it moved')
        self.assertEqual(u.home_bytes, 310 * MB)
        self.assertEqual(self.removed(), [], 'data left: nobody is touched')

    def test_first_reading_after_a_restart_is_not_counted_twice(self):
        self.home(self.awa)
        self.sync([(self.awa, self.s(self.awa, PHONE, 80, '*2'))])
        self.assertEqual(self.usage().away_bytes, 0, 'no earlier reading: counting starts here')

    def test_switching_the_rule_on_does_not_bill_old_sessions(self):
        self.home(self.awa)
        bob = self.member('bob')
        self.sync([(bob, self.s(bob, PHONE2, 0, '*7'))])          # the router is being read already
        self.sync([(bob, self.s(bob, PHONE2, 1, '*7')), (self.awa, self.s(self.awa, PHONE, 900, '*2', uptime='3d'))])
        self.assertEqual(self.usage().away_bytes, 0, 'online for 3 days before TapTap watched it: counting starts now')
        self.sync([(self.awa, self.s(self.awa, PHONE, 905, '*2', uptime='3d'))])
        self.assertEqual(self.usage().away_bytes, 5 * MB)

    def test_vouchers_and_members_without_a_rule_are_not_metered(self):
        gold = MemberPlan.objects.create(business=self.biz, name='Gold', price=300, duration_minutes=43200, max_devices=2)
        bob = self.member('bob', plan=gold)
        card = Voucher.objects.create(business=self.biz, router=self.router, code='ABC123', plan_name='Day', duration_minutes=1440,
                                      max_devices=1, status='active')
        rows = [(bob, self.s(bob, PHONE, 0)), (card, self.s(card, PHONE2, 0, '*5'))]
        self.sync(rows)
        self.sync([(bob, self.s(bob, PHONE, 900)), (card, self.s(card, PHONE2, 900, '*5'))], times=3)
        self.assertFalse(MemberRoamUsage.objects.exists())
        self.assertEqual(self.removed(), [])


class UsedUp(Base):
    def use_up(self, v=None):
        v = v or self.awa
        self.sync([(v, self.s(v, PHONE, 0, '*2'))])
        self.sync([(v, self.s(v, PHONE, 101, '*2'))])

    def test_away_stops_home_keeps_working(self):
        self.home(self.awa)
        self.sync([(self.awa, self.s(self.awa, HOME, 0, '*1')), (self.awa, self.s(self.awa, PHONE, 0, '*2'))])
        rows = [(self.awa, self.s(self.awa, HOME, 500, '*1')), (self.awa, self.s(self.awa, PHONE, 101, '*2'))]
        self.assertEqual(self.sync(rows), 0, 'one reading is not enough')
        self.assertTrue(self.usage().used_up_at)
        self.assertEqual(self.sync(rows), 1)
        self.assertEqual(self.removed(), ['*2'], 'the phone away is removed, the house stays online')
        self.assertIn('c-*2', self.svc.res['/ip/hotspot/cookie'].removed)
        self.assertTrue(VoucherEvent.objects.filter(voucher=self.awa, reason='Roaming data used up', event='note').exists())
        self.assertTrue(VoucherEvent.objects.filter(voucher=self.awa, reason='Roaming data used up', event='enforced').exists())

    def test_warning_once_before_the_end(self):
        self.home(self.awa)
        self.sync([(self.awa, self.s(self.awa, PHONE, 0, '*2'))])
        self.sync([(self.awa, self.s(self.awa, PHONE, 85, '*2'))])
        self.sync([(self.awa, self.s(self.awa, PHONE, 86, '*2'))])
        self.assertEqual(VoucherEvent.objects.filter(voucher=self.awa, reason='Roaming data almost used').count(), 1)
        self.assertIsNone(self.usage().used_up_at)

    def test_home_share_keeps_half_the_devices_at_a_bridged_home(self):
        # A bridged home: phones are seen one by one, home is the house's IP range.
        self.home(self.awa, mac='', ip='10.5.60.0/24', match='ip')
        home_rows = lambda mb: [(self.awa, self.s(self.awa, m, mb, sid, ip=f'10.5.60.{i}', uptime=up))
                                for i, (m, sid, up) in enumerate([(PHONE, '*1', '3h'), (PHONE2, '*2', '2h'),
                                                                   (PHONE3, '*3', '1h'), (HOME, '*4', '5m')], start=10)]
        self.sync([(self.awa, self.s(self.awa, 'AA:00:00:00:00:01', 0, '*9', ip='10.9.9.9'))] + home_rows(0))
        self.sync([(self.awa, self.s(self.awa, 'AA:00:00:00:00:01', 150, '*9', ip='10.9.9.9'))] + home_rows(1))
        self.assertTrue(self.usage().used_up_at)
        self.assertEqual(self.usage().home_bytes, 4 * MB)
        rows = [(self.awa, self.s(self.awa, 'AA:00:00:00:00:01', 150, '*9', ip='10.9.9.9'))] + home_rows(2)
        self.sync(rows)
        self.assertEqual(sorted(self.removed()), ['*3', '*4', '*9'],
                         '4 devices × 50 % = 2 stay at home (the ones online first); the device away stops')

    def test_chosen_devices_stay_on_at_home(self):
        self.home(self.awa, mac='', ip='10.5.60.0/24', match='ip')
        for slot, mac in enumerate([PHONE, PHONE2, PHONE3, HOME], start=1):
            VoucherDeviceBinding.objects.create(business=self.biz, voucher=self.awa, slot_no=slot, current_mac=mac)
        fr.set_home_slots(self.awa, ['3', '4'])
        with self.assertRaises(fr.RoamError):
            fr.set_home_slots(self.awa, ['1', '2', '3'])
        rows = lambda mb: [(self.awa, self.s(self.awa, m, mb, sid, ip=f'10.5.60.{i}', uptime=up))
                           for i, (m, sid, up) in enumerate([(PHONE, '*1', '3h'), (PHONE2, '*2', '2h'),
                                                              (PHONE3, '*3', '1h'), (HOME, '*4', '5m')], start=10)]
        self.sync(rows(0))
        MemberRoamUsage.objects.filter(member=self.awa).update(away_bytes=200 * MB)
        self.sync(rows(1))
        self.sync(rows(2))
        self.assertEqual(sorted(self.removed()), ['*1', '*2'])

    def test_top_up_gives_roaming_back_and_books_the_sale(self):
        self.home(self.awa)
        self.use_up()
        st, sale = fr.top_up(self.awa, 500, paid='25', method='cash', user=self.u)
        self.assertFalse(st['used_up'])
        self.assertIsNone(self.usage().used_up_at)
        self.assertEqual(self.usage().topup_mb, 500)
        self.assertEqual(sale.amount, Decimal('25.00'))
        self.assertEqual(VoucherSale.objects.get(pk=sale.pk).voucher_code, 'awa.k')
        cache.delete(f'fr:strike:{self.awa.pk}:{PHONE}')
        self.assertEqual(self.sync([(self.awa, self.s(self.awa, PHONE, 102, '*2'))], times=2), 0)
        with self.assertRaises(fr.RoamError):
            fr.top_up(self.awa, 0)

    def test_link_routers_get_a_queued_command(self):
        self.home(self.awa)
        self.use_up()
        rows = [(self.awa, self.s(self.awa, PHONE, 102, '*2'))]
        with mock.patch('core.voucher_history.channel', return_value='TapTap Link'), mock.patch('core.linkops.send') as send:
            fr.enforce(self.router, rows)
            fr.enforce(self.router, rows)
        send.assert_called_once()
        self.assertEqual(send.call_args[0][1:3], ('hotspot_kick', {'user': 'awa.k', 'mac': PHONE}))

    def test_a_fault_never_breaks_live_sync(self):
        self.home(self.awa)
        self.use_up()
        with mock.patch('core.device_lock.remove_session', side_effect=RuntimeError('router gone')):
            self.assertEqual(self.sync([(self.awa, self.s(self.awa, PHONE, 103, '*2'))], times=2), 0)

    def test_staff_switching_the_lock_off_leaves_the_member_free(self):
        lk = self.home(self.awa)
        lk.enabled = False
        lk.save()
        self.sync([(self.awa, self.s(self.awa, PHONE, 0, '*2'))])
        self.sync([(self.awa, self.s(self.awa, PHONE, 900, '*2'))], times=3)
        self.assertEqual(self.removed(), [])
        self.assertIsNone(fr.governs(self.awa))


class AwayAtOnce(Base):
    def test_only_n_devices_away_at_once_the_first_ones_stay(self):
        self.home(self.awa)
        PlanRoamRule.objects.filter(pk=self.rule.pk).update(away_at_once=2)
        rows = [(self.awa, self.s(self.awa, m, 1, sid, uptime=up))
                for m, sid, up in [(PHONE, '*1', '2h'), (PHONE2, '*2', '1h'), (PHONE3, '*3', '2m')]]
        self.sync(rows)
        self.sync(rows)
        self.assertEqual(self.removed(), ['*3'], 'the newcomer goes; the two devices that were out first stay')


class Learning(Base):
    def test_home_router_is_learned_never_a_phone(self):
        self.sync([(self.awa, self.s(self.awa, PHONE, 0, '*2'))])
        lk = MemberWifiLock.objects.get(member=self.awa)
        self.assertTrue(lk.from_plan and lk.learn and lk.enabled, 'Home + Roam plans give members a learning lock')
        self.assertFalse(lk.places.exists(), "a phone's random MAC is never learned as home")
        self.sync([(self.awa, self.s(self.awa, HOME, 0, '*1'))])
        self.assertEqual(list(lk.places.values_list('mac', flat=True)), [HOME])

    def test_wifi_lock_does_not_refuse_a_roaming_member(self):
        self.home(self.awa)
        self.sync([(self.awa, self.s(self.awa, PHONE, 0, '*2'))])
        self.sync([(self.awa, self.s(self.awa, PHONE, 10, '*2'))], times=3)
        self.assertEqual(self.removed(), [])
        self.assertEqual(MemberWifiLock.objects.get(member=self.awa).refused, 0)


class Periods(Base):
    def test_month_week_day_keys(self):
        now = timezone.now()
        for period, prefix in (('month', 'm'), ('week', 'w'), ('day', 'd')):
            self.rule.period = period
            start, key, resets = fr.window(self.rule, self.awa, now)
            self.assertTrue(key.startswith(prefix))
            self.assertTrue(start <= now < resets)

    def test_paid_period_starts_at_renewal_and_early_renewal_waits(self):
        now = timezone.now()
        Voucher.objects.filter(pk=self.awa.pk).update(used_at=now - timedelta(days=40))
        self.awa.refresh_from_db()
        MemberRenewal.objects.create(business=self.biz, member=self.awa, member_username='awa.k', plan_name='Family',
                                     renewed_at=now - timedelta(days=10), old_expires_at=now - timedelta(days=11))
        start, key, _ = fr.window(self.rule, self.awa, now)
        self.assertEqual(start, now - timedelta(days=10))
        fr.forget_window(self.awa)
        # renewed early (old period still had 5 days): the new roaming period starts when the old one ends
        MemberRenewal.objects.create(business=self.biz, member=self.awa, member_username='awa.k', plan_name='Family',
                                     renewed_at=now - timedelta(hours=1), old_expires_at=now + timedelta(days=5))
        start2, key2, resets2 = fr.window(self.rule, self.awa, now)
        self.assertEqual((start2, key2), (start, key))
        self.assertEqual(resets2, now + timedelta(days=5))


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'family-roam-portal'}})
class Portal(Base):
    def setUp(self):
        super().setUp()
        self.page = PortalPage.objects.create(business=self.biz, name='Login', slug='b-login', kind='login', is_published=True)
        self.home(self.awa)

    def check(self, mac, ip='10.5.50.20'):
        r = self.client.post(f'/p/{self.page.slug}/check/', json.dumps({'code': 'awa.k', 'password': 'secret1', 'member': True,
                                                                       'mac': mac, 'ip': ip}), content_type='application/json')
        return r.status_code, r.json()

    def test_away_login_works_while_data_is_left(self):
        code, d = self.check(PHONE)
        self.assertEqual(code, 200, d)
        self.assertTrue(d['success'])

    def test_used_up_away_is_sent_to_buy_a_voucher_home_still_works(self):
        MemberRoamUsage.objects.create(business=self.biz, member=self.awa, period_key=fr.window(self.rule, self.awa)[1],
                                       period_start=timezone.now(), away_bytes=100 * MB)
        code, d = self.check(PHONE)
        self.assertEqual(code, 403)
        self.assertEqual((d['kind'], d['title'], d['buy']), ('roam_used', 'Roaming data used up', True))
        self.assertIn('use a voucher', d['message'])
        self.assertIn('Awa’s house', d['message'])
        code, d = self.check(HOME)
        self.assertEqual(code, 200, d)

    def test_too_many_away_at_once(self):
        PlanRoamRule.objects.filter(pk=self.rule.pk).update(away_at_once=1)
        cache.set(f'fr:live:{self.awa.pk}', {'home': [], 'away': [PHONE2]}, 60)
        code, d = self.check(PHONE)
        self.assertEqual((code, d['kind']), (403, 'roam_busy'))
        self.assertEqual(self.check(PHONE2)[0], 200, 'the device already out may log in again')

    def test_router_state_endpoint_answers_too(self):
        MemberRoamUsage.objects.create(business=self.biz, member=self.awa, period_key=fr.window(self.rule, self.awa)[1],
                                       period_start=timezone.now(), away_bytes=100 * MB)
        r = self.client.post(f'/p/{self.page.slug}/state/', json.dumps({'code': 'awa.k', 'mac': PHONE, 'ip': '10.5.50.20'}),
                             content_type='text/plain')
        self.assertEqual(r.json().get('kind'), 'roam_used')


class Pages(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.u)

    def test_plan_rule_form_on_the_wifi_lock_page(self):
        r = self.client.get(reverse('member_wifi_lock'))
        self.assertContains(r, 'Home + Roam')
        self.assertContains(r, 'awa.k')
        r = self.client.post(reverse('member_wifi_lock'), {'action': 'roam_rule', 'plan': self.family.pk, 'roam_on': '1',
                                                           'roam_amount': '2', 'roam_unit': 'GB', 'roam_period': 'month',
                                                           'home_share': '50', 'away_at_once': '2', 'warn_at': '80'}, follow=True)
        self.assertContains(r, '2 GB')
        self.rule.refresh_from_db()
        self.assertEqual((self.rule.roam_mb, self.rule.period, self.rule.away_at_once), (2048, 'month', 2))
        self.assertTrue(MemberWifiLock.objects.get(member=self.awa).learn, 'current members learn their home router')
        r = self.client.post(reverse('member_wifi_lock'), {'action': 'roam_rule', 'plan': self.family.pk, 'roam_on': '1',
                                                           'roam_amount': '1', 'roam_unit': 'GB', 'away_at_once': '9'}, follow=True)
        self.assertContains(r, 'at most that many away at once')

    def test_member_page_card_top_up_and_home_devices(self):
        self.home(self.awa)
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=self.awa, slot_no=1, current_mac=HOME, label='TP-Link')
        r = self.client.get(reverse('member_detail', args=[self.awa.pk]))
        self.assertContains(r, 'Home + Roam')
        self.assertContains(r, 'roaming data')
        url = reverse('member_support', args=[self.awa.pk])
        r = self.client.post(url, {'action': 'roam_topup', 'roam_amount': '1', 'roam_unit': 'GB', 'paid': '40', 'method': 'cash'},
                             follow=True)
        self.assertContains(r, '1 GB of roaming data added')
        self.assertEqual(MemberRoamUsage.objects.get(member=self.awa).topup_mb, 1024)
        self.client.post(url, {'action': 'roam_home', 'home_slot': ['1']})
        self.assertEqual(MemberRoamSetting.objects.get(member=self.awa).home_slots, [1])

    def test_member_portal_shows_roaming_left(self):
        from core import member_self_service as svc
        self.home(self.awa)
        with mock.patch.object(svc, 'current_member', return_value=self.awa), mock.patch.object(svc, 'agreement_ok', return_value=True):
            r = self.client.get(reverse('member_portal'))
        self.assertContains(r, 'Roaming data')
        self.assertContains(r, '100 MB')
