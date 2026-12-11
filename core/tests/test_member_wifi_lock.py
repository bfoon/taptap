"""Wi-Fi router lock: a member's login works only through their own Wi-Fi router (core/member_wifi_lock.py)."""
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import member_wifi_lock as wl
from core.models import (Business, MemberWifiLock, MemberWifiPlace, MemberWifiSighting, PlanWifiLock, PortalPage, Router, Voucher,
                         VoucherEvent)
from core.models_member_plans import MemberPlan, MemberPlanAssignment

HOME = '1C:3B:F3:12:AB:7E'       # the member's home router (does NAT: every phone behind it shows this MAC)
FRIEND = '6A:11:22:33:44:55'     # a friend somewhere else, using the shared login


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


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'wifi-lock-tests'}})
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.u = User.objects.create_user('owner', 'o@x.gm', 'pw-123456')
        self.biz = Business.objects.create(user=self.u, business_name='Kunda Net', owner_name='Awa', phone='7000000',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=self.biz, name='Main', ip_address='10.0.0.1', username='a', password='p')
        self.gold = MemberPlan.objects.create(business=self.biz, name='Gold', price=300, duration_minutes=43200, max_devices=2)
        self.awa = self.member('awa.k')

    def member(self, code, plan=None):
        plan = plan or self.gold
        m = Voucher.objects.create(business=self.biz, router=self.router, code=code, password='secret1', login_type='member',
                                   plan_name=plan.name, router_profile=plan.router_profile_name, source='taptap', price=plan.price,
                                   max_devices=plan.max_devices, status='active', used_at=timezone.now(),
                                   expires_at=timezone.now() + timedelta(days=20))
        MemberPlanAssignment.objects.create(member=m, plan=plan)
        return m

    def lock(self, v, *places, match='mac', learn=False, max_places=1):
        lk = MemberWifiLock.objects.create(member=v, business=self.biz, match=match, learn=learn, max_places=max_places)
        for mac, ip in places:
            MemberWifiPlace.objects.create(lock=lk, mac=mac, ip=ip)
        return lk

    def session(self, v, mac, ip='10.5.50.20', sid='*1'):
        return {'.id': sid, 'id': sid, 'user': v.code, 'mac-address': mac, 'address': ip, 'bytes-in': '100', 'bytes-out': '100'}

    def sync(self, rows, times=1):
        svc = FakeSvc([dict(s) for _, s in rows], [{'id': 'c1', 'user': v.code, 'mac-address': s['mac-address']} for v, s in rows])
        n = 0
        for _ in range(times):
            n += wl.enforce(self.router, rows, svc=svc)
        return n, svc


class Matching(Base):
    def test_ip_rules(self):
        self.assertEqual(wl.norm_ip_rule(' 10.5.50.7 '), '10.5.50.7')
        self.assertEqual(wl.norm_ip_rule('10.5.60.9/24'), '10.5.60.0/24')
        self.assertEqual(wl.norm_ip_rule('10.5.50.20-10.5.50.10'), '10.5.50.10-10.5.50.20')
        self.assertEqual(wl.norm_ip_rule('10.5.50.7/32'), '10.5.50.7')
        with self.assertRaises(wl.LockError):
            wl.norm_ip_rule('10.5.50')
        self.assertTrue(wl.ip_in('10.5.60.0/24', '10.5.60.77'))
        self.assertFalse(wl.ip_in('10.5.60.0/24', '10.5.61.1'))
        self.assertTrue(wl.ip_in('10.5.50.10-10.5.50.20', '10.5.50.15'))
        self.assertFalse(wl.ip_in('10.5.50.10-10.5.50.20', '10.5.50.21'))
        self.assertFalse(wl.ip_in('10.5.50.7', ''))

    def test_every_filled_field_must_match(self):
        p = MemberWifiPlace(mac=HOME, ip='10.5.50.20')
        self.assertTrue(wl.place_matches(p, HOME.lower(), '10.5.50.20'))
        self.assertFalse(wl.place_matches(p, HOME, '10.5.50.21'))
        self.assertFalse(wl.place_matches(p, FRIEND, '10.5.50.20'))
        self.assertFalse(wl.place_matches(MemberWifiPlace(), HOME, '10.5.50.20'))


class LiveSync(Base):
    def test_shared_login_elsewhere_is_disconnected_home_stays(self):
        self.lock(self.awa, (HOME, ''))
        rows = [(self.awa, self.session(self.awa, HOME, sid='*1')), (self.awa, self.session(self.awa, FRIEND, '10.5.50.99', sid='*2'))]
        n, svc = self.sync(rows)
        self.assertEqual(n, 0, 'one reading is not enough — never cut someone off on a single glimpse')
        n, svc = self.sync(rows)
        self.assertEqual(n, 1)
        self.assertEqual(svc.res['/ip/hotspot/active'].removed, ['*2'], 'only the friend is removed, home stays online')
        self.assertEqual(svc.res['/ip/hotspot/cookie'].removed, ['c1'][:0] + [c['id'] for c in svc.res['/ip/hotspot/cookie'].rows
                                                                             if c['mac-address'] == FRIEND])
        lk = MemberWifiLock.objects.get(member=self.awa)
        self.assertEqual((lk.refused, lk.last_refused_mac), (1, FRIEND))
        self.assertTrue(VoucherEvent.objects.filter(voucher=self.awa, event='enforced', reason='Not on its Wi-Fi router').exists())

    def test_not_locked_members_and_vouchers_are_never_touched(self):
        bob = self.member('bob')
        card = Voucher.objects.create(business=self.biz, router=self.router, code='ABC123', plan_name='Day', duration_minutes=1440,
                                      max_devices=1, status='active')
        rows = [(bob, self.session(bob, FRIEND)), (card, self.session(card, FRIEND))]
        n, svc = self.sync(rows, times=3)
        self.assertEqual(n, 0)
        self.assertEqual(svc.res['/ip/hotspot/active'].removed, [])
        self.assertTrue(MemberWifiSighting.objects.filter(member=bob, mac=FRIEND).exists(), 'members are still seen, for the radar')
        self.assertFalse(MemberWifiSighting.objects.filter(member=card).exists())

    def test_lock_off_or_paused_member_is_left_alone(self):
        lk = self.lock(self.awa, (HOME, ''))
        lk.enabled = False
        lk.save()
        self.assertEqual(self.sync([(self.awa, self.session(self.awa, FRIEND))], times=3)[0], 0)

    def test_learns_the_first_router_then_refuses_others(self):
        self.lock(self.awa, learn=True)
        self.sync([(self.awa, self.session(self.awa, HOME))])
        place = MemberWifiPlace.objects.get(lock__member=self.awa)
        self.assertEqual((place.mac, place.ip, place.learned), (HOME, '', True))
        n, svc = self.sync([(self.awa, self.session(self.awa, FRIEND, sid='*9'))], times=2)
        self.assertEqual(n, 1)
        self.assertEqual(svc.res['/ip/hotspot/active'].removed, ['*9'])

    def test_mac_and_ip_and_networks(self):
        self.lock(self.awa, (HOME, '10.5.50.20'), match='mac_ip')
        self.assertEqual(self.sync([(self.awa, self.session(self.awa, HOME, '10.5.50.20'))], times=2)[0], 0)
        cache.clear()
        self.assertEqual(self.sync([(self.awa, self.session(self.awa, HOME, '10.5.50.21'))], times=2)[0], 1, 'same MAC, other IP')
        cache.clear()
        bob = self.member('bob')
        self.lock(bob, ('', '10.5.60.0/24'), match='ip')
        self.assertEqual(self.sync([(bob, self.session(bob, FRIEND, '10.5.60.40'))], times=2)[0], 0)
        self.assertEqual(self.sync([(bob, self.session(bob, FRIEND, '10.5.70.40'))], times=2)[0], 1)

    def test_plan_rule_locks_new_members_to_their_first_router(self):
        PlanWifiLock.objects.create(plan=self.gold, learn_first=True)
        self.sync([(self.awa, self.session(self.awa, HOME))])
        lk = MemberWifiLock.objects.get(member=self.awa)
        self.assertTrue(lk.from_plan and lk.enabled)
        self.assertEqual(list(lk.places.values_list('mac', flat=True)), [HOME])

    def test_link_routers_get_a_queued_command(self):
        self.lock(self.awa, (HOME, ''))
        rows = [(self.awa, self.session(self.awa, FRIEND))]
        with mock.patch('core.voucher_history.channel', return_value='TapTap Link'), mock.patch('core.linkops.send') as send:
            wl.enforce(self.router, rows)
            wl.enforce(self.router, rows)
        send.assert_called_once()
        self.assertEqual(send.call_args[0][1:3], ('hotspot_kick', {'user': 'awa.k', 'mac': FRIEND}))

    def test_a_fault_never_breaks_live_sync(self):
        self.lock(self.awa, (HOME, ''))
        with mock.patch('core.device_lock.remove_session', side_effect=RuntimeError('router gone')):
            self.assertEqual(self.sync([(self.awa, self.session(self.awa, FRIEND))], times=2)[0], 0)


class Portal(Base):
    def setUp(self):
        super().setUp()
        self.page = PortalPage.objects.create(business=self.biz, name='Login', slug='b-login', kind='login', is_published=True)

    def check(self, mac, ip='10.5.50.20'):
        r = self.client.post(f'/p/{self.page.slug}/check/', json.dumps({'code': 'awa.k', 'password': 'secret1', 'member': True,
                                                                       'mac': mac, 'ip': ip}), content_type='application/json')
        return r.status_code, r.json()

    def test_shared_login_is_refused_on_the_portal(self):
        lk = self.lock(self.awa, (HOME, ''))
        MemberWifiPlace.objects.filter(lock=lk).update(label='Awa’s house')
        code, d = self.check(FRIEND)
        self.assertEqual(code, 403)
        self.assertEqual(d['title'], 'This membership works on its own Wi-Fi')
        self.assertIn('Awa’s house', d['message'])
        code, d = self.check(HOME)
        self.assertNotEqual(d.get('title'), 'This membership works on its own Wi-Fi')

    def test_learning_lock_does_not_refuse_on_the_portal(self):
        self.lock(self.awa, learn=True)
        self.assertNotEqual(self.check(FRIEND)[1].get('title'), 'This membership works on its own Wi-Fi')


class Pages(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.u)

    def test_member_page_saves_and_turns_off(self):
        url = reverse('member_support', args=[self.awa.pk])
        r = self.client.get(reverse('member_detail', args=[self.awa.pk]))
        self.assertContains(r, 'Wi-Fi router lock')
        r = self.client.post(url, {'action': 'wifi_lock', 'enabled': '1', 'match': 'mac', 'place_label': ['Home', ''],
                                   'place_mac': [HOME.lower().replace(':', '-'), ''], 'place_ip': ['', '']}, follow=True)
        self.assertContains(r, 'can now only connect through Home')
        lk = MemberWifiLock.objects.get(member=self.awa)
        self.assertEqual(list(lk.places.values_list('mac', flat=True)), [HOME])
        r = self.client.post(url, {'action': 'wifi_lock', 'enabled': '1', 'match': 'mac', 'place_label': ['x'], 'place_mac': ['nonsense'],
                                   'place_ip': ['']}, follow=True)
        self.assertContains(r, 'is not a MAC address')
        self.assertEqual(lk.places.count(), 1, 'a wrong entry changes nothing')
        self.client.post(url, {'action': 'wifi_lock_off'})
        lk.refresh_from_db()
        self.assertFalse(lk.enabled)

    def test_lock_to_a_place_it_was_seen_at(self):
        MemberWifiSighting.objects.create(business=self.biz, member=self.awa, router=self.router, mac=HOME, ip='10.5.50.20',
                                          last_seen=timezone.now())
        r = self.client.get(reverse('member_detail', args=[self.awa.pk]))
        self.assertContains(r, 'Lock to this')
        s = MemberWifiSighting.objects.get()
        self.client.post(reverse('member_support', args=[self.awa.pk]), {'action': 'wifi_lock_here', 'sighting': s.pk, 'match': 'mac'})
        lk = MemberWifiLock.objects.get(member=self.awa)
        self.assertTrue(lk.enabled)
        self.assertEqual(list(lk.places.values_list('mac', 'ip')), [(HOME, '')])

    def test_radar_and_plan_rules_page(self):
        now = timezone.now()
        for i in range(4):                      # seen at 4 places, plan allows 2 devices
            MemberWifiSighting.objects.create(business=self.biz, member=self.awa, mac=f'6A:00:00:00:00:0{i}', last_seen=now)
        r = self.client.get(reverse('member_wifi_lock'))
        self.assertContains(r, 'Sharing radar')
        self.assertContains(r, 'awa.k')
        self.client.post(reverse('member_wifi_lock'), {'action': 'learn', 'member': self.awa.pk})
        self.assertTrue(MemberWifiLock.objects.get(member=self.awa).learn)
        self.assertEqual(wl.radar(self.biz), [], 'locked members leave the radar')
        bob = self.member('bob')
        r = self.client.post(reverse('member_wifi_lock'), {'action': 'plan_rule', 'plan': self.gold.pk, 'learn_first': '1', 'match': 'mac',
                                                            'places': '1', 'apply_now': '1'}, follow=True)
        self.assertContains(r, 'locked to the router of their first login')
        self.assertTrue(PlanWifiLock.objects.get(plan=self.gold).learn_first)
        self.assertTrue(MemberWifiLock.objects.get(member=bob).from_plan)
        self.assertContains(self.client.get(reverse('members')), 'Wi-Fi lock')
