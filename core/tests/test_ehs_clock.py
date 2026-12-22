"""EasyHotSpot boxes keep TapTap's clock (core/ehs_clock.py): TapTap sends the exact end of its vouchers and members
with every write, and corrects the box wherever it differs."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import agent, ehs_clock
from core.models import AgentCommand, Business, Router, RouterAgent, Voucher


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'ehsclk'}})
class Clock(TestCase):
    def setUp(self):
        cache.clear()
        self.u = User.objects.create_user('awa', 'awa@x.gm', 'pw')
        self.biz = Business.objects.create(user=self.u, business_name='Kunda Net', owner_name='Awa', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.box = self.router('EHS box', '7.16 (EasyHotSpot)', 'EasyHotSpot')
        self.now = timezone.now()
        self.end = self.now + timedelta(days=20)
        self.member = Voucher.objects.create(business=self.biz, router=self.box, code='ANNA7', plan_name='Gold',
                                             login_type='member', password='pw', expires_at=self.end,
                                             used_at=self.now - timedelta(days=10), duration_minutes=43200)
        self.unused = Voucher.objects.create(business=self.biz, router=self.box, code='V100', plan_name='1 Hour',
                                             duration_minutes=60)
        self.made_there = Voucher.objects.create(business=self.biz, router=self.box, code='R1', plan_name='1 Hour',
                                                 source='mikrotik', duration_minutes=60, used_at=self.now)

    def router(self, name, ver, board):
        r = Router.objects.create(business=self.biz, name=name, ip_address='', connection_mode='agent', status='Online')
        RouterAgent.objects.create(router=r, token_hash=name[0] * 64, last_seen_at=timezone.now(), board=board,
                                   enrolled_at=timezone.now(), script_version=9, ros_version=ver)
        return r

    def cmd(self, router, kind, params):
        return AgentCommand(router=router, kind=kind, params=params, expires_at=timezone.now() + timedelta(hours=1))

    def test_every_write_carries_taptaps_end_to_the_box_only(self):
        users = [{'n': 'ANNA7', 'prof': 'taptap-member-plan-1', 'lim': '30d'}, {'n': 'V100', 'prof': '1 Hour'},
                 {'n': 'R1', 'prof': '1 Hour'}]
        body = agent.command_body(self.cmd(self.box, 'hotspot_users', {'users': users, 'profiles': []}))
        self.assertIn(f'/ip hotspot user set [find name="ANNA7"] ehs-ends={int(self.end.timestamp())}', body)
        self.assertIn('/ip hotspot user set [find name="V100"] ehs-time=3600', body)     # starts at the first login
        self.assertNotIn('[find name="R1"] ehs-ends', body)                             # not TapTap's to decide
        self.assertNotIn('[find name="R1"] ehs-time', body)
        body = agent.command_body(self.cmd(self.box, 'hotspot_users_limit', {'users': [{'n': 'ANNA7', 'lim': '1d'}]}))
        self.assertIn('ehs-ends=', body)
        body = agent.command_body(self.cmd(self.box, 'hotspot_user_extend', {'name': 'ANNA7', 'seconds': 3600}))
        self.assertIn('ehs-ends=', body)
        mikrotik = self.router('Shop', '7.16', 'hAP ax2')
        body = agent.command_body(self.cmd(mikrotik, 'hotspot_users', {'users': users, 'profiles': []}))
        self.assertNotIn('ehs-ends', body)                                              # no RouterOS has these
        self.assertNotIn('ehs-time', body)

    def test_unlimited_and_frozen(self):
        Voucher.objects.filter(pk=self.member.pk).update(expires_at=None, duration_minutes=0)
        self.member.refresh_from_db()
        self.assertEqual(ehs_clock.fields_for(self.member), {'ehs-ends': 0})
        Voucher.objects.filter(pk=self.member.pk).update(frozen_at=timezone.now())
        self.member.refresh_from_db()
        self.assertEqual(ehs_clock.fields_for(self.member), {})

    def test_the_box_check_in_is_corrected_where_it_differs(self):
        e = int(self.end.timestamp())
        tme = f'ANNA7={e - 11 * 86400},V100=?,R1=123,nobody=5'
        self.assertEqual(ehs_clock.note_heartbeat(self.box, {'tme': tme}), 2)
        cmd, = AgentCommand.objects.filter(kind='ehs_times')
        self.assertEqual(cmd.params['users'], [{'n': 'ANNA7', 'e': e}, {'n': 'V100', 't': 3600}])
        body = agent.command_body(cmd)
        self.assertIn(f'/ip hotspot user set [find name="ANNA7"] ehs-ends={e}', body)
        self.assertIn('ehs-time=3600', body)
        self.assertIn(cmd.kind, agent.VOUCHER_KINDS)
        agent.wrap(cmd, 'https://tt.example', 'no')
        # within a minute and a half: right; a code the box started first: left to the box
        cache.clear()
        AgentCommand.objects.all().delete()
        self.assertEqual(ehs_clock.note_heartbeat(self.box, {'tme': f'ANNA7={e + 30},V100={e}'}), 0)

    def test_never_in_a_loop(self):
        tme = f'ANNA7={int(self.end.timestamp()) - 3600}'
        self.assertEqual(ehs_clock.note_heartbeat(self.box, {'tme': tme}), 1)
        self.assertEqual(ehs_clock.note_heartbeat(self.box, {'tme': tme}), 0)          # a minute between reads
        cache.delete(ehs_clock.BOX_KEY.format(self.box.pk))
        self.assertEqual(ehs_clock.note_heartbeat(self.box, {'tme': tme}), 0)          # one command at a time
        AgentCommand.objects.update(status='done')
        cache.delete(ehs_clock.BOX_KEY.format(self.box.pk))
        self.assertEqual(ehs_clock.note_heartbeat(self.box, {'tme': tme}), 0)          # five minutes per customer
        self.assertEqual(ehs_clock.note_heartbeat(self.box, {}), 0)

    def test_a_sync_of_the_box_table_checks_every_one(self):
        rows = [{'name': 'ANNA7', 'ehs-ends': str(int(self.end.timestamp()) - 86400)}, {'name': 'V100'}]
        self.assertEqual(ehs_clock.correct_rows(self.box, rows), 1)
        mikrotik = self.router('Shop', '7.16', 'hAP ax2')
        self.assertEqual(ehs_clock.correct_rows(mikrotik, rows), 0)

    def test_bad_lists_are_refused(self):
        for users in ([], [{'n': 'a', 'e': 'x'}], [{'n': 'a', 'e': 1, 't': 2}], [{'n': 'a=b', 'e': 1}]):
            with self.assertRaises(ValueError):
                agent.queue(self.box, ehs_clock.KIND, {'users': users})

    def test_the_heartbeat_hands_it_over(self):
        with mock.patch('core.ehs_clock.note_heartbeat') as noted:
            agent.handle_poll(self.box.agent, {'id': 'ehs-box', 'ver': '7.16 (EasyHotSpot)', 'sv': '9', 'tme': 'ANNA7=1'},
                              '198.51.100.7', 'https://taptap.test')
        noted.assert_called_once()
        self.assertEqual(noted.call_args[0][1]['tme'], 'ANNA7=1')
