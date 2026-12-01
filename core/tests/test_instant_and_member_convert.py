"""Instant saves (core/instant.py) and "Change to a normal voucher" for members (core/member_convert.py)."""
import json
import time
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import instant, member_convert, voucher_history as vh
from core.models import AgentCommand, Business, PortalPage, Router, RouterAgent, Voucher, VoucherEvent
from core.models_member_plans import MemberConversion, MemberPlan, MemberPlanAssignment


def _biz(name='owner'):
    u = User.objects.create_user(name, f'{name}@x.gm', 'pw')
    biz = Business.objects.create(user=u, business_name='Kunda Net', owner_name='O', phone='1',
                                  trial_ends_at=timezone.now() + timedelta(days=30))
    return u, biz


@override_settings(CELERY_TASK_ALWAYS_EAGER=True)
class InstantSteps(TestCase):
    """Direct API routers: the page never waits for the router; the worker sends it, in order."""

    def setUp(self):
        cache.clear()
        self.user, self.biz = _biz()
        self.router = Router.objects.create(business=self.biz, name='hAP', ip_address='10.0.0.1', username='a', password='b')
        self.assertEqual(vh.channel(self.router), 'Direct API')
        now = timezone.now()
        self.v = Voucher.objects.create(business=self.biz, router=self.router, code='ABC123', plan_name='Day',
                                        duration_minutes=1440, used_at=now - timedelta(hours=1),
                                        expires_at=now + timedelta(hours=23), source='taptap', mikrotik_sync_status='Synced')

    def test_router_step_is_queued_during_a_save_and_runs_after(self):
        with mock.patch('core.mikrotik.MikroTikService') as svc:
            with self.captureOnCommitCallbacks() as callbacks:
                with instant.deferred():
                    via, text, ok = vh._router_apply(self.v, 'disable', user=self.user)
            self.assertEqual((via, text, ok), ('Direct API', instant.SENDING, True))
            svc.assert_not_called()                              # nobody waited for the router
        self.assertEqual(instant.jobs(self.v.pk)[0]['state'], 'queued')
        with mock.patch('core.voucher_history._router_apply', return_value=('Direct API', 'Disabled on the router', True)) as fn:
            for cb in callbacks:
                cb()
        fn.assert_called_once()
        self.assertEqual(fn.call_args.args[1], 'disable')
        self.assertEqual(fn.call_args.kwargs['user'], self.user)
        job = instant.jobs(self.v.pk)[0]
        self.assertEqual((job['state'], job['text']), ('done', 'Disabled on the router'))

    def test_outside_a_save_it_still_runs_at_once(self):
        with mock.patch('core.mikrotik.MikroTikService') as svc:
            svc.return_value.connect.side_effect = ConnectionError('offline')
            via, text, ok = vh._router_apply(self.v, 'disable')
        self.assertFalse(ok)                                     # tasks / scripts keep their real answer
        self.assertEqual(instant.jobs(self.v.pk), [])

    def test_steps_run_in_order_and_a_failure_does_not_stop_the_rest(self):
        calls = []

        def push(v):
            calls.append(len(calls))
            if len(calls) == 1:
                raise ConnectionError('router offline')
            return True
        with mock.patch('core.views_agents.push_one', side_effect=push):
            with self.captureOnCommitCallbacks(execute=True):
                with instant.deferred():
                    instant.later(self.v, 'push')
                    instant.later(self.v, 'push')
        self.assertEqual(calls, [0, 1])
        newest, oldest = instant.jobs(self.v.pk)
        self.assertEqual((oldest['state'], newest['state']), ('failed', 'done'))
        self.assertIn('router offline', oldest['text'])

    def test_a_failed_save_cancels_its_router_steps(self):
        with self.captureOnCommitCallbacks() as callbacks:
            with self.assertRaises(RuntimeError):
                with instant.deferred():
                    instant.later(self.v, 'push')
                    raise RuntimeError('the form had an error')
        self.assertEqual(callbacks, [])                          # nothing started
        self.assertEqual(instant.jobs(self.v.pk)[0]['state'], 'cancelled')
        with mock.patch('core.views_agents.push_one') as push:
            instant.run_queue(self.v.pk)
        push.assert_not_called()

    def test_fast_lane_send_waits_behind_the_queued_steps(self):
        from core import voucher_fastlane as fl
        with self.captureOnCommitCallbacks() as callbacks:
            with instant.deferred():
                instant.later(self.v, 'apply', 'enable', action='enable', minutes=60)
                fl._local.pending = {self.v.pk}
                with mock.patch('core.voucher_fastlane.sync_now') as now:
                    fl._flush()
                now.assert_not_called()                          # it goes into the queue, after "add time"
        order = []
        with mock.patch('core.voucher_history._router_apply', side_effect=lambda *a, **k: order.append('apply') or ('Direct API', 'ok', True)), \
                mock.patch('core.voucher_fastlane.sync_now', side_effect=lambda *a, **k: order.append('sync') or {'hAP': 'sent'}):
            for cb in callbacks:
                cb()
        self.assertEqual(order, ['apply', 'sync'])

    def test_disable_page_answers_at_once_and_the_history_line_is_corrected(self):
        self.client.force_login(self.user)
        with mock.patch('core.mikrotik.MikroTikService') as svc, mock.patch('core.voucher_fastlane.sync_now', return_value={}):
            with self.captureOnCommitCallbacks() as callbacks:
                t0 = time.time()
                r = self.client.post(reverse('disable_voucher', args=[self.v.pk]), {'reason': 'customer left'})
                self.assertLess(time.time() - t0, 5)
            self.assertEqual(r.status_code, 302)
            svc.assert_not_called()
            ev = VoucherEvent.objects.filter(voucher=self.v).order_by('-pk').first()
            self.assertEqual(ev.router_result, instant.SENDING)
            with mock.patch('core.voucher_history._router_apply', return_value=('Direct API', 'Disabled and signed out', True)):
                for cb in callbacks:
                    cb()
        ev.refresh_from_db()
        self.assertEqual(ev.router_result, 'Disabled and signed out')
        self.v.refresh_from_db()
        self.assertEqual(self.v.status, 'disabled')

    def test_pause_of_several_vouchers_is_one_queued_router_call(self):
        from core import voucher_freeze as vf
        now = timezone.now()
        w = Voucher.objects.create(business=self.biz, router=self.router, code='XYZ789', plan_name='Day', duration_minutes=1440,
                                   used_at=now - timedelta(hours=1), expires_at=now + timedelta(hours=23), source='taptap')
        with mock.patch('core.mikrotik.MikroTikService') as svc, mock.patch('core.voucher_fastlane.sync_now', return_value={}):
            with self.captureOnCommitCallbacks() as callbacks:
                with instant.deferred():
                    out = vf.freeze([self.v, w], user=self.user, reason='unpaid')
            svc.assert_not_called()
            self.assertEqual(out['router'], [(True, instant.SENDING)])
            with mock.patch('core.voucher_freeze._router_set', return_value=(True, 'hAP: 2 updated.')) as rs:
                for cb in callbacks:
                    cb()
        rs.assert_called_once()
        self.assertEqual({v.pk for v in rs.call_args.args[1]}, {self.v.pk, w.pk})
        for x in (self.v, w):                                    # both history lines say what the router answered
            self.assertEqual(VoucherEvent.objects.filter(voucher=x, event='frozen').get().router_result, 'hAP: 2 updated.')

    def test_live_badge_endpoint(self):
        self.client.force_login(self.user)
        instant.later(self.v, 'push')
        data = self.client.get(reverse('voucher_live', args=[self.v.pk])).json()
        self.assertEqual((data['level'], data['busy'], data['router']), ('wait', True, 'hAP'))
        other_user, other = _biz('other')
        self.client.force_login(other_user)
        self.assertEqual(self.client.get(reverse('voucher_live', args=[self.v.pk])).status_code, 404)


@override_settings(CELERY_TASK_ALWAYS_EAGER=True)
class MemberToVoucher(TestCase):
    """A member suspended and carried on as a normal voucher — and restored."""

    def setUp(self):
        cache.clear()
        self.user, self.biz = _biz()
        self.router = Router.objects.create(business=self.biz, name='hAP', ip_address='10.0.0.1', username='a',
                                            password='b', connection_mode='agent')
        RouterAgent.objects.create(router=self.router, token_hash='h' * 64, last_seen_at=timezone.now(), enrolled_at=timezone.now())
        self.assertEqual(vh.channel(self.router), 'TapTap Link')
        self.mp = MemberPlan.objects.create(business=self.biz, name='Family Monthly', price=500, duration_minutes=43200,
                                            max_devices=3, speed_limit='5M/5M')
        now = timezone.now()
        with self.captureOnCommitCallbacks(execute=True):
            self.m = Voucher.objects.create(business=self.biz, router=self.router, code='awa.j', password='secret1',
                                            login_type='member', plan_name=self.mp.name, router_profile=self.mp.router_profile_name,
                                            duration_minutes=43200, max_devices=3, rate_limit='5M/5M', source='taptap',
                                            used_at=now - timedelta(days=2), expires_at=now + timedelta(days=28))
            MemberPlanAssignment.objects.create(member=self.m, plan=self.mp)

    def convert(self, **kw):
        with self.captureOnCommitCallbacks(execute=True):
            conv = member_convert.convert(self.m, user=self.user, reason='stopped the plan', **kw)
        self.m.refresh_from_db()
        return conv

    def last_row(self):
        cmd = AgentCommand.objects.filter(router=self.router, kind='hotspot_users').order_by('-pk').first()
        self.assertIsNotNone(cmd, 'nothing was sent to the router')
        return next(u for u in cmd.params['users'] if u['n'] == self.m.code)

    def test_preview_says_what_happens(self):
        p = member_convert.preview(self.m)
        self.assertTrue(p['can'])
        self.assertEqual((p['plan'], p['devices'], p['speed']), ('Family Monthly', 3, '5M/5M'))
        self.assertFalse(p['profile'].startswith('taptap-member-plan'))
        self.assertTrue(p['case_hint'] is False or 'CAPITALS' in ' '.join(p['warnings']))

    def test_convert_suspends_member_and_keeps_plan_and_configuration(self):
        end_before = vh.ends_at(self.m)
        conv = self.convert()
        m = self.m
        self.assertFalse(m.is_member)
        self.assertEqual(m.login_password, 'awa.j')                    # password = username, like every voucher
        self.assertEqual((m.plan_name, m.duration_minutes, m.max_devices, m.rate_limit), ('Family Monthly', 43200, 3, '5M/5M'))
        self.assertEqual(vh.ends_at(m), end_before)                    # time is kept
        self.assertFalse(m.router_profile.startswith('taptap-member-plan'))
        self.assertFalse(MemberPlanAssignment.objects.filter(member=m).exists())   # the member side is suspended
        self.assertEqual(conv.snapshot['password'], 'secret1')
        self.assertEqual(conv.plan, self.mp)
        row = self.last_row()                                          # the router gets the new password and profile
        self.assertEqual((row['pw'], row['prof']), ('awa.j', m.router_profile))
        self.assertTrue(VoucherEvent.objects.filter(voucher=m, reason='stopped the plan').exists())

    def test_cannot_convert_twice(self):
        self.convert()
        with self.assertRaises(member_convert.ConvertError):
            member_convert.convert(self.m, user=self.user)

    def test_restore_gives_back_the_member(self):
        conv = self.convert()
        with self.captureOnCommitCallbacks(execute=True):
            member_convert.restore(conv, user=self.user)
        self.m.refresh_from_db()
        conv.refresh_from_db()
        self.assertTrue(self.m.is_member)
        self.assertEqual(self.m.login_password, 'secret1')
        self.assertEqual(self.m.router_profile, self.mp.router_profile_name)
        self.assertEqual(MemberPlanAssignment.objects.get(member=self.m).plan, self.mp)
        self.assertIsNotNone(conv.restored_at)
        self.assertIsNone(member_convert.open_conversion(self.m))

    def test_restore_asks_for_a_plan_when_the_old_one_is_locked(self):
        conv = self.convert()
        MemberPlan.objects.filter(pk=self.mp.pk).update(lock_kind='locked')
        conv.refresh_from_db()
        with self.assertRaises(member_convert.ConvertError):
            member_convert.restore(conv, user=self.user)
        other = MemberPlan.objects.create(business=self.biz, name='Weekly', price=150, duration_minutes=10080, max_devices=2)
        with self.captureOnCommitCallbacks(execute=True):
            member_convert.restore(conv, user=self.user, plan=other)
        self.m.refresh_from_db()
        self.assertEqual((self.m.plan_name, self.m.max_devices), ('Weekly', 2))

    def test_pages(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse('member_detail', args=[self.m.pk])).content.decode()
        self.assertIn('Change to a normal voucher', page)
        self.assertIn(reverse('member_to_voucher', args=[self.m.pk]), page)
        # the typed username must match
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('member_to_voucher', args=[self.m.pk]), {'confirm': 'wrong', 'reason': 'x'})
        self.m.refresh_from_db()
        self.assertTrue(self.m.is_member)
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(reverse('member_to_voucher', args=[self.m.pk]), {'confirm': 'AWA.J', 'reason': 'x'})
        self.assertRedirects(r, reverse('voucher_detail', args=[self.m.pk]), fetch_redirect_response=False)
        self.m.refresh_from_db()
        self.assertFalse(self.m.is_member)
        vpage = self.client.get(reverse('voucher_detail', args=[self.m.pk])).content.decode()
        self.assertIn('Restore as member', vpage)
        self.assertIn('Was member awa.j', vpage)
        self.assertIn('Suspended — changed to vouchers', self.client.get(reverse('members')).content.decode())
        conv = MemberConversion.objects.get(voucher=self.m)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('member_restore', args=[conv.pk]))
        self.m.refresh_from_db()
        self.assertTrue(self.m.is_member)

    def test_member_tab_on_the_login_page_still_works(self):
        self.convert()
        page = PortalPage.objects.create(business=self.biz, name='Login', slug='kunda-login', kind='login', is_published=True,
                                         config={'theme': {}, 'blocks': []})
        url = reverse('portal_check', args=[page.slug])

        def check(**body):
            return self.client.post(url, json.dumps(body), content_type='application/json')
        r = check(code='awa.j', member=True, password='secret1')       # the old password no longer works…
        self.assertEqual(r.status_code, 404)
        self.assertIn('now a voucher', r.json()['message'])
        r = check(code='awa.j', member=True, password='awa.j')         # …the username as password does
        self.assertTrue(r.json().get('success'), r.content)
        r = check(code='awa.j', member=False)                          # and so does the voucher box
        self.assertTrue(r.json().get('success'), r.content)

    def test_old_member_editor_is_gone(self):
        self.client.force_login(self.user)
        r = self.client.get(reverse('catalog_member_edit', args=[self.m.pk]))
        self.assertRedirects(r, reverse('member_detail', args=[self.m.pk]), fetch_redirect_response=False)
