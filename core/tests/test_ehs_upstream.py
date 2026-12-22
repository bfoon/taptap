"""An EasyHotSpot box whose customers reach the internet through a MikroTik it manages: TapTap shows that router's
lines on the box's internet pages, with every customer on the line and port they use (core/ehs_upstream.py)."""
import json
import time
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import ehs_upstream, line_hub
from core.models import Business, Router, RouterAgent


def k_tables():
    return {
        '/interface': [{'name': 'ether1', 'type': 'ether', 'running': 'true', 'rx-byte': '1000', 'tx-byte': '500'},
                       {'name': 'ether3', 'type': 'ether', 'running': 'true', 'rx-byte': '2000', 'tx-byte': '900'},
                       {'name': 'bridge-hs', 'type': 'bridge', 'running': 'true'},
                       {'name': 'ether5', 'type': 'ether', 'running': 'true'}],
        '/ip/dhcp-client': [{'interface': 'ether1', 'status': 'bound', 'address': '192.168.1.179/24', 'gateway': '192.168.1.1'},
                            {'interface': 'ether3', 'status': 'bound', 'address': '192.168.8.20/24', 'gateway': '192.168.8.1'}],
        '/ip/address': [{'address': '192.168.1.179/24', 'interface': 'ether1', 'dynamic': 'true'},
                        {'address': '192.168.8.20/24', 'interface': 'ether3', 'dynamic': 'true'},
                        {'address': '172.16.0.1/16', 'interface': 'bridge-hs'}],
        '/ip/route': [{'dst-address': '0.0.0.0/0', 'gateway': '1.0.0.1', 'distance': '1', 'active': 'true',
                       'comment': 'EHS Balance: internet via ether1 (main line)'},
                      {'dst-address': '0.0.0.0/0', 'gateway': '8.8.4.4', 'distance': '2', 'active': 'false',
                       'comment': 'EHS Balance: internet via ether3'},
                      {'dst-address': '1.0.0.1/32', 'gateway': '192.168.1.1', 'comment': 'EHS Balance: watch ether1 through 1.0.0.1'},
                      {'dst-address': '8.8.4.4/32', 'gateway': '192.168.8.1', 'comment': 'EHS Balance: watch ether3 through 8.8.4.4'}],
        '/ip/firewall/mangle': [{'chain': 'prerouting', 'action': 'mark-connection', 'new-connection-mark': 'ehs-ether1',
                                 'per-connection-classifier': 'both-addresses:2/0', 'comment': 'EHS Balance: share 1/2 → ether1'},
                                {'chain': 'prerouting', 'action': 'mark-connection', 'new-connection-mark': 'ehs-ether3',
                                 'per-connection-classifier': 'both-addresses:2/1', 'comment': 'EHS Balance: share 2/2 → ether3'}],
        '/ip/firewall/nat': [{'chain': 'srcnat', 'action': 'masquerade', 'out-interface': 'ether1'},
                             {'chain': 'srcnat', 'action': 'masquerade', 'out-interface': 'ether3'}],
        '/ip/hotspot': [{'name': 'hs1', 'interface': 'bridge-hs'}],
    }


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'ehsups'}})
class Upstream(TestCase):
    def setUp(self):
        cache.clear()
        u = User.objects.create_user('awa', 'awa@x.gm', 'pw')
        self.biz = Business.objects.create(user=u, business_name='Kunda Net', owner_name='Awa', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.box = Router.objects.create(business=self.biz, name='TapTap Kerrserign', ip_address='', connection_mode='agent',
                                         status='Online')
        RouterAgent.objects.create(router=self.box, token_hash='e' * 64, last_seen_at=timezone.now(), board='EasyHotSpot',
                                   enrolled_at=timezone.now(), script_version=9, ros_version='7.16 (EasyHotSpot)')
        users = {'BFOON1': [{'ip': '172.16.4.82', 'mac': '2E:11:22:33:A7:CE', 'down_bps': 12_000_000, 'up_bps': 288_000}],
                 'KJF9Z': [{'ip': '172.16.7.116', 'mac': 'AA:BB:CC:00:E5:B3', 'down_bps': 3_000_000, 'up_bps': 234_000}],
                 'W82XP': [{'ip': '172.16.8.239', 'mac': '16:00:00:00:E2:75', 'down_bps': 1, 'up_bps': 1}]}
        cache.set(f'tt:tr:users:{self.box.pk}', {'at': timezone.now().isoformat(), 'users': users}, 600)

    def doc(self, **over):
        d = {'id': 'k1', 'name': 'TapTap K', 'identity': 'TapTap K', 'version': '7.16.2', 'board': 'hAP ax2', 'at': int(time.time()),
             'v': 'abc', 'tables': k_tables(), 'rates': {'ether1': [8_000_000, 500_000], 'ether3': [4_000_000, 300_000]},
             'people': {'172.16.4.82': ['ether1', 'ether5', 40, 'router'], '172.16.7.116': ['ether3', 'wlan1', 12, 'router']},
             'lines': ['ether1', 'ether3'],
             'balance': {'method': 'pcc', 'sticky': 'both-addresses',
                         'lines': [{'iface': 'ether1', 'weight': 1, 'check': '1.0.0.1', 'gw': '192.168.1.1'},
                                   {'iface': 'ether3', 'weight': 1, 'check': '8.8.4.4', 'gw': '192.168.8.1'}]},
             'customers': 2}
        d.update(over)
        return d

    def send(self, **over):
        return ehs_upstream.note_heartbeat(self.box, {'ups': json.dumps(self.doc(**over))})

    def test_the_box_page_shows_the_mikrotiks_lines_and_who_is_on_which(self):
        self.assertTrue(self.send())
        rows = line_hub.open_rows(self.box, live=True)
        st = line_hub.state(self.box, rows)
        self.assertEqual([l['interface'] for l in st['lines']], ['ether1', 'ether3'])     # not the box's own port
        self.assertEqual([l['share'] for l in st['lines']], [50, 50])                     # the box's load balancing
        self.assertTrue(all(l['up'] for l in st['lines']))
        self.assertEqual(st['upstream']['name'], 'TapTap K')
        self.assertEqual(st['setup']['strategy_label'], 'Share the load')
        self.assertEqual([l['use'] for l in st['lines']], ['managed', 'managed'])
        cols = {c['interface']: c for c in st['board']['columns']}
        self.assertEqual([p['code'] for p in cols['ether1']['people']], ['BFOON1'])
        self.assertEqual(cols['ether1']['people'][0]['port'], 'ether5')                   # the port they are on
        self.assertEqual(cols['ether3']['people'][0]['port'], 'wlan1')
        self.assertEqual([p['code'] for p in st['board']['unplaced']], ['W82XP'])        # no traffic seen yet
        self.assertEqual((st['board']['placed'], st['board']['online']), (2, 3))
        self.assertFalse(st['board']['can_move'])
        self.assertIn('MikroTik › TapTap K › Load balancing', st['board']['why'])
        self.assertEqual(line_hub.live_rates(self.box, rows, ['ether1'])['ether1']['rx_bps'], 8_000_000)
        json.dumps(st)

    def test_tables_are_kept_between_reads(self):
        self.send()
        doc = self.doc(people={'172.16.8.239': ['ether3', 'ether2', 3, 'router']})
        doc.pop('tables')
        self.assertTrue(ehs_upstream.note_heartbeat(self.box, {'ups': json.dumps(doc)}))
        b = line_hub.board(self.box)
        self.assertIn('W82XP', [p['code'] for c in b['columns'] if c['interface'] == 'ether3' for p in c['people']])

    def test_a_read_without_tables_and_none_kept_is_ignored(self):
        doc = self.doc()
        doc.pop('tables')
        self.assertFalse(ehs_upstream.note_heartbeat(self.box, {'ups': json.dumps(doc)}))
        self.assertIsNone(ehs_upstream.rows_for(self.box))
        for bad in ('', 'not json', json.dumps([1]), 'x' * (ehs_upstream.MAX_RAW + 1)):
            self.assertFalse(ehs_upstream.note_heartbeat(self.box, {'ups': bad}))

    def test_an_old_read_says_nothing(self):
        self.send()
        later = timezone.now() + timedelta(seconds=ehs_upstream.FRESH_S + 5)
        self.assertIsNone(ehs_upstream.doc_for(self.box, now=later))

    def test_load_balancing_everywhere_is_the_mikrotiks(self):
        from core.wan_analysis import current_load_balancing, for_router
        self.send()
        lb = current_load_balancing(None, self.box)
        self.assertEqual(sorted(l['interface'] for l in lb['wan_links']), ['ether1', 'ether3'])
        self.assertNotEqual(lb['method'], 'Single WAN')
        self.assertEqual(lb['upstream']['name'], 'TapTap K')
        self.assertEqual(for_router(self.box)['upstream']['name'], 'TapTap K')

    def test_changes_are_made_on_the_box(self):
        self.send()
        with self.assertRaisesMessage(line_hub.HubError, 'TapTap K'):
            line_hub.move(self.box, {'devices': [{'ip': '172.16.4.82'}], 'interface': 'ether3'}, None)
        from core.views_wan import apply_lines
        out, status = apply_lines(self.box, line_hub._setup(self.box), {}, None)
        self.assertEqual(status, 409)
        self.assertIn('Load balancing', out['message'])

    def test_the_designer_detects_the_mikrotiks_lines(self):
        from core import wan
        self.send()
        facts = wan.detect(ehs_upstream.detect_service(self.box))
        self.assertEqual(sorted(l['interface'] for l in facts['links']), ['ether1', 'ether3'])

    def test_traffic_history_counts_the_mikrotiks_lines(self):
        from core import traffic
        self.send()
        svc = mock.Mock()
        svc.interfaces.side_effect = AssertionError('the box’s own ports are not its customers’ lines')
        self.assertEqual(sorted(traffic.wan_interfaces(self.box)), ['ether1', 'ether3'])
        rows, at = ehs_upstream.interface_rows(self.box)
        self.assertEqual({r['name'] for r in rows} >= {'ether1', 'ether3'}, True)

    def test_other_routers_are_untouched(self):
        other = Router.objects.create(business=self.biz, name='Shop', ip_address='', connection_mode='agent', status='Online')
        self.send()
        self.assertIsNone(ehs_upstream.rows_for(other))
        self.assertEqual(ehs_upstream.refuse(other), '')

    def test_the_heartbeat_hands_it_over(self):
        from core import agent
        with mock.patch('core.ehs_upstream.note_heartbeat') as noted:
            agent.handle_poll(self.box.agent, {'id': 'ehs-box', 'ver': '7.16 (EasyHotSpot)', 'sv': '9', 'ups': '{}'},
                              '198.51.100.7', 'https://taptap.test')
        noted.assert_called_once()
