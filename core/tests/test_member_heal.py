"""A member refused by the router at login: the real cause, an honest answer, no "Fixed. Type your password" loop."""
import hashlib
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase
from django.utils import timezone

from core import agent, member_heal as mh, voucher_ready as vr
from core.models import AgentCommand, RouterHotspotProfile, VoucherDeviceBinding, VoucherEvent
from core.models_member_plans import MemberPlan, MemberPlanAssignment
from core.tests.test_voucher_ready import Base

PHONE = 'AA:BB:CC:00:00:01'
OLD = 'AA:BB:CC:00:00:77'
OTHER = 'DE:AD:BE:EF:00:02'


def proof(pw, salt='0123456789abcdef'):
    return {'s': salt, 'r': hashlib.md5((salt + pw).encode()).hexdigest()}


class MemberBase(Base):
    devices = 1

    def setUp(self):
        super().setUp()
        self.plan = MemberPlan.objects.create(business=self.biz, name='Unlimited', duration_minutes=0, duration_unit='unlimited',
                                              max_devices=self.devices)
        self.member = self.voucher('bfoon1', login_type='member', password='Secret9', duration_minutes=0,
                                   max_devices=self.devices, router_profile=self.plan.router_profile_name)
        MemberPlanAssignment.objects.create(member=self.member, plan=self.plan)

    def heal(self, error, **extra):
        body = {'t': vr.token_for(self.member), 'error': error, 'mac': PHONE, **extra}
        return self.post('heal', body)

    def cmds(self, kind):
        return list(AgentCommand.objects.filter(router=self.router, kind=kind, status='queued'))

    def online(self, *rows):
        cache.set(f'tt:tr:users:{self.router.pk}', {'at': timezone.now().isoformat(), 'users': {'BFOON1': list(rows)}}, 600)

    def profile_on_router(self, shared):
        RouterHotspotProfile.objects.create(business=self.biz, router=self.router, name=self.plan.router_profile_name,
                                            shared_users=shared)


class WrongOrRightPassword(MemberBase):
    def test_wrong_password_is_said_at_once_and_nothing_goes_to_the_router(self):
        d = self.heal('invalid username or password', k=proof('secret9'))
        self.assertFalse(d['retry'])
        self.assertTrue(d['wrong'])
        self.assertIn('password is not right for bfoon1', d['message'])
        self.assertNotIn('Fixed', d['message'])
        self.assertEqual(self.queued_users(), [])

    def test_right_password_refused_resends_the_member_and_logs_in_by_itself(self):
        d = self.heal('invalid username or password', k=proof('Secret9'))
        self.assertTrue(d['retry'])
        self.assertTrue(d['auto'])
        self.assertIn('old password', d['message'])
        self.assertIn('bfoon1', self.queued_users())
        self.assertTrue(VoucherEvent.objects.filter(voucher=self.member, reason='Member login').exists())

    def test_an_older_page_without_a_proof_still_gets_the_member_sent_again(self):
        d = self.heal('invalid username or password')
        self.assertTrue(d['retry'])
        self.assertIn('sent to the Wi-Fi again', d['message'])

    def test_the_same_refusal_again_and_again_stops_with_what_the_router_said(self):
        for _ in range(mh.MAX_FIXES):
            cache.delete(f'tt:heal:v:{self.member.pk}')
            self.assertTrue(self.heal('invalid username or password', k=proof('Secret9'))['retry'])
        cache.delete(f'tt:heal:v:{self.member.pk}')
        d = self.heal('invalid username or password', k=proof('Secret9'))
        self.assertFalse(d['retry'])
        self.assertIn('did not accept this username and password', d['message'])
        self.assertIn('Ask the shop', d['message'])

    def test_a_finished_or_switched_off_member_is_told_so(self):
        self.member.status = 'disabled'
        self.member.save(update_fields=['status'])
        d = self.heal('invalid username or password', k=proof('Secret9'))
        self.assertFalse(d['retry'])
        self.assertIn('switched off', d['message'])

    def test_vouchers_keep_their_own_heal(self):
        v = self.voucher('ABC999')
        d = self.post('heal', {'t': vr.token_for(v), 'error': 'invalid username or password'})
        self.assertTrue(d['retry'])
        self.assertEqual(d['message'], 'Fixing your connection…')


class Devices(MemberBase):
    devices = 3

    def test_a_profile_with_fewer_devices_than_the_plan_is_corrected(self):
        self.profile_on_router(1)
        self.online({'mac': OTHER, 'quiet': None})
        d = self.heal('no more sessions are allowed for user bfoon1', k=proof('Secret9'))
        self.assertTrue(d['retry'])
        self.assertIn("allowed 1 device for your account instead of your plan's 3", d['message'])
        cmd = self.cmds('hotspot_users')[0]
        self.assertIn('shared-users=3', agent.command_body(cmd))


class FifteenDevices(MemberBase):
    devices = 15

    def test_free_places_are_never_called_full(self):
        # TapTap K, 23 Dec 2026: bfoon1 online on the phone only, the router refused the Windows desktop.
        self.profile_on_router(15)
        self.online({'mac': 'A6:90:44:57:02:A1', 'quiet': None})
        for _ in range(mh.MAX_FIXES):
            cache.delete(f'tt:heal:v:{self.member.pk}')
            d = self.heal('no more sessions are allowed for user bfoon1', k=proof('Secret9'))
            self.assertTrue(d['retry'])
            self.assertIn("online on 1 of your plan's 15 devices", d['message'])
        cache.delete(f'tt:heal:v:{self.member.pk}')
        d = self.heal('no more sessions are allowed for user bfoon1', k=proof('Secret9'))
        self.assertFalse(d['retry'])
        self.assertNotIn('full', d)
        self.assertNotIn('already online on 15', d['message'])
        self.assertIn('You are online on 1 of your 15 devices', d['message'])


class OneDevice(MemberBase):
    devices = 1

    def test_this_phones_own_old_connection_is_removed(self):
        self.profile_on_router(1)
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=self.member, slot_no=1, device_token_hash='fp1',
                                            current_mac=OLD)
        self.online({'mac': OLD, 'quiet': timezone.now().timestamp() - 600})
        d = self.heal('no more sessions are allowed for user bfoon1', fp='fp1', k=proof('Secret9'))
        self.assertTrue(d['retry'])
        self.assertIn('old connection', d['message'])
        kicks = self.cmds('hotspot_kick')
        self.assertEqual([(c.params['user'], c.params['mac']) for c in kicks], [('bfoon1', OLD)])

    def test_a_busy_other_device_is_never_removed_by_itself(self):
        self.profile_on_router(1)
        VoucherDeviceBinding.objects.create(business=self.biz, voucher=self.member, slot_no=1, device_token_hash='fp1',
                                            current_mac=OLD, label='Tecno Spark')
        self.online({'mac': OLD, 'quiet': None})            # moving data right now: a real device
        d = self.heal('no more sessions are allowed for user bfoon1', fp='fp-other', k=proof('Secret9'))
        self.assertFalse(d['retry'])
        self.assertTrue(d['full'])
        self.assertTrue(d['can_free'])
        self.assertIn('already online on 1 device (Tecno Spark)', d['message'])
        self.assertEqual(self.cmds('hotspot_kick'), [])
        self.assertEqual(self.cmds('hotspot_member_free'), [])

    def test_the_member_signs_the_other_device_out_with_the_right_password(self):
        self.profile_on_router(1)
        self.online({'mac': OTHER, 'quiet': None})
        d = self.heal('no more sessions are allowed for user bfoon1', k=proof('Secret9'), free=1)
        self.assertTrue(d['retry'])
        self.assertTrue(d['auto'])
        cmd = self.cmds('hotspot_member_free')[0]
        self.assertEqual(cmd.params, {'user': 'bfoon1', 'mac': PHONE})
        body = agent.command_body(cmd)
        self.assertIn('/ip hotspot active find where user="bfoon1"', body)
        self.assertIn('!= "AA:BB:CC:00:00:01"', body)

    def test_no_sign_out_without_the_right_password(self):
        self.profile_on_router(1)
        self.online({'mac': OTHER, 'quiet': None})
        for k in (None, proof('wrong')):
            cache.delete(f'tt:heal:v:{self.member.pk}')
            d = self.heal('no more sessions are allowed for user bfoon1', free=1, **({'k': k} if k else {}))
            self.assertFalse(d['retry'])
        self.assertEqual(self.cmds('hotspot_member_free'), [])
        cache.delete(f'tt:heal:v:{self.member.pk}')
        d = self.heal('no more sessions are allowed for user bfoon1')
        self.assertTrue(d['full'])
        self.assertFalse(d['can_free'])

    def test_a_box_refusal_counts_as_devices_full(self):
        self.profile_on_router(1)
        self.online({'mac': OTHER, 'quiet': None})
        d = self.heal('Your account is already online on 1 device(s).', k=proof('Secret9'))
        self.assertTrue(d['full'])


class LinkBodies(Base):
    def body(self, profiles):
        cmd = AgentCommand(router=self.router, kind='hotspot_users',
                           params={'users': [{'n': 'm1', 'prof': profiles[0]['name'], 'pw': 'x'}], 'profiles': profiles})
        return agent.command_body(cmd)

    def test_member_plan_profiles_that_exist_get_the_plans_devices(self):
        b = self.body([{'name': 'taptap-unlimited-member-plan-6', 'shared': 3, 'rate': ''}])
        self.assertIn('profile get $ttP shared-users]] < 3', b)
        self.assertIn('profile set $ttP shared-users=3', b)

    def test_unlimited_device_profiles_use_the_number_in_their_name(self):
        b = self.body([{'name': 'taptap-unlimited-2-devices-5M-5M', 'shared': 9, 'rate': '5M/5M'}])
        self.assertIn('shared-users=2 }', b)

    def test_voucher_plan_profiles_and_one_device_plans_are_left_alone(self):
        self.assertNotIn('$ttP', self.body([{'name': 'Daily', 'shared': 4, 'rate': ''}]))
        self.assertNotIn('$ttP', self.body([{'name': 'taptap-member-plan-8', 'shared': 1, 'rate': ''}]))

    def test_a_twin_copy_on_an_existing_user_keeps_its_twin_mark(self):
        cmd = AgentCommand(router=self.router, kind='hotspot_users', params={
            'users': [{'n': 'bfoon1', 'prof': 'p', 'pw': 'x', 'dis': True, 'c': 'TapTap member bfoon1 (twin)'},
                      {'n': 'ABC123', 'prof': 'p', 'c': 'TapTap voucher'}], 'profiles': [{'name': 'p', 'shared': 1}]})
        b = agent.command_body(cmd)
        update_twin = b.split('find name="bfoon1"]] = 0)')[1].split('on-error')[0]
        self.assertIn('comment="TapTap member bfoon1 (twin)"', update_twin.split('else=')[1])
        update_voucher = b.split('find name="ABC123"]] = 0)')[1].split('on-error')[0]
        self.assertNotIn('comment=', update_voucher.split('else=')[1])

    def test_member_free_checks_its_values(self):
        with self.assertRaises(ValueError):
            agent.queue(self.router, 'hotspot_member_free', {'user': 'bad name"', 'mac': PHONE})
        with self.assertRaises(ValueError):
            agent.queue(self.router, 'hotspot_member_free', {'user': 'bfoon1', 'mac': 'nope'})
        agent.queue(self.router, 'hotspot_member_free', {'user': 'bfoon1'})


QUEUE_ERROR = 'internal error: login failed: failed to add queue: already have such name (6)'


class StuckSpeedQueue(MemberBase):
    # TapTap K, 23 Dec 2026: the router kept speed queues of ended sessions and refused every later login of those
    # names. The page said "The Wi-Fi had an old password for you" and TapTap reset the member's time — both wrong.
    def test_a_member_is_not_told_about_an_old_password(self):
        d = self.heal(QUEUE_ERROR, k=proof('Secret9'))
        self.assertTrue(d['retry'])
        self.assertIn('could not start your session', d['message'])
        self.assertNotIn('password', d['message'])
        self.assertEqual(self.queued_users(), [])                     # nothing to send: the member is fine
        cache.delete(f'tt:heal:v:{self.member.pk}')
        d = self.heal(QUEUE_ERROR, k=proof('Secret9'))
        self.assertFalse(d['retry'])
        self.assertIn('Ask the shop to restart the router', d['message'])

    def test_a_voucher_gets_one_more_try_and_no_time_reset(self):
        v = self.voucher('AHH6M')
        d = self.post('heal', {'t': vr.token_for(v), 'error': QUEUE_ERROR})
        self.assertTrue(d['retry'])
        self.assertEqual(self.queued_users(), [])
        self.assertFalse(AgentCommand.objects.filter(kind='voucher_unstick').exists())
        cache.delete(f'tt:heal:v:{v.pk}')
        d = self.post('heal', {'t': vr.token_for(v), 'error': QUEUE_ERROR})
        self.assertFalse(d['retry'])
        self.assertEqual(d['message'], vr.QUEUE_HELP)


class Words(SimpleTestCase):
    def test_router_refusals_in_plain_words(self):
        self.assertIn('most devices', mh.explain('no more sessions are allowed for user bfoon1'))
        self.assertIn('time on this account is used up', mh.explain('user bfoon1 has reached uptime limit'))
        self.assertIn('username and password', mh.explain('invalid username or password'))
        self.assertEqual(mh.explain('This account is switched off. Ask the shop.'), 'This account is switched off. Ask the shop.')
        self.assertEqual(vr.classify('Your account is already online on 2 device(s).'), 'sessions')
        self.assertEqual(vr.classify(QUEUE_ERROR), 'queue')
        self.assertEqual(mh.explain(QUEUE_ERROR), vr.QUEUE_HELP)

    def test_password_proof(self):
        v = mock.Mock(login_password='Secret9')
        self.assertTrue(mh.password_matches(v, proof('Secret9')))
        self.assertFalse(mh.password_matches(v, proof('secret9')))
        self.assertIsNone(mh.password_matches(v, None))
        self.assertIsNone(mh.password_matches(v, {'s': 'short', 'r': 'x'}))
        self.assertIsNone(mh.password_matches(mock.Mock(login_password='Mot de passé'), proof('Mot de passé')))
