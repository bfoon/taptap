"""Editing a voucher plan in place (core/plan_edit.py): rules, effects on vouchers, routers, history, pages."""
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import agent, plan_edit as pe
from core.models import (AgentCommand, Business, PlanChange, Router, RouterAgent, RouterHotspotProfile, Voucher,
                         VoucherPlan)


@override_settings(CELERY_TASK_ALWAYS_EAGER=True)
@mock.patch('core.portal_deploy.schedule_redeploy')
class PlanEditTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('owner', 'o@x.gm', 'pw')
        self.biz = Business.objects.create(user=self.user, business_name='Kunda Net', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.api = Router.objects.create(business=self.biz, name='hAP', ip_address='10.0.0.1', username='a', password='b')
        self.link = Router.objects.create(business=self.biz, name='Shop', ip_address='10.0.0.2', username='a', password='b',
                                          connection_mode='agent')
        RouterAgent.objects.create(router=self.link, token_hash='h' * 64, last_seen_at=timezone.now(), enrolled_at=timezone.now())
        self.plan = VoucherPlan.objects.create(business=self.biz, name='7-DAYS', price=120, duration_minutes=10080,
                                               duration_unit='days', max_devices=1, price_source='manual')
        for r in (self.api, self.link):
            RouterHotspotProfile.objects.create(business=self.biz, router=r, name='7-DAYS', shared_users=1, is_present=True)
        now = timezone.now()
        mk = lambda code, **kw: Voucher.objects.create(**{'business': self.biz, 'router': self.api, 'code': code,
                                                          'plan_name': '7-DAYS', 'duration_minutes': 10080, 'price': 120,
                                                          'source': 'taptap', 'mikrotik_sync_status': 'Synced', **kw})
        self.unsold = mk('AAA111')
        self.zero = mk('AAA222', price=0)
        self.sold = mk('AAA333', sold_at=now)
        self.used = mk('AAA444', sold_at=now, used_at=now - timedelta(days=1), expires_at=now + timedelta(days=6))

    def form(self, **kw):
        data = {'price': '120', 'duration_value': '7', 'duration_unit': 'days', 'max_devices': '1', 'speed_limit': '',
                'data_limit_mb': '', 'active': '1'}
        data.update(kw)
        return data

    def save(self, options=None, expect=None, **kw):
        with self.captureOnCommitCallbacks(execute=True):
            return pe.apply(self.plan, pe.read(self.plan, self.form(**kw)), user=self.user, options=options, expect=expect)

    # ── the rules ──
    def test_bad_values_are_refused_with_a_clear_reason(self, _r):
        for kw, words in (({'speed_limit': 'fast'}, 'Speed looks like'), ({'price': ''}, 'Type a price'),
                          ({'max_devices': '0'}, 'from 1 to'), ({'price': '-5'}, 'between 0'),
                          ({'duration_value': ''}, 'how long'), ({'data_limit_mb': 'lots'}, 'whole number')):
            with self.assertRaisesMessage(pe.PlanEditError, words):
                pe.read(self.plan, self.form(**kw))

    def test_an_imported_complex_speed_is_kept_when_not_touched(self, _r):
        VoucherPlan.objects.filter(pk=self.plan.pk).update(speed_limit='2M/4M 4M/8M 1500k/3000k 16/16 8')
        self.plan.refresh_from_db()
        new = pe.read(self.plan, self.form(speed_limit='2M/4M 4M/8M 1500k/3000k 16/16 8', price='150'))
        self.assertEqual(list(pe.diff(self.plan, new)), ['price'])

    def test_speed_is_written_the_router_way(self, _r):
        new = pe.read(self.plan, self.form(speed_limit='512k/2m'))
        self.assertEqual(new['speed_limit'], '512k/2M')

    def test_nothing_changed(self, _r):
        change, msg = self.save()
        self.assertIsNone(change)
        self.assertIn('nothing changed', msg)
        self.assertFalse(PlanChange.objects.exists())

    # ── price ──
    def test_price_change_fills_zero_and_reprices_unsold_only_when_asked(self, _r):
        eff = pe.effects(self.plan, pe.read(self.plan, self.form(price='150')))
        self.assertIn('reprice_unsold', [x['option'] for x in eff['effects']])
        change, msg = self.save(price='150')
        for v, price in ((self.unsold, 120), (self.zero, 150), (self.sold, 120), (self.used, 120)):
            v.refresh_from_db()
            self.assertEqual(v.price, price, v.code)
        self.assertEqual(change.fields['price'], ['120.00', '150.00'])
        self.save(options={'reprice_unsold': True}, price='160')
        self.unsold.refresh_from_db()
        self.sold.refresh_from_db()
        self.assertEqual((self.unsold.price, self.sold.price), (160, 120))       # sold ones never change
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.price_source, 'manual')

    # ── length ──
    def test_new_length_for_unused_vouchers_only_when_asked(self, _r):
        with mock.patch('core.voucher_push.push_vouchers') as push:
            self.save(duration_value='14')
        push.assert_not_called()
        self.unsold.refresh_from_db()
        self.assertEqual(self.unsold.duration_minutes, 10080)
        with mock.patch('core.voucher_push.push_vouchers') as push:
            self.save(options={'retime_unused': True}, duration_value='30')
        pushed = {v.code for v in push.call_args.args[0]}
        self.assertEqual(pushed, {'AAA111', 'AAA222', 'AAA333'})                   # never the one running
        self.used.refresh_from_db()
        self.assertEqual(self.used.duration_minutes, 10080)
        self.unsold.refresh_from_db()
        self.assertEqual(self.unsold.duration_minutes, 30 * 1440)

    # ── devices & speed on the routers ──
    def test_devices_and_speed_reach_every_router_profile(self, _r):
        with mock.patch('core.mikrotik.MikroTikService') as svc:
            profs = svc.return_value.connect.return_value.resource.return_value
            profs.get.return_value = [{'id': '*5', 'name': '7-DAYS'}]
            change, msg = self.save(max_devices='2', speed_limit='5M/5M')
        profs.set.assert_called_once_with(id='*5', shared_users='2', rate_limit='5M/5M')
        cmd = AgentCommand.objects.get(router=self.link, kind='hotspot_profile_set')
        self.assertEqual(cmd.params, {'profile': '7-DAYS', 'shared': 2, 'rate': '5M/5M'})
        self.assertIn('rate-limit="5M/5M"', agent.command_body(cmd))
        change.refresh_from_db()
        self.assertEqual({r['name']: r['state'] for r in change.rollout['routers']}, {'hAP': 'done', 'Shop': 'done'})
        self.assertEqual(RouterHotspotProfile.objects.get(router=self.api).rate_limit, '5M/5M')
        self.unsold.refresh_from_db()
        self.assertEqual(self.unsold.max_devices, 2)
        self.assertIn('router profile 7-DAYS sent to 2 routers', msg)

    def test_clearing_the_speed_really_clears_it(self, _r):
        VoucherPlan.objects.filter(pk=self.plan.pk).update(speed_limit='5M/5M')
        self.plan.refresh_from_db()
        with mock.patch('core.mikrotik.MikroTikService') as svc:
            profs = svc.return_value.connect.return_value.resource.return_value
            profs.get.return_value = [{'id': '*5'}]
            self.save(speed_limit='')
        profs.set.assert_called_once_with(id='*5', shared_users='1', rate_limit='')
        cmd = AgentCommand.objects.get(router=self.link, kind='hotspot_profile_set')
        self.assertIn('rate-limit=""', agent.command_body(cmd))

    def test_an_offline_router_can_be_sent_again(self, _r):
        with mock.patch('core.mikrotik.MikroTikService') as svc:
            svc.return_value.connect.side_effect = ConnectionError('timed out')
            change, _ = self.save(max_devices='3')
        change.refresh_from_db()
        bad = [r for r in change.rollout['routers'] if r['state'] == 'failed']
        self.assertEqual([r['name'] for r in bad], ['hAP'])
        with mock.patch('core.mikrotik.MikroTikService') as svc:
            svc.return_value.connect.return_value.resource.return_value.get.return_value = [{'id': '*1'}]
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(pe.retry(change), 1)
        change.refresh_from_db()
        self.assertTrue(all(r['state'] == 'done' for r in change.rollout['routers']))
        self.assertEqual(AgentCommand.objects.filter(router=self.link, kind='hotspot_profile_set').count(), 1)   # not resent

    def test_unlimited_plan_moves_its_vouchers_to_the_new_shared_profile(self, _r):
        VoucherPlan.objects.filter(pk=self.plan.pk).update(duration_minutes=0, duration_unit='unlimited', is_free=True, price=0)
        self.plan.refresh_from_db()
        with mock.patch('core.voucher_push.push_vouchers') as push, mock.patch('core.plan_edit.set_profile') as setp:
            change, _ = self.save(max_devices='2', duration_unit='unlimited', duration_value='', is_free='1')
        setp.assert_not_called()                                  # taptap-unlimited-1-device is shared: never changed
        self.assertEqual(change.rollout, {})
        self.assertEqual({v.code for v in push.call_args.args[0]}, {'AAA111', 'AAA222', 'AAA333', 'AAA444'})

    def test_profile_shared_with_another_plan_is_left_alone(self, _r):
        VoucherPlan.objects.create(business=self.biz, name='Week promo', price=100, mikrotik_profile_name='7-DAYS')
        eff = pe.effects(self.plan, pe.read(self.plan, self.form(max_devices='2')))
        self.assertTrue(any(x['tone'] == 'warn' and 'Week promo' in x['text'] for x in eff['effects']))
        with mock.patch('core.plan_edit.set_profile') as setp:
            change, _ = self.save(max_devices='2')
        setp.assert_not_called()

    def test_router_made_plan_keeps_its_router_length_but_takes_devices(self, _r):
        VoucherPlan.objects.filter(pk=self.plan.pk).update(source='mikrotik', mikrotik_profile_name='7-DAYS')
        self.plan.refresh_from_db()
        with self.assertRaisesMessage(pe.PlanEditError, 'router profile'):
            pe.read(self.plan, self.form(duration_value='14'))
        new = pe.read(self.plan, {'price': '120', 'max_devices': '2', 'active': '1'})   # no length field on its page
        self.assertEqual(new['duration_minutes'], 10080)
        self.assertEqual(pe.read(self.plan, self.form(duration_value='14'), from_list=True)['duration_minutes'], 14 * 1440)

    # ── safety ──
    def test_sealed_and_stale_saves_are_refused(self, _r):
        old = pe.version(self.plan)
        VoucherPlan.objects.filter(pk=self.plan.pk).update(price=130)          # someone else saved meanwhile
        with self.assertRaises(pe.PlanEditError) as ctx:
            self.save(price='150', expect=old)
        self.assertTrue(ctx.exception.stale)
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.price, 130)
        VoucherPlan.objects.filter(pk=self.plan.pk).update(sale_lock='sealed')
        with self.assertRaisesMessage(pe.PlanEditError, 'sealed'):
            self.save(price='150')

    def test_rename_only_when_nothing_uses_the_name(self, _r):
        with self.assertRaisesMessage(pe.PlanEditError, 'Vouchers use this name'):
            pe.read(self.plan, self.form(name='Week'))
        fresh = VoucherPlan.objects.create(business=self.biz, name='Trial', price=5, duration_minutes=60, duration_unit='hours')
        new = pe.read(fresh, {'name': 'Trial  hour ', 'price': '5', 'duration_value': '1', 'duration_unit': 'hours', 'active': '1'})
        self.assertEqual(new['name'], 'Trial hour')
        with self.assertRaisesMessage(pe.PlanEditError, 'already exists'):
            pe.read(fresh, {'name': '7-days', 'price': '5', 'duration_value': '1', 'duration_unit': 'hours'})

    def test_link_command_is_checked(self, _r):
        with self.assertRaises(ValueError):
            agent.queue(self.link, 'hotspot_profile_set', {'profile': '7-DAYS', 'shared': 2, 'rate': '5M"; /system reset'})
        with self.assertRaises(ValueError):
            agent.queue(self.link, 'hotspot_profile_set', {'profile': '7-DAYS', 'shared': 0, 'rate': ''})

    # ── pages ──
    def test_plan_page_edit_preview_and_save(self, _r):
        self.client.force_login(self.user)
        page = self.client.get(reverse('plan_detail', args=[self.plan.pk])).content.decode()
        self.assertIn('id="plan-edit"', page)
        self.assertIn('data-pe-open', page)
        url = reverse('plan_edit_preview', args=[self.plan.pk])
        d = self.client.get(url, self.form(price='150', version=pe.version(self.plan))).json()
        self.assertTrue(d['ok'])
        self.assertFalse(d['stale'])
        self.assertEqual(d['changes'][0]['after'], 'D150')
        self.assertFalse(self.client.get(url, self.form(speed_limit='quick')).json()['ok'])
        with mock.patch('core.mikrotik.MikroTikService'), self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(reverse('plan_edit', args=[self.plan.pk]),
                                 {**self.form(price='150', max_devices='2'), 'version': pe.version(self.plan), 'reprice_unsold': '1'})
        self.assertRedirects(r, reverse('plan_detail', args=[self.plan.pk]) + '#plan-settings', fetch_redirect_response=False)
        self.plan.refresh_from_db()
        self.assertEqual((self.plan.price, self.plan.max_devices), (150, 2))
        self.unsold.refresh_from_db()
        self.assertEqual(self.unsold.price, 150)
        page = self.client.get(reverse('plan_detail', args=[self.plan.pk])).content.decode()
        self.assertIn('Recent changes', page)
        self.assertIn('Put back', page)
        self.assertIn('data-pe-rollout', page)
        roll = self.client.get(reverse('plan_rollout', args=[self.plan.pk])).json()
        self.assertEqual(roll['profile'], '7-DAYS')

    def test_an_error_keeps_what_was_typed(self, _r):
        self.client.force_login(self.user)
        r = self.client.post(reverse('plan_edit', args=[self.plan.pk]), self.form(price='150', speed_limit='superfast'))
        self.assertRedirects(r, reverse('plan_detail', args=[self.plan.pk]) + '?edit=1#plan-settings', fetch_redirect_response=False)
        page = self.client.get(r['Location']).content.decode()
        self.assertIn('data-draft=', page)
        self.assertIn('superfast', page)
        self.assertIn('Speed looks like', page)
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.price, 120)

    def test_plans_list_quick_editor_uses_the_same_rules(self, _r):
        self.client.force_login(self.user)
        with mock.patch('core.mikrotik.MikroTikService'), self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('plan_update', args=[self.plan.pk]),
                             {'price': '200', 'duration_value': '7', 'duration_unit': 'days', 'max_devices': '3', 'active': '1', 'apply_unsold': '1'})
        self.plan.refresh_from_db()
        self.assertEqual((self.plan.price, self.plan.max_devices, self.plan.active), (200, 3, True))
        self.unsold.refresh_from_db()
        self.assertEqual(self.unsold.price, 200)
        ch = PlanChange.objects.get(plan=self.plan)
        self.assertEqual(ch.rollout['shared'], 3)
        self.assertTrue(AgentCommand.objects.filter(router=self.link, kind='hotspot_profile_set').exists())

    def test_old_editor_address_opens_the_plan_page(self, _r):
        self.client.force_login(self.user)
        r = self.client.get(reverse('catalog_plan_edit', args=[self.plan.pk]))
        self.assertRedirects(r, reverse('plan_detail', args=[self.plan.pk]) + '?edit=1#plan-settings', fetch_redirect_response=False)

    def test_put_back_values_are_offered(self, _r):
        self.save(price='150', speed_limit='2M/2M')
        self.client.force_login(self.user)
        from core.views_plan_edit import detail_context
        req = self.client.get(reverse('plan_detail', args=[self.plan.pk])).wsgi_request
        h = detail_context(req, VoucherPlan.objects.get(pk=self.plan.pk))['plan_history'][0]
        self.assertEqual(json.loads(h['back_json']), {'price': '120', 'speed_limit': ''})
