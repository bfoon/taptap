"""EasyHotSpot appliances: vouchers the box makes itself reach TapTap at once, filed as TapTap batches."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import ehs_sync
from core.agent_inventory import _users
from core.models import AgentCommand, Business, Router, RouterAgent, RouterSyncJob, Voucher, VoucherBatch, VoucherPlan

BATCH = '9f2c1e0a7b5d4c3e8f6a1b2c3d4e5f60'


def box_row(code, batch=BATCH, name='Test shop', size=3, price='10.00', profile='1 Hour', **kw):
    row = {'.id': '*' + code[-3:], 'name': code, 'password': code, 'profile': profile, 'uptime': '0s',
           'limit-uptime': '1h', 'disabled': 'false', 'ehs-price': price}
    if batch:
        row.update({'ehs-batch': batch, 'ehs-batch-name': name, 'ehs-batch-size': str(size)})
    row.update(kw)
    return row


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'ehssync'}})
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.u = User.objects.create_user('awa', 'awa@x.gm', 'pw')
        self.biz = Business.objects.create(user=self.u, business_name='Kunda Net', owner_name='Awa', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=self.biz, name='EHS box', ip_address='', connection_mode='agent',
                                            status='Online')
        RouterAgent.objects.create(router=self.router, token_hash='e' * 64, last_seen_at=timezone.now(),
                                   enrolled_at=timezone.now(), script_version=9, ros_version='7.16 (EasyHotSpot)')
        self.plan = VoucherPlan.objects.create(business=self.biz, name='1 Hour', price=0, duration_minutes=60,
                                               max_devices=1, source='mikrotik')


class FiledAsBatches(Base):
    def test_box_vouchers_become_one_taptap_batch_at_the_box_price(self):
        rows = [box_row('35925977'), box_row('52753547'), box_row('36289873')]
        summary = _users(self.router, rows, timezone.now())
        self.assertEqual(summary['pulled_vouchers'], 3)
        self.assertEqual(summary.get('ehs_filed'), 3)
        batch = VoucherBatch.objects.get(business=self.biz)
        self.assertEqual((batch.name, batch.quantity, batch.plan), ('Test shop', 3, self.plan))
        self.assertEqual(batch.note, f'EasyHotSpot batch {BATCH}')
        self.assertEqual(batch.created_by_label, 'EasyHotSpot box EHS box')
        vs = Voucher.objects.filter(code__in=['35925977', '52753547', '36289873'])
        self.assertEqual({(v.batch_id, v.price, v.source, v.router_id) for v in vs},
                         {(batch.pk, Decimal('10.00'), 'mikrotik', self.router.pk)})

    def test_the_next_sync_never_makes_a_second_batch(self):
        _users(self.router, [box_row('35925977')], timezone.now())
        _users(self.router, [box_row('35925977'), box_row('52753547')], timezone.now())
        self.assertEqual(VoucherBatch.objects.filter(business=self.biz).count(), 1)
        self.assertEqual(Voucher.objects.filter(batch__isnull=False).count(), 2)

    def test_a_voucher_imported_before_the_update_is_filed_later(self):
        v = Voucher.objects.create(business=self.biz, router=self.router, code='44835584', plan_name='1 Hour',
                                   price=0, source='mikrotik', mikrotik_sync_status='Synced')
        _users(self.router, [box_row('44835584')], timezone.now())
        v.refresh_from_db()
        self.assertEqual((v.batch.name, v.price), ('Test shop', Decimal('10.00')))

    def test_two_box_batches_stay_apart(self):
        _users(self.router, [box_row('11111111'), box_row('22222222', batch='a' * 32, name='Market stall')], timezone.now())
        self.assertEqual(sorted(VoucherBatch.objects.values_list('name', flat=True)), ['Market stall', 'Test shop'])

    def test_a_batch_deleted_in_taptap_stays_deleted(self):
        _users(self.router, [box_row('11111111')], timezone.now())
        batch = VoucherBatch.objects.get()
        VoucherBatch.objects.filter(pk=batch.pk).update(deleted_at=timezone.now())
        _users(self.router, [box_row('11111111'), box_row('22222222')], timezone.now())
        self.assertEqual(VoucherBatch.all_objects.count(), 1)
        self.assertIsNone(Voucher.objects.get(code='22222222').batch_id)

    def test_vouchers_taptap_made_and_mikrotik_rows_are_left_alone(self):
        mine = VoucherBatch.objects.create(business=self.biz, name='TapTap batch', plan=self.plan, quantity=1)
        tt = Voucher.objects.create(business=self.biz, router=self.router, code='TT000001', plan_name='1 Hour', price=5,
                                    source='taptap', batch=mine, mikrotik_sync_status='Synced')
        _users(self.router, [box_row('TT000001', batch='b' * 32), {'name': 'MIKHMON1', 'profile': '1 Hour'}],
               timezone.now())
        tt.refresh_from_db()
        self.assertEqual((tt.batch_id, tt.price), (mine.pk, Decimal('5.00')))
        self.assertIsNone(Voucher.objects.get(code='MIKHMON1').batch_id)
        self.assertEqual(VoucherBatch.objects.count(), 1)

    def test_a_single_box_voucher_without_a_batch_still_gets_its_price(self):
        _users(self.router, [box_row('77777777', batch='', price='25.00')], timezone.now())
        v = Voucher.objects.get(code='77777777')
        self.assertEqual((v.price, v.batch_id), (Decimal('25.00'), None))


class ReadsAtOnce(Base):
    def pieces(self):
        return sorted(AgentCommand.objects.filter(router=self.router, kind='inventory_piece')
                      .values_list('params__kind', 'status'))

    def test_a_mikrotik_heartbeat_changes_nothing(self):
        self.assertFalse(ehs_sync.note_heartbeat(self.router, {'id': 'MikroTik', 'n': '3'}))
        self.assertEqual(self.pieces(), [])

    def test_a_box_change_asks_for_the_two_voucher_tables_not_a_full_sync(self):
        self.assertTrue(ehs_sync.note_heartbeat(self.router, {'uv': '1700000000000'}, now=1000))
        self.assertEqual(self.pieces(), [('hotspot_user_profiles', 'queued'), ('hotspot_users', 'queued')])
        self.assertFalse(RouterSyncJob.objects.exists())
        self.assertFalse(ehs_sync.note_heartbeat(self.router, {'uv': '1700000000000'}, now=2000))   # same value
        self.assertEqual(len(self.pieces()), 2)

    def test_bursts_are_merged_and_nothing_is_lost(self):
        ehs_sync.note_heartbeat(self.router, {'uv': '1'}, now=1000)
        AgentCommand.objects.update(status='done')
        self.assertFalse(ehs_sync.note_heartbeat(self.router, {'uv': '2'}, now=1010))   # 10 s later: waits
        self.assertTrue(ehs_sync.waiting(self.router))
        self.assertFalse(ehs_sync.note_heartbeat(self.router, {'uv': '3'}, now=1030))
        self.assertTrue(ehs_sync.note_heartbeat(self.router, {'uv': '3'}, now=1061))    # the gap is over: read once
        self.assertFalse(ehs_sync.waiting(self.router))
        self.assertEqual(AgentCommand.objects.filter(status='queued').count(), 2)

    def test_tables_not_sent_yet_are_not_asked_for_twice(self):
        ehs_sync.note_heartbeat(self.router, {'uv': '1'}, now=1000)
        ehs_sync.note_heartbeat(self.router, {'uv': '2'}, now=2000)
        self.assertEqual(len(self.pieces()), 2)

    def test_they_ride_ahead_of_a_running_full_sync(self):
        from core import agent
        from core.agent_inventory import start_agent_inventory_sync
        job = RouterSyncJob.objects.create(business=self.biz, router=self.router, status='running')
        start_agent_inventory_sync(job)
        AgentCommand.objects.filter(params__kind__in=ehs_sync.TABLES).update(status='done')   # its voucher tables went
        ehs_sync.note_heartbeat(self.router, {'uv': '1'}, now=1000)
        order = list(AgentCommand.objects.filter(router=self.router, status='queued')
                     .annotate(prio=agent.delivery_order(False)).order_by('prio', 'created_at')[:2])
        self.assertEqual([(c.params['kind'], c.params.get('ehs')) for c in order],
                         [('hotspot_user_profiles', True), ('hotspot_users', True)])

    def test_a_big_box_is_read_less_often(self):
        from core import router_load
        cache.set(router_load._k(self.router.pk, 'size'), 12000, 600)
        self.assertEqual(ehs_sync.gap(self.router), 300)

    def test_through_the_tunnel_the_next_live_pass_reads_the_table(self):
        from core import router_load
        cache.set(router_load._k(self.router.pk, 'full'), 12345.0, 600)
        with mock.patch('core.tunnel.tunnel_ready', return_value=True):
            self.assertTrue(ehs_sync.note_heartbeat(self.router, {'uv': '7'}, now=1000))
        self.assertTrue(router_load.full_due(self.router, now=12346.0))
        self.assertEqual(self.pieces(), [])

    def test_the_tables_are_imported_without_a_sync_job(self):
        ehs_sync.note_heartbeat(self.router, {'uv': '1'}, now=1000)
        from core.agent_inventory import process_piece
        cmd = AgentCommand.objects.get(params__kind='hotspot_users')
        cache.set(f'tt:agent-inventory-rows:{cmd.pk}', [box_row('35925977'), box_row('52753547')], 600)
        self.assertEqual(process_piece(cmd.pk), 2)
        self.assertEqual(VoucherBatch.objects.get().vouchers.count(), 2)

    def test_the_heartbeat_hands_the_signal_over(self):
        from core import agent
        with mock.patch('core.ehs_sync.note_heartbeat') as noted:
            agent.handle_poll(self.router.agent, {'id': 'ehs-box', 'ver': '7.16 (EasyHotSpot)', 'uv': '42', 'sv': '9'},
                              '198.51.100.7', 'https://taptap.test')
        noted.assert_called_once()
        self.assertEqual(noted.call_args[0][1]['uv'], '42')
