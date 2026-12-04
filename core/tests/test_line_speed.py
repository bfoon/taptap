"""Each line's speed, TapTap ↔ router, the main line (manual / automatic) and its advice (core/line_speed.py), the
phone's Internet lines endpoints and Today bands (core/views_mobile_lines.py), and the sales-drop alert
(core/sales_watch.py)."""
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core import signing
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import agent, line_speed as speed, nettools as nt
from core.models import AgentCommand, Business, Router, RouterAgent, RouterConfigSnapshot, VoucherSale, WanSetup
from core.models_events import EventAlert, EventRule
from core.models_line_speed import LineChoice
from core.models_nettools import NetTest
from core.tests.test_line_hub import ADDRS, CACHE, CONFIG, DHCP_CLIENTS, FILTER, IFACES, MANGLE_FAILOVER, NAT, ROUTES, URL

NOW = lambda: timezone.now().isoformat()
IPS = ['162.159.140.220', '172.66.0.218']


def balanced(script):
    """Braces and quotes of a RouterOS body pair up (outside escaped quotes)."""
    s = script.replace('\\"', '')
    return s.count('{') == s.count('}') and s.count('"') % 2 == 0 and s.count('(') == s.count(')') and s.count('[') == s.count(']')


@override_settings(CACHES=CACHE, AUTH_EMAIL_OTP=False, SITE_URL=URL, CELERY_TASK_ALWAYS_EAGER=True)
class Base(TestCase):
    link = True

    def setUp(self):
        cache.clear()
        cache.set('tt:lh:ttaddr', ['203.0.113.7'], 600)
        cache.set('tt:ls:ips', IPS, 600)                       # no DNS in tests
        self.owner = User.objects.create_user('owner@x.gm', 'owner@x.gm', 'pw-123456')
        self.biz = Business.objects.create(user=self.owner, business_name='Kerr Sering', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        if self.link:
            self.router = Router.objects.create(business=self.biz, name='TapTap K', connection_mode='agent', status='Online')
            RouterAgent.objects.create(router=self.router, token_hash='h' * 64, last_seen_at=timezone.now(), enrolled_at=timezone.now(),
                                       script_version=9, ros_version='7.15.3 (stable)')
        else:
            self.router = Router.objects.create(business=self.biz, name='TapTap K', ip_address='10.0.0.1', username='a', password='p',
                                                status='Online')
        self.setup = WanSetup.objects.create(router=self.router, config=json.loads(json.dumps(CONFIG)), status='active',
                                             facts={'v7': True, 'links': [], 'lans': []})
        self.client.force_login(self.owner)

    def snapshot(self, **over):
        rows = {'/interface': IFACES, '/interface/ethernet': [{'name': 'ether1'}, {'name': 'ether3'}, {'name': 'ether5'}],
                '/ip/dhcp-client': DHCP_CLIENTS, '/ip/address': ADDRS, '/ip/route': ROUTES, '/ip/firewall/mangle': MANGLE_FAILOVER,
                '/ip/firewall/nat': NAT, '/ip/firewall/filter': FILTER, '/ip/hotspot': [{'interface': 'bridge-hotspot'}],
                '/interface/bridge/port': [], '/ip/dhcp-server': [], '/ip/dhcp-server/network': [], '/ip/pool': []}
        rows.update(over)
        sections = {p: {'path': p, 'rows': r, 'at': NOW()} for p, r in rows.items()}
        return RouterConfigSnapshot.objects.update_or_create(router=self.router, defaults={'sections': sections})[0]

    def measured(self, iface, mbps, loss=0, days=0, label=None):
        t = NetTest.objects.create(business=self.biz, router=self.router, kind='wanspeed', target=label or iface, status='done',
                                   params={'interface': iface, 'label': label or iface, 'type': 'dhcp'},
                                   result={'ok': True, 'mbps': mbps, 'ms': 30, 'loss': loss, 'mb_used': 9}, finished_at=timezone.now())
        if days:
            NetTest.objects.filter(pk=t.pk).update(created_at=timezone.now() - timedelta(days=days),
                                                   finished_at=timezone.now() - timedelta(days=days))
        return t

    def post(self, url, data):
        return self.client.post(url, json.dumps(data), content_type='application/json')


# ═══════════════════════ the router-side script (TapTap Link) ═══════════════════════
class LinkScript(Base):
    def params(self, **over):
        p = {'kind': 'wanspeed', 'interface': 'ether5', 'label': 'QCell', 'type': 'dhcp', 'gateway': '192.168.2.1', 'ips': IPS, 'run': 'ab12'}
        p.update(over)
        return p

    def test_the_script_pins_the_test_to_one_line_and_always_removes_its_routes(self):
        body = speed.link_body('wanspeed', self.params(), agent.rs, URL)
        self.assertTrue(balanced(body), body)
        tag = '"TapTap Doctor speed ether5"'
        self.assertIn(f':local tag {tag}', body)
        self.assertIn('/ip route remove [find where comment~"^TapTap Doctor speed "]', body)    # before: leftovers too
        self.assertEqual(body.count('/ip route remove [find where comment=$tag]'), 1)          # after: its own
        self.assertIn('/ip route add dst-address=($a . "/32") gateway=$gw comment=$tag', body)
        self.assertIn('!(comment=$tag)', body)                                                  # never over someone's route
        self.assertIn('[/ip dhcp-client get [find where interface="ether5"] gateway]', body)  # the modem's address now
        self.assertIn('($gw . "%" . "ether5")', body)
        self.assertIn('rx-byte', body)
        self.assertIn('/tool flood-ping address=$first', body)
        for ip in IPS:
            self.assertIn(f'"{ip}"', body)

    def test_static_and_pppoe_lines(self):
        body = speed.link_body('wanspeed', self.params(type='static', gateway='10.9.9.1'), agent.rs, URL)
        self.assertIn(':local gw "10.9.9.1%ether5"', body)
        self.assertTrue(balanced(body))
        body = speed.link_body('wanspeed', self.params(type='pppoe', interface='pppoe-out1', gateway='pppoe-out1'), agent.rs, URL)
        self.assertIn(':local gw "pppoe-out1"', body)
        self.assertTrue(balanced(body))

    def test_the_reach_script_downloads_from_taptap(self):
        token = signing.dumps({'r': self.router.pk, 'm': speed.BLOB_MAX}, salt=speed.BLOB_SALT, compress=False)
        body = speed.link_body('reach', {'kind': 'reach', 'token': token}, agent.rs, URL)
        self.assertTrue(balanced(body), body)
        self.assertIn(f'{URL}/api/agent/v1/lineblob?t={token}&n=1000000', body)
        self.assertIn(':resolve "taptap.example"', body)

    def test_odd_parameters_never_reach_a_router(self):
        for bad in (dict(interface='ether5"; /system reset'), dict(type='script'), dict(type='static', gateway='x'),
                    dict(ips=['10.0.0.1']), dict(ips=['1.1.1.1']), dict(ips=IPS * 3), dict(run='a b')):
            with self.assertRaises(ValueError, msg=bad):
                speed.validate('wanspeed', self.params(**bad))
        with self.assertRaises(ValueError):
            speed.validate('reach', {'token': 'x'})
        with self.assertRaises(ValueError):                    # Network tools cannot start one by hand either
            nt.clean_params('wanspeed', {})

    def test_the_whole_command_builds_inside_the_link_batch(self):
        self.snapshot()
        out = speed.start(self.router, self.owner, 'line', 'ether5')
        cmd = AgentCommand.objects.get(router=self.router, kind='nettest')
        self.assertEqual(cmd.params['kind'], 'wanspeed')
        self.assertEqual(cmd.params['interface'], 'ether5')
        self.assertEqual(out['tests'][0]['status'], 'waiting')
        whole = nt.link_body(cmd, URL, 'no', 'n0nce')
        self.assertTrue(balanced(whole))
        self.assertIn('/api/agent/v1/nettest?c=', whole)


# ═══════════════════════ reading the answers ═══════════════════════
class Results(Base):
    def lines(self, text):
        return nt._lines(text.encode())

    def test_a_download_that_went_through_the_line(self):
        t = NetTest(router=self.router, kind='wanspeed', params={'interface': 'ether5', 'label': 'QCell'})
        res = speed.parse_link(t, self.lines('gw=192.168.2.1%ether5\nip=162.159.140.220\ns1=finished|977|00:00:01\nc1=1030000\n'
                                              's2=finished|14648|00:00:06\nc2=15400000\np=5|31ms\n'))
        self.assertTrue(res['ok'], res)
        self.assertEqual(res['mbps'], 20.0)                    # 15 MB in 6 s
        self.assertTrue(res['through'])
        self.assertEqual(res['ms'], 31.0)
        self.assertEqual(res['loss'], 0)
        self.assertIn('QCell', res['note'])

    def test_a_download_that_left_by_another_line_is_not_shown_as_its_speed(self):
        t = NetTest(router=self.router, kind='wanspeed', params={'interface': 'ether5', 'label': 'QCell'})
        res = speed.parse_link(t, self.lines('s1=finished|977|00:00:01\nc1=20000\np=5|31ms\n'))
        self.assertFalse(res['ok'])
        self.assertTrue(res['leaked'])
        self.assertIsNone(res['mbps'])
        self.assertIn('did not go through QCell', res['note'])

    def test_a_line_with_no_gateway_or_route(self):
        t = NetTest(router=self.router, kind='wanspeed', params={'interface': 'ether5', 'label': 'QCell'})
        self.assertIn('no gateway', speed.parse_link(t, self.lines('gw=\nerr=gateway\n'))['note'])
        self.assertIn('test route', speed.parse_link(t, self.lines('gw=1.2.3.4%ether5\nerr=route\n'))['note'])
        res = speed.parse_link(t, self.lines('s1=x\nc1=0\np=0|\n'))
        self.assertFalse(res['ok'])
        self.assertIn('pings were not answered', res['note'])

    def test_the_router_answer_finishes_the_test_and_frees_the_router(self):
        self.snapshot()
        speed.start(self.router, self.owner, 'line', 'ether5')
        self.assertTrue(cache.get(speed.RUN_LOCK.format(self.router.pk)))
        cmd = AgentCommand.objects.get(router=self.router, kind='nettest')
        t = nt.receive_link(cmd, b's1=finished|977|00:00:01\nc1=1030000\np=5|20ms\n')
        self.assertEqual(t.status, 'done')
        self.assertEqual(t.result['mbps'], 8.0)
        self.assertIsNone(cache.get(speed.RUN_LOCK.format(self.router.pk)))
        self.assertEqual(nt.summary(t), '8.0 Mbit/s · 20.0 ms')


# ═══════════════════════ over the RouterOS API ═══════════════════════
class FakeRes:
    def __init__(self, svc, path):
        self.svc, self.path = svc, path

    def get(self, **f):
        rows = self.svc.tables.get(self.path, [])
        return [dict(r) for r in rows if all(str(r.get(k.replace('_', '-'))) == str(v) for k, v in f.items())]

    def add(self, **f):
        row = {k.replace('_', '-'): v for k, v in f.items()}
        row['id'] = f'*{len(self.svc.tables.setdefault(self.path, [])) + 100}'
        self.svc.tables[self.path].append(row)
        self.svc.log.append(('add', self.path, row))
        return row['id']

    def remove(self, id):
        self.svc.tables[self.path] = [r for r in self.svc.tables[self.path] if r.get('id') != id]
        self.svc.log.append(('remove', self.path, id))

    def call(self, cmd, args):
        return self.svc.call(self.path, cmd, args)


class FakeSvc:
    def __init__(self, leak=False, fail=False):
        self.tables = {'/ip/route': [{'id': '*1', 'dst-address': '0.0.0.0/0', 'gateway': '1.1.1.1', 'comment': 'TapTap WAN x'},
                                     {'id': '*9', 'dst-address': '162.159.140.220/32', 'gateway': '9.9.9.9', 'comment': 'TapTap Doctor speed ether1'}],
                       '/interface': [{'name': 'ether5', 'rx-byte': '1000'}],
                       '/ip/dhcp-client': [{'interface': 'ether5', 'gateway': '192.168.2.1'}],
                       '/system/identity': [{'name': 'K'}]}
        self.log, self.leak, self.fail = [], leak, fail

    def resource(self, path):
        return FakeRes(self, path)

    def call(self, path, cmd, args):
        if cmd == 'ping':
            return [{'host': '162.159.140.220', 'time': '25ms', 'seq': '0'}]
        if cmd == 'fetch':
            import time
            time.sleep(0.02)
            if self.fail:
                raise RuntimeError('failure: connection timeout')
            n = int(args['url'].split('bytes=')[-1].split('&')[0]) if 'bytes=' in args['url'] else int(args['url'].split('n=')[-1])
            if not self.leak:
                row = self.tables['/interface'][0]
                row['rx-byte'] = str(int(row['rx-byte']) + n + 5000)
            return [{'status': 'finished', 'downloaded': str(n // 1024)}]
        return []

    def close(self):
        pass


class ApiRunner(Base):
    link = False
    P = {'interface': 'ether5', 'label': 'QCell', 'type': 'dhcp', 'gateway': '192.168.2.1', 'ips': IPS}

    def test_the_test_routes_go_through_the_line_and_are_removed(self):
        svc = FakeSvc()
        res = speed.run_line_api(svc, dict(self.P))
        self.assertTrue(res['ok'], res)
        self.assertTrue(res['through'])
        added = [r for op, p, r in svc.log if op == 'add']
        self.assertEqual({r['dst-address'] for r in added}, {'162.159.140.220/32', '172.66.0.218/32'})
        self.assertTrue(all(r['gateway'] == '192.168.2.1%ether5' and r['comment'] == 'TapTap Doctor speed ether5' for r in added))
        self.assertFalse([r for r in svc.tables['/ip/route'] if r['comment'].startswith('TapTap Doctor speed')])   # nothing left
        self.assertEqual(svc.tables['/ip/route'][0]['comment'], 'TapTap WAN x')                                    # theirs kept

    def test_a_route_is_removed_even_when_the_download_breaks(self):
        svc = FakeSvc(fail=True)
        res = speed.run_line_api(svc, dict(self.P))
        self.assertFalse(res['ok'])
        self.assertFalse([r for r in svc.tables['/ip/route'] if r['comment'].startswith('TapTap Doctor speed')])

    def test_a_leak_is_caught_by_the_port_counter(self):
        res = speed.run_line_api(FakeSvc(leak=True), dict(self.P))
        self.assertFalse(res['ok'])
        self.assertTrue(res['leaked'])

    def test_a_whole_run_on_the_api(self):
        self.snapshot()
        with mock.patch('core.mikrotik.MikroTikService.connect', return_value=FakeSvc()):
            out = speed.start(self.router, self.owner, 'all')
        self.assertEqual(len(out['tests']), 2)
        self.assertTrue(all(t['status'] == 'done' and t['mbps'] for t in out['tests']), out)
        self.assertIsNone(cache.get(speed.RUN_LOCK.format(self.router.pk)))

    def test_reach_measures_taptap_to_router(self):
        token = signing.dumps({'r': self.router.pk, 'm': speed.BLOB_MAX}, salt=speed.BLOB_SALT, compress=False)
        res = speed.run_reach_api(FakeSvc(), self.router, token)
        self.assertTrue(res['ok'])
        self.assertIsNotNone(res['api_ms'])
        self.assertIsNotNone(res['mbps'])
        self.assertIn('answers TapTap', res['note'])


# ═══════════════════════ which line may be main ═══════════════════════
class MainLine(Base):
    def line(self, iface, label, up=True):
        return {'interface': iface, 'label': label, 'up': up, 'missing': False, 'client_off': False, 'port_off': False}

    def test_verdicts(self):
        self.measured('ether1', 60, label='Starlink')
        self.measured('ether5', 10, label='QCell')
        lines = [self.line('ether1', 'Starlink'), self.line('ether5', 'QCell'), self.line('ether3', 'Africell'),
                 self.line('ether7', 'Gamtel', up=False)]
        v = speed.judge(lines, speed.latest(self.router))
        self.assertTrue(v['ether1']['can_main'] and v['ether1']['best'])
        self.assertEqual(v['ether5']['state'], 'slow')                  # 10 vs 60: under a third
        self.assertIn('6.0× more', v['ether5']['text'])
        self.assertEqual(v['ether3']['state'], 'untested')
        self.assertEqual(v['ether7']['state'], 'down')
        self.measured('ether5', 35, label='QCell')
        v = speed.judge(lines, speed.latest(self.router))
        self.assertEqual(v['ether5']['state'], 'weaker')                # allowed, with a warning
        self.assertTrue(v['ether5']['can_main'])
        self.measured('ether5', 1.2, label='QCell')
        self.assertEqual(speed.judge(lines, speed.latest(self.router))['ether5']['state'], 'slow')
        self.measured('ether5', 40, loss=60, label='QCell')
        self.assertEqual(speed.judge(lines, speed.latest(self.router))['ether5']['state'], 'lossy')

    def test_the_design_puts_the_chosen_line_first_with_its_own_health_check(self):
        facts = {'links': [{'interface': 'ether1', 'type': 'dhcp', 'gateway': '192.168.1.1'},
                           {'interface': 'ether5', 'type': 'dhcp', 'gateway': '192.168.2.1'}]}
        lines = [dict(self.line('ether1', 'Starlink'), speed=100), dict(self.line('ether5', 'QCell'), speed=20)]
        cfg = speed.main_config(self.setup, facts, 'ether5', lines)
        self.assertEqual(cfg['strategy'], 'failover')
        self.assertEqual([l['interface'] for l in cfg['links']], ['ether5', 'ether1'])
        self.assertEqual({l['interface']: l['check'] for l in cfg['links']}, {'ether1': '1.1.1.1', 'ether5': '8.8.8.8'})
        from core import wan
        norm, errors, _ = wan.normalize(cfg, facts)
        self.assertEqual(errors, [])
        lines[0]['up'] = False                                          # Starlink down: QCell alone
        cfg = speed.main_config(self.setup, facts, 'ether5', lines)
        self.assertEqual(cfg['strategy'], 'single')
        self.assertEqual(cfg['primary'], 'ether5')

    def test_a_slow_or_untested_line_cannot_be_made_main(self):
        self.snapshot()
        r = self.post(f'/routers/{self.router.pk}/internet/speed/', {'action': 'main', 'interface': 'ether5'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('not been tested', r.json()['message'])
        self.measured('ether1', 80, label='Starlink')
        self.measured('ether5', 5, label='QCell')
        r = self.post(f'/routers/{self.router.pk}/internet/speed/', {'action': 'main', 'interface': 'ether5'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('slow everyone down', r.json()['message'])
        self.assertFalse(AgentCommand.objects.filter(router=self.router, kind='wan_lines').exists())

    def test_making_a_line_main_through_link(self):
        self.snapshot()
        self.measured('ether1', 30, label='Starlink')
        self.measured('ether5', 45, label='QCell')
        r = self.client.get(f'/routers/{self.router.pk}/internet/speed/main/', {'interface': 'ether5'})
        self.assertTrue(r.json()['can'], r.content)
        self.assertTrue(any('moves them to Starlink' in e for e in r.json()['effects']))
        r = self.post(f'/routers/{self.router.pk}/internet/speed/', {'action': 'main', 'interface': 'ether5'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['via_link'])
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.config['strategy'], 'failover')
        self.assertEqual([l['interface'] for l in self.setup.config['links'] if l['enabled']], ['ether5', 'ether1'])
        self.assertEqual(self.setup.status, 'pending')
        steps = [c.params['step'] for c in AgentCommand.objects.filter(router=self.router, kind='wan_lines').order_by('pk')]
        self.assertEqual(steps[0], 'arm')                               # the safety timer first
        ch = LineChoice.objects.get(router=self.router)
        self.assertEqual((ch.mode, ch.line), ('manual', 'ether5'))
        self.assertEqual(ch.history[-1]['label'], 'QCell')
        r = self.post(f'/routers/{self.router.pk}/internet/speed/', {'action': 'main', 'interface': 'ether1'})
        self.assertEqual(r.status_code, 400)                            # one change at a time
        self.assertIn('still on its way', r.json()['message'])

    def test_automatic_picks_the_clearly_faster_line(self):
        self.snapshot()
        self.measured('ether1', 30, label='Starlink')
        self.measured('ether5', 35, label='QCell')                        # not 1.5× faster: Starlink stays
        r = self.post(f'/routers/{self.router.pk}/internet/speed/', {'action': 'auto', 'retest_hours': 12})
        self.assertEqual(r.status_code, 200, r.content)
        ch = LineChoice.objects.get(router=self.router)
        self.assertEqual((ch.mode, ch.retest_hours), ('auto', 12))
        self.assertIn('stays the main line', ch.last_note)
        self.assertFalse(AgentCommand.objects.filter(router=self.router, kind='wan_lines').exists())
        self.measured('ether5', 90, label='QCell')
        msg, via = speed.auto_router(self.router.pk, 'test')
        self.assertTrue(via, msg)
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.config['links'][0]['interface'], 'ether5')
        ch.refresh_from_db()
        self.assertIn('became the main line', ch.last_note)
        alert = EventAlert.objects.get(business=self.biz, kind='line_main')
        self.assertIn('QCell', alert.title)

    def test_periodic_retests_due_automatic_routers(self):
        self.snapshot()
        LineChoice.objects.create(router=self.router, mode='auto', retest_hours=6)
        speed.periodic()
        self.assertEqual(AgentCommand.objects.filter(router=self.router, kind='nettest').count(), 2)   # both lines


# ═══════════════════════ the screens ═══════════════════════
class Screens(Base):
    def test_the_website_panel_and_live_reading(self):
        self.snapshot()
        self.measured('ether1', 60, label='Starlink')
        with mock.patch('core.linklive.rates', return_value={'ether1': {'rx_bps': 12_000_000, 'tx_bps': 1_000_000},
                                                             'ether5': {'rx_bps': 2_000_000, 'tx_bps': 300_000}}):
            d = self.client.get(f'/routers/{self.router.pk}/internet/speed/').json()
            live = self.client.get(f'/routers/{self.router.pk}/internet/speed/live/').json()
        self.assertTrue(d['ok'], d)
        by = {l['interface']: l for l in d['lines']}
        self.assertEqual(by['ether1']['role'], 'main')
        self.assertEqual(by['ether5']['role'], 'backup')
        self.assertEqual(by['ether1']['capacity'], 60)
        self.assertEqual(by['ether5']['verdict']['state'], 'untested')
        self.assertTrue(any(a['action'] and a['action']['kind'] == 'test' for a in d['advice']))
        self.assertIn('ether1', live['rates'])

    def test_the_internet_lines_page_has_the_panel(self):
        self.snapshot()
        r = self.client.get(f'/routers/{self.router.pk}/internet/')
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('id="lineSpeed"', html)
        self.assertIn(f'"state":"/routers/{self.router.pk}/internet/speed/"', html)
        self.assertIn('js/line-speed.js', html)

    def test_the_phone_endpoints(self):
        self.snapshot()
        base = f'/api/mobile/v1/routers/{self.router.pk}/lines/'
        self.assertTrue(self.client.get(base, {'ping': 1}).json()['ok'])
        d = self.client.get(base).json()
        self.assertTrue(d['ok'], d)
        self.assertTrue(d['can']['manage'])
        self.assertEqual(len(d['lines']), 2)
        r = self.post(base, {'action': 'test', 'what': 'all'})
        self.assertEqual(r.status_code, 200, r.content)
        ids = ','.join(str(t['id']) for t in r.json()['tests'])
        t = self.client.get(base + 'tests/', {'ids': ids}).json()
        self.assertEqual(len(t['tests']), 2)
        r = self.post(base, {'action': 'test', 'what': 'all'})
        self.assertEqual(r.status_code, 400)                            # one run at a time
        self.assertIn('already running', r.json()['message'])
        r = self.client.get(base + 'main/', {'interface': 'ether5'})
        self.assertFalse(r.json()['can'])

    def test_a_seller_cannot_change_lines_from_the_phone(self):
        from core.models_team import TeamMember
        seller = User.objects.create_user('s@x.gm', 's@x.gm', 'pw-123456')
        TeamMember.objects.create(business=self.biz, user=seller, role='voucher_support', is_active=True)
        self.client.force_login(seller)
        self.snapshot()
        r = self.post(f'/api/mobile/v1/routers/{self.router.pk}/lines/', {'action': 'test'})
        self.assertEqual(r.status_code, 403)

    def test_the_blob_needs_a_fresh_signed_link(self):
        token = signing.dumps({'r': self.router.pk, 'm': 2000}, salt=speed.BLOB_SALT, compress=False)
        self.client.logout()
        r = self.client.get('/api/agent/v1/lineblob', {'t': token, 'n': 1500})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(b''.join(r.streaming_content)), 1500)
        self.assertEqual(self.client.get('/api/agent/v1/lineblob', {'t': token, 'n': 5000}).status_code, 404)
        self.assertEqual(self.client.get('/api/agent/v1/lineblob', {'t': 'nope', 'n': 10}).status_code, 404)


# ═══════════════════════ sales fell on a router / router down ═══════════════════════
@override_settings(CACHES=CACHE, AUTH_EMAIL_OTP=False)
class SalesWatch(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user('o@x.gm', 'o@x.gm', 'pw-123456')
        self.biz = Business.objects.create(user=self.owner, business_name='Kerr', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30), currency='D')
        self.r = Router.objects.create(business=self.biz, name='Market', ip_address='10.0.0.1', username='a', password='p', status='Online')
        Router.objects.filter(pk=self.r.pk).update(created_at=timezone.now() - timedelta(days=30))
        self.r.refresh_from_db()
        self.client.force_login(self.owner)

    def sell(self, when, n=1, amount=25):
        for _ in range(n):
            VoucherSale.objects.create(business=self.biz, router=self.r, plan_name='Day', amount=Decimal(amount), sold_at=when)

    def usual(self, per_window=8, now=None):
        now = now or timezone.now()
        for d in range(1, 8):
            self.sell(now - timedelta(days=d, hours=1), per_window)

    def test_a_drop_is_found_with_what_may_explain_it(self):
        from core.sales_watch import drops
        now = timezone.now()
        self.usual(8, now)
        self.sell(now - timedelta(minutes=30), 2)
        found = drops(self.biz, {'hours': 3, 'drop': 50}, now)
        self.assertEqual(len(found), 1)
        d = found[0]
        self.assertEqual((d['now'], d['usual'], d['pct']), (2, 8, 75))
        cache.clear()
        self.sell(now - timedelta(minutes=20), 4)                                   # 6 of 8: not a drop
        self.assertEqual(drops(self.biz, {'hours': 3, 'drop': 50}, now), [])

    def test_a_quiet_router_is_not_judged(self):
        from core.sales_watch import drops
        self.usual(1)
        self.assertEqual(drops(self.biz, {'hours': 3}), [])

    def test_the_alert_fires_once_and_reaches_the_bell(self):
        from core.business_alerts import evaluate
        now = timezone.now()
        self.usual(9, now)
        rule = EventRule.objects.create(business=self.biz, kind='sales_drop', name='Sales fell', params={'hours': 3, 'drop': 50})
        self.assertEqual(evaluate(self.biz, now, force=True), 1)
        a = EventAlert.objects.get(business=self.biz, kind='sales_drop')
        self.assertIn('Sales down on Market: 0 in 3 h (usually 9)', a.title)
        self.assertIn('usually 9', a.body)
        self.assertEqual(a.link, f'/routers/{self.r.pk}/control/')
        self.assertEqual(evaluate(self.biz, now, force=True), 0)                    # stays quiet while it is true
        rule.refresh_from_db()
        self.assertTrue(rule.firing)

    def test_the_phone_today_page_gets_bands(self):
        now = timezone.now()
        self.usual(9, now)
        down = Router.objects.create(business=self.biz, name='Beach', ip_address='10.0.0.2', username='a', password='p', status='Offline')
        Router.objects.filter(pk=down.pk).update(last_watch_at=now - timedelta(minutes=25))
        d = self.client.get('/api/mobile/v1/home/').json()
        kinds = {(b['kind'], b['router_id']) for b in d['attention']}
        self.assertIn(('router_down', down.pk), kinds)
        self.assertIn(('sales_drop', self.r.pk), kinds)
        band = next(b for b in d['attention'] if b['kind'] == 'router_down')
        self.assertIn('Beach is offline', band['title'])
        self.assertIn('25 min', band['text'])
        self.assertTrue(band['advice'])
        sales = next(b for b in d['attention'] if b['kind'] == 'sales_drop')
        self.assertTrue(any('online on it' in w or 'Nobody is connected' in w or 'vouchers' in w for w in sales['advice']) or sales['advice'] == [])

    def test_a_paused_rule_hides_the_sales_band(self):
        self.usual(9)
        EventRule.objects.create(business=self.biz, kind='sales_drop', name='x', params={}, enabled=False)
        d = self.client.get('/api/mobile/v1/home/').json()
        self.assertFalse([b for b in d['attention'] if b['kind'] == 'sales_drop'])

    def test_the_alert_can_be_saved_from_the_alerts_page(self):
        r = self.client.post('/alerts/business/', {'kind': 'sales_drop', 'hours': '2', 'drop': '60', 'open_from': '8', 'open_to': '22',
                                                    'router': str(self.r.pk), 'level': 'warning', 'bell': 'on', 'desktop': 'on'})
        self.assertIn(r.status_code, (302, 200))
        rule = EventRule.objects.get(business=self.biz, kind='sales_drop')
        self.assertEqual(rule.params, {'hours': '2', 'drop': '60', 'open_from': '8', 'open_to': '22', 'router': self.r.pk})
