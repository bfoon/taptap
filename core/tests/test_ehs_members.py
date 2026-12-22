"""EasyHotSpot boxes: members the box has only hashed get their passwords again (core/ehs_members.py), so they log in
on every router — a MikroTik's login page sends the password hashed (CHAP)."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import agent, ehs_members
from core.models import AgentCommand, Business, Router, RouterAgent, Voucher


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'ehsmem'}})
class MemberPasswords(TestCase):
    def setUp(self):
        cache.clear()
        self.u = User.objects.create_user('awa', 'awa@x.gm', 'pw')
        self.biz = Business.objects.create(user=self.u, business_name='Kunda Net', owner_name='Awa', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.box = Router.objects.create(business=self.biz, name='EHS box', ip_address='', connection_mode='agent',
                                         status='Online')
        RouterAgent.objects.create(router=self.box, token_hash='e' * 64, last_seen_at=timezone.now(),
                                   enrolled_at=timezone.now(), script_version=9, ros_version='7.16 (EasyHotSpot)')
        self.anna = Voucher.objects.create(business=self.biz, router=self.box, code='ANNA7', plan_name='Gold',
                                           login_type='member', password='s3cr"et$')
        self.bob = Voucher.objects.create(business=self.biz, router=self.box, code='BOB8', plan_name='Gold',
                                          login_type='member', password='')
        Voucher.objects.create(business=self.biz, router=self.box, code='V1', plan_name='1 Hour')   # a voucher

    def cmds(self):
        return list(AgentCommand.objects.filter(router=self.box, kind=ehs_members.KIND))

    def test_the_box_asks_and_taptap_sends_only_its_members_passwords(self):
        n = ehs_members.note_heartbeat(self.box, {'mpw': 'anna7,BOB8,V1,nobody,"bad'})
        self.assertEqual(n, 2)
        cmd, = self.cmds()
        self.assertEqual(cmd.params['users'], [{'n': 'anna7', 'pw': 's3cr"et$'}, {'n': 'BOB8', 'pw': 'BOB8'}])
        body = agent.command_body(cmd)
        self.assertIn('/ip hotspot user set [find name="anna7"] password="s3cr\\"et\\$"', body)
        self.assertIn('password="BOB8"', body)         # a member with no own password logs in with its code
        self.assertNotIn('V1', body)
        self.assertNotIn('limit-uptime', body)          # only the password changes on the box
        self.assertIn(cmd.kind, agent.VOUCHER_KINDS)    # customers wait: it travels first
        agent.wrap(cmd, 'https://tt.example', 'no')     # fits TapTap Link like any command

    def test_never_in_a_loop(self):
        ehs_members.note_heartbeat(self.box, {'mpw': 'ANNA7'})
        self.assertEqual(ehs_members.note_heartbeat(self.box, {'mpw': 'ANNA7'}), 0)    # one waits already
        AgentCommand.objects.update(status='done')
        self.assertEqual(ehs_members.note_heartbeat(self.box, {'mpw': 'ANNA7'}), 0)    # two minutes between
        cache.delete(ehs_members.BOX_KEY.format(self.box.pk))
        self.assertEqual(ehs_members.note_heartbeat(self.box, {'mpw': 'ANNA7'}), 0)    # ten for the same member
        self.assertEqual(ehs_members.note_heartbeat(self.box, {'mpw': 'ANNA7,BOB8'}), 1)
        self.assertEqual(len(self.cmds()), 2)

    def test_other_businesses_and_deleted_members_are_never_sent(self):
        other = Business.objects.create(user=User.objects.create_user('x', 'x@x.gm', 'pw'), business_name='Other',
                                        owner_name='X', phone='2', trial_ends_at=timezone.now() + timedelta(days=30))
        Voucher.objects.create(business=other, code='ZED', plan_name='Gold', login_type='member', password='z')
        Voucher.objects.filter(pk=self.bob.pk).update(deleted_at=timezone.now())
        self.assertEqual(ehs_members.note_heartbeat(self.box, {'mpw': 'ZED,BOB8'}), 0)
        self.assertEqual(ehs_members.note_heartbeat(self.box, {}), 0)                   # a MikroTik: nothing

    def test_bad_lists_are_refused(self):
        for users in ([], [{'n': 'a b', 'pw': 'x'}], [{'n': 'ok', 'pw': ''}], [{'n': f'u{i}', 'pw': 'x'} for i in range(21)]):
            with self.assertRaises(ValueError):
                agent.queue(self.box, ehs_members.KIND, {'users': users})

    def test_the_heartbeat_hands_it_over(self):
        with mock.patch('core.ehs_members.note_heartbeat') as noted:
            agent.handle_poll(self.box.agent, {'id': 'ehs-box', 'ver': '7.16 (EasyHotSpot)', 'sv': '9', 'mpw': 'ANNA7'},
                              '198.51.100.7', 'https://taptap.test')
        noted.assert_called_once()
        self.assertEqual(noted.call_args[0][1]['mpw'], 'ANNA7')


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'ehsmfx'}})
class MemberRefresh(MemberPasswords):
    """``mfx``: the box wants members in full (brought in from a router, two passwords, refused a moment ago)."""

    def test_taptap_sends_each_member_whole(self):
        RouterAgent.objects.filter(router=self.box).update(board='EasyHotSpot')
        Voucher.objects.filter(pk=self.anna.pk).update(status='active', customer_name='Anna Bah',
                                                       expires_at=timezone.now() + timedelta(days=20))
        n = ehs_members.note_heartbeat(self.box, {'mfx': 'anna7,V1,nobody'})
        self.assertEqual(n, 1)
        cmd, = AgentCommand.objects.filter(router=self.box, kind='hotspot_users')
        u, = cmd.params['users']
        self.assertEqual((u['n'], u['pw'], u['dis'], u['c']), ('anna7', 's3cr"et$', False, 'TapTap member ANNA7 · Anna Bah'))
        self.assertTrue(u['prof'])
        body = agent.command_body(AgentCommand.objects.select_related('router').get(pk=cmd.pk))
        self.assertIn('password="s3cr\\"et\\$"', body)
        self.assertIn('comment="TapTap member ANNA7', body)                # a member on the box, not a code
        self.assertIn('ehs-ends=', body)                                   # its exact end (core/ehs_clock.py)
        self.assertEqual(ehs_members.note_heartbeat(self.box, {'mfx': 'anna7'}), 0)      # two minutes between
        cache.delete(ehs_members.FULL_KEY.format(self.box.pk))
        self.assertEqual(ehs_members.note_heartbeat(self.box, {'mfx': 'anna7'}), 0)      # ten per member

    def test_an_expired_member_goes_off(self):
        Voucher.objects.filter(pk=self.bob.pk).update(status='expired')
        ehs_members.note_heartbeat(self.box, {'mfx': 'BOB8'})
        u, = AgentCommand.objects.get(router=self.box, kind='hotspot_users').params['users']
        self.assertTrue(u['dis'])
