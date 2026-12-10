"""New vouchers go at once; a customer at the login page is never stuck behind clean-up; an old voucher's clean-up
never throws a phone off Wi-Fi while it signs in with a new voucher; a late Internet-lines part never lands on a
router that already undid the change."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from core import agent as link, expiry, expiry_purge, voucher_history, voucher_ready as vr, wan_link
from core.models import AgentCommand, Voucher, VoucherDeviceBinding
from core.routeros_analysis import analyze_wan
from core.tests.test_voucher_priority import CACHE, URL, Base

PHONE = 'A4:83:E7:1C:0F:2B'
OTHER = '11:22:33:44:55:66'


def old(cmd, minutes):
    AgentCommand.objects.filter(pk=cmd.pk).update(created_at=timezone.now() - timedelta(minutes=minutes))


@override_settings(CACHES=CACHE)
class CleanupRidesLast(Base):
    def cleanup(self, names, minutes=10):
        c = link.queue(self.router, 'hotspot_users_remove', {'names': names, 'ids': [], 'reason': 'expired'},
                       label='Time ran out: remove', minutes=60 * 24)
        old(c, minutes)
        return c

    def test_new_vouchers_leave_before_an_older_clean_up_backlog(self):
        for i in range(5):
            self.cleanup([f'OLD{i}{j}' for j in range(20)], minutes=30 - i)
        v = self.voucher('NEW001', mikrotik_sync_status='Pending')
        link.push_pending_vouchers(self.router)
        script = link.build_response(self.router, URL)
        sent = self.sent()
        self.assertIn('NEW001', script, 'the voucher being sold goes at this check-in')
        if 'OLD00' in script:
            self.assertLess(script.index('NEW001'), script.index('OLD00'), 'and before the clean-up')
        self.assertLessEqual(sum(1 for c in sent if c.params.get('reason') == 'expired'), 1, 'one clean-up per check-in')
        v.refresh_from_db()
        self.assertEqual(v.mikrotik_sync_status, 'Queued')

    def test_bin_removals_keep_their_place(self):
        c = link.queue(self.router, 'hotspot_users_remove', {'names': ['DEL1']}, label='Remove deleted')
        old(c, 5)
        link.build_response(self.router, URL)
        self.assertIn(c.pk, [x.pk for x in self.sent()])

    def test_login_push_jumps_the_queue(self):
        for i in range(3):
            link.queue(self.router, 'disconnect', {'user': f'X{i}'}, label='Disconnect')
            old(AgentCommand.objects.latest('pk'), 20)
        v = self.voucher('TYPED1', mikrotik_sync_status='Pending')
        with mock.patch('core.linklive.link_state', return_value=(True, '')):
            r = vr.make_ready(v)
        self.assertFalse(r['ready'])
        script = link.build_response(self.router, URL)
        self.assertIn('TYPED1', script)
        self.assertLess(script.index('TYPED1'), script.index('X0'), 'the voucher typed at the login page leaves first')


@override_settings(CACHES=CACHE)
class OnePurgeAtATime(Base):
    def test_only_one_small_removal_on_its_way(self):
        now = timezone.now()
        for i in range(70):
            self.voucher(f'EXP{i:03d}', status='expired', expires_at=now - timedelta(hours=1))
        expiry_purge.run(Voucher.objects.filter(business=self.biz), now)
        cache.clear()
        expiry_purge.run(Voucher.objects.filter(business=self.biz), now)
        cmds = AgentCommand.objects.filter(router=self.router, kind='hotspot_users_remove')
        self.assertEqual(cmds.count(), 1)
        self.assertEqual(len(cmds[0].params['names']), expiry_purge.LINK_CHUNK)

    def test_add_time_takes_it_out_of_a_waiting_removal(self):
        v = self.voucher('BACK02', status='expired', expires_at=timezone.now() - timedelta(minutes=5))
        expiry_purge.run(Voucher.objects.filter(business=self.biz))
        cmd = AgentCommand.objects.get(kind='hotspot_users_remove')
        self.assertIn('BACK02', cmd.params['names'])
        with mock.patch('core.voucher_history._router_apply', return_value=('TapTap Link', 'queued', True)) as apply:
            ok, _ = voucher_history.enable(Voucher.objects.get(pk=v.pk), add_minutes=60)
        self.assertTrue(ok)
        apply.assert_called_once()                       # still on the router: a normal switch-on
        cmd.refresh_from_db()
        self.assertEqual(cmd.status, 'cancelled')
        v.refresh_from_db()
        self.assertEqual((v.status, v.router_removal), ('active', ''))


@override_settings(CACHES=CACHE)
class NewVoucherPhoneKeepsWifi(Base):
    def test_phone_locked_to_a_new_voucher_is_not_dropped(self):
        now = timezone.now()
        gone = self.voucher('GONE01', status='expired', expires_at=now - timedelta(minutes=2))
        new = self.voucher('NEW777', expires_at=now + timedelta(hours=3))
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=new, current_mac=PHONE)     # typed at the login page
        cmd = link.queue(self.router, 'hotspot_users_disable',
                         {'names': ['GONE01'], 'disabled': True, 'reason': 'expired', 'macs': [PHONE, OTHER]}, label='x')
        body = link.command_body(cmd)
        self.assertNotIn(f'$drop m="{PHONE}"', body)
        self.assertIn(f'$drop m="{OTHER}"', body)
        self.assertEqual(expiry.spare_macs(gone, [PHONE, OTHER]), [OTHER])

    def test_claim_made_after_queueing_is_respected_when_it_leaves(self):
        now = timezone.now()
        self.voucher('GONE02', status='expired', expires_at=now - timedelta(minutes=2))
        cmd = link.queue(self.router, 'hotspot_users_remove', {'names': ['GONE02'], 'ids': [], 'reason': 'expired', 'macs': [PHONE]},
                         label='x')
        new = self.voucher('NEW888', expires_at=now + timedelta(hours=3))
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=new, current_mac=PHONE)
        self.assertNotIn(f'$drop m="{PHONE}"', link.command_body(cmd))

    def test_cookie_phone_is_not_dropped_but_session_phone_is(self):
        body = link.command_body(AgentCommand(kind='hotspot_users_remove', params={'names': ['GONE03'], 'reason': 'expired'}))
        cookie_loop = body[body.index('/ip hotspot cookie find'):]
        self.assertNotIn('$drop', cookie_loop.split('}', 2)[0] + cookie_loop.split('}', 2)[1])
        active_loop = body[body.index('/ip hotspot active find user'):body.index('/ip hotspot cookie find')]
        self.assertIn('$drop m=$m', active_loop)
        self.assertEqual(body.count('{'), body.count('}'))

    def test_api_release_spares_the_new_vouchers_phone(self):
        from core.mikrotik import MikroTikService
        new = self.voucher('NEW999', expires_at=timezone.now() + timedelta(hours=3))
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=new, current_mac=PHONE)
        removed = []

        class Res:
            def __init__(self, rows): self.rows = rows
            def get(self, **kw): return [r for r in self.rows if all(r.get(k) == v for k, v in kw.items())]
            def remove(self, id): removed.append(id)
        tables = {'/ip/hotspot/active': Res([]), '/ip/hotspot/cookie': Res([{'id': '*C', 'user': 'OLD1', 'mac-address': PHONE}]),
                  '/ip/hotspot/host': Res([{'id': '*H', 'mac-address': PHONE}, {'id': '*H2', 'mac-address': OTHER}])}
        svc = MikroTikService.__new__(MikroTikService)
        svc.router = self.router
        svc.resource = lambda p: tables.get(p) or Res([])
        svc.release_devices('OLD1', [OTHER])
        self.assertIn('*C', removed)                     # the old cookie goes
        self.assertNotIn('*H', removed)                  # the phone on the new voucher keeps its host / Wi-Fi
        self.assertIn('*H2', removed)


class LinesApplyNeverLandsLate(Base):
    def test_part_refuses_once_the_timer_fired(self):
        body = wan_link.body({'step': 'part', 'source': '/ip route add dst-address=0.0.0.0/0 gateway=1.1.1.1'})
        guard = body.index('/system scheduler find where name="TapTap-WAN-undo"')
        self.assertLess(guard, body.index('/ip route add'))
        self.assertIn(':error', body[:body.index('/ip route add')])

    def test_failed_part_cancels_the_parts_still_waiting(self):
        from core.models import WanSetup
        setup = WanSetup.objects.create(router=self.router, status='pending', original={}, facts={'v7': True},
                                        last_result={'via': 'link', 'stage': 'sending'})
        a = link.queue(self.router, 'wan_lines', {'step': 'part', 'source': 'x'}, label='p1')
        b = link.queue(self.router, 'wan_lines', {'step': 'part', 'source': 'y'}, label='p2')
        AgentCommand.objects.filter(pk=a.pk).update(status='failed', result='the safety timer already undid this change')
        setup.last_result = {'via': 'link', 'stage': 'sending', 'commands': [a.pk, b.pk]}
        setup.save()
        with mock.patch('core.linkops.send', return_value=mock.Mock(pk=999)):
            stage = wan_link.progress(self.router)
        self.assertEqual(stage, 'undoing')
        b.refresh_from_db()
        self.assertEqual(b.status, 'cancelled')

    def test_timer_grows_with_the_number_of_parts(self):
        self.assertEqual(max(wan_link.MIN_MINUTES, wan_link.PER_PART_BASE + 12), 17)


class FastTrackGuardPosition(Base):
    def lb(self, filter_rules):
        mangle = [{'chain': 'prerouting', 'per-connection-classifier': 'src-address:2/0', 'action': 'mark-connection',
                   'new-connection-mark': 'TT-ether1'},
                  {'chain': 'prerouting', 'per-connection-classifier': 'src-address:2/1', 'action': 'mark-connection',
                   'new-connection-mark': 'TT-ether2'}]
        return analyze_wan(routes=[], mangle=mangle, filter_rules=filter_rules)

    def guard(self, mark):
        return {'chain': 'forward', 'action': 'accept', 'connection-state': 'established,related', 'connection-mark': mark}

    def test_guard_below_fasttrack_is_reported(self):
        ft = {'chain': 'forward', 'action': 'fasttrack-connection', 'connection-state': 'established,related'}
        above = self.lb([self.guard('TT-ether1'), self.guard('TT-ether2'), ft])
        below = self.lb([ft, self.guard('TT-ether1'), self.guard('TT-ether2')])
        warn = lambda r: any('FastTrack' in w for w in r.get('warnings', []))
        if (above.get('method') or '') not in ('PCC', 'Policy routing'):
            self.skipTest('analysis needs routes to call this PCC')
        self.assertFalse(warn(above))
        self.assertTrue(warn(below))


@override_settings(CACHES=CACHE)
class TimeCorrectionsNeverPileUp(Base):
    """518 'hotspot_users_limit' commands waited on one router: new vouchers and logins waited behind them."""

    def limit(self, rows, minutes_ago=0):
        c = link.queue(self.router, 'hotspot_users_limit', {'users': [{'n': n, 'lim': lim} for n, lim in rows], 'profiles': []},
                       label='Give users their plan')
        if minutes_ago:
            old(c, minutes_ago)
        return c

    def test_the_same_users_corrected_again_replace_the_waiting_correction(self):
        first = self.limit([('AAA', '1h'), ('BBB', '1h')], minutes_ago=5)
        self.limit([('AAA', '2h'), ('BBB', '2h')])
        first.refresh_from_db()
        self.assertEqual(first.status, 'cancelled')
        self.assertEqual(AgentCommand.objects.filter(kind='hotspot_users_limit', status='queued').count(), 1)

    def test_a_partial_overlap_keeps_the_other_users(self):
        first = self.limit([('AAA', '1h'), ('CCC', '1h')], minutes_ago=5)
        self.limit([('AAA', '2h')])
        first.refresh_from_db()
        self.assertEqual([u['n'] for u in first.params['users']], ['CCC'])

    def test_an_existing_backlog_is_folded_at_check_in(self):
        rows = [('U%03d' % i, '1h') for i in range(10)]
        for k in range(50):                               # the same 10 users, queued 50 times (as on Hap Ax3)
            AgentCommand.objects.create(router=self.router, kind='hotspot_users_limit', label='x',
                                        params={'users': [{'n': n, 'lim': lim} for n, lim in rows], 'profiles': []},
                                        expires_at=timezone.now() + timedelta(hours=1))
        self.assertEqual(link.compact_time(self.router, force=True), 49)
        self.assertEqual(AgentCommand.objects.filter(kind='hotspot_users_limit', status='queued').count(), 1)

    def test_a_new_voucher_leaves_before_an_older_correction_backlog(self):
        for i in range(30):
            self.limit([('OLD%02d' % i, '1h')], minutes_ago=60 - i)
        self.voucher('NEW123', mikrotik_sync_status='Pending')
        link.push_pending_vouchers(self.router)
        script = link.build_response(self.router, URL)
        self.assertIn('NEW123', script)
        if 'OLD00' in script:
            self.assertLess(script.index('NEW123'), script.index('OLD00'))

    def test_a_voucher_push_takes_its_user_out_of_an_older_correction(self):
        first = self.limit([('SAME1', '1h'), ('OTHER', '1h')], minutes_ago=5)
        link.queue(self.router, 'hotspot_users', {'users': [{'n': 'SAME1', 'p': 'SAME1'}], 'profiles': [], 'ids': []},
                   label='Send 1 voucher')
        first.refresh_from_db()
        self.assertEqual([u['n'] for u in first.params['users']], ['OTHER'])
