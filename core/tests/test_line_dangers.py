"""A second internet line must never stop customers from logging in ("sales stopped at 9:53 after I connected my
secondary link"): the quick WAN recipe never ties with TapTap's lines, and the analysis + an alert catch a line that
does (core/routeros_analysis.line_dangers, core/wan_analysis.alarm)."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from core import agent, wan_analysis
from core.models import AgentCommand, Business, Notification, Router, WanSetup
from core.routeros_analysis import analyze_wan, line_dangers

OURS = [
    {'dst-address': '8.8.8.8/32', 'gateway': '192.168.1.1%ether1', 'scope': '10', 'active': 'true',
     'comment': 'TapTap WAN #a1 · check 8.8.8.8 via Starlink gw=ether1;', 'immediate-gw': '192.168.1.1%ether1'},
    {'dst-address': '0.0.0.0/0', 'gateway': '8.8.8.8', 'distance': '1', 'target-scope': '11', 'check-gateway': 'ping',
     'active': 'true', 'comment': 'TapTap WAN #a1 · only line: Starlink', 'immediate-gw': '192.168.1.1%ether1',
     'routing-table': 'main'},
]
NEW_LINE = {'dst-address': '0.0.0.0/0', 'gateway': '192.168.100.1', 'distance': '1', 'active': 'true', 'dynamic': 'true',
            'immediate-gw': '192.168.100.1%ether2', 'routing-table': 'main'}
DHCP = [{'interface': 'ether1', 'status': 'bound', 'address': '192.168.1.50/24', 'gateway': '192.168.1.1'},
        {'interface': 'ether2', 'status': 'bound', 'address': '192.168.100.20/24', 'gateway': '192.168.100.1'}]
ADDR = [{'address': '192.168.1.50/24', 'interface': 'ether1'}, {'address': '192.168.100.20/24', 'interface': 'ether2'},
        {'address': '10.5.50.1/24', 'interface': 'bridge'}]
HS = [{'name': 'hs1', 'interface': 'bridge'}]


class Dangers(SimpleTestCase):
    def test_new_line_tying_with_taptaps_lines_is_flagged_first(self):
        r = analyze_wan(routes=OURS + [NEW_LINE], dhcp_clients=DHCP, addresses=ADDR, hotspot_servers=HS)
        self.assertEqual([d['key'] for d in r['dangers']], ['unchecked_tie:ether2'])
        self.assertIn('About half of all connections', r['warnings'][0])

    def test_better_distance_takes_everything(self):
        d = line_dangers(OURS + [dict(NEW_LINE, distance='0')], DHCP, ADDR, HS)
        self.assertIn('Every connection', d[0]['text'])

    def test_a_backup_or_health_checked_line_is_fine(self):
        self.assertEqual(line_dangers(OURS + [dict(NEW_LINE, distance='10')], DHCP, ADDR, HS), [])
        self.assertEqual(line_dangers(OURS + [dict(NEW_LINE, **{'check-gateway': 'ping'})], DHCP, ADDR, HS), [])
        self.assertEqual(line_dangers(OURS, DHCP, ADDR, HS), [])

    def test_two_lines_without_taptap_setup_are_left_alone(self):
        plain = dict(NEW_LINE, gateway='192.168.1.1', **{'immediate-gw': '192.168.1.1%ether1'})
        self.assertEqual(line_dangers([plain, NEW_LINE], DHCP, ADDR, HS), [])

    def test_modem_on_the_customer_network(self):
        clash = [DHCP[0], dict(DHCP[1], address='10.5.50.77/24')]
        d = line_dangers(OURS, clash, ADDR, HS)
        self.assertEqual(d[0]['key'], 'customer_net:ether2')
        self.assertIn('10.5.50.0/24', d[0]['text'])

    def test_dhcp_client_on_the_hotspot_port(self):
        d = line_dangers(OURS, DHCP + [{'interface': 'bridge', 'status': 'bound', 'address': '192.168.0.9/24'}], ADDR, HS)
        self.assertIn('customer_net:bridge', [x['key'] for x in d])


class QuickRecipe(SimpleTestCase):
    def body(self, **p):
        return agent.command_body(AgentCommand(kind='wan_dhcp_nat', params={'name': 'ether2', **p}))

    def test_with_taptap_lines_it_adds_no_route(self):
        b = self.body(managed=True)
        self.assertIn('add-default-route=no', b)
        self.assertNotIn('add-default-route=yes', b)

    def test_without_it_is_a_backup_not_a_tie(self):
        b = self.body()
        self.assertIn('default-route-distance=10', b)
        self.assertIn('else={ /ip dhcp-client set', b)            # an existing client is corrected too
        self.assertEqual(b.count('{'), b.count('}'))


class Alarm(TestCase):
    def setUp(self):
        owner = User.objects.create_user('o@x.gm', 'o@x.gm', 'pw-123456')
        self.biz = Business.objects.create(user=owner, business_name='Shop', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=self.biz, name='hAP', connection_mode='agent')

    def test_owner_is_told_once(self):
        lb = analyze_wan(routes=OURS + [NEW_LINE], dhcp_clients=DHCP, addresses=ADDR, hotspot_servers=HS)
        self.assertEqual(wan_analysis.alarm(self.router, lb), 1)
        self.assertEqual(wan_analysis.alarm(self.router, lb), 0)      # same problem: no second email for 6 hours
        n = Notification.objects.get(business=self.biz, event='line_danger')
        self.assertEqual(n.severity, 'critical')
        self.assertIn('ether2', n.body)

    def test_api_recipe_follows_the_setup(self):
        from core.mikrotik import MikroTikService
        WanSetup.objects.create(router=self.router, status='active', config={}, facts={})
        svc = MikroTikService.__new__(MikroTikService)
        svc.router = self.router
        dhcp = mock.Mock()
        dhcp.get.return_value = []
        nat = mock.Mock()
        nat.get.return_value = []
        svc.resource = lambda p: dhcp if p == '/ip/dhcp-client' else nat
        svc.set_interface_disabled = mock.Mock()
        svc.remove_bridge_port = mock.Mock(return_value=0)
        svc.configure_wan_dhcp_nat('ether2')
        self.assertEqual(dhcp.add.call_args.kwargs['add_default_route'], 'no')
