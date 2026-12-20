"""Change plan for a whole batch or one voucher (core/plan_swap.py) — and the batch page's old "Swap profile", which
moved only the router profile (the vouchers kept the old plan's time and price, and an EasyHotSpot box moved them to
the new plan while TapTap still showed the old one)."""
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import plan_swap as PS
from core.models import (AgentCommand, Business, PlanSwap, Router, RouterAgent, RouterHotspotUser, Voucher, VoucherBatch,
                         VoucherPlan)


class FakeRes:
    def __init__(self, svc, path):
        self.svc, self.path = svc, path

    def get(self, **kw):
        return [r for r in self.svc.db.get(self.path, []) if all(str(r.get(k)) == str(v) for k, v in kw.items())]

    def set(self, id=None, **kw):
        self.svc.calls.append((self.path, id, kw))


class FakeSvc:
    db, calls = {}, []

    def __init__(self, router, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def connect(self):
        return self

    def close(self):
        pass

    def resource(self, path):
        return FakeRes(self, path)

    def ensure_hotspot_profile(self, name, shared, rate):
        FakeSvc.calls.append(('ensure', name, shared, rate))

    def upsert_voucher(self, code, profile, **kw):
        FakeSvc.calls.append(('upsert', code, profile, kw))
        return True, '*9'


@override_settings(CELERY_TASK_ALWAYS_EAGER=True)
class Base(TestCase):
    def setUp(self):
        cache.clear()
        p = mock.patch('core.portal_deploy.schedule_redeploy')
        p.start()
        self.addCleanup(p.stop)
        FakeSvc.db, FakeSvc.calls = {'/ip/hotspot/user': []}, []
        self.now = timezone.now()
        self.owner = User.objects.create_user('o@x.gm', 'o@x.gm', 'pw-123456')
        self.b = Business.objects.create(user=self.owner, business_name='Kerr Wi-Fi', owner_name='O', phone='7000001',
                                         trial_ends_at=self.now + timedelta(days=30), feature_tier='pro')
        self.link = Router.objects.create(business=self.b, name='Shop', ip_address='10.0.0.2', username='a', password='b',
                                          connection_mode='agent')
        RouterAgent.objects.create(router=self.link, token_hash='h' * 64, last_seen_at=self.now, enrolled_at=self.now)
        self.box = Router.objects.create(business=self.b, name='EHS box', ip_address='10.0.0.3', username='a', password='b',
                                         connection_mode='agent')
        RouterAgent.objects.create(router=self.box, token_hash='i' * 64, last_seen_at=self.now, enrolled_at=self.now,
                                   board='EasyHotSpot x86_64')
        self.api = Router.objects.create(business=self.b, name='hAP', ip_address='10.9.8.7', username='u', password='p')
        self.day = VoucherPlan.objects.create(business=self.b, name='1-DAY', price=25, duration_minutes=1440, max_devices=1)
        self.week = VoucherPlan.objects.create(business=self.b, name='7-DAYS', price=120, duration_minutes=10080, max_devices=2)
        self.hour = VoucherPlan.objects.create(business=self.b, name='1-HOUR', price=10, duration_minutes=60, max_devices=1)
        self.batch = VoucherBatch.objects.create(business=self.b, name='Shop stock', plan=self.day, quantity=5)
        started = self.now - timedelta(hours=2)
        self.unsold = self.mk('AB0001')
        self.sold = self.mk('AB0002', sold_at=self.now)
        self.in_use = self.mk('AB0003', sold_at=started, used_at=started, expires_at=started + timedelta(days=1))
        self.expired = self.mk('AB0004', status='expired', used_at=started - timedelta(days=2))
        self.off = self.mk('AB0005', status='disabled')

    def mk(self, code, router=None, source='taptap', batch=True, **kw):
        return Voucher.objects.create(**{'business': self.b, 'batch': self.batch if batch else None, 'router': router or self.link,
                                         'code': code, 'plan_name': '1-DAY', 'price': 25, 'duration_minutes': 1440, 'max_devices': 1,
                                         'source': source, 'mikrotik_sync_status': 'Synced', **kw})

    def fresh(self, v):
        return Voucher.objects.get(pk=v.pk)

    def batch_vouchers(self):
        return list(Voucher.objects.filter(batch=self.batch).select_related('router'))


class EngineTests(Base):
    def test_preview_changes_nothing(self):
        d = PS.preview(self.b, self.batch_vouchers(), self.week)
        self.assertEqual((d['moved'], d['unused'], d['in_use'], d['repriced']), (3, 3, 0, 2))
        self.assertEqual(d['skipped'], {'in_use_stays': 1, 'gone': 1})
        self.assertEqual((d['value_before'], d['value_after']), (50.0, 240.0))
        self.assertEqual(self.fresh(self.unsold).plan_name, '1-DAY')

    def test_a_batch_really_changes_plan(self):
        with self.captureOnCommitCallbacks(execute=True):
            sw = PS.apply(self.b, self.batch_vouchers(), self.week, self.owner, batch=self.batch)
        v = self.fresh(self.unsold)
        self.assertEqual((v.plan_name, v.duration_minutes, v.max_devices, v.price, v.router_profile), ('7-DAYS', 10080, 2, 120, ''))
        self.assertEqual((self.fresh(self.sold).plan_name, self.fresh(self.sold).price), ('7-DAYS', 25))   # sold: its price
        self.assertEqual(self.fresh(self.in_use).plan_name, '1-DAY')
        self.assertEqual(self.fresh(self.expired).plan_name, '1-DAY')
        self.assertEqual(VoucherBatch.objects.get(pk=self.batch.pk).plan, self.week)
        self.assertEqual((sw.moved, sw.counts['repriced']), (3, 2))
        cmd = AgentCommand.objects.get(router=self.link, kind='hotspot_users')        # TapTap's own: sent again
        users = {u['n']: u for u in cmd.params['users']}
        self.assertEqual((users['AB0001']['prof'], users['AB0001']['lim']), ('7-DAYS', '14d'))   # 7 days × 2 devices
        self.assertTrue(self.unsold.events.filter(detail__text__startswith='Plan changed: 1-DAY → 7-DAYS').exists())

    def test_a_send_still_waiting_gets_the_new_plan(self):
        """A send of the vouchers was waiting in the Link queue (TapTap holds new sends back while one waits):
        it must not take the old plan to the router after the change."""
        from core.agent import push_pending_vouchers
        Voucher.objects.filter(batch=self.batch).update(mikrotik_sync_status='Pending')
        self.assertTrue(push_pending_vouchers(self.link))
        waiting = AgentCommand.objects.get(router=self.link, kind='hotspot_users', status='queued')
        self.assertEqual({u['n']: u['prof'] for u in waiting.params['users']}['AB0001'], '1-DAY')
        with self.captureOnCommitCallbacks(execute=True):
            PS.apply(self.b, self.batch_vouchers(), self.week, self.owner, batch=self.batch)
        waiting.refresh_from_db()
        rows = {u['n']: u for u in waiting.params['users']}
        self.assertEqual((rows['AB0001']['prof'], rows['AB0001']['lim']), ('7-DAYS', '14d'))
        self.assertEqual(rows['AB0003']['prof'], '1-DAY')                               # in use: it stayed
        self.assertIn('7-DAYS', {p['name'] for p in waiting.params['profiles']})

    def test_in_use_keep_or_fresh_and_nobody_is_cut_off(self):
        end = self.in_use.expires_at
        PS.apply(self.b, [self.in_use], self.week, self.owner, in_use='keep')
        v = self.fresh(self.in_use)
        self.assertEqual((v.plan_name, v.expires_at, v.max_devices, v.duration_minutes), ('7-DAYS', end, 2, 1440))
        PS.apply(self.b, [v], self.day, self.owner, in_use='keep')
        PS.apply(self.b, [self.fresh(v)], self.week, self.owner, in_use='fresh')
        v = self.fresh(v)
        self.assertEqual((v.duration_minutes, v.expires_at), (10080, v.used_at + timedelta(days=7)))
        with self.assertRaisesMessage(PS.SwapError, 'would leave them no time'):
            PS.apply(self.b, [v], self.hour, self.owner, in_use='fresh')                  # used 2 h of a 1-hour plan
        self.assertEqual(self.fresh(v).plan_name, '7-DAYS')

    def test_vouchers_made_on_a_box_move_in_one_command_with_the_box_rules(self):
        mine = [self.mk('EHS001', router=self.box, source='mikrotik'),
                self.mk('EHS002', router=self.box, source='mikrotik', sold_at=self.now, used_at=self.now, expires_at=self.now + timedelta(days=1))]
        PS.apply(self.b, mine, self.week, self.owner, in_use='keep')
        cmd = AgentCommand.objects.get(router=self.box, kind='hotspot_users_plan')
        self.assertTrue(cmd.params['box'])
        users = {u['n']: u for u in cmd.params['users']}
        self.assertEqual(users['EHS001'], {'n': 'EHS001', 'price': '120.00'})            # the box's plan decides the time
        self.assertEqual(users['EHS002'], {'n': 'EHS002', 'mode': 'keep'})
        from core.agent import command_body
        body = command_body(cmd)
        self.assertIn('profile="7-DAYS" ehs-price="120.00"', body)
        self.assertIn('ehs-plan-mode=keep', body)

    def test_vouchers_made_on_a_mikrotik_get_the_profile_and_the_plans_time(self):
        mine = [self.mk('MK001', router=self.link, source='mikrotik', batch=False)]
        PS.apply(self.b, mine, self.week, self.owner)
        cmd = AgentCommand.objects.get(router=self.link, kind='hotspot_users_plan')
        self.assertEqual((cmd.params['box'], cmd.params['users']), (False, [{'n': 'MK001', 'lim': '7d'}]))
        from core.agent import command_body
        self.assertNotIn('ehs-', command_body(cmd))                                   # no RouterOS has those fields

    def test_direct_api_router(self):
        v = self.mk('MK002', router=self.api, source='mikrotik', batch=False)
        FakeSvc.db['/ip/hotspot/user'] = [{'id': '*7', 'name': 'MK002', 'profile': '1-DAY'}]
        RouterHotspotUser.objects.create(business=self.b, router=self.api, username='MK002', profile='1-DAY', is_present=True)
        with mock.patch('core.mikrotik.MikroTikService', FakeSvc):
            sw = PS.apply(self.b, [v], self.week, self.owner)
        self.assertIn(('ensure', '7-DAYS', 2, ''), FakeSvc.calls)
        self.assertIn(('/ip/hotspot/user', '*7', {'profile': '7-DAYS', 'limit-uptime': '7d'}), FakeSvc.calls)
        self.assertEqual(RouterHotspotUser.objects.get(username='MK002').profile, '7-DAYS')
        self.assertTrue(sw.routers[0]['ok'])

    def test_undo(self):
        sw = PS.apply(self.b, self.batch_vouchers(), self.week, self.owner, batch=self.batch)
        Voucher.objects.filter(pk=self.unsold.pk).update(sold_at=self.now)               # sold at 120 since
        Voucher.objects.filter(pk=self.off.pk).update(plan_name='1-HOUR')               # moved again since
        self.assertEqual(PS.undo(sw, self.owner), 2)
        self.assertEqual((self.fresh(self.unsold).plan_name, self.fresh(self.unsold).price, self.fresh(self.unsold).duration_minutes),
                         ('1-DAY', 120, 1440))
        self.assertEqual(self.fresh(self.off).plan_name, '1-HOUR')
        self.assertEqual(VoucherBatch.objects.get(pk=self.batch.pk).plan, self.day)
        with self.assertRaisesMessage(PS.SwapError, 'already undone'):
            PS.undo(PlanSwap.objects.get(pk=sw.pk), self.owner)

    def test_a_sealed_plan_stays_as_sold(self):
        VoucherPlan.objects.filter(pk=self.day.pk).update(sale_lock='sealed')
        with self.assertRaisesMessage(PS.SwapError, 'sealed'):
            PS.apply(self.b, self.batch_vouchers(), self.week, self.owner)


class PageTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def test_the_old_swap_to_another_plan_now_moves_the_vouchers(self):
        """The bug: the vouchers kept 1-DAY (its time and price) with only the 7-DAYS profile on the router."""
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(reverse('batch_health_action', args=[self.batch.pk]), {'action': 'swap', 'target': f'plan:{self.week.pk}'},
                                 follow=True)
        self.assertContains(r, 'moved to plan 7-DAYS')
        v = self.fresh(self.unsold)
        self.assertEqual((v.plan_name, v.duration_minutes, v.price, v.router_profile), ('7-DAYS', 10080, 120, ''))
        self.assertEqual(VoucherBatch.objects.get(pk=self.batch.pk).plan, self.week)

    def test_batch_page_window_preview_change_and_undo(self):
        r = self.client.get(reverse('batch_detail', args=[self.batch.pk]))
        self.assertContains(r, 'id="psModal"')
        self.assertContains(r, f'value="{self.week.pk}"')
        r = self.client.get(reverse('batch_plan_preview', args=[self.batch.pk]), {'to': self.week.pk, 'in_use': 'keep'})
        self.assertEqual((r.json()['moved'], r.json()['in_use']), (4, 1))
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(reverse('batch_plan_change', args=[self.batch.pk]), {'to': self.week.pk, 'in_use': 'stay', 'reprice': '1'},
                                 follow=True)
        self.assertContains(r, '3 vouchers now on 7-DAYS')
        self.assertContains(r, 'Plan changes')
        sw = PlanSwap.objects.get()
        r = self.client.post(reverse('plan_swap_undo', args=[sw.pk]), follow=True)
        self.assertContains(r, 'Undone: 3 vouchers back on 1-DAY')

    def test_voucher_page(self):
        r = self.client.get(reverse('voucher_detail', args=[self.unsold.pk]))
        self.assertContains(r, 'data-bs-target="#psModal"')
        self.assertNotContains(r, 'name="in_use" value="fresh"')
        r = self.client.post(reverse('voucher_plan_change', args=[self.unsold.pk]), {'to': self.week.pk, 'reprice': '1'}, follow=True)
        self.assertContains(r, '1 voucher now on 7-DAYS')
        self.assertContains(r, 'Undo')
        self.assertContains(self.client.get(reverse('voucher_detail', args=[self.in_use.pk])), 'name="in_use" value="fresh"')
        self.assertNotContains(self.client.get(reverse('voucher_detail', args=[self.expired.pk])), 'id="psModal"')

    def test_the_voucher_profile_picker_uses_the_same_rules(self):
        self.client.post(reverse('voucher_set_profile', args=[self.unsold.pk]), {'profile': f'plan:{self.week.pk}'})
        v = self.fresh(self.unsold)
        self.assertEqual((v.plan_name, v.price), ('7-DAYS', 120))                         # not sold: the plan's price
        self.assertEqual(PlanSwap.objects.get().voucher_id, v.pk)


class FollowTheBoxTests(Base):
    """The box changed a batch's plan (its batch page): TapTap's batch and prices follow (core/ehs_sync.py)."""

    def test_batch_plan_and_moved_price_follow_once(self):
        from core import ehs_sync
        self.batch.note = ehs_sync.NOTE.format('abc123')
        self.batch.save(update_fields=['note'])
        v = self.mk('BOX001', router=self.box, source='mikrotik')
        row = {'name': 'BOX001', 'profile': '7-DAYS', 'ehs-price': '120.00', 'ehs-batch': 'abc123', 'ehs-batch-plan': '7-DAYS',
               'ehs-plan-moved': '2026-12-20T20:00:00+00:00'}
        ehs_sync.attach(v, row, self.box, {})
        self.assertEqual(VoucherBatch.objects.get(pk=self.batch.pk).plan, self.week)
        self.assertEqual(self.fresh(v).price, 120)
        Voucher.objects.filter(pk=v.pk).update(price=110)                                # repriced in TapTap afterwards
        ehs_sync.attach(self.fresh(v), row, self.box, {})
        self.assertEqual(self.fresh(v).price, 110)                                       # the same change: not again
        ehs_sync.attach(self.fresh(v), {**row, 'ehs-plan-moved': '2026-12-21T08:00:00+00:00'}, self.box, {})
        self.assertEqual(self.fresh(v).price, 120)                                       # a new change on the box
        Voucher.objects.filter(pk=v.pk).update(sold_at=self.now, price=99)
        ehs_sync.attach(self.fresh(v), {**row, 'ehs-plan-moved': '2026-12-22T08:00:00+00:00'}, self.box, {})
        self.assertEqual(self.fresh(v).price, 99)                                        # sold: never


class LinkCommandTests(TestCase):
    def test_the_plan_command_is_checked(self):
        from core.agent import queue
        r = SimpleNamespace(pk=1)
        with self.assertRaisesMessage(ValueError, 'Invalid plan change'):
            with mock.patch('core.agent.AgentCommand.objects.create'):
                queue(r, 'hotspot_users_plan', {'profile': {'name': '7-DAYS'}, 'users': [{'n': 'A"; /system reset'}]})
