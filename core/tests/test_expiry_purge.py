"""Expired vouchers leave the router at once and TapTap lets go of their devices (core/expiry_purge.py), and a
full sync never jumps back to "waiting" (core/tasks.py, core/agent_inventory.py)."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import agent, expiry, expiry_purge, voucher_bin
from core.models import (AgentCommand, Business, Router, RouterAgent, RouterHotspotUser, RouterSyncJob, SessionIncident,
                         Voucher, VoucherDeviceBinding, VoucherEvent)

PHONE = 'A4:83:E7:1C:0F:2B'
CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'expiry-purge'}}


class Base(TestCase):
    def setUp(self):
        cache.clear()
        owner = User.objects.create_user('o@x.gm', 'o@x.gm', 'pw-123456')
        self.biz = Business.objects.create(user=owner, business_name='Shop', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.link = Router.objects.create(business=self.biz, name='Link', ip_address='', username='', password='',
                                          connection_mode='agent', status='Online')
        RouterAgent.objects.create(router=self.link, token_hash='h' * 64, last_seen_at=timezone.now(), enrolled_at=timezone.now())
        self.api = Router.objects.create(business=self.biz, name='Api', ip_address='10.0.0.1', username='a', password='p')

    def voucher(self, code, router, **kw):
        now = timezone.now()
        kw.setdefault('status', 'active')
        kw.setdefault('used_at', now - timedelta(hours=2))
        kw.setdefault('expires_at', now - timedelta(minutes=1))
        return Voucher.objects.create(business=self.biz, router=router, code=code, duration_minutes=60, **kw)


@override_settings(CACHES=CACHE)
class LinkPurgeTests(Base):
    def test_time_up_removes_it_from_the_router_and_frees_its_devices(self):
        v = self.voucher('OLD999', self.link)
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=v, current_mac=PHONE, label='iPhone 13')
        RouterHotspotUser.objects.create(business=self.biz, router=self.link, username='OLD999', mac_address=PHONE)
        inc = SessionIncident.objects.create(business=self.biz, router=self.link, voucher=v, username='OLD999',
                                             mac_address=PHONE, reason='expired')
        cache.set(f'tt:linkactive:{self.link.pk}', [{'user': 'OLD999', 'mac-address': PHONE}, {'user': 'NEW1'}], 600)

        expiry.sweep(business=self.biz, recheck=True)

        v.refresh_from_db()
        self.assertEqual(v.status, 'expired')
        self.assertEqual(v.router_removal, 'queued')
        cmd = AgentCommand.objects.get(router=self.link, kind='hotspot_users_remove')
        self.assertEqual(cmd.params['names'], ['OLD999'])
        self.assertEqual(cmd.params['reason'], 'expired')
        self.assertIn(PHONE, cmd.params['macs'])
        # TapTap side: devices in the history, then off the voucher; sessions forgotten
        self.assertFalse(VoucherDeviceBinding.objects.filter(voucher=v).exists())
        ev = VoucherEvent.objects.get(voucher=v, event='mac_reset')
        self.assertEqual(ev.detail['devices'][0]['mac'], PHONE)
        self.assertEqual(ev.detail['devices'][0]['label'], 'iPhone 13')
        self.assertEqual(RouterHotspotUser.objects.get(router=self.link, username='OLD999').mac_address, '')
        inc.refresh_from_db()
        self.assertEqual(inc.status, 'ended')
        self.assertEqual([r['user'] for r in cache.get(f'tt:linkactive:{self.link.pk}')], ['NEW1'])
        # its phones are freed AT ONCE in the voucher lane (with the MAC read before the devices were forgotten):
        # a phone whose session the router already ended must get its login page back now, not after the removal
        fast = AgentCommand.objects.get(router=self.link, kind='hotspot_users_disable')
        self.assertEqual(fast.params['names'], ['OLD999'])
        self.assertIn(PHONE, fast.params['macs'])
        self.assertIn(f'$drop m="{PHONE}"', agent.command_body(fast))

        # the router confirms → archived, kept in TapTap
        voucher_bin.link_ack(cmd, True)
        expiry_purge.run(Voucher.objects.filter(business=self.biz))
        v.refresh_from_db()
        self.assertEqual(v.status, 'archived')
        self.assertTrue(VoucherEvent.objects.filter(voucher=v, event='archived').exists())
        self.assertFalse(RouterHotspotUser.objects.get(router=self.link, username='OLD999').is_present)

    def test_history_is_written_once(self):
        v = self.voucher('OLD777', self.link)
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=v, current_mac=PHONE)
        expiry.sweep(business=self.biz, recheck=True)
        Voucher.objects.filter(pk=v.pk).update(router_removal='failed')
        cache.clear()
        expiry_purge.run(Voucher.objects.filter(business=self.biz))
        self.assertEqual(VoucherEvent.objects.filter(voucher=v, event='mac_reset').count(), 1)

    def test_members_keep_their_router_account_and_devices(self):
        m = self.voucher('member1', self.link, login_type='member')
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=m, current_mac=PHONE)
        expiry.sweep(business=self.biz, recheck=True)
        m.refresh_from_db()
        self.assertEqual(m.status, 'expired')
        self.assertFalse(AgentCommand.objects.filter(kind='hotspot_users_remove').exists())
        self.assertTrue(VoucherDeviceBinding.objects.filter(voucher=m).exists())

    def test_voucher_with_time_left_is_never_touched(self):
        v = self.voucher('LIVE01', self.link, expires_at=timezone.now() + timedelta(hours=1))
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=v, current_mac=PHONE)
        expiry.sweep(business=self.biz, recheck=True)
        v.refresh_from_db()
        self.assertEqual(v.status, 'active')
        self.assertFalse(AgentCommand.objects.filter(kind='hotspot_users_remove').exists())
        self.assertTrue(VoucherDeviceBinding.objects.filter(voucher=v).exists())

    def test_a_removal_the_router_never_confirmed_is_sent_again(self):
        v = self.voucher('STUCK1', self.link, status='expired', router_removal='queued')
        expiry_purge.run(Voucher.objects.filter(business=self.biz))
        self.assertEqual(AgentCommand.objects.filter(kind='hotspot_users_remove').count(), 1)
        v.refresh_from_db()
        self.assertEqual(v.router_removal, 'queued')

    def test_old_bin_mark_does_not_skip_the_router(self):
        v = self.voucher('REUSE1', self.link, router_removal='removed')   # from an earlier bin / restore
        expiry.sweep(business=self.biz, recheck=True)
        v.refresh_from_db()
        self.assertEqual(v.status, 'expired')                            # not archived without leaving the router
        self.assertTrue(AgentCommand.objects.filter(kind='hotspot_users_remove').exists())


class LinkScriptTests(TestCase):
    def test_remove_switches_off_then_ends_sessions_then_deletes(self):
        cmd = AgentCommand(kind='hotspot_users_remove', params={'names': ['OLD999'], 'reason': 'expired', 'macs': [PHONE]})
        body = agent.command_body(cmd)
        self.assertTrue(body.startswith(agent.DROP_DEVICE))
        off = body.index('disabled=yes')
        self.assertLess(off, body.index('/ip hotspot active remove $a'))
        self.assertLess(body.index('/ip hotspot cookie remove $c'), body.index('/ip hotspot user remove'))
        self.assertIn(f'$drop m="{PHONE}"', body)
        self.assertEqual(body.count('{'), body.count('}'))


@override_settings(CACHES=CACHE)
class ApiPurgeTests(Base):
    def test_api_router_removes_and_archives_at_once(self):
        v = self.voucher('API001', self.api)
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=v, current_mac=PHONE)
        svc = mock.Mock()
        order = []
        svc.disable_voucher.side_effect = lambda c: order.append('off')
        svc.release_devices.side_effect = lambda c, m, **kw: order.append('free')
        with mock.patch('core.mikrotik.MikroTikService') as M, \
                mock.patch('core.voucher_bin.remove_with_service', side_effect=lambda s, c: (order.append('delete'), (c, []))[1]):
            M.return_value.connect.return_value = svc
            expiry.mark_expired([v], timezone.now(), 'Time ran out', 'Direct API')
            expiry_purge.run(Voucher.objects.filter(business=self.biz))
        self.assertEqual(order, ['off', 'free', 'delete'])
        v.refresh_from_db()
        self.assertEqual(v.status, 'archived')
        self.assertFalse(VoucherDeviceBinding.objects.filter(voucher=v).exists())


@override_settings(CACHES=CACHE)
class AddTimeAfterArchiveTests(Base):
    def test_add_time_sends_an_archived_voucher_to_the_router_again(self):
        from core import voucher_history
        v = self.voucher('BACK01', self.link, status='archived', router_removal='removed')
        with mock.patch('core.voucher_push.push_vouchers', return_value={self.link: '1 voucher(s) going to Link'}) as push:
            ok, result = voucher_history.enable(v, add_minutes=60)
        self.assertTrue(ok)
        push.assert_called_once()
        v.refresh_from_db()
        self.assertEqual((v.status, v.router_removal), ('active', ''))


@override_settings(CACHES=CACHE)
class IncidentOrderTests(Base):
    def test_expired_session_is_fixed_with_one_ordered_command(self):
        v = self.voucher('OLD555', self.link, status='expired')
        inc = SessionIncident.objects.create(business=self.biz, router=self.link, voucher=v, username='OLD555',
                                             mac_address=PHONE, reason='expired')
        agent.fix_incident_via_link(inc, by='auto')
        kinds = list(AgentCommand.objects.filter(router=self.link).values_list('kind', flat=True))
        self.assertEqual(kinds, ['hotspot_users_disable'])
        cmd = AgentCommand.objects.get(router=self.link)
        self.assertEqual(cmd.params['reason'], 'expired')
        v.refresh_from_db()
        self.assertEqual(v.status, 'expired')

    def test_archived_voucher_seen_online_stays_archived(self):
        v = self.voucher('ARCH01', self.link, status='archived')
        inc = SessionIncident.objects.create(business=self.biz, router=self.link, voucher=v, username='ARCH01', reason='expired')
        agent.fix_incident_via_link(inc, by='auto')
        v.refresh_from_db()
        self.assertEqual(v.status, 'archived')

    def test_session_under_another_spelling_is_caught(self):
        v = self.voucher('ABC123', self.link, status='expired')
        with mock.patch('core.agent.fix_incident_via_link') as fix, mock.patch('core.traffic.collect_sessions'), \
                mock.patch('core.fair_usage.enforce'):
            agent.ingest_sessions(self.link, [{'user': 'abc123', 'mac-address': PHONE, 'uptime': '5m', 'id': '*1'}],
                                  timezone.now())
        self.assertTrue(SessionIncident.objects.filter(voucher=v, reason='expired').exists())
        fix.assert_called_once()


class SyncNeverJumpsBackTests(Base):
    def test_a_second_copy_of_the_task_leaves_a_running_sync_alone(self):
        from core.tasks import sync_router_task
        job = RouterSyncJob.objects.create(business=self.biz, router=self.link, status='running', progress=60,
                                           phase='TapTap Link inventory: 40/61 sections')
        with mock.patch('core.agent_inventory.start_agent_inventory_sync') as start:
            out = sync_router_task.run(job.pk)
        start.assert_not_called()
        self.assertIn('skipped', out)
        job.refresh_from_db()
        self.assertEqual((job.progress, job.phase), (60, 'TapTap Link inventory: 40/61 sections'))

    def test_a_finished_sync_is_not_restarted(self):
        from core.tasks import sync_router_task
        job = RouterSyncJob.objects.create(business=self.biz, router=self.link, status='success', progress=100,
                                           phase='Synchronization complete through TapTap Link')
        with mock.patch('core.agent_inventory.start_agent_inventory_sync') as start:
            sync_router_task.run(job.pk)
        start.assert_not_called()
        job.refresh_from_db()
        self.assertEqual(job.status, 'success')

    def test_tunnel_drop_keeps_the_progress(self):
        from core.tasks import sync_router_task
        job = RouterSyncJob.objects.create(business=self.biz, router=self.link, status='queued', progress=0)

        def half_then_fail(router, progress):
            progress(40, 'Importing vouchers')
            raise RuntimeError('tunnel down')
        with mock.patch('core.tunnel.tunnel_ready', return_value=True), mock.patch('core.tunnel.mark_tunnel_error'), \
                mock.patch('core.tasks.sync_router', side_effect=half_then_fail), mock.patch('core.agent.queue'):
            sync_router_task.run(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, 'running')
        self.assertGreaterEqual(job.progress, 40)
        self.assertNotIn('Waiting for TapTap Link', job.phase)
