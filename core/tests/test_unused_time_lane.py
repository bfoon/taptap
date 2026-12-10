"""517 "Match router time to TapTap (4 vouchers)" commands blocked Hap Ax3: unsold vouchers were corrected as urgent,
4 per command, expiring after an hour — never finished, queued again after every sync. And the lines apply left an
older TapTap version's health-check routes active (core/wan.py)."""
from unittest import mock

from core import agent, router_time as rt, voucher_ready as vr, wan
from core.models import AgentCommand, Voucher
from core.tests.test_sync_light import LinkLanes


class UnusedVouchersBackground(LinkLanes):
    def test_unused_vouchers_go_to_the_background_lane_in_bigger_batches(self):
        for i in range(25):
            self.voucher(f'NEW{i:02d}')                               # never used
            self.mirror(f'NEW{i:02d}', '12h', '0s')                   # router has the wrong time for a 24 h plan
        self.voucher('USED1', used_ago=6 * 3600); self.mirror('USED1', '20h', '6h')    # would cut a customer early
        rt.repair_link(self.router)
        urgent = AgentCommand.objects.filter(router=self.router, kind='hotspot_users_limit')
        background = AgentCommand.objects.filter(router=self.router, kind='hotspot_users_time')
        self.assertEqual([u['n'] for c in urgent for u in c.params['users']], ['USED1'])
        self.assertEqual(background.count(), 3)                       # 25 unused → 10 + 10 + 5
        self.assertTrue(all(c.params['lane'] == 'unused' for c in background))
        self.assertTrue(all((c.expires_at - c.created_at).total_seconds() > 20 * 3600 for c in background))
        self.assertNotIn('hotspot_users_time', agent.VOUCHER_KINDS)   # never in front of a voucher being sold

    def test_not_queued_again_while_waiting(self):
        self.voucher('NEWX'); self.mirror('NEWX', '12h', '0s')
        rt.repair_link(self.router)
        from django.core.cache import cache
        cache.delete(f'tt:rt:fix:{self.router.pk}:NEWX')
        rt.repair_link(self.router)
        self.assertEqual(AgentCommand.objects.filter(router=self.router, kind='hotspot_users_time').count(), 1)

    def test_login_pushes_a_voucher_whose_correction_still_waits(self):
        v = self.voucher('NEWL', mikrotik_sync_status='Synced'); self.mirror('NEWL', '12h', '0s')
        rt.repair_link(self.router)
        need, why, state = vr.needs_send(Voucher.objects.get(pk=v.pk))
        self.assertTrue(need)
        self.assertEqual(state, 'limit')


class OldTapTapCheckRoutes(LinkLanes):
    def test_link_apply_switches_off_an_older_taptap_check_route(self):
        line = wan.op_lines({'op': 'disable_conflicting_hosts', 'hosts': ['8.8.8.8']}, True, run='abc')[0]
        self.assertIn('!(comment~"^(TapTap WAN|TapTap Doctor)")', line)
        self.assertNotIn('!(comment~"^TapTap")', line)

    def test_api_apply_switches_off_an_older_taptap_check_route(self):
        rows = [{'id': '*8', 'dst-address': '8.8.8.8/32', 'comment': 'TapTap check Starlink 2', 'disabled': 'false'},
                {'id': '*9', 'dst-address': '8.8.8.8/32', 'comment': 'TapTap WAN #c9 · check 8.8.8.8 via ether1 gw=ether1;',
                 'disabled': 'false'},
                {'id': '*A', 'dst-address': '8.8.8.8/32', 'comment': 'TapTap Doctor probe', 'disabled': 'false'}]
        for row in rows:
            ok = not (row['comment'].startswith(wan.OWN_PREFIXES))
            self.assertEqual(ok, row['id'] == '*8', row['comment'])
