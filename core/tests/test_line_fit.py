"""Line fit (core/line_fit.py): a line that passes pings but only carries ~1,400-byte packets is found and fixed from
TapTap; idle power-over-cable on a line port is switched off; router restarts are noticed; crossed health checks
are flagged. Built from the hAP ax³ "TapTap K" of 10 Dec 2026."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core import agent, line_fit as lf, nettools
from core.models import AgentCommand, Business, Notification, Router, RouterAgent
from core.models_nettools import NetTest
from core.routeros_analysis import line_dangers

CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'linefit'}}
LINES = [{'interface': 'ether1', 'type': 'dhcp', 'gateway': '192.168.0.1', 'label': 'Starlink'},
         {'interface': 'ether3', 'type': 'dhcp', 'gateway': '192.168.1.1', 'label': 'StarlinkQ'}]


class Script(SimpleTestCase):
    def body(self, fix=True, i=0):
        return lf.link_body({'kind': 'linefit', 'line': LINES[i], 'fix': fix, 'run': 'ab12'}, agent.rs)

    def test_tests_the_line_through_its_own_modem_and_cleans_up(self):
        b = self.body()
        self.assertIn('gateway=$gw comment=$t', b)
        self.assertIn('size=$s do-not-fragment', b)
        self.assertIn('1500;1492', b)
        self.assertIn('/ip route remove [find where comment=$t]', b)
        self.assertEqual(b.count('{'), b.count('}'))
        self.assertIn('"TapTap Doctor fit ether1"', b)      # every TapTap route reader skips "TapTap Doctor…"

    def test_fix_adds_both_directions_and_replaces_a_hand_rule(self):
        b = self.body()
        self.assertIn('out-interface=$q action=change-mss new-mss=$m', b)
        self.assertIn('in-interface=$q action=change-mss new-mss=$m', b)
        self.assertIn('tcp-mss=(($m+1)."-65535")', b)
        self.assertIn('small packets', b)
        self.assertIn('poe-out=off', b)
        self.assertIn('"waiting-for-load"', b)

    def test_check_only_changes_nothing(self):
        b = self.body(fix=False)
        self.assertNotIn('change-mss', b)
        self.assertNotIn('poe-out=off', b)

    def test_parse_the_taptap_k_answer(self):
        a = lf.parse_link({'line': LINES[0], 'fix': True}, [('gw', '192.168.0.1%ether1'), ('sm', '3'), ('mt', '1400'), ('fx', 'set'),
                                                              ('po', 'auto-on|waiting-for-load'), ('pf', '1')])
        b = lf.parse_link({'line': LINES[1], 'fix': True}, [('gw', '192.168.1.1%ether3'), ('sm', '3'), ('mt', '1500')])
        r = lf.result([a['line'], b['line']], '12m42s', True)
        x, y = r['lines']
        self.assertEqual((x['state'], x['mtu'], x['mss'], x['poe_fixed']), ('fixed', 1400, 1360, True))
        self.assertIn('1400 bytes', x['text'])
        self.assertIn('switched off', x['text'])
        self.assertEqual(y['state'], 'ok')
        self.assertEqual(r['title'], 'Fixed: every line fits now')
        self.assertEqual(r['uptime_s'], 762)

    def test_a_dead_line_and_a_tiny_one(self):
        a = lf.parse_link({'line': LINES[0]}, [('gw', '1.1.1.1%ether1'), ('sm', '0'), ('mt', '0')])
        b = lf.parse_link({'line': LINES[1]}, [('gw', '1%ether3'), ('sm', '3'), ('mt', '0')])
        r = lf.result([a['line'], b['line']], '', True)
        self.assertEqual([l['state'] for l in r['lines']], ['down', 'bad'])
        self.assertEqual(r['state'], 'bad')
        c = lf.parse_link({'line': LINES[0]}, [('gw', ''), ('er', 'gw')])
        self.assertEqual(lf.result([c['line']], '', True)['lines'][0]['state'], 'down')

    def test_validation(self):
        with self.assertRaises(ValueError):
            lf.validate({'line': {'interface': 'ether1; /system reset', 'type': 'dhcp'}})
        with self.assertRaises(ValueError):
            lf.validate({'line': LINES[0], 'run': 'x"; /system reset'})
        lf.validate({'line': LINES[0], 'fix': True, 'run': 'ab12'})

    def test_uptime_parsing(self):
        for text, secs in (('12m42s', 762), ('1w2d03:04:05', 7 * 86400 + 2 * 86400 + 3 * 3600 + 245), ('3d4h', 3 * 86400 + 4 * 3600),
                           ('00:00:30', 30)):
            self.assertEqual(lf.uptime_seconds(text), secs, text)
        self.assertIsNone(lf.uptime_seconds(''))


class CrossedCheck(SimpleTestCase):
    def test_older_route_sending_a_check_host_out_of_the_other_modem(self):
        routes = [{'dst-address': '8.8.8.8/32', 'gateway': '192.168.1.1%ether3', 'comment': 'TapTap check Starlink 2', 'active': 'true',
                   'routing-table': 'main'},
                  {'dst-address': '1.1.1.1/32', 'gateway': '192.168.0.1%ether1', 'comment': 'TapTap check Starlink 1', 'active': 'true',
                   'routing-table': 'main'}]
        d = line_dangers(routes, [], [], [], hints={'8.8.8.8': 'ether1', '1.1.1.1': 'ether3'})
        self.assertEqual(sorted(x['key'] for x in d), ['crossed_check:1.1.1.1', 'crossed_check:8.8.8.8'])
        self.assertEqual(line_dangers(routes, [], [], [], hints={'8.8.8.8': 'ether3', '1.1.1.1': 'ether1'}), [])


@override_settings(CACHES=CACHE)
class Runs(TestCase):
    def setUp(self):
        cache.clear()
        owner = User.objects.create_user('o@x.gm', 'o@x.gm', 'pw-123456')
        self.biz = Business.objects.create(user=owner, business_name='Shop', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=self.biz, name='TapTap K', connection_mode='agent', status='Online')
        self.agent = RouterAgent.objects.create(router=self.router, token_hash='f' * 64, last_seen_at=timezone.now(),
                                                enrolled_at=timezone.now(), script_version=9, ros_version='7.24')

    def start(self, **kw):
        with mock.patch('core.line_fit.lines_of', return_value=LINES), mock.patch('core.line_hub.on_link', return_value=True):
            return lf.start(self.router, None, **kw)

    def test_link_run_queues_one_small_command_per_line_and_combines_the_answers(self):
        run = self.start()
        tests = lf.run_tests(self.router, run)
        self.assertEqual([t.status for t in tests], ['waiting', 'waiting'])
        cmds = [AgentCommand.objects.get(pk=t.command_id) for t in tests]
        for c in cmds:
            script = agent.wrap(c, 'https://t.example', agent.tls_flag('https://t.example'))   # the real Link path
            self.assertIn('change-mss', script)
            self.assertIn('/api/agent/v1/nettest', script)
            self.assertLessEqual(len(script), agent.MAX_SCRIPT)
        with self.assertRaises(lf.FitError):
            self.start()                                  # one run at a time
        nettools.receive_link(cmds[0], b'gw=192.168.0.1%ether1\nsm=3\nmt=1400\nfx=set\npo=auto-on|waiting-for-load\npf=1\n')
        self.assertEqual(lf.state(self.router)['test']['status'], 'waiting')       # one line still out
        self.assertFalse(Notification.objects.filter(event='line_danger').exists())
        nettools.receive_link(cmds[1], b'gw=192.168.1.1%ether3\nsm=3\nmt=1500\n')
        st = lf.state(self.router)
        self.assertEqual(st['test']['status'], 'done')
        self.assertEqual(st['test']['result']['lines'][0]['mss'], 1360)
        n = Notification.objects.get(business=self.biz, event='line_danger')
        self.assertIn('1400 bytes', n.body)
        self.start()                                      # the lock was released

    def test_auto_runs_first_time_then_waits_a_day(self):
        with mock.patch('core.line_fit.lines_of', return_value=LINES), mock.patch('core.line_hub.on_link', return_value=True):
            self.assertIsNotNone(lf.auto(self.router))
            NetTest.objects.filter(router=self.router).update(status='done')
            cache.set(f'tt:lf:ports:{self.router.pk}', 'ether1,ether3')
            cache.delete(f'tt:lf:auto:{self.router.pk}')
            cache.delete(lf.RUN_LOCK.format(self.router.pk))
            self.assertIsNone(lf.auto(self.router))
            cache.delete(f'tt:lf:auto:{self.router.pk}')
            NetTest.objects.filter(router=self.router).update(created_at=timezone.now() - timedelta(days=2))
            self.assertIsNotNone(lf.auto(self.router))

    def test_restart_is_noticed_once(self):
        now = timezone.now()
        self.assertTrue(lf.note_uptime(self.router, '1d02:00:00', '00:05:00', now))
        self.assertFalse(lf.note_uptime(self.router, '00:05:00', '00:06:00', now))          # still up
        self.assertFalse(lf.note_uptime(self.router, '1d02:00:00', '00:05:10', now + timedelta(seconds=10)))   # same restart
        n = Notification.objects.get(business=self.biz, event='router_restarted')
        self.assertIn('restarted', n.subject)
        self.assertEqual(lf.state(self.router)['restarts_24h'], 1)

    def test_heartbeat_hook(self):
        self.agent.uptime = '2d00:00:00'
        self.agent.save(update_fields=['uptime'])
        with mock.patch('core.line_fit.note_uptime') as note:
            try:
                agent.handle_poll(self.agent, {'up': '00:03:00'}, '1.2.3.4', 'https://t.example')
            except Exception:
                pass
        note.assert_called()
        self.assertEqual(note.call_args.args[1:3], ('2d00:00:00', '00:03:00'))


class ApiRun(SimpleTestCase):
    def test_finds_the_size_and_sets_the_rules(self):
        added, removed = [], []

        class Res:
            def __init__(self, rows=None): self.rows = rows or []
            def get(self, **kw): return list(self.rows)
            def add(self, **kw): added.append(kw); self.rows.append({'id': f'*{len(added)}', **{k.replace('_', '-'): v for k, v in kw.items()}})
            def remove(self, id): removed.append(id); self.rows[:] = [r for r in self.rows if r.get('id') != id]
            def set(self, **kw): added.append(('set', kw))
            def call(self, cmd, args):
                if cmd == 'ping':
                    ok = int(args.get('size') or 56) <= 1400
                    return [{'seq': str(i), 'time': '77ms' if ok else None, 'status': '' if ok else 'packet too big'}
                            for i in range(int(args['count']))]
                if cmd == 'monitor':
                    return [{'poe-out-status': 'waiting-for-load'}]
                return []
        tables = {'/ip/route': Res(), '/ip/firewall/mangle': Res([{'id': '*H', 'comment': 'TapTap: line 1 small packets (MSS 1360)',
                                                                    'out-interface': 'ether1'}]),
                  '/ip/dhcp-client': Res([{'interface': 'ether1', 'gateway': '192.168.0.1'}]),
                  '/interface/ethernet/poe': Res([{'id': '*P', 'name': 'ether1', 'poe-out': 'auto-on'}]),
                  '/system/resource': Res([{'uptime': '12m42s'}])}
        root = Res()
        svc = mock.Mock()
        svc.resource = lambda p: root if p == '/' else tables.setdefault(p, Res())
        with mock.patch('core.line_fit.time.sleep'):
            r = lf.run_api(svc, {'line': LINES[0], 'fix': True, 'run': 'ab12'})
        l = r['line']
        self.assertEqual((l['mtu'], l['fix'], l['poe_fixed']), (1400, 'set', True))
        mss_rules = [a for a in added if isinstance(a, dict) and a.get('action') == 'change-mss']
        self.assertEqual(len(mss_rules), 2)
        self.assertEqual({a['new_mss'] for a in mss_rules}, {'1360'})
        self.assertIn('*H', removed)                       # the hand-made rule is replaced
        self.assertFalse([x for x in tables['/ip/route'].rows if 'TapTap Doctor fit' in str(x.get('comment'))])


@override_settings(CACHES=CACHE, CELERY_TASK_ALWAYS_EAGER=True)
class DirectApiRun(TestCase):
    def test_api_router_runs_every_line_on_one_connection(self):
        cache.clear()
        owner = User.objects.create_user('a@x.gm', 'a@x.gm', 'pw-123456')
        biz = Business.objects.create(user=owner, business_name='Shop', owner_name='O', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        router = Router.objects.create(business=biz, name='Api', ip_address='10.0.0.1', username='a', password='p')
        answers = iter([{'ok': True, 'uptime': '1d', 'line': {**LINES[0], 'small': 3, 'mtu': 1400, 'fix': 'set'}},
                        {'ok': True, 'uptime': '1d', 'line': {**LINES[1], 'small': 3, 'mtu': 1500, 'fix': ''}}])
        with mock.patch('core.line_fit.lines_of', return_value=LINES), mock.patch('core.line_hub.on_link', return_value=False), \
                mock.patch('core.mikrotik.MikroTikService') as M, mock.patch('core.line_fit.run_api', side_effect=lambda svc, p: next(answers)):
            M.return_value.connect.return_value = mock.Mock()
            lf.start(router, None)
        M.return_value.connect.assert_called_once()
        st = lf.state(router)
        self.assertEqual(st['test']['status'], 'done')
        self.assertEqual([l['state'] for l in st['test']['result']['lines']], ['fixed', 'ok'])
        self.assertTrue(Notification.objects.filter(business=biz, event='line_danger').exists())


@override_settings(CACHES=CACHE, AUTH_EMAIL_OTP=False)
class Page(TestCase):
    def test_owner_reads_and_starts_from_the_internet_lines_page(self):
        cache.clear()
        owner = User.objects.create_user('p@x.gm', 'p@x.gm', 'pw-123456')
        biz = Business.objects.create(user=owner, business_name='Shop', owner_name='O', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        router = Router.objects.create(business=biz, name='TapTap K', connection_mode='agent', status='Online')
        RouterAgent.objects.create(router=router, token_hash='g' * 64, last_seen_at=timezone.now(), enrolled_at=timezone.now(),
                                   uptime='12m42s')
        self.client.force_login(owner)
        url = f'/routers/{router.pk}/internet/fit/'
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()['uptime'], '12m42s')
        with mock.patch('core.line_fit.lines_of', return_value=LINES), mock.patch('core.line_hub.on_link', return_value=True):
            r = self.client.post(url, data='{"fix": true}', content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()['test']['status'], 'waiting')
        page = self.client.get(f'/routers/{router.pk}/internet/')
        self.assertContains(page, 'id="lineFit"')
        self.assertContains(page, 'js/line-fit.js')
