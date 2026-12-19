"""EasyHotSpot fleet: boxes check in signed (key pinned per appliance), land on the map from their address, are judged
up to date against the newest EasyHotSpot, and their help requests reach support and the answers go back."""
import hashlib
import json
import os
import time
from datetime import timedelta
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import agent as link
from core import ehs_fleet as F
from core.models import Business, ChatMessage, Router
from core.models_appliance import ApplianceClaim
from core.models_fleet import EhsBox, EhsBoxHelp, EhsBoxHelpMessage

CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'fleet'}}
AID = 'EHS-ABCD-EFGH-2345-JKLM'
GAMBIA = '197.255.192.10'
HEAD = {'sha': 'b' * 40, 'title': 'Faster portal', 'date': '2026-12-14T01:00:00Z'}


class Box:
    """A box's side of the protocol: its key, and signed check-ins."""

    def __init__(self, aid=AID):
        self.aid, self.key = aid, Ed25519PrivateKey.generate()

    @property
    def pub(self):
        return self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()

    def body(self, **kw):
        b = {'v': 1, 'aid': self.aid, 'pub': self.pub, 'ts': int(time.time()),
             'box': {'name': 'Kunda tower', 'hostname': 'ehs-kunda', 'business': 'Kunda Net', 'version': '1.0.0',
                     'uptime': 86400, 'load': 12, 'mem': 40, 'disk': 22, 'sessions': 37,
                     'wans': [{'name': 'fibre', 'up': True}, {'name': 'lte', 'up': False}], 'linked': False},
             'upd': {'state': 'current', 'commit': 'b' * 40, 'checked': '2026-12-14T02:00:00Z', 'mode': 'auto'},
             'help': [], 'msgs': [], 'got': []}
        b.update(kw)
        return b

    def raw(self, body):
        return json.dumps(body, separators=(',', ':')).encode()

    def sign(self, raw):
        return self.key.sign(hashlib.sha256(raw).digest()).hex()


@override_settings(CACHES=CACHE, CELERY_TASK_ALWAYS_EAGER=True, SITE_URL='https://taptap.test')
class FleetApiBase(TestCase):
    def setUp(self):
        cache.clear()
        self.box = Box()
        self.newest = mock.patch.object(F, 'newest', return_value=HEAD)
        self.newest.start()
        self.env = mock.patch.dict(os.environ, {'IP_GEO_ONLINE': '0', 'GEOIP_CITY_DB': '', 'IPINFO_TOKEN': ''})
        self.env.start()
        self.agent_user = User.objects.create_superuser('fatou', 'fatou@taptap.test', 'S3cure-pass!', first_name='Fatou')

    def tearDown(self):
        mock.patch.stopall()

    def checkin(self, body=None, box=None, ip=GAMBIA, token=None, sig=None):
        box = box or self.box
        raw = box.raw(body if body is not None else box.body())
        extra = {'HTTP_X_EHS_SIGNATURE': sig or box.sign(raw), 'REMOTE_ADDR': ip}
        if token:
            extra['HTTP_AUTHORIZATION'] = f'Bearer {token}'
        return self.client.post('/api/fleet/v1/checkin', raw, content_type='application/json', **extra)


class FleetApiTests(FleetApiBase):
    def test_a_box_checks_in_and_lands_on_the_map(self):
        r = self.checkin()
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual((d['next'], d['box']['status']), (600, 'Up to date'))
        b = EhsBox.objects.get()
        self.assertEqual((b.appliance_id, b.pub, b.name, b.version, b.verdict), (AID, self.box.pub, 'Kunda tower', '1.0.0', 'current'))
        self.assertEqual(b.stats['sessions'], 37)
        self.assertEqual([w['up'] for w in b.stats['wans']], [True, False])
        # placed from its address (here: the offline country table — no online lookups in tests)
        self.assertEqual((b.geo_cc, b.geo_source, b.geo_ip), ('GM', 'country', GAMBIA))
        self.assertIsNotNone(b.geo_lat)
        self.assertTrue(F.online(b))
        self.assertEqual(self.checkin().json()['box']['place'], 'The Gambia')

    def test_signature_key_pinning_and_clock(self):
        self.assertEqual(self.checkin(sig='0' * 128).status_code, 403)               # not signed by its key
        self.assertEqual(self.checkin().status_code, 200)
        thief = Box()                                                                 # someone else claims the id
        r = self.checkin(box=thief)
        self.assertEqual((r.status_code, r.json()['code']), (409, 'key_mismatch'))
        self.assertEqual(EhsBox.objects.get().pub, self.box.pub)
        self.assertEqual(EhsBox.objects.get().stats['key_conflict']['pub'], thief.pub)      # seen, marked, not taken
        self.assertTrue(F.online(EhsBox.objects.get()))
        # the box was reinstalled: its new key is accepted once the old one has been quiet for 3 days…
        EhsBox.objects.update(last_seen=timezone.now() - timedelta(days=4))
        self.assertEqual(self.checkin(box=thief).status_code, 200)
        self.assertIsNotNone(EhsBox.objects.get().key_changed_at)
        # a wrong clock is refused with TapTap's time, so the box can correct itself
        r = self.checkin(thief.body(ts=int(time.time()) - 7200), box=thief)
        self.assertEqual((r.status_code, r.json()['code']), (400, 'clock'))
        self.assertAlmostEqual(r.json()['now'], time.time(), delta=5)

    def test_link_token_vouches_for_a_new_key_and_links_the_business(self):
        owner = User.objects.create_user('awa@x.gm', 'awa@x.gm', 'pw')
        biz = Business.objects.create(user=owner, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        router = Router.objects.create(business=biz, name='Kunda market tower', ip_address='', connection_mode='agent')
        token, _ = link.new_token(router)
        ApplianceClaim.objects.create(appliance_id=AID, business=biz, router=router)
        self.checkin()
        b = EhsBox.objects.get()
        self.assertEqual((b.router, b.business, b.name), (router, biz, 'Kunda market tower'))
        new = Box()
        self.assertEqual(self.checkin(box=new, token=token).status_code, 200)          # reinstalled, but vouched for
        self.assertEqual(EhsBox.objects.get().pub, new.pub)

    def test_what_the_owner_deletes_on_the_box_is_deleted_here_too(self):
        """Box → TapTap: plans, vouchers, members deleted on the box go to TapTap's bin by TapTap's rules."""
        from core.models import Voucher, VoucherPlan
        owner = User.objects.create_user('awa3@x.gm', 'awa3@x.gm', 'pw')
        biz = Business.objects.create(user=owner, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        router = Router.objects.create(business=biz, name='TapTap K', ip_address='', connection_mode='agent')
        ApplianceClaim.objects.create(appliance_id=AID, business=biz, router=router)
        self.checkin(self.box.body())                                           # the box is known, claimed
        empty = VoucherPlan.objects.create(business=biz, name='Empty', price='5', duration_minutes=30)
        busy = VoucherPlan.objects.create(business=biz, name='Busy', price='10', duration_minutes=60)
        Voucher.objects.create(business=biz, code='UNUSED1', plan_name='Busy', router=router)
        Voucher.objects.create(business=biz, code='USED1', plan_name='Busy', router=router, used_at=timezone.now())
        dels = [{'id': '1', 'kind': 'voucher', 'key': 'UNUSED1', 'name': 'UNUSED1', 'by': 'boss'},
                {'id': '2', 'kind': 'voucher', 'key': 'USED1', 'name': 'USED1'},
                {'id': '3', 'kind': 'member', 'key': 'nobody', 'name': 'nobody'},
                {'id': '4', 'kind': 'plan', 'key': str(empty.pk), 'name': 'Empty'},
                {'id': '5', 'kind': 'plan', 'key': 'Busy', 'name': 'Busy'}]
        r = self.checkin(self.box.body(deletes=dels))
        a = r.json()['acked']['deletes']
        self.assertEqual({k: v['status'] for k, v in a.items()},
                         {'1': 'done', '2': 'kept', '3': 'absent', '4': 'done', '5': 'kept'})
        self.assertIsNotNone(Voucher.all_objects.get(code='UNUSED1').deleted_at)
        self.assertIn('boss', Voucher.all_objects.get(code='UNUSED1').delete_reason)
        self.assertEqual(Voucher.objects.get(code='USED1').status, 'disabled')         # used: kept, switched off
        self.assertIsNotNone(VoucherPlan.all_objects.get(pk=empty.pk).deleted_at)
        self.assertFalse(VoucherPlan.objects.get(pk=busy.pk).active)                    # codes in use: off only
        self.assertIn('Switched off', a['5']['text'])

    def test_the_box_says_its_business_in_numbers_and_gets_the_prices(self):
        from core.models import VoucherPlan
        owner = User.objects.create_user('awa2@x.gm', 'awa2@x.gm', 'pw')
        biz = Business.objects.create(user=owner, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        router = Router.objects.create(business=biz, name='TapTap K', ip_address='', connection_mode='agent')
        ApplianceClaim.objects.create(appliance_id=AID, business=biz, router=router)
        hour = VoucherPlan.objects.create(business=biz, name='1 Hour', mikrotik_profile_name='1Hour', price='10.00',
                                          duration_minutes=60)
        gone = VoucherPlan.objects.create(business=biz, name='Gone', price='5', duration_minutes=30, active=False)
        VoucherPlan.all_objects.filter(pk=gone.pk).update(deleted_at=timezone.now())
        data = {'at': int(time.time()), 'sessions': 12, 'vouchers': {'unused': 40, 'active': 9, 'bogus': 7},
                'sales': {'today': {'amount': '250.00', 'count': 10}, 'd7': {'amount': 'x', 'count': -3}},
                'plans': 4, 'plans_no_price': 1, 'members': 3, 'currency': 'GMD',
                'routers': {'total': 1, 'online': 1, 'brain': 1}}
        brains = [{'id': 'a' * 32, 'name': 'TapTap K', 'identity': 'TapTap K', 'serial': 'HFA09XYZ',
                   'macs': ['F4:1E:57:A5:DE:40', 'bad'], 'host': '10.10.10.1', 'version': '7.24.5',
                   'board': 'hAP ax3', 'online': True}, 'junk']
        r = self.checkin(self.box.body(data=data, brains=brains))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['plans'], [
            {'id': str(hour.pk), 'name': '1 Hour', 'profile': '1Hour', 'price': '10.00', 'minutes': 60, 'free': False,
             'active': True, 'deleted': False},
            {'id': str(gone.pk), 'name': 'Gone', 'profile': 'Gone', 'price': '5.00', 'minutes': 30, 'free': False,
             'active': False, 'deleted': True}])           # the bin's plan too: the box deletes its copy
        self.assertTrue(r.json()['plans_complete'])
        self.assertEqual(r.json()['plans_business'], str(biz.pk))
        st = EhsBox.objects.get().stats
        self.assertEqual(st['hotspot']['vouchers'], {'unused': 40, 'active': 9})
        self.assertEqual(st['hotspot']['sales']['d7'], {'amount': '0.00', 'count': 0})
        self.assertEqual(st['brains'][0]['macs'], ['F4:1E:57:A5:DE:40'])
        self.assertEqual(len(st['brains']), 1)
        staff = User.objects.create_superuser('sup', 'sup@taptap.test', 'S3cure-pass!')
        self.client.force_login(staff)
        page = self.client.get(f'/platform/boxes/{EhsBox.objects.get().pk}/')
        self.assertContains(page, 'On the box now')
        self.assertContains(page, '250.00 GMD')
        self.assertContains(page, 'Routers the box is the brain for')
        r = self.checkin(self.box.body(private=True, data=data))
        self.assertEqual(r.json()['plans'], [])                                         # a private box: nothing
        self.assertFalse(r.json()['plans_complete'])

    def test_taptaps_changes_go_through_the_box_that_is_the_brain(self):
        from core.models import AgentCommand
        owner = User.objects.create_user('awa3@x.gm', 'awa3@x.gm', 'pw')
        biz = Business.objects.create(user=owner, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        router = Router.objects.create(business=biz, name='TapTap K', ip_address='', connection_mode='agent')
        ApplianceClaim.objects.create(appliance_id=AID, business=biz, router=router)
        before = link.queue(router, 'hotspot_profile_set', {'profile': 'Gold', 'rate': '2M/4M', 'shared': 1}, 'Gold: 4M')
        self.assertEqual(before.status, 'queued')                                     # no box yet: straight to the router
        brains = [{'id': 'b' * 32, 'name': 'TapTap K', 'identity': 'TapTap K', 'online': True}]
        r = self.checkin(self.box.body(brains=brains))
        self.assertEqual(r.json()['next'], F.EVERY_BRAIN)
        cmd = link.queue(router, 'hotspot_profile_set', {'profile': 'Gold', 'rate': '3M/6M', 'shared': 2}, 'Gold: 6M')
        self.assertEqual(AgentCommand.objects.get(pk=cmd.pk).status, 'handed')
        voucher = link.queue(router, 'hotspot_user_remove', {'name': 'ABC123'}, 'remove ABC123')
        self.assertEqual(AgentCommand.objects.get(pk=voucher.pk).status, 'queued')    # vouchers: straight on
        r = self.checkin(self.box.body(brains=brains)).json()
        self.assertEqual(r['next'], F.EVERY_HELP)
        h = r['handoffs'][0]
        self.assertEqual((h['id'], h['brain'], h['kind']), (cmd.pk, 'b' * 32, 'hotspot_profile_set'))
        self.assertIn('Gold', h['body'])
        r = self.checkin(self.box.body(brains=brains, handoffs=[{'id': cmd.pk, 'status': 'held', 'result': ''}])).json()
        self.assertIn(cmd.pk, r['acked']['handoff'])
        self.assertIn("Waiting for the box's owner", AgentCommand.objects.get(pk=cmd.pk).result)
        self.checkin(self.box.body(brains=brains, handoffs=[{'id': cmd.pk, 'status': 'done', 'result': 'applied, version a1b2'}]))
        done = AgentCommand.objects.get(pk=cmd.pk)
        self.assertEqual(done.status, 'done')
        self.assertIn('Done by the EasyHotSpot box', done.result)
        third = link.queue(router, 'reboot', {}, 'Restart')
        self.assertEqual(AgentCommand.objects.get(pk=third.pk).status, 'handed')
        cache.delete(f'tt:ehs:brain:{router.pk}')                                    # the box went silent
        from core import ehs_brain
        self.assertEqual(ehs_brain.housekeeping()['back_to_router'], 1)
        self.assertEqual(AgentCommand.objects.get(pk=third.pk).status, 'queued')    # the router gets it itself

    def test_update_verdicts(self):
        self.assertEqual(F.verdict({'state': 'current', 'commit': 'b' * 40}, HEAD), 'current')
        self.assertEqual(F.verdict({'state': 'current', 'commit': 'a' * 40, 'checked': '2026-12-13T00:00:00Z'}, HEAD), 'behind')
        self.assertEqual(F.verdict({'state': 'current', 'commit': 'a' * 40, 'checked': '2026-12-14T03:00:00Z'}, HEAD), 'current')
        for state, v in (('ready', 'ready'), ('installing', 'installing'), ('failed', 'failed'), ('available', 'behind'),
                         ('downloading', 'behind'), ('off', 'off')):
            self.assertEqual(F.verdict({'state': state, 'commit': 'a' * 40}, HEAD), v, state)
        self.assertEqual(F.verdict({'state': 'error', 'commit': 'a' * 40}, HEAD), 'behind')
        self.assertEqual(F.verdict({'state': 'unknown'}, None), 'unknown')
        body = self.box.body(upd={'state': 'failed', 'commit': 'a' * 40, 'error': 'portal does not answer'})
        self.assertEqual(self.checkin(body).json()['box']['status'], 'Update failed')
        self.assertEqual(EhsBox.objects.get().update['error'], 'portal does not answer')

    def test_private_box_stays_off_the_map(self):
        body = {'v': 1, 'aid': AID, 'pub': self.box.pub, 'ts': int(time.time()), 'private': True, 'help': [], 'msgs': [],
                'got': []}
        self.assertEqual(self.checkin(body).status_code, 200)
        b = EhsBox.objects.get()
        self.assertTrue(b.private)
        self.assertEqual((b.stats, b.geo_lat), ({}, None))
        self.assertTrue(F.online(b))                                   # working: listed, never on the map
        self.client.force_login(self.agent_user)
        self.assertIn(AID, [x['aid'] for x in
                            self.client.get('/platform/boxes/').context['rows']])
        r = self.client.get('/platform/boxes/?show=all')
        self.assertNotIn(AID, json.dumps(json.loads(r.context['points'] and '[]' or '[]')))
        self.assertEqual(r.context['points'], [])

    @mock.patch.object(F, 'PER_MINUTE', 100)                 # many check-ins in this one test
    def test_help_goes_to_support_and_the_answer_back_to_the_box(self):
        h = {'id': '5d8c7c3e-0000-4000-8000-000000000001', 'category': 'internet', 'urgent': True,
             'message': 'Customers connect but the login page never opens', 'page': '/hotspot/',
             'contact': {'name': 'Awa', 'phone': '+220 7000000', 'email': 'awa@x.gm'}, 'by': 'awa',
             'health': {'box': {'version': '1.0.0'}}, 'at': timezone.now().isoformat(), 'status': 'open'}
        d = self.checkin(self.box.body(help=[h])).json()
        self.assertEqual(d['acked']['help'], [h['id']])
        self.assertEqual(d['next'], 60)                                     # an open request: check in every minute
        hr = EhsBoxHelp.objects.get()
        self.assertTrue(hr.ref.startswith('H-'))
        self.assertEqual((hr.status, hr.urgent, hr.contact_phone, hr.messages.count()), ('new', True, '+220 7000000', 1))
        self.assertEqual(d['help'][0]['ref'], hr.ref)
        self.assertIn('[URGENT] Box help', mail.outbox[-1].subject)        # support agents are told at once
        self.assertIn('fatou@taptap.test', mail.outbox[-1].to)
        # the box sends it again (its answer was lost): still one request
        self.checkin(self.box.body(help=[h]))
        self.assertEqual(EhsBoxHelp.objects.count(), 1)
        # support answers on the platform page
        self.client.force_login(self.agent_user)
        page = self.client.get(f'/platform/boxes/help/{hr.ref}/')
        self.assertContains(page, 'login page never opens')
        self.assertContains(page, '+220 7000000')
        self.client.post(f'/platform/boxes/help/{hr.ref}/', {'action': 'answer', 'body': 'Restart the LTE router please'})
        hr.refresh_from_db()
        self.assertEqual((hr.status, hr.assigned_to), ('open', self.agent_user))
        d = self.checkin().json()
        msgs = d['help'][0]['messages']
        self.assertEqual([m['body'] for m in msgs], ['Restart the LTE router please'])
        self.assertEqual(msgs[0]['by'], 'Fatou · TapTap support')
        self.assertEqual(self.checkin().json()['help'][0]['messages'], msgs)   # sent again until the box confirms…
        self.assertEqual(self.checkin(self.box.body(got=[msgs[0]['id']])).json()['help'][0]['messages'], [])   # …then not
        self.assertIsNotNone(EhsBoxHelpMessage.objects.get(pk=msgs[0]['id']).delivered_at)
        # the box answers back and closes it
        m = {'id': '5d8c7c3e-0000-4000-8000-0000000000aa', 'req': h['id'], 'body': 'It works now, thanks', 'by': 'Awa'}
        d = self.checkin(self.box.body(msgs=[m])).json()
        self.assertEqual(d['acked']['msgs'], [m['id']])
        self.assertEqual(EhsBoxHelp.objects.get().status, 'waiting')
        self.checkin(self.box.body(msgs=[m]))
        self.assertEqual(EhsBoxHelpMessage.objects.filter(box_ref=m['id']).count(), 1)
        self.checkin(self.box.body(help=[dict(h, status='solved')]))
        self.assertEqual(EhsBoxHelp.objects.get().status, 'solved')
        # one check-in with a last word and "solved": it ends solved
        self.checkin(self.box.body(help=[dict(h, status='open')]))
        self.assertEqual(EhsBoxHelp.objects.get().status, 'waiting')                # opened again on the box
        last = dict(m, id='5d8c7c3e-0000-4000-8000-0000000000bb', body='Fixed for good')
        self.checkin(self.box.body(help=[dict(h, status='solved')], msgs=[last]))
        self.assertEqual(EhsBoxHelp.objects.get().status, 'solved')

    def test_help_from_a_connected_box_shows_in_the_business_support_chat(self):
        owner = User.objects.create_user('awa@x.gm', 'awa@x.gm', 'pw')
        biz = Business.objects.create(user=owner, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        router = Router.objects.create(business=biz, name='Kunda tower', ip_address='', connection_mode='agent')
        token, _ = link.new_token(router)
        h = {'id': 'r1', 'message': 'Vouchers print blank', 'category': 'vouchers', 'status': 'open'}
        self.checkin(self.box.body(help=[h]), token=token)
        hr = EhsBoxHelp.objects.get()
        self.assertEqual(hr.business, biz)
        note = ChatMessage.objects.get(thread__business=biz, thread__kind='support')
        self.assertIn(hr.ref, note.body)
        self.assertTrue(note.system)
        self.assertIn(f'/platform/boxes/help/{hr.ref}/', note.page_url)
        self.assertEqual(note.thread.support_status, 'open')

    def test_support_asks_a_box_to_check_for_updates(self):
        self.checkin()
        b = EhsBox.objects.get()
        self.client.force_login(self.agent_user)
        self.client.post(f'/platform/boxes/{b.pk}/', {'action': 'check_updates'})
        self.assertTrue(self.checkin().json()['check_updates'])
        self.assertFalse(self.checkin().json()['check_updates'])               # once

    def test_rate_limits(self):
        for _ in range(F.PER_MINUTE):
            self.assertEqual(self.checkin().status_code, 200)
        self.assertEqual(self.checkin().status_code, 429)


@override_settings(CACHES=CACHE, CELERY_TASK_ALWAYS_EAGER=True, SITE_URL='https://taptap.test')
class IncidentTests(FleetApiBase):
    """A box tells what it went through — its admin pages repaired, freezes — and TapTap staff see it."""

    def test_incidents_are_kept_updated_and_shown(self):
        import time as _t
        from core.models_fleet import EhsBoxIncident
        now = int(_t.time())
        body = self.box.body()
        body['incidents'] = [
            {'id': 'web-1', 'kind': 'web', 'state': 'open', 'title': 'The admin pages do not answer',
             'cause': 'Files the web pages may not write', 'started': now - 120, 'stuck': False,
             'steps': [{'at': now - 100, 'what': 'Files given back to the web pages (3 changed)', 'ok': True}],
             'log': 'PermissionError: [Errno 13]'},
            {'id': 'hw-e1', 'kind': 'hardware', 'state': 'fixed', 'title': 'The processor locked up', 'hw': 'lockup',
             'cause': 'The kernel itself got stuck.', 'started': now - 300, 'ended': now - 300, 'steps': []},
            {'id': 'bad id!', 'title': 'x', 'started': now}, {'id': 'web-old', 'title': 'x', 'started': now - 90 * 86400},
            'junk']
        self.assertEqual(self.checkin(body).status_code, 200)
        box = EhsBox.objects.get()
        self.assertEqual(sorted(box.incidents.values_list('ref', flat=True)), ['hw-e1', 'web-1'])
        web = box.incidents.get(ref='web-1')
        self.assertEqual((web.state, web.kind, web.steps[0]['what']), ('open', 'web', 'Files given back to the web pages (3 changed)'))
        body = self.box.body()
        body['ts'] += 1
        body['incidents'] = [{'id': 'web-1', 'kind': 'web', 'state': 'fixed', 'title': 'The admin pages do not answer',
                              'started': now - 120, 'ended': now - 30,
                              'steps': [{'at': now - 100, 'what': 'Files given back', 'ok': True},
                                        {'at': now - 30, 'what': 'The pages answer again', 'ok': True}]}]
        self.assertEqual(self.checkin(body).status_code, 200)
        web.refresh_from_db()
        self.assertEqual((web.state, len(web.steps)), ('fixed', 2))
        self.assertEqual(EhsBoxIncident.objects.count(), 2, 'one of each')
        self.client.force_login(self.agent_user)
        r = self.client.get(f'/platform/boxes/{box.pk}/')
        self.assertContains(r, 'What it went through')
        self.assertContains(r, 'The pages answer again')
        self.assertContains(r, 'froze 1× in 30 days')
        EhsBoxIncident.objects.filter(ref='web-1').update(state='open', ended_at=None)
        r = self.client.get('/platform/boxes/?show=all')
        self.assertContains(r, 'pages down')


class FleetPageTests(TestCase):
    def setUp(self):
        cache.clear()
        mock.patch.object(F, 'newest', return_value=HEAD).start()
        mock.patch.dict(os.environ, {'IP_GEO_ONLINE': '0'}).start()
        now = timezone.now()
        mk = lambda aid, **kw: EhsBox.objects.create(appliance_id=aid, pub='a' * 64, last_seen=kw.pop('seen', now), **kw)
        self.ok = mk('EHS-AAAA-AAAA-AAAA-AAAA', name='Brikama', commit='b' * 40, verdict='current', geo_lat=13.27, geo_lng=-16.65,
                     geo_city='Brikama', geo_country='The Gambia', stats={'sessions': 12, 'wans': [{'name': 'fibre', 'up': True}]})
        self.behind = mk('EHS-BBBB-BBBB-BBBB-BBBB', name='Bakau', commit='a' * 40, verdict='behind', geo_lat=13.47, geo_lng=-16.68)
        self.failed = mk('EHS-CCCC-CCCC-CCCC-CCCC', name='Soma', verdict='failed', geo_lat=13.43, geo_lng=-15.53)
        self.gone = mk('EHS-DDDD-DDDD-DDDD-DDDD', name='Farafenni', verdict='current', seen=now - timedelta(hours=3),
                       geo_lat=13.57, geo_lng=-15.6)
        self.staff = User.objects.create_superuser('fatou', 'fatou@taptap.test', 'pw')
        self.customer = User.objects.create_user('awa', 'awa@x.gm', 'pw')

    def tearDown(self):
        mock.patch.stopall()

    def test_only_support_sees_the_fleet(self):
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get('/platform/boxes/').status_code, 403)
        from core.models_chat import SupportAgent
        SupportAgent.objects.create(user=self.customer)                     # a support agent who is not a superuser
        r = self.client.get('/platform/boxes/')
        self.assertEqual(r.status_code, 200, r.content[:300])

    def test_map_page_counts_and_filters(self):
        self.client.force_login(self.staff)
        r = self.client.get('/platform/boxes/')
        s = r.context['s']
        self.assertEqual((s['online'], s['current'], s['behind'], s['failed'], s['offline'], s['pct']), (3, 1, 1, 1, 1, 33))
        self.assertEqual({p['name'] for p in r.context['points']}, {'Brikama', 'Bakau', 'Soma'})   # working now
        self.assertContains(r, 'EasyHotSpot boxes')
        r = self.client.get('/platform/boxes/?show=offline')
        self.assertEqual([p['name'] for p in r.context['points']], ['Farafenni'])
        r = self.client.get('/platform/boxes/?show=all&q=bakau')
        self.assertEqual([p['name'] for p in r.context['rows']], ['Bakau'])
        d = self.client.get('/platform/boxes/api/?show=failed').json()
        self.assertEqual([p['name'] for p in d['points']], ['Soma'])

    def test_box_page_pin_and_housekeeping(self):
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(f'/platform/boxes/{self.ok.pk}/'), 'Brikama')
        self.client.post(f'/platform/boxes/{self.ok.pk}/', {'action': 'pin', 'lat': '13.2701', 'lng': '-16.6512'})
        self.ok.refresh_from_db()
        self.assertEqual(F.place(self.ok)[2], 'pinned')
        self.assertEqual(F.place(self.ok)[:2], (13.2701, -16.6512))
        res = F.housekeeping()
        self.assertEqual(res['offline'], 1)
        self.assertIsNotNone(EhsBox.objects.get(pk=self.gone.pk).went_offline_at)


class IpGeoTests(TestCase):
    def test_offline_country_and_private_addresses(self):
        from core import ip_geo
        with mock.patch.dict(os.environ, {'IP_GEO_ONLINE': '0', 'GEOIP_CITY_DB': '', 'IPINFO_TOKEN': ''}):
            p = ip_geo.locate(GAMBIA)
        self.assertEqual((p['cc'], p['source']), ('GM', 'country'))
        for ip in ('10.1.2.3', '192.168.1.1', '100.64.0.9', '127.0.0.1', 'nonsense', ''):
            self.assertIsNone(ip_geo.locate(ip), ip)

    def test_ipwho_answer_is_used(self):
        from core import ip_geo
        answer = {'success': True, 'latitude': 13.4549, 'longitude': -16.579, 'city': 'Serrekunda', 'region': 'Kanifing',
                  'country': 'Gambia', 'country_code': 'GM', 'connection': {'isp': 'Africell'}}
        with mock.patch.dict(os.environ, {'IP_GEO_ONLINE': '1', 'GEOIP_CITY_DB': '', 'IPINFO_TOKEN': ''}), \
                mock.patch.object(ip_geo, '_get', return_value=(200, answer)):
            p = ip_geo.locate(GAMBIA)
        self.assertEqual((p['city'], p['isp'], p['source'], p['lat']), ('Serrekunda', 'Africell', 'ipwho', 13.4549))



class FleetAlwaysSeenTests(FleetApiBase):
    """As long as a box is online it is on the platform: a new key, the details switched off, or only its Link."""

    def test_staff_accept_a_new_key(self):
        self.assertEqual(self.checkin().status_code, 200)
        new = Box()
        self.assertEqual(self.checkin(box=new).status_code, 409)
        b = EhsBox.objects.get()
        self.client.force_login(self.agent_user)
        self.assertContains(self.client.get(f'/platform/boxes/{b.pk}/'), 'Accept the new key')
        self.client.post(f'/platform/boxes/{b.pk}/', {'action': 'accept_key'})
        b.refresh_from_db()
        self.assertEqual(b.pub, new.pub)
        self.assertNotIn('key_conflict', b.stats)
        self.assertEqual(self.checkin(box=new).status_code, 200)

    def test_the_link_heartbeat_keeps_it_online(self):
        owner = User.objects.create_user('awa@x.gm', 'awa@x.gm', 'pw')
        biz = Business.objects.create(user=owner, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        router = Router.objects.create(business=biz, name='box', ip_address='', connection_mode='agent')
        b = EhsBox.objects.create(appliance_id=AID, pub=self.box.pub, router=router,
                                  last_seen=timezone.now() - timedelta(hours=3))
        self.assertFalse(F.online(b))
        F.seen_by_link(router)
        b.refresh_from_db()
        self.assertTrue(F.online(b))
