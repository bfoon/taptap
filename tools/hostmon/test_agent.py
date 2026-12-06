"""Tests for the host monitor agent: python3 -m unittest tools/hostmon/test_agent.py (no Docker, no journal needed)."""
import json
import os
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import agent  # noqa: E402


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as fh:
        fh.write(text)


MEMINFO = """MemTotal:        3000000 kB
MemFree:          200000 kB
MemAvailable:     475000 kB
Buffers:           20000 kB
Cached:           300000 kB
SwapCached:            0 kB
Shmem:             10000 kB
SReclaimable:      40000 kB
SwapTotal:       2097148 kB
SwapFree:        1997148 kB
Dirty:               100 kB
"""


class FakeHost(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.proc = os.path.join(self.tmp, 'proc')
        write(self.tmp, 'proc/stat', 'cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 50 0 50 400 0 0 0 0\ncpu1 50 0 50 400 0 0 0 0\nbtime 1700000000\n')
        write(self.tmp, 'proc/meminfo', MEMINFO)
        write(self.tmp, 'proc/loadavg', '1.50 0.80 0.40 3/412 12345\n')
        write(self.tmp, 'proc/vmstat', 'pswpin 10\npswpout 20\npgmajfault 5\noom_kill 3\n')
        write(self.tmp, 'proc/pressure/memory', 'some avg10=12.50 avg60=4.00 avg300=1.00 total=1\nfull avg10=2.00 avg60=1.00 avg300=0.00 total=1\n')
        write(self.tmp, 'proc/1/net/dev', 'Inter-|   Receive\n face |bytes\n  eth0: 1000 10 0 0 0 0 0 0 2000 20 0 0 0 0 0 0\n'
                                          '    lo: 50 1 0 0 0 0 0 0 50 1 0 0 0 0 0 0\nveth1: 9 1 0 0 0 0 0 0 9 1 0 0 0 0 0 0\n')
        write(self.tmp, 'proc/diskstats', '   8       0 sda 100 0 2000 0 50 0 4000 0 0 0 0\n   8       1 sda1 90 0 1800 0 45 0 3600 0 0 0 0\n'
                                          '   7       0 loop0 5 0 10 0 0 0 0 0 0 0 0\n')
        cid = 'a' * 64
        write(self.tmp, 'proc/4242/status', 'Name:\tcelery\nState:\tS (sleeping)\nPPid:\t1\nUid:\t0\t0\t0\t0\nVmRSS:\t  286720 kB\nThreads:\t3\n')
        write(self.tmp, 'proc/4242/stat', '4242 (celery) S 1 1 1 0 -1 0 0 0 0 0 500 300 0 0 20 0 3 0 1 1 1')
        write(self.tmp, 'proc/4242/cmdline', 'celery\x00-A\x00config\x00worker\x00-Q\x00live\x00')
        write(self.tmp, 'proc/4242/cgroup', f'0::/system.slice/docker-{cid}.scope\n')

    def test_cpu_and_memory(self):
        t1 = agent.cpu_times(self.proc)
        t2 = {k: [v[0] + 50, v[1], v[2] + 50, v[3] + 100, 0, 0, 0, 0] for k, v in t1.items()}
        busy, iowait, steal = agent.cpu_percent(t1['cpu'], t2['cpu'])
        self.assertEqual(busy, 50.0)
        self.assertEqual(agent.boot_time(self.proc), 1700000000)
        mem = agent.memory_summary(agent.meminfo(self.proc))
        self.assertEqual(mem['total'], 3000000 * 1024)
        self.assertEqual(mem['used'], (3000000 - 475000) * 1024)
        self.assertAlmostEqual(mem['used_pct'], 84.2, places=1)
        self.assertEqual(mem['swap_used'], 100000 * 1024)

    def test_load_vm_pressure_net_disk(self):
        self.assertEqual(agent.loadavg(self.proc)[:3], (1.5, 0.8, 0.4))
        self.assertEqual(agent.vmstat(self.proc)['oom_kill'], 3)
        self.assertEqual(agent.pressure(self.proc)['memory']['some']['avg10'], 12.5)
        nd = agent.net_dev(self.proc, os.path.join(self.tmp, 'sys'))
        self.assertEqual(nd['eth0'], (1000, 2000))
        self.assertTrue(agent.is_virtual_iface('veth1') and agent.is_virtual_iface('lo') and not agent.is_virtual_iface('eth0'))
        self.assertEqual(agent.disk_io(self.proc), (2000 * 512, 4000 * 512))   # the partition and loop device are not added

    def test_processes_map_to_containers(self):
        procs = agent.processes(self.proc)
        p = procs[4242]
        self.assertEqual(p['name'], 'celery')
        self.assertEqual(p['rss'], 286720 * 1024)
        self.assertEqual(p['ticks'], 800)
        self.assertEqual(p['container'], 'a' * 64)
        self.assertIn('-Q live', p['cmd'])


class Parsers(unittest.TestCase):
    def test_kernel_oom(self):
        msg = ('Out of memory: Killed process 31337 (celery) total-vm:812345kB, anon-rss:290816kB, file-rss:0kB, '
               'shmem-rss:0kB, UID:0 pgtables:900kB oom_score_adj:300')
        kind, sev, title, detail, extra = agent.classify_kernel(msg)
        self.assertEqual((kind, sev, extra['process'], extra['rss_mb']), ('oom', 'critical', 'celery', 284))
        self.assertFalse(extra['cgroup'])
        cg = 'Memory cgroup out of memory: Killed process 7 (python) total-vm:1kB, anon-rss:716800kB, file-rss:0kB'
        self.assertTrue(agent.classify_kernel(cg)[4]['cgroup'])
        ctx = ('oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=docker-x.scope,mems_allowed=0,'
               f'oom_memcg=/system.slice/docker-{"b" * 64}.scope,task_memcg=/system.slice/docker-{"b" * 64}.scope,task=celery,pid=31337,uid=0')
        self.assertEqual(agent.oom_container(ctx), ('b' * 64, 'celery'))
        self.assertEqual(agent.oom_container('something else'), (None, None))
        hung = agent.classify_kernel('INFO: task kworker/0:1:123 blocked for more than 120 seconds.')
        self.assertEqual(hung[0], 'hung')
        self.assertIsNone(agent.classify_kernel('eth0: link up'))

    def test_ssh(self):
        self.assertEqual(agent.classify_ssh('Accepted password for root from 197.255.1.2 port 50000 ssh2'),
                         ('ok', 'root', '197.255.1.2', 'password'))
        self.assertEqual(agent.classify_ssh('Failed password for root from 77.239.124.153 port 4000 ssh2'),
                         ('fail', 'root', '77.239.124.153', 'password'))
        self.assertEqual(agent.classify_ssh('Invalid user admin from 1.2.3.4 port 22'), ('invalid', 'admin', '1.2.3.4', ''))
        # the same attempt's follow-up lines are not counted twice
        self.assertIsNone(agent.classify_ssh('Failed password for invalid user admin from 1.2.3.4 port 22 ssh2'))
        self.assertIsNone(agent.classify_ssh('Connection closed by invalid user admin 1.2.3.4 port 22 [preauth]'))

    def test_earlyoom_and_fail2ban(self):
        e = agent.classify_earlyoom('sending SIGTERM to process 4242 uid 0 "celery": oom_score 900, VmRSS 280 MiB, cmdline "celery"')
        self.assertEqual((e[0], e[4]['process'], e[4]['rss_mb']), ('earlyoom', 'celery', 280))
        bans = agent.parse_f2b('2026-11-30 06:00:01,123 fail2ban.actions        [811]: NOTICE  [sshd] Ban 77.239.124.153\n'
                               '2026-11-30 07:00:01,123 fail2ban.actions        [811]: NOTICE  [sshd] Unban 77.239.124.153\n')
        self.assertEqual([(b['action'], b['ip'], b['jail']) for b in bans], [('ban', '77.239.124.153', 'sshd'), ('unban', '77.239.124.153', 'sshd')])

    def test_boots(self):
        text = ('IDX BOOT ID                          FIRST ENTRY                 LAST ENTRY\n'
                ' -1 0123456789abcdef0123456789abcdef Fri 2026-11-28 10:00:00 UTC Sun 2026-11-30 05:40:12 UTC\n'
                '  0 fedcba9876543210fedcba9876543210 Sun 2026-11-30 06:02:00 UTC Sun 2026-11-30 06:30:00 UTC\n')
        boots = agent.parse_boots(text)
        self.assertEqual([b['idx'] for b in boots], [-1, 0])
        self.assertEqual(boots[1]['first'] - boots[0]['last'], 21 * 60 + 48)

    def test_log_stream(self):
        frame = lambda kind, text: bytes([kind, 0, 0, 0]) + struct.pack('>I', len(text)) + text  # noqa: E731
        data = frame(1, b'2026-11-30T06:00:00.123456789Z hello\n') + frame(2, b'2026-11-30T06:00:01.000000000Z boom\n')
        lines = agent.parse_log_stream(data)
        self.assertEqual([(x['stream'], x['line']) for x in lines], [('stdout', 'hello'), ('stderr', 'boom')])
        self.assertEqual(lines[0]['t'], '2026-11-30T06:00:00.123Z')
        self.assertEqual(agent.parse_log_stream(b'2026-11-30T06:00:00Z plain\n', tty=True)[0]['line'], 'plain')

    def test_container_metrics(self):
        st = {'memory_stats': {'usage': 300 * 2 ** 20, 'limit': 700 * 2 ** 20, 'stats': {'inactive_file': 20 * 2 ** 20}},
              'cpu_stats': {'cpu_usage': {'total_usage': 2_000_000_000}, 'system_cpu_usage': 20_000_000_000},
              'networks': {'eth0': {'rx_bytes': 10, 'tx_bytes': 20}}, 'pids_stats': {'current': 9},
              'blkio_stats': {'io_service_bytes_recursive': [{'op': 'read', 'value': 5}, {'op': 'Write', 'value': 7}]}}
        first = agent.container_metrics(st)
        self.assertEqual(first['mem'], 280 * 2 ** 20)
        self.assertEqual(first['cache'], 0)                         # no file cache reported: nothing taken off
        # a database: most of what Docker counts is file cache the kernel gives back when needed
        db = {'memory_stats': {'usage': 740 * 2 ** 20, 'limit': 768 * 2 ** 20,
                               'stats': {'inactive_file': 19 * 2 ** 20, 'active_file': 300 * 2 ** 20}}}
        m = agent.container_metrics(db)
        self.assertEqual((m['mem'], m['cache']), (721 * 2 ** 20, 300 * 2 ** 20))
        v1 = {'memory_stats': {'usage': 100, 'stats': {'total_inactive_file': 10, 'total_active_file': 500}}}
        self.assertEqual(agent.container_metrics(v1)['cache'], 90)  # cgroup v1 names; never more than what is counted
        self.assertEqual((first['net_rx_total'], first['blk_w_total'], first['pids']), (10, 7, 9))
        st2 = json.loads(json.dumps(st))
        st2['cpu_stats'] = {'cpu_usage': {'total_usage': 3_000_000_000}, 'system_cpu_usage': 24_000_000_000}
        self.assertEqual(agent.container_metrics(st2, first)['cpu'], 25.0)   # 1 s of 4 s of all-core time

    def test_rhythm_and_ssh_settings(self):
        base = 1796000000
        logins = [{'ts': base + i * 3600 + (i % 2) * 30, 'user': 'root', 'ip': '197.255.9.9', 'method': 'password'} for i in range(6)]
        runs = agent.login_rhythm(logins)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]['count'], 6)
        tmp = tempfile.mkdtemp()
        write(tmp, 'etc/ssh/sshd_config', 'Include /etc/ssh/sshd_config.d/*.conf\nPasswordAuthentication yes\nPermitRootLogin yes\n')
        write(tmp, 'etc/ssh/sshd_config.d/10-taptap.conf', 'PasswordAuthentication no\n')
        self.assertEqual(agent.ssh_settings(tmp), {'password_auth': 'no', 'root_login': 'yes', 'kbd_auth': 'yes'})

    def test_iso(self):
        self.assertEqual(agent._iso('2026-11-30T06:00:00.5Z'), 1796018400.5)
        self.assertIsNone(agent._iso('0001-01-01T00:00:00Z'))


class StoreAndApi(unittest.TestCase):
    def test_history_fills_gaps_and_incidents_dedupe(self):
        store = agent.Store(os.path.join(tempfile.mkdtemp(), 'x.sqlite3'))
        t = int(time.time() // 60) * 60
        for i in (10, 9, 2):                    # minutes 8..3 missing: the server was down
            store.run('INSERT INTO host_min (ts, cpu, mem_used, mem_total) VALUES (?, ?, ?, ?)', (t - i * 60, 20.0 + i, 1e9, 3e9))
        mon = agent.Monitor.__new__(agent.Monitor)
        mon.store, mon.static, mon.status = store, {'cores': 2}, {}
        h = mon.history('1h')
        cpu = h['host']['cpu']
        self.assertEqual(len(h['t']), len(cpu))
        self.assertEqual(sum(1 for x in cpu if x is not None), 3)
        self.assertIn(None, cpu)
        self.assertEqual(store.incident(t, 'oom', 'critical', 'x', key='k1'), 1)
        self.assertEqual(store.incident(t, 'oom', 'critical', 'x', key='k1'), 0)
        for i in range(70):
            store.run('INSERT INTO ssh (ts, kind, user, ip, method) VALUES (?,?,?,?,?)', (t - 600 + i, 'fail', 'root', '77.239.124.153', 'password'))
        inc = mon.incidents(1)
        self.assertEqual(inc['kinds'], {'oom': 1, 'ssh': 1})
        sec = mon.security(24)
        self.assertEqual(sec['top_ips'][0]['ip'], '77.239.124.153')
        self.assertEqual(sec['totals']['fail'], 70)


class Fail2banRepeat(unittest.TestCase):
    def test_bans_that_grow_are_recognised(self):
        root = tempfile.mkdtemp()
        self.assertFalse(agent.f2b_escalates(root))
        write(root, 'etc/fail2ban/jail.local', '[sshd]\nenabled = true\nbantime = 1h\n')
        self.assertFalse(agent.f2b_escalates(root))
        write(root, 'etc/fail2ban/jail.d/recidive.local', '[recidive]\nenabled = true\n')
        self.assertTrue(agent.f2b_escalates(root))
        root2 = tempfile.mkdtemp()
        write(root2, 'etc/fail2ban/jail.local', '[DEFAULT]\nbantime.increment = true\n')
        self.assertTrue(agent.f2b_escalates(root2))
        self.assertIn('bantime.increment = true', agent.F2B_GROW_FIX)

    def test_an_address_banned_again_and_again_is_one_incident(self):
        store = agent.Store(os.path.join(tempfile.mkdtemp(), 'x.sqlite3'))
        mon = agent.Monitor.__new__(agent.Monitor)
        mon.store, mon.static, mon.status = store, {'cores': 2}, {}
        t = int(time.time() // 3600) * 3600 - 7200          # inside one UTC day is not needed: grouped per day
        day = int(t // 86400) * 86400
        for i, ip in enumerate(['202.165.25.8', '202.165.25.8', '202.165.25.8', '2.57.122.209']):
            store.run('INSERT INTO ssh (ts, kind, user, ip, method) VALUES (?,?,?,?,?)', (day + 60 + i * 60, 'ban', 'sshd', ip, ''))
        items = [r for r in mon.incidents(3)['items'] if r['kind'] == 'ban']
        titles = sorted(r['title'] for r in items)
        self.assertEqual(titles, ['fail2ban banned 2.57.122.209', 'fail2ban banned 202.165.25.8 3× — it keeps coming back'])
        three = [r for r in items if r.get('count') == 3][0]
        self.assertEqual(three['severity'], 'warning')
        self.assertIn('ufw insert 1 deny from 202.165.25.8', three['detail'])
        top = mon.security(48)
        self.assertEqual(top['bans_grow'], agent.f2b_escalates())


if __name__ == '__main__':
    unittest.main()


class CrashLoops(unittest.TestCase):
    """A container that exits every minute is one incident that counts, with what it said before stopping."""

    def make(self):
        mon = agent.Monitor.__new__(agent.Monitor)
        mon.store = agent.Store(os.path.join(tempfile.mkdtemp(), 'x.sqlite3'))
        mon.lock, mon.containers, mon.stopping, mon.unhealthy = __import__('threading').RLock(), {}, {}, set()
        mon.loops, mon.restart_loops, mon.static, mon.status = {}, {}, {'cores': 2}, {}
        mon.host, mon.probes, mon.oom_times, mon.alert_since = {}, {}, [], {}

        class FakeDocker:
            def logs(self, cid, tail=200, since=0, tty=False):
                return [{'t': '', 'stream': 'stdout', 'line': 'turn: set CHAT_TURN_SECRET in .env'}]
        mon.docker = FakeDocker()
        return mon

    def die(self, mon, t, code=1, cid='c' * 64):
        mon.on_event({'Action': 'die', 'Actor': {'ID': cid, 'Attributes': {'name': 'taptap-turn-1', 'exitCode': str(code)}},
                      'time': int(t), 'timeNano': int(t * 1e9)})

    def test_one_incident_per_loop_with_last_lines_and_an_alert(self):
        mon, t0 = self.make(), time.time() - 600
        for i in range(5):
            self.die(mon, t0 + i * 60)
        rows = mon.store.rows("SELECT * FROM incidents WHERE kind='crash'")
        self.assertEqual(len(rows), 1)
        self.assertIn('keeps stopping (exit 1): 5×', rows[0]['title'])
        self.assertIn('turn: set CHAT_TURN_SECRET in .env', rows[0]['detail'])
        self.assertEqual(rows[0]['severity'], 'critical')
        self.assertAlmostEqual(rows[0]['ts'], t0 + 240, places=0)       # moves up the timeline with the latest exit
        alerts = [a for a in mon.alerts() if a['key'] == 'loop:taptap-turn-1']
        self.assertEqual(len(alerts), 1)
        self.assertIn('CHAT_TURN_SECRET', alerts[0]['detail'])

    def test_container_memory_warning_leaves_out_the_file_cache(self):
        mon, MB = self.make(), 2 ** 20
        def ctr(cid, mem, cache, limit=768 * MB):
            held = mem - cache
            return {'id': cid, 'name': cid, 'state': 'running', 'metrics': {
                'mem': mem, 'mem_limit': limit, 'mem_pct': round(100.0 * mem / limit, 1), 'mem_cache': cache,
                'mem_held': held, 'mem_held_pct': round(100.0 * held / limit, 1)}}
        mon.containers = {'db': ctr('db', 721 * MB, 300 * MB),           # 94% counted, 55% its own: no warning
                          'web': ctr('web', 720 * MB, 5 * MB),            # 93% its own: warned
                          'live': ctr('live', 740 * MB, 40 * MB),         # warned, and told about its cache
                          'old': {'id': 'old', 'name': 'old', 'state': 'running',          # an older agent's numbers
                                  'metrics': {'mem': 700 * MB, 'mem_limit': 768 * MB, 'mem_pct': 91.1}}}
        keys = {a['key']: a for a in mon.alerts() if a['key'].startswith('ctrmem:')}
        self.assertEqual(set(keys), {'ctrmem:web', 'ctrmem:live', 'ctrmem:old'})
        self.assertEqual(keys['ctrmem:web']['detail'], '715 MB of 768 MB.')             # a few MB of cache: not worth a word
        self.assertIn('(+ 40 MB file cache, given back when needed)', keys['ctrmem:live']['detail'])
        self.assertEqual(keys['ctrmem:old']['detail'], '700 MB of 768 MB.')

    def test_a_new_loop_after_a_quiet_spell_is_a_new_incident(self):
        mon, t0 = self.make(), time.time() - 7200
        self.die(mon, t0)
        self.die(mon, t0 + 3600)
        self.assertEqual(len(mon.store.rows("SELECT * FROM incidents WHERE kind='crash'")), 2)

    def test_deliberate_stop_is_not_a_crash(self):
        mon, t = self.make(), time.time()
        mon.on_event({'Action': 'kill', 'Actor': {'ID': 'c' * 64, 'Attributes': {'name': 'x'}}, 'time': int(t), 'timeNano': int(t * 1e9)})
        self.die(mon, t + 1, code=143)
        self.assertEqual([r['kind'] for r in mon.store.rows('SELECT kind FROM incidents')], ['stop'])


class HostFiles(unittest.TestCase):
    def test_settings_are_copied_but_never_keys(self):
        root = tempfile.mkdtemp()
        write(root, 'etc/fail2ban/jail.local', '[sshd]\nenabled = true\n')
        write(root, 'etc/ssh/sshd_config.d/10-taptap.conf', 'PasswordAuthentication no\n')
        write(root, 'etc/nginx/sites-enabled/taptap', 'server { listen 443 ssl; }\n')
        write(root, 'etc/nginx/sites-enabled/privkey.pem', 'x')
        write(root, 'etc/nginx/conf.d/inline.conf', '-----BEGIN PRIVATE KEY-----\n')
        write(root, 'etc/shadow', 'root:$6$x')
        files = agent.host_files(root)
        self.assertEqual(sorted(files), ['etc/fail2ban/jail.local', 'etc/nginx/sites-enabled/taptap', 'etc/ssh/sshd_config.d/10-taptap.conf'])
