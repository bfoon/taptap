"""Tests for the backup helper: python3 -m unittest tools/backup/test_service.py

The end-to-end test runs when PostgreSQL tools (pg_dump, pg_restore, psql 16) are on PATH and PGHOST/PGUSER/PGPASSWORD
reach a server with a superuser: it works on its own throwaway database, never on the one named in PGDATABASE."""
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import service  # noqa: E402


class Pure(unittest.TestCase):
    def test_env_secrets_are_fingerprinted_not_shown(self):
        out = service.mask_env('SECRET_KEY=abc\nPOSTGRES_PASSWORD=pw\nDEBUG=0\nexport API_TOKEN = t0k\nEMPTY_KEY=\n')
        self.assertNotIn('abc', out)
        self.assertNotIn('t0k', out)
        self.assertIn('DEBUG=0', out)
        self.assertIn('EMPTY_KEY=', out)
        self.assertRegex(out, r'SECRET_KEY=•+ \(fingerprint [0-9a-f]{6}\)')
        self.assertNotEqual(service.mask_env('SECRET_KEY=a'), service.mask_env('SECRET_KEY=b'), 'a change still shows')

    def test_names(self):
        self.assertTrue(service.NAME_RX.match('taptap-vps-20261130_143756-full.tar'))
        for bad in ('../x.tar', 'x.tar/../../etc', '.hidden.tar', 'x.zip', ''):
            self.assertFalse(service.NAME_RX.match(bad), bad)
        m = service.KEPT_RX.match('taptap_prev_20261130_143834')
        self.assertEqual((m.group('db'), m.group('why')), ('taptap', 'prev'))
        self.assertEqual(service.safe_label('vps taptap.network!'), 'vps-taptap-network')
        self.assertEqual(service.qident('a"b'), '"a""b"')
        self.assertEqual(service.qlit("it's"), "'it''s'")

    def test_readme_explains_a_manual_restore(self):
        text = service.readme({'server': 'vps', 'created_iso': '2026-11-30T14:00:00Z', 'kind': 'full', 'includes_env': True,
                               'database': {'name': 'taptap', 'size': 1 << 20, 'tables': [{}] * 3, 'version': '16.4'},
                               'code': {'branch': 'master', 'commit': 'abcdef1234567890'}, 'setup_files': ['.env']})
        for want in ('sha256sum -c SHA256SUMS', 'pg_restore --no-owner', 'git checkout abcdef123456', 'docker compose up -d db'):
            self.assertIn(want, text)

    def test_checksums_of_an_archive(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'taptap-x.tar')
        data = b'hello'
        import hashlib
        manifest = {'format': service.FORMAT, 'checksums': {'database.dump': hashlib.sha256(data).hexdigest()}}
        with tarfile.open(path, 'w:') as tar:
            for name, body in (('manifest.json', json.dumps(manifest).encode()), ('database.dump', data)):
                info = tarfile.TarInfo(name)
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
        self.assertEqual(service.read_manifest(path)['format'], service.FORMAT)
        self.assertTrue(service.Service.check_sums(path, manifest))
        manifest['checksums']['database.dump'] = '0' * 64
        self.assertFalse(service.Service.check_sums(path, manifest))

    def test_not_a_backup(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'x.tar')
        with tarfile.open(path, 'w:') as tar:
            info = tarfile.TarInfo('something.txt')
            info.size = 1
            tar.addfile(info, io.BytesIO(b'x'))
        with self.assertRaises(ValueError):
            service.read_manifest(path)

    def test_jobs_run_one_at_a_time_and_are_remembered(self):
        d = tempfile.mkdtemp()
        jobs = service.Jobs(os.path.join(d, 'jobs.json'))
        gate = __import__('threading').Event()

        def work(job):
            job.step('a')
            gate.wait(5)
            job.step('a', 'done', 'fine')
            return {'x': 1}
        j = jobs.start(service.Job('backup', 'One', [('a', 'A')]), work)
        with self.assertRaises(service.Busy):
            jobs.start(service.Job('backup', 'Two', [('a', 'A')]), work)
        gate.set()
        for _ in range(50):
            if j.state != 'running':
                break
            time.sleep(0.05)
        self.assertEqual((j.state, j.result, j.progress), ('done', {'x': 1}, 100.0))
        self.assertEqual(service.Jobs(os.path.join(d, 'jobs.json')).history[-1]['title'], 'One')


def _have_postgres():
    if not (shutil.which('pg_dump') and shutil.which('pg_restore') and shutil.which('psql') and os.getenv('PGHOST')):
        return False
    try:
        return service.psql('SELECT rolsuper FROM pg_roles WHERE rolname = current_user', db='postgres')[0][0] == 't'
    except Exception:
        return False


@unittest.skipUnless(_have_postgres(), 'needs PostgreSQL 16 client tools and a reachable server (PGHOST, PGUSER, PGPASSWORD)')
class EndToEnd(unittest.TestCase):
    """Backup → test restore → change data → restore (with a writer connected) → switch back → clean up."""

    def setUp(self):
        self.db = 'bktest_' + uuid.uuid4().hex[:8]
        self.old_db, self.old_dir, self.old_project = service.DB, service.BACKUP_DIR, service.PROJECT_DIR
        service.psql(f'CREATE DATABASE {self.db}', db='postgres')
        service.DB = self.db
        service.BACKUP_DIR = tempfile.mkdtemp()
        service.PROJECT_DIR = tempfile.mkdtemp()
        with open(os.path.join(service.PROJECT_DIR, '.env'), 'w') as fh:
            fh.write('SECRET_KEY=one\n')
        service.psql('CREATE TABLE core_voucher (id serial PRIMARY KEY, code text UNIQUE); '
                     'CREATE TABLE django_session (session_key varchar(40) PRIMARY KEY, session_data text, expire_date timestamptz); '
                     'CREATE TABLE django_migrations (id serial PRIMARY KEY, app text, name text, applied timestamptz); '
                     "INSERT INTO django_migrations (app, name, applied) VALUES ('core', '0001_initial', now()); "
                     "INSERT INTO core_voucher (code) SELECT 'V' || g FROM generate_series(1, 500) g", db=self.db)
        self.svc = service.Service()

    def tearDown(self):
        for d in [self.db] + [k['name'] for k in service.kept_databases()]:
            service.drop_database(d)
        service.DB, service.BACKUP_DIR, service.PROJECT_DIR = self.old_db, self.old_dir, self.old_project

    def wait(self, job):
        for _ in range(600):
            if job.state != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(job.state, 'done', job.error)
        return job.result

    def count(self):
        return int(service.psql('SELECT count(*) FROM core_voucher', db=self.db)[0][0])

    def test_round_trip(self):
        name = self.wait(self.svc.start_backup('database'))['backup']
        meta = service.read_meta(name)
        self.assertTrue(meta['verified'])
        rows = {t['table']: t['rows'] for t in meta['manifest']['database']['tables']}
        self.assertEqual(rows['core_voucher'], 500)

        tested = self.wait(self.svc.start_test(name))['tested']
        self.assertTrue(tested['ok'])
        self.assertEqual(service.kept_databases(), [], 'the scratch database is gone')

        service.psql("DELETE FROM core_voucher WHERE id <= 100; INSERT INTO django_session VALUES ('k1', 'data', now() + interval '1 day')",
                     db=self.db)
        a = self.svc.analyze(name)
        cmp = {t['table']: (t['backup'], t['now']) for t in a['tables']}
        self.assertEqual(cmp['core_voucher'], (500, 400))

        writer = subprocess.Popen(['psql', '-X', '-q', '-d', self.db, '-c',
                                   "DO $$ BEGIN FOR i IN 1..300 LOOP PERFORM count(*) FROM core_voucher; PERFORM pg_sleep(0.05); END LOOP; END $$;"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.5)
        with self.assertRaises(ValueError):
            self.svc.start_restore(name, confirm='wrong')
        r = self.wait(self.svc.start_restore(name, confirm=self.db))
        writer.wait(timeout=30)
        self.assertEqual(self.count(), 500, 'the data is back')
        self.assertEqual(r['sessions_kept'], 1, 'who was signed in stays signed in')
        self.assertTrue(r['safety_backup'].endswith('-before-restore.tar'))
        prev = r['previous_database']
        service.psql(f'ALTER DATABASE {prev} WITH ALLOW_CONNECTIONS true', db='postgres')
        self.assertEqual(int(service.psql('SELECT count(*) FROM core_voucher', db=prev)[0][0]), 400, 'the replaced data is kept')

        self.wait(self.svc.start_switch(prev, confirm=self.db))
        self.assertEqual(self.count(), 400, 'switch back undoes the restore')
        kept = [k['name'] for k in service.kept_databases()]
        self.assertEqual(len(kept), 1)
        self.svc.drop_kept(kept[0])
        self.assertEqual(service.kept_databases(), [])

    def test_setup_files_go_back_with_the_old_one_kept(self):
        name = self.wait(self.svc.start_backup('setup'))['backup']
        with open(os.path.join(service.PROJECT_DIR, '.env'), 'w') as fh:
            fh.write('SECRET_KEY=two\nNEW=1\n')
        a = self.svc.analyze(name)
        env = [s for s in a['setup'] if s['file'] == '.env'][0]
        self.assertFalse(env['same'])
        self.assertNotIn('two', env['diff'])
        r = self.wait(self.svc.start_restore(name, database=False, setup=['.env']))
        self.assertEqual(r['setup_restored'], ['.env'])
        with open(os.path.join(service.PROJECT_DIR, '.env')) as fh:
            self.assertEqual(fh.read(), 'SECRET_KEY=one\n')
        kept = [f for f in os.listdir(service.PROJECT_DIR) if f.startswith('.env.before-restore-')]
        self.assertEqual(len(kept), 1)


if __name__ == '__main__':
    unittest.main()
