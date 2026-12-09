"""EasyHotSpot boxes: Voucher Studio designs reach the box, the box's heartbeat says what its customers see,
and a MikroTik is never sent any of it."""
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import ehs_designs
from core.models import AgentCommand, Business, Router, RouterAgent, VoucherDesign


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'ehsdesigns'}},
                   SITE_URL='https://tt.example')
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.u = User.objects.create_user('awa', 'awa@x.gm', 'pw')
        self.biz = Business.objects.create(user=self.u, business_name='Kunda Net', owner_name='Awa', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.box = Router.objects.create(business=self.biz, name='EHS box', ip_address='', connection_mode='agent',
                                         status='Online')
        RouterAgent.objects.create(router=self.box, token_hash='e' * 64, last_seen_at=timezone.now(), board='EasyHotSpot',
                                   enrolled_at=timezone.now(), script_version=9, ros_version='7.16 (EasyHotSpot)')
        self.mt = Router.objects.create(business=self.biz, name='hAP', ip_address='', connection_mode='agent', status='Online')
        RouterAgent.objects.create(router=self.mt, token_hash='m' * 64, last_seen_at=timezone.now(), board='hAP ax2',
                                   enrolled_at=timezone.now(), script_version=9, ros_version='7.16')
        self.d = VoucherDesign.objects.create(business=self.biz, name='Blue', is_default=True,
                                              config={'size': {'w': 60, 'h': 35}, 'elements': []})
        p = mock.patch('core.features.enabled', return_value=True)
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch('core.linkops.uses_link', return_value=True)
        p2.start()
        self.addCleanup(p2.stop)


class Bundle(Base):
    def test_only_boxes_and_the_file_has_everything_to_print(self):
        self.assertTrue(ehs_designs.is_box(self.box))
        self.assertFalse(ehs_designs.is_box(self.mt))
        self.assertEqual([r.pk for r in ehs_designs.boxes(self.biz)], [self.box.pk])
        b = ehs_designs.bundle(self.biz, 'https://tt.example')
        self.assertEqual(b['kind'], 'taptap-voucher-designs')
        self.assertEqual([(d['name'], d['is_default']) for d in b['designs']], [('Blue', True)])
        self.assertIn('TapVoucher', b['renderer'])
        self.assertIn('qrcode', b['renderer'])
        self.assertEqual(len(b['version']), 16)
        self.assertIn('A4', b['papers'])
        tok = ehs_designs.make_token(self.box)
        r = self.client.get(f'/p/ehs-files/{tok}/voucher-designs.json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(json.loads(r.content)['version'], b['version'])
        self.assertEqual(self.client.get(f'/p/ehs-files/{ehs_designs.make_token(self.mt)}/voucher-designs.json').status_code, 404)
        self.assertEqual(self.client.get('/p/ehs-files/forged/voucher-designs.json').status_code, 404)

    def test_version_follows_the_designs(self):
        v1 = ehs_designs.version(self.biz)
        self.d.config = {'size': {'w': 50, 'h': 30}}
        self.d.save()
        self.assertEqual(ehs_designs.version(self.biz), v1)                 # cached …
        ehs_designs.changed(self.biz)
        self.assertNotEqual(ehs_designs.version(self.biz), v1)              # … until a design is saved

    def test_without_the_designer_feature_boxes_keep_their_own_slips(self):
        with mock.patch('core.features.enabled', return_value=False):
            self.assertEqual(ehs_designs.bundle(self.biz)['designs'], [])


class Heartbeat(Base):
    def test_box_missing_designs_gets_them_once(self):
        self.assertTrue(ehs_designs.note_heartbeat(self.box, {'vd': '', 'pm': 'taptap', 'pd': 'abc'}))
        cmd = AgentCommand.objects.get(router=self.box, kind='ehs_designs')
        self.assertIn('voucher-designs.json', ehs_designs.link_command_body(cmd, 'no'))
        self.assertIn('dst-path="easyhotspot/voucher-designs.json"', ehs_designs.link_command_body(cmd, 'no'))
        self.assertFalse(ehs_designs.note_heartbeat(self.box, {'vd': '', 'pm': 'taptap'}))   # sent: wait RESEND
        self.assertEqual(AgentCommand.objects.filter(router=self.box, kind='ehs_designs').count(), 1)
        want = ehs_designs.version(self.biz)
        cache.clear()
        self.assertFalse(ehs_designs.note_heartbeat(self.box, {'vd': want, 'pm': 'ehs'}))     # in step
        self.assertEqual(ehs_designs.box_state(self.box)['label'], "Kept on the box — it shows EasyHotSpot's own page")

    def test_mikrotik_heartbeat_changes_nothing(self):
        self.assertFalse(ehs_designs.note_heartbeat(self.mt, {'id': 'hAP', 'board': 'hAP ax2'}))
        self.assertFalse(AgentCommand.objects.filter(kind='ehs_designs').exists())
        self.assertIsNone(ehs_designs.box_state(self.mt))

    def test_handle_poll_calls_it(self):
        from core import agent
        with mock.patch('core.ehs_designs.note_heartbeat') as nh:
            try:
                agent.handle_poll(self.box.agent, {'id': 'EHS', 'board': 'EasyHotSpot', 'vd': '', 'pm': 'taptap'}, '10.0.0.2', 'https://tt.example')
            except Exception:
                pass
        self.assertTrue(nh.called)

    def test_tunnel_box_gets_a_script_over_the_api(self):
        with mock.patch('core.linkops.uses_link', return_value=False), \
                mock.patch('core.portal_deploy._run_script') as run:
            ok, msg = ehs_designs.push(self.box)
        self.assertTrue(ok)
        self.assertIn('/p/ehs-files/', run.call_args[0][1])
        self.assertIn('check-certificate=yes-without-crl', run.call_args[0][1])

    def test_expired_link_refused(self):
        cmd = AgentCommand(router=self.box, kind='ehs_designs', params={'token': 'x', 'base': 'https://tt.example'})
        with self.assertRaises(ValueError):
            ehs_designs.link_command_body(cmd, 'no')


class StudioRows(Base):
    def test_portal_studio_router_list_shows_the_box(self):
        self.client.force_login(self.u)
        ehs_designs.note_heartbeat(self.box, {'vd': ehs_designs.version(self.biz), 'pm': 'taptap', 'pd': 'x'})
        rows = {r['name']: r for r in self.client.get('/studio/portal/deploy/status/').json()['routers']}
        self.assertEqual(rows['EHS box']['box']['label'], 'Customers see it on the box')
        self.assertEqual(rows['EHS box']['box']['vouchers'], 'up to date')
        self.assertIsNone(rows['hAP']['box'])

    def test_saving_a_design_queues_boxes(self):
        self.client.force_login(self.u)
        with mock.patch('core.tasks.push_ehs_designs.apply_async') as go:
            self.client.post(f'/studio/vouchers/{self.d.pk}/action/', {'action': 'duplicate'})
        go.assert_called_once()
