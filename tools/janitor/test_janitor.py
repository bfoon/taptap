"""Tests for the disk helper: python3 -m unittest tools/janitor/test_janitor.py"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
DAY = 86400


def load(env):
    with mock.patch.dict(os.environ, env):
        spec = importlib.util.spec_from_file_location('janitor_under_test', os.path.join(HERE, 'janitor.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


def write(path, size, age_days=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as fh:
        fh.write(b'x' * size)
    t = time.time() - age_days * DAY
    os.utime(path, (t, t))
    return path


ID1, ID2 = 'a' * 64, 'b' * 64
ANON_OLD, ANON_NEW, ANON_USED = '1' * 64, '2' * 64, '3' * 64


def sample_df(t):
    old, new = int(t - 30 * DAY), int(t - DAY / 2)
    return {
        'LayersSize': 9_000_000_000,
        'Images': [
            {'Id': 'sha256:' + 'd' * 64, 'RepoTags': ['<none>:<none>'], 'Size': 900, 'SharedSize': 100, 'Containers': 0, 'Created': old},
            {'Id': 'sha256:' + 'e' * 64, 'RepoTags': ['taptap-web:latest'], 'Size': 5000, 'SharedSize': 0, 'Containers': 2, 'Created': old},
            {'Id': 'sha256:' + 'f' * 64, 'RepoTags': ['coturn/coturn:4'], 'Size': 700, 'SharedSize': 0, 'Containers': 0, 'Created': old},
            {'Id': 'sha256:' + '9' * 64, 'RepoTags': ['fresh:1'], 'Size': 300, 'SharedSize': 0, 'Containers': 0, 'Created': new},
        ],
        'BuildCache': [
            {'ID': 'c1', 'Type': 'regular', 'Size': 4000, 'InUse': False, 'Shared': False, 'LastUsedAt': '2020-01-01T00:00:00Z'},
            {'ID': 'c2', 'Type': 'regular', 'Size': 50, 'InUse': True, 'Shared': False, 'LastUsedAt': '2020-01-01T00:00:00Z'},
            {'ID': 'c3', 'Type': 'regular', 'Size': 60, 'InUse': False, 'Shared': False,
             'LastUsedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t - 600))},
        ],
        'Containers': [
            {'Id': ID1, 'Names': ['/taptap-web-1'], 'State': 'running', 'SizeRw': 10, 'Created': old,
             'Labels': {'com.docker.compose.service': 'web', 'com.docker.compose.project': 'taptap'}},
            {'Id': ID2, 'Names': ['/taptap-turn-1'], 'State': 'exited', 'SizeRw': 20, 'Created': old,
             'Labels': {'com.docker.compose.service': 'turn', 'com.docker.compose.project': 'taptap'}},
            {'Id': 'c' * 64, 'Names': ['/test-run'], 'State': 'exited', 'SizeRw': 30, 'Created': old, 'Labels': {}},
            {'Id': '8' * 64, 'Names': ['/taptap-web-run-1'], 'State': 'exited', 'SizeRw': 40, 'Created': old,
             'Labels': {'com.docker.compose.service': 'web', 'com.docker.compose.oneoff': 'True'}},
        ],
        'Volumes': [
            {'Name': 'taptap_pgdata', 'Labels': {'com.docker.compose.volume': 'pgdata', 'com.docker.compose.project': 'taptap'},
             'UsageData': {'Size': 8_000, 'RefCount': 0}, 'CreatedAt': '2024-01-01T00:00:00Z'},
            {'Name': ANON_OLD, 'Labels': None, 'UsageData': {'Size': 500, 'RefCount': 0}, 'CreatedAt': '2024-01-01T00:00:00Z'},
            {'Name': ANON_NEW, 'Labels': None, 'UsageData': {'Size': 5, 'RefCount': 0},
             'CreatedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t - 3600))},
            {'Name': ANON_USED, 'Labels': None, 'UsageData': {'Size': 7, 'RefCount': 1}, 'CreatedAt': '2024-01-01T00:00:00Z'},
        ],
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        d = lambda *p: os.path.join(self.tmp, *p)    # noqa: E731
        for x in ('root', 'log', 'apt', 'core', 'ctr', 'data'):
            os.makedirs(d(x))
        self.J = load({'JANITOR_ROOT': d('root'), 'JANITOR_LOGS': d('log'), 'JANITOR_APT': d('apt'),
                       'JANITOR_COREDUMP': d('core'), 'JANITOR_CONTAINERS': d('ctr'), 'JANITOR_DATA': d('data'),
                       'DOCKER_SOCK': d('docker.sock'), 'JANITOR_LOG_MAX_MB': '1', 'JANITOR_JOURNAL_MB': '1',
                       'MONITOR_TOKEN': 'tok'})
        self.d = d
        test = self

        class FakeDocker(self.J.Docker):
            def __init__(self):
                super().__init__(d('docker.sock'))
                self.calls = []

            def available(self):
                return True

            def send(self, method, path, timeout=60):
                test.assertTrue(True)
                self.calls.append((method, path))
                if path == '/system/df':
                    return sample_df(time.time())
                if path.startswith('/build/prune'):
                    return {'CachesDeleted': ['c1'], 'SpaceReclaimed': 4000}
                if path.startswith('/images/prune'):
                    return {'ImagesDeleted': [{'Untagged': 'x:1'}, {'Deleted': 'sha256:' + 'd' * 64}], 'SpaceReclaimed': 800}
                if path.startswith('/containers/prune'):
                    return {'ContainersDeleted': ['c' * 64], 'SpaceReclaimed': 30}
                if method == 'DELETE':
                    return None
                return {}
        self.docker = FakeDocker()
        self.j = self.J.Janitor(self.docker)


class DockerOnlyWhatItNeeds(Base):
    def test_the_allow_list(self):
        dk = self.J.Docker(self.d('nope.sock'))
        for method, path in (('POST', '/containers/create'), ('POST', '/containers/abc/exec'), ('POST', '/containers/abc/start'),
                             ('DELETE', '/volumes/taptap_pgdata'), ('DELETE', '/containers/abc'), ('POST', '/images/create'),
                             ('POST', '/volumes/prune'), ('GET', '/containers/abc/archive?path=/etc')):
            with self.assertRaises(self.J.DockerRefused, msg=f'{method} {path}'):
                dk.call(method, path)
        for method, path in (('GET', '/system/df'), ('POST', '/build/prune?all=true'), ('DELETE', '/volumes/' + ANON_OLD)):
            dk.check(method, path)                  # allowed (not sent: no socket here)

    def test_what_docker_holds_and_what_each_clean_up_would_take(self):
        f = self.J.docker_facts(sample_df(time.time()))
        self.assertEqual(f['images'], 9_000_000_000)
        self.assertEqual([i['Id'][7:8] for i in f['dangling']], ['d'])
        self.assertEqual([i['RepoTags'] for i in f['unused']], [['coturn/coturn:4']])        # not the fresh one
        self.assertEqual([c['ID'] for c in f['cache_old']], ['c1'])
        self.assertEqual(sorted(c['Names'][0] for c in f['stopped']), ['/taptap-web-run-1', '/test-run'])   # never a service
        self.assertEqual([v['name'] for v in f['anonymous']], [ANON_OLD])                    # never named, new or used

    def test_docker_clean_ups_use_the_right_filters(self):
        res = self.j.clean('dangling-images', by='boss')
        self.assertEqual((res['freed'], res['by']), (800, 'boss'))
        self.assertEqual([i['name'] for i in res['items']], ['x:1', 'd' * 12])
        self.j.clean('build-cache')
        self.j.clean('stopped-containers')
        self.j.clean('anonymous-volumes')
        sent = [p for m, p in self.docker.calls if m != 'GET']
        import urllib.parse as up
        q = [dict(up.parse_qsl(up.urlparse(p).query)) for p in sent]
        self.assertEqual(json.loads(q[0]['filters']), {'dangling': ['true']})
        self.assertEqual((q[1]['all'], json.loads(q[1]['filters'])), ('true', {'until': ['24h']}))
        self.assertEqual(json.loads(q[2]['filters']), {'until': ['72h'], 'label!': ['com.docker.compose.project']})
        self.assertEqual(json.loads(q[3]['filters']), {'until': ['72h'], 'label': ['com.docker.compose.oneoff=True']})
        self.assertEqual(sent[4], '/volumes/' + ANON_OLD)
        self.assertEqual(len(self.j.history()), 4)


class Files(Base):
    def test_journal_keeps_the_active_file_and_stays_under_its_size(self):
        jd = self.d('log', 'journal', 'm1')
        write(os.path.join(jd, 'system.journal'), 600_000)
        write(os.path.join(jd, 'system@0001-a.journal'), 600_000, 20)
        write(os.path.join(jd, 'system@0002-b.journal'), 600_000, 10)
        write(os.path.join(jd, 'user-1000@0003-c.journal'), 10_000, 40)    # old: goes whatever the size
        res = self.j.clean('journal')
        left = sorted(os.listdir(jd))
        self.assertIn('system.journal', left)
        self.assertNotIn('user-1000@0003-c.journal', left)
        self.assertNotIn('system@0001-a.journal', left)
        self.assertGreater(res['freed'], 600_000)

    def test_container_logs_rotated_go_big_current_ones_are_emptied(self):
        cd = self.d('ctr', ID1)
        cur = write(os.path.join(cd, f'{ID1}-json.log'), 2 * 1024 * 1024)
        old = write(os.path.join(cd, f'{ID1}-json.log.1'), 1000)
        small = write(os.path.join(self.d('ctr', ID2), f'{ID2}-json.log'), 1000)
        write(os.path.join(cd, 'config.v2.json'), 50)
        plan = self.j.preview('container-logs')
        self.assertEqual(sorted(i['name'] for i in plan['items']), ['taptap-web-1 (current log)', 'taptap-web-1 (older log)'])
        self.j.clean('container-logs')
        self.assertEqual(os.path.getsize(cur), 0)
        self.assertFalse(os.path.exists(old))
        self.assertEqual(os.path.getsize(small), 1000)
        self.assertTrue(os.path.exists(os.path.join(cd, 'config.v2.json')))

    def test_old_rotated_logs_apt_and_crash_dumps(self):
        keep = [write(self.d('log', 'syslog'), 100, 30), write(self.d('log', 'syslog.1'), 100, 2),
                write(self.d('log', 'nginx', 'access.log'), 100, 30), write(self.d('apt', 'archives', 'lock'), 0),
                write(self.d('core', 'core.new.zst'), 100, 0)]
        gone = [write(self.d('log', 'syslog.2.gz'), 100, 9), write(self.d('log', 'nginx', 'access.log.3.gz'), 100, 9),
                write(self.d('log', 'dpkg.log-20261101'), 100, 30), write(self.d('apt', 'archives', 'x_1.0.deb'), 5000),
                write(self.d('apt', 'archives', 'partial', 'y.deb.FAILED'), 10), write(self.d('core', 'core.old.zst'), 100, 3)]
        for rid in ('old-logs', 'apt-cache', 'core-dumps'):
            self.j.clean(rid)
        self.assertTrue(all(os.path.exists(p) for p in keep))
        self.assertFalse(any(os.path.exists(p) for p in gone))

    def test_previews_change_nothing_and_show_no_paths(self):
        p = write(self.d('apt', 'archives', 'x_1.0.deb'), 5000)
        res = self.j.preview('apt-cache')
        self.assertEqual((res['count'], res['dry_run'], set(res['items'][0])), (1, True, {'name', 'size', 'note'}))
        self.assertTrue(os.path.exists(p))
        self.assertEqual(self.j.history(), [])


class AutoClean(Base):
    def test_runs_the_safe_ones_until_it_is_low_enough_then_waits_an_hour(self):
        write(self.d('apt', 'archives', 'x_1.0.deb'), 5000)
        pcts = iter([90] * 6 + [72] * 10)                  # (the tick, then before / after each, then the check)
        with mock.patch.object(self.J, 'worst_pct', lambda: next(pcts)):
            res = self.j.auto_tick(t=time.time())
        self.assertEqual([r for r, _f in res['done']], ['build-cache', 'dangling-images'])     # under 75: stops
        self.assertTrue(all(h['auto'] for h in self.j.history()))
        self.assertNotIn('unused-images', [h['recipe'] for h in self.j.history()])
        with mock.patch.object(self.J, 'worst_pct', lambda: 95):
            self.assertIsNone(self.j.auto_tick(t=time.time() + 60))                         # not twice in an hour

    def test_off_or_low_does_nothing_and_settings_keep_careful_ones_out(self):
        with mock.patch.object(self.J, 'worst_pct', lambda: 60):
            self.assertIsNone(self.j.auto_tick())
        s = self.j.save_settings({'enabled': False, 'at': 90, 'to': 95, 'recipes': ['journal', 'unused-images', 'nope']})
        self.assertEqual((s['enabled'], s['at'], s['to'], s['recipes']), (False, 90, 85, ['journal']))
        with mock.patch.object(self.J, 'worst_pct', lambda: 99):
            self.assertIsNone(self.j.auto_tick())


class Biggest(Base):
    def test_folders_by_size_docker_own_storage_marked(self):
        write(self.d('root', 'srv', 'big.bin'), 300_000)
        write(self.d('root', 'home', 'a', 'f'), 10_000)
        write(self.d('root', 'var', 'lib', 'docker', 'overlay2', 'l', 'x'), 999_999)
        write(self.d('root', 'var', 'lib', 'docker', 'containers', 'c', 'log'), 5_000)
        os.makedirs(self.d('root', 'proc', '1'))
        top = self.J.biggest('/')
        self.assertEqual([k['name'] for k in top['children']][:2], ['srv', 'home'])
        self.assertNotIn('proc', [k['name'] for k in top['children']])
        var = next(k for k in top['children'] if k['name'] == 'var')
        self.assertLess(var['size'], 999_999)                                          # Docker's images not walked
        dk = self.J.biggest('/var/lib/docker')
        self.assertTrue(next(k for k in dk['children'] if k['name'] == 'overlay2')['docker'])
        with self.assertRaises(FileNotFoundError):
            self.J.biggest('/../../etc/none')


class Http(Base):
    def setUp(self):
        super().setUp()
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), self.J.make_handler(self.j))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.base = f'http://127.0.0.1:{self.srv.server_address[1]}'

    def req(self, path, body=None, token='tok'):
        r = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                   headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_token_preview_by_default_and_unknown_recipes(self):
        self.assertEqual(self.req('/v1/disk', token='bad')[0], 401)
        code, d = self.req('/v1/disk')
        self.assertEqual(code, 200)
        self.assertIn('build-cache', [r['id'] for r in d['recipes']])
        self.assertEqual(next(r for r in d['recipes'] if r['id'] == 'build-cache')['size'], 4000)
        code, d = self.req('/v1/clean', {'recipe': 'build-cache'})
        self.assertEqual((code, d['dry_run']), (200, True))
        self.assertFalse([c for c in self.docker.calls if c[0] == 'POST'])
        self.assertEqual(self.req('/v1/clean', {'recipe': 'rm-rf'})[0], 400)
        code, d = self.req('/v1/clean', {'recipe': 'build-cache', 'dry_run': False, 'by': 'boss'})
        self.assertEqual((code, d['freed']), (200, 4000))


if __name__ == '__main__':
    unittest.main()
