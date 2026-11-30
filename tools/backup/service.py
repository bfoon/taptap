#!/usr/bin/env python3
"""TapTap backup helper — the engine behind Platform › Server › Backups.

Runs in its own container (built on postgres:16-alpine, so pg_dump / pg_restore match the database exactly) and
answers the web app on the internal Docker network only. Standard-library Python, nothing else.

A backup is ONE plain .tar file that any computer can open:

    manifest.json        what is inside: when, which server, database size, every table and its rows, migrations
    README-RESTORE.md    how to restore it by hand on a brand-new server (no TapTap needed)
    SHA256SUMS           checksums of every file below (sha256sum -c SHA256SUMS)
    database.dump        pg_dump custom format (compressed), the whole TapTap database
    setup/               .env, docker-compose files, Dockerfiles, entrypoint: how the containers are set up
    host/                reference copies of the server's own settings (nginx, fail2ban, earlyoom, ssh, swap, ufw)
    routers/             RouterOS backup files TapTap stored for your routers

Every backup is checked right after it is made (the archive is read back with pg_restore --list), and any backup can
be "test restored": loaded into a scratch database, its rows counted against the manifest, then thrown away.

A restore never overwrites the live database in place: the backup is loaded into a new database, checked, and then
the two are swapped by renaming (TapTap pauses for a second or two). The database it replaced is kept, so
"Switch back" undoes the restore in the same way. A safety backup of the current data is made first.

Nightly backups at BACKUP_HOUR (server time), keeping BACKUP_KEEP of them. With MONITOR_TOKEN set, every request but
/health needs "Authorization: Bearer <token>".
"""
from __future__ import annotations

import calendar
import collections
import difflib
import hashlib
import hmac
import io
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import tarfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = '1.0.0'
FORMAT = 'taptap-backup/1'
log = logging.getLogger('backup')

DB = os.getenv('PGDATABASE', 'taptap')
BACKUP_DIR = os.getenv('BACKUP_DIR', '/backups')
PROJECT_DIR = os.getenv('PROJECT_DIR', '/project')
ROUTER_DIR = os.getenv('ROUTER_BACKUP_DIR', '/router_backups')
LISTEN = os.getenv('BACKUP_LISTEN', '0.0.0.0:9200')
TOKEN = (os.getenv('BACKUP_TOKEN') or os.getenv('MONITOR_TOKEN') or '').strip()
MONITOR_URL = os.getenv('MONITOR_URL', 'http://monitor:9100').rstrip('/')
MONITOR_TOKEN = os.getenv('MONITOR_TOKEN', '').strip()
SERVER_NAME = os.getenv('SERVER_NAME', '').strip()


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return int(default)


BACKUP_HOUR = _int('BACKUP_HOUR', 3)            # -1: no nightly backup
BACKUP_KEEP = _int('BACKUP_KEEP', 7)            # nightly backups kept
SAFETY_KEEP = _int('BACKUP_SAFETY_KEEP', 3)     # automatic "before restore" backups kept
RESTORE_JOBS = max(1, _int('BACKUP_RESTORE_JOBS', 2))
EXACT_ROWS_UNDER = _int('BACKUP_EXACT_ROWS_UNDER', 2_000_000)
MAX_UPLOAD = _int('BACKUP_MAX_UPLOAD_MB', 20480) * 1024 * 1024

# How the containers are set up: copied into setup/ and offered back on restore (each file chosen separately).
SETUP_FILES = ['.env', 'docker-compose.yml', 'docker-compose.override.yml', 'docker-compose.tunnel.yml', 'Dockerfile',
               'Dockerfile.tunnel', 'entrypoint.sh', 'requirements.txt', 'tools/hostmon/Dockerfile', 'tools/backup/Dockerfile']
SECRET_KEY_RX = re.compile(r'(PASS|SECRET|TOKEN|KEY|PRIVATE|CREDENTIAL|DSN)', re.I)
NAME_RX = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.tar$')
KEPT_RX = re.compile(r'^(?P<db>.+)_(?P<why>prev|restore|test)_(?P<ts>\d{8}_\d{6})$')
FRIENDLY = {'core_voucher': 'Vouchers', 'core_business': 'Businesses', 'auth_user': 'Users', 'core_router': 'Routers',
            'core_vouchersale': 'Sales', 'core_subscription': 'Subscriptions', 'core_voucherplan': 'Plans',
            'core_voucherbatch': 'Batches', 'core_chatmessage': 'Chat messages', 'core_agent': 'Agents',
            'core_teammember': 'Team members', 'core_voucherevent': 'Voucher history', 'core_routerhotspotuser': 'Router users',
            'django_session': 'Sign-in sessions', 'core_expense': 'Expenses', 'core_cashcollection': 'Cash collections'}
KEY_TABLES = ['core_business', 'auth_user', 'core_router', 'core_voucher', 'core_vouchersale', 'core_subscription',
              'core_voucherplan', 'core_chatmessage']


def now():
    return time.time()


def stamp(t=None):
    return time.strftime('%Y%m%d_%H%M%S', time.gmtime(t or now()))


def iso(t=None):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t or now()))


def human(n):
    n = float(n or 0)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if abs(n) < 1024 or unit == 'TB':
            return f'{n:.0f} {unit}' if unit in ('B', 'KB') else f'{n:.1f} {unit}'
        n /= 1024
    return str(n)


def server_name():
    if SERVER_NAME:
        return SERVER_NAME
    try:
        return json.loads(_monitor('/v1/overview', timeout=3))['static']['hostname'] or socket.gethostname()
    except Exception:
        return socket.gethostname()


def safe_label(text):
    return re.sub(r'[^A-Za-z0-9-]+', '-', str(text or '')).strip('-')[:40] or 'server'


# ─────────────────────────────────────────── PostgreSQL ───────────────────────────────────────────

class PgError(RuntimeError):
    pass


def qident(name):
    return '"' + str(name).replace('"', '""') + '"'


def qlit(text):
    return "'" + str(text).replace("'", "''") + "'"


def psql(sql, db=None, timeout=600):
    """Run SQL with psql; returns rows as lists of strings (tab-separated output)."""
    p = subprocess.run(['psql', '-X', '-q', '-v', 'ON_ERROR_STOP=1', '-At', '-F', '\t', '-d', db or DB, '-c', sql],
                       capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise PgError((p.stderr or p.stdout).strip()[:600])
    return [line.split('\t') for line in p.stdout.splitlines() if line != '']


def db_exists(name):
    return bool(psql(f'SELECT 1 FROM pg_database WHERE datname = {qlit(name)}', db='postgres'))


class Session:
    """One psql connection kept open, for queries inside one transaction (the snapshot pg_dump copies)."""

    def __init__(self, db=None):
        self.p = subprocess.Popen(['psql', '-X', '-q', '-At', '-F', '\t', '-v', 'ON_ERROR_STOP=1', '-d', db or DB],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)

    def query(self, sql):
        marker = 'END-' + uuid.uuid4().hex
        self.p.stdin.write(sql.strip().rstrip(';') + ';\n\\echo ' + marker + '\n')
        self.p.stdin.flush()
        rows = []
        for line in self.p.stdout:
            line = line.rstrip('\n')
            if line == marker:
                return rows
            if line != '':
                rows.append(line.split('\t'))
        raise PgError((self.p.stderr.read() or 'psql stopped').strip()[:600])

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=30)
        except Exception:
            self.p.kill()


def db_facts(db=None, exact=True, query=None):
    """Size, version, every table with its rows, and the newest migration per app. With ``query`` (a Session's), the
    counts come from that session's transaction — the same snapshot pg_dump copies, so they match the dump exactly."""
    db = db or DB
    q = query or (lambda sql: psql(sql, db=db, timeout=300))
    size = int(q('SELECT pg_database_size(current_database())')[0][0])
    version = q('SHOW server_version')[0][0]
    tables = []
    for name, est in q("SELECT relname, n_live_tup FROM pg_stat_user_tables WHERE schemaname = 'public' ORDER BY relname"):
        tables.append({'table': name, 'rows': int(est or 0), 'exact': False})
    if exact and tables:
        small = [t for t in tables if t['rows'] < EXACT_ROWS_UNDER]
        for i in range(0, len(small), 60):
            part = small[i:i + 60]
            sql = ' UNION ALL '.join(f"SELECT {qlit(t['table'])}, count(*) FROM public.{qident(t['table'])}" for t in part)
            counts = dict(q(sql))
            for t in part:
                t['rows'], t['exact'] = int(counts.get(t['table'], 0)), True
    migrations = {}
    if any(t['table'] == 'django_migrations' for t in tables):
        for app, last, n in q('SELECT app, max(name), count(*) FROM django_migrations GROUP BY app'):
            migrations[app] = {'last': last, 'count': int(n)}
    return {'name': db, 'size': size, 'version': version, 'tables': tables, 'migrations': migrations,
            'rows': sum(t['rows'] for t in tables)}


def kept_databases():
    out = []
    for name, size, allow in psql("SELECT datname, pg_database_size(datname), datallowconn FROM pg_database "
                                  f"WHERE datname LIKE {qlit(DB.replace('_', chr(92) + '_') + chr(92) + '_%')} ORDER BY datname",
                                  db='postgres'):
        m = KEPT_RX.match(name)
        if not m or m.group('db') != DB:
            continue
        ts = calendar.timegm(time.strptime(m.group('ts'), '%Y%m%d_%H%M%S'))
        out.append({'name': name, 'size': int(size), 'kind': m.group('why'), 'at': ts, 'connectable': allow == 't'})
    return out


def terminate(name):
    psql(f'SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = {qlit(name)} AND pid <> pg_backend_pid()',
         db='postgres')


def swap(live, incoming, keep_as):
    """Make database `incoming` the live one: block and end connections to `live`, rename it to `keep_as`, rename
    `incoming` to `live`. The apps reconnect by themselves (a second or two of errors at most)."""
    for n in (live, incoming, keep_as):
        if not re.fullmatch(r'[A-Za-z0-9_]+', n):
            raise PgError(f'unsafe database name {n!r}')
    if db_exists(keep_as):
        raise PgError(f'{keep_as} already exists')
    psql(f'ALTER DATABASE {qident(live)} WITH ALLOW_CONNECTIONS false', db='postgres')
    renamed = False
    try:
        for _ in range(40):
            terminate(live)
            terminate(incoming)
            left = psql(f'SELECT count(*) FROM pg_stat_activity WHERE datname IN ({qlit(live)}, {qlit(incoming)}) '
                        'AND pid <> pg_backend_pid()', db='postgres')
            if int(left[0][0]) == 0:
                break
            time.sleep(0.25)
        psql(f'ALTER DATABASE {qident(live)} RENAME TO {qident(keep_as)}', db='postgres')
        renamed = True
        psql(f'ALTER DATABASE {qident(incoming)} RENAME TO {qident(live)}', db='postgres')
        psql(f'ALTER DATABASE {qident(live)} WITH ALLOW_CONNECTIONS true', db='postgres')
    except Exception:
        # put things back as they were
        try:
            if renamed and not db_exists(live):
                psql(f'ALTER DATABASE {qident(keep_as)} RENAME TO {qident(live)}', db='postgres')
            psql(f'ALTER DATABASE {qident(live)} WITH ALLOW_CONNECTIONS true', db='postgres')
        except Exception:
            log.exception('swap rollback')
        raise


def create_like_live(name):
    enc, collate, ctype = psql(f'SELECT pg_encoding_to_char(encoding), datcollate, datctype FROM pg_database '
                               f'WHERE datname = {qlit(DB)}', db='postgres')[0]
    psql(f'CREATE DATABASE {qident(name)} TEMPLATE template0 ENCODING {qlit(enc)} LC_COLLATE {qlit(collate)} '
         f'LC_CTYPE {qlit(ctype)}', db='postgres')


def drop_database(name):
    psql(f'DROP DATABASE IF EXISTS {qident(name)} WITH (FORCE)', db='postgres', timeout=600)


# ─────────────────────────────────────────── jobs ───────────────────────────────────────────

class Busy(RuntimeError):
    pass


class Job:
    def __init__(self, kind, title, steps):
        self.id = uuid.uuid4().hex[:12]
        self.kind, self.title = kind, title
        self.steps = [{'key': k, 'label': label, 'state': 'waiting', 'detail': ''} for k, label in steps]
        self.state, self.progress, self.detail, self.error = 'running', 0.0, '', ''
        self.started, self.finished, self.result = now(), None, {}
        self.log = collections.deque(maxlen=300)

    def step(self, key, state='running', detail=''):
        for s in self.steps:
            if s['key'] == key:
                s['state'] = state
                if detail:
                    s['detail'] = detail
            elif state == 'running' and s['state'] == 'running':
                s['state'] = 'done'
        if detail:
            self.detail = detail
        self.note(f'{key}: {state} {detail}'.strip())
        done = sum(1 for s in self.steps if s['state'] in ('done', 'skipped'))
        self.progress = max(self.progress, round(100.0 * done / max(1, len(self.steps)), 1))

    def sub(self, fraction, detail=''):
        """Progress inside the running step."""
        idx = next((i for i, s in enumerate(self.steps) if s['state'] == 'running'), None)
        if idx is not None:
            base = 100.0 * idx / len(self.steps)
            self.progress = round(min(99.0, base + 100.0 / len(self.steps) * max(0.0, min(1.0, fraction))), 1)
        if detail:
            self.detail = detail
            for s in self.steps:
                if s['state'] == 'running':
                    s['detail'] = detail

    def note(self, text):
        self.log.append(f'{time.strftime("%H:%M:%S", time.gmtime())} {text}')

    def as_dict(self):
        return {'id': self.id, 'kind': self.kind, 'title': self.title, 'steps': self.steps, 'state': self.state,
                'progress': self.progress, 'detail': self.detail, 'error': self.error, 'started': self.started,
                'finished': self.finished, 'result': self.result, 'log': list(self.log)[-80:],
                'elapsed': (self.finished or now()) - self.started}


class Jobs:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.current = None
        self.history = []
        try:
            with open(path) as fh:
                self.history = json.load(fh)[-30:]
        except (OSError, ValueError):
            self.history = []

    def start(self, job, fn, *args):
        with self.lock:
            if self.current and self.current.state == 'running':
                raise Busy(f'Another job is running: {self.current.title}')
            self.current = job

        def run():
            try:
                job.result = fn(job, *args) or {}
                job.state = 'done'
                for s in job.steps:
                    if s['state'] in ('running', 'waiting'):
                        s['state'] = 'done' if s['state'] == 'running' else 'skipped'
                job.progress = 100.0
            except Exception as exc:
                log.exception('job %s', job.title)
                job.state, job.error = 'failed', str(exc)[:800]
                for s in job.steps:
                    if s['state'] == 'running':
                        s['state'] = 'failed'
                job.note(f'failed: {exc}')
            finally:
                job.finished = now()
                self.remember(job)
        threading.Thread(target=run, name=f'job-{job.id}', daemon=True).start()
        return job

    def remember(self, job):
        with self.lock:
            self.history = [h for h in self.history if h['id'] != job.id] + [job.as_dict()]
            self.history = self.history[-30:]
            try:
                tmp = self.path + '.tmp'
                with open(tmp, 'w') as fh:
                    json.dump(self.history, fh)
                os.replace(tmp, self.path)
            except OSError:
                pass

    def get(self, job_id):
        if self.current and self.current.id == job_id:
            return self.current.as_dict()
        return next((h for h in self.history if h['id'] == job_id), None)

    def busy(self):
        return bool(self.current and self.current.state == 'running')


# ─────────────────────────────────────────── archive helpers ───────────────────────────────────────────

class HashingWriter(io.RawIOBase):
    def __init__(self, fh):
        self.fh, self.h, self.n = fh, hashlib.sha256(), 0

    def writable(self):
        return True

    def tell(self):
        return self.n

    def write(self, b):
        self.h.update(b)
        self.n += len(b)
        return self.fh.write(b)


def sha256_file(path, job=None, label=''):
    h, total, done = hashlib.sha256(), os.path.getsize(path), 0
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
            done += len(chunk)
            if job and total:
                job.sub(done / total, f'{label} {human(done)} of {human(total)}')
    return h.hexdigest()


def meta_path(name):
    return os.path.join(BACKUP_DIR, name + '.json')


def read_meta(name):
    try:
        with open(meta_path(name)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write_meta(name, meta):
    tmp = meta_path(name) + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(meta, fh)
    os.replace(tmp, meta_path(name))


def read_manifest(path):
    with tarfile.open(path, 'r:') as tar:
        try:
            m = tar.extractfile('manifest.json')
        except KeyError:
            raise ValueError('Not a TapTap backup: it has no manifest.json')
        manifest = json.loads(m.read().decode('utf-8'))
    if manifest.get('format') != FORMAT:
        raise ValueError(f'Unknown backup format {manifest.get("format")!r}')
    return manifest


def mask_env(text):
    """A .env with every secret value replaced by a short fingerprint: a diff still shows that it changed."""
    out = []
    for line in text.splitlines():
        m = re.match(r'^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*)$', line)
        if m and SECRET_KEY_RX.search(m.group(2)) and m.group(4).strip():
            fp = hashlib.sha256(m.group(4).strip().encode()).hexdigest()[:6]
            line = f'{m.group(1)}{m.group(2)}{m.group(3)}•••••• (fingerprint {fp})'
        out.append(line)
    return '\n'.join(out)


def _text(path):
    with open(path, encoding='utf-8', errors='replace') as fh:
        return fh.read()


def git_version(project=None):
    project = project or PROJECT_DIR
    try:
        head = _text(os.path.join(project, '.git', 'HEAD')).strip()
        if head.startswith('ref: '):
            ref = head[5:]
            path = os.path.join(project, '.git', ref)
            if os.path.exists(path):
                return {'branch': ref.rsplit('/', 1)[-1], 'commit': _text(path).strip()[:40]}
            for line in _text(os.path.join(project, '.git', 'packed-refs')).splitlines():
                if line.strip().endswith(ref):
                    return {'branch': ref.rsplit('/', 1)[-1], 'commit': line.split()[0][:40]}
            return {'branch': ref.rsplit('/', 1)[-1], 'commit': ''}
        return {'branch': '', 'commit': head[:40]}
    except OSError:
        return {}


def _monitor(path, timeout=10):
    headers = {'Authorization': f'Bearer {MONITOR_TOKEN}'} if MONITOR_TOKEN else {}
    with urllib.request.urlopen(urllib.request.Request(MONITOR_URL + path, headers=headers), timeout=timeout) as r:
        return r.read()


def readme(manifest):
    db = manifest.get('database') or {}
    code = manifest.get('code') or {}
    setup = ', '.join(manifest.get('setup_files') or []) or 'none'
    return f"""# TapTap backup — {manifest.get('server')} · {manifest.get('created_iso')}

Kind: {manifest.get('kind')}. Database `{db.get('name', '–')}`: {human(db.get('size', 0))}, {len(db.get('tables', []))} tables,
PostgreSQL {db.get('version', '–')}. TapTap code: {code.get('branch', '?')} {code.get('commit', '?')[:12]}.
Setup files: {setup}.

## Check the archive

    mkdir /tmp/restore && tar -xf THIS-FILE.tar -C /tmp/restore
    cd /tmp/restore && sha256sum -c SHA256SUMS

## Easiest: restore from TapTap

Platform › Server › Backups › Restore from file… → choose this file. TapTap shows what would change, makes a safety
backup, loads the data into a new database, and keeps the old one so you can switch back.

## By hand, on a brand-new server (TapTap not running)

1. Install Docker:  `curl -fsSL https://get.docker.com | sh`
2. Get the code:    `git clone https://github.com/bfoon/taptap /opt/taptap` (then `git checkout {code.get('commit', '')[:12] or '<commit>'}`
   for exactly the version that made this backup)
3. Put the setup back:  `cp -a /tmp/restore/setup/. /opt/taptap/`
4. Start only the database:  `cd /opt/taptap && docker compose up -d db && sleep 15`
5. Load the data:
       docker compose exec -T db sh -c 'pg_restore --no-owner --no-privileges --clean --if-exists \\
           -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < /tmp/restore/database.dump
6. Start everything:  `docker compose up -d --build`
7. Router backups:  `docker compose cp /tmp/restore/routers/. web:/app/router_backups/` (if the folder exists)

`host/` holds copies of the old server's own settings (nginx, fail2ban, earlyoom, ssh, swap, firewall) for
reference — compare before copying anything into /etc. To harden a new server: `sh tools/server-hardening.sh`.

This file contains your .env (passwords and keys) and all customer data{' (the .env was left out of this one)' if not manifest.get('includes_env') else ''}. Keep it somewhere safe.
"""


# ─────────────────────────────────────────── the service ───────────────────────────────────────────

class Service:
    def __init__(self):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        for sub in ('work', 'uploads'):
            os.makedirs(os.path.join(BACKUP_DIR, sub), exist_ok=True)
        self.jobs = Jobs(os.path.join(BACKUP_DIR, '.jobs.json'))
        self.db_cache = (0, None)

    # ───────── listing ─────────
    def backups(self):
        out = []
        for fn in sorted(os.listdir(BACKUP_DIR), reverse=True):
            if not NAME_RX.match(fn):
                continue
            path = os.path.join(BACKUP_DIR, fn)
            meta = read_meta(fn)
            if meta is None:
                try:
                    meta = {'manifest': read_manifest(path), 'origin': 'found'}
                    write_meta(fn, meta)
                except Exception as exc:
                    meta = {'manifest': {}, 'origin': 'found', 'problem': str(exc)[:200]}
            m = meta.get('manifest') or {}
            db = m.get('database') or {}
            key = {t['table']: t['rows'] for t in db.get('tables', []) if t['table'] in KEY_TABLES}
            out.append({'name': fn, 'size': os.path.getsize(path), 'created': m.get('created', os.path.getmtime(path)),
                        'kind': m.get('kind', '?'), 'origin': meta.get('origin', 'created'), 'auto': meta.get('auto', False),
                        'label': m.get('label', ''), 'server': m.get('server', ''), 'verified': meta.get('verified'),
                        'tested': meta.get('tested'), 'downloads': meta.get('downloads', []), 'problem': meta.get('problem', ''),
                        'db_size': db.get('size'), 'tables': len(db.get('tables', [])), 'rows': db.get('rows'),
                        'key_rows': key, 'setup_files': m.get('setup_files', []), 'host_files': len(m.get('host_files', [])),
                        'router_files': m.get('router_files', 0), 'includes_env': m.get('includes_env', False),
                        'code': m.get('code', {}), 'took': meta.get('took')})
        out.sort(key=lambda b: b['created'], reverse=True)
        return out

    def status(self):
        t = now()
        cached_at, facts = self.db_cache
        if facts is None or t - cached_at > 60:
            try:
                facts = db_facts(exact=False)
                facts = {k: facts[k] for k in ('name', 'size', 'version', 'rows')} | {'tables': len(facts['tables']),
                                                                                         'migrations': facts['migrations'].get('core', {})}
                self.db_cache = (t, facts)
            except Exception as exc:
                facts = {'name': DB, 'error': str(exc)[:300]}
        try:
            kept = kept_databases()
        except Exception:
            kept = []
        du = shutil.disk_usage(BACKUP_DIR)
        backups = self.backups()
        used = sum(b['size'] for b in backups)
        nxt = None
        if BACKUP_HOUR >= 0:
            lt = time.localtime(t)
            nxt = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, BACKUP_HOUR, 0, 0, 0, 0, -1))
            if nxt <= t:
                nxt += 86400
        current = self.jobs.current.as_dict() if self.jobs.current else None
        return {'ok': True, 't': t, 'version': VERSION, 'server': server_name(), 'database': facts, 'backups': backups,
                'kept_databases': kept, 'job': current, 'jobs': self.jobs.history[-10:],
                'schedule': {'hour': BACKUP_HOUR, 'keep': BACKUP_KEEP, 'next': nxt, 'tz': time.strftime('%Z')},
                'disk': {'free': du.free, 'total': du.total, 'used_by_backups': used},
                'can_restore_setup': os.access(PROJECT_DIR, os.W_OK), 'router_dir': os.path.isdir(ROUTER_DIR)}

    # ───────── making a backup ─────────
    def start_backup(self, kind='full', include_env=True, label='', auto=False, origin='created'):
        if kind not in ('full', 'database', 'setup'):
            raise ValueError('kind must be full, database or setup')
        steps = [('check', 'Checking space')]
        if kind in ('full', 'database'):
            steps += [('facts', 'Counting every table'), ('dump', 'Copying the database'), ('verify', 'Reading the copy back')]
        if kind in ('full', 'setup'):
            steps += [('setup', 'Collecting the server setup')]
        if kind == 'full':
            steps += [('routers', 'Adding router backups')]
        steps += [('pack', 'Packing one file')]
        title = {'full': 'Full backup', 'database': 'Database backup', 'setup': 'Setup backup'}[kind]
        if auto:
            title = 'Nightly backup'
        job = Job('backup', title, steps)
        return self.jobs.start(job, self._backup, kind, include_env, label, auto, origin)

    def _backup(self, job, kind, include_env, label, auto, origin):
        name = self.make_backup(job, kind, include_env, label, auto, origin)
        if auto:
            self.prune('auto', BACKUP_KEEP)
        return {'backup': name}

    def make_backup(self, job, kind, include_env=True, label='', auto=False, origin='created'):
        t0 = now()
        server = server_name()
        name = f'taptap-{safe_label(server)}-{stamp(t0)}-{"before-restore" if origin == "safety" else kind}.tar'
        work = os.path.join(BACKUP_DIR, 'work', name[:-4])
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        try:
            job.step('check')
            facts = None
            need = 50 * 1024 * 1024
            if kind in ('full', 'database'):
                size = int(psql('SELECT pg_database_size(current_database())')[0][0])
                need += size // 2
            free = shutil.disk_usage(BACKUP_DIR).free
            if free < need:
                raise RuntimeError(f'Not enough disk space: {human(free)} free, about {human(need)} needed. '
                                   'Delete old backups or kept databases first.')
            job.step('check', 'done', f'{human(free)} free')
            manifest = {'format': FORMAT, 'kind': kind, 'created': t0, 'created_iso': iso(t0), 'server': server, 'label': label[:120],
                        'agent': VERSION, 'code': git_version(), 'includes_env': False, 'setup_files': [], 'host_files': [],
                        'router_files': 0, 'docker': [], 'checksums': {}}
            members = []          # (arcname, path)
            if kind in ('full', 'database'):
                job.step('facts')
                # One read-only transaction: its snapshot is counted here and handed to pg_dump, so the row counts in
                # the manifest are exactly what the dump holds, while TapTap keeps writing.
                sess = Session(DB)
                try:
                    sess.query('BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    snapshot = sess.query('SELECT pg_export_snapshot()')[0][0]
                    sess.query('SET LOCAL statement_timeout = 600000')
                    facts = db_facts(DB, query=sess.query)
                    manifest['database'] = facts
                    job.step('facts', 'done', f'{len(facts["tables"])} tables · {facts["rows"]:,} rows · {human(facts["size"])}')
                    job.step('dump')
                    dump = os.path.join(work, 'database.dump')
                    self._pg_dump(job, dump, len(facts['tables']), snapshot)
                    sess.query('COMMIT')
                finally:
                    sess.close()
                job.step('dump', 'done', human(os.path.getsize(dump)))
                job.step('verify')
                listed = subprocess.run(['pg_restore', '--list', dump], capture_output=True, text=True, timeout=600)
                if listed.returncode != 0:
                    raise RuntimeError('The copy cannot be read back: ' + listed.stderr.strip()[:300])
                data_items = sum(1 for line in listed.stdout.splitlines() if ' TABLE DATA ' in line)
                manifest['database']['archive_items'] = data_items
                manifest['checksums']['database.dump'] = sha256_file(dump, job, 'Checksum')
                job.step('verify', 'done', f'{data_items} tables readable')
                members.append(('database.dump', dump))
            if kind in ('full', 'setup'):
                job.step('setup')
                files = self._collect_setup(work, include_env)
                manifest['setup_files'] = [a for a, _ in files]
                manifest['includes_env'] = 'setup/.env' in [a for a, _ in files]
                manifest['setup_files'] = [a[len('setup/'):] for a, _ in files]
                members += files
                host, docker = self._collect_host(work)
                manifest['host_files'] = [a[len('host/'):] for a, _ in host]
                manifest['docker'] = docker
                members += host
                job.step('setup', 'done', f'{len(files)} setup files · {len(host)} host files · {len(docker)} containers')
            if kind == 'full':
                job.step('routers')
                n = 0
                if os.path.isdir(ROUTER_DIR):
                    for dirpath, _, fns in os.walk(ROUTER_DIR):
                        for fn in fns:
                            path = os.path.join(dirpath, fn)
                            members.append(('routers/' + os.path.relpath(path, ROUTER_DIR), path))
                            n += 1
                manifest['router_files'] = n
                job.step('routers', 'done', f'{n} files' if os.path.isdir(ROUTER_DIR) else 'folder not mounted')
            job.step('pack')
            for arc, path in members:
                if arc not in manifest['checksums']:
                    manifest['checksums'][arc] = sha256_file(path)
            sums = ''.join(f'{h}  {a}\n' for a, h in sorted(manifest['checksums'].items()))
            dest = os.path.join(BACKUP_DIR, name)
            tmp = dest + '.partial'
            total = sum(os.path.getsize(p) for _, p in members) or 1
            with open(tmp, 'wb') as raw:
                hw = HashingWriter(raw)
                with tarfile.open(fileobj=hw, mode='w:', format=tarfile.PAX_FORMAT) as tar:
                    for arc, data in (('manifest.json', json.dumps(manifest, indent=1).encode()),
                                      ('README-RESTORE.md', readme(manifest).encode()), ('SHA256SUMS', sums.encode())):
                        info = tarfile.TarInfo(arc)
                        info.size, info.mtime, info.mode = len(data), int(t0), 0o600
                        tar.addfile(info, io.BytesIO(data))
                    done = 0
                    for arc, path in members:
                        info = tar.gettarinfo(path, arcname=arc)
                        info.uid = info.gid = 0
                        info.uname = info.gname = 'root'
                        with open(path, 'rb') as fh:
                            tar.addfile(info, fh)
                        done += info.size
                        job.sub(done / total, f'{human(done)} of {human(total)}')
            os.replace(tmp, dest)
            took = round(now() - t0, 1)
            write_meta(name, {'manifest': manifest, 'origin': origin, 'auto': auto, 'verified': kind == 'setup' or bool(
                manifest.get('database', {}).get('archive_items')), 'sha256': hw.h.hexdigest(), 'took': took, 'downloads': []})
            job.step('pack', 'done', f'{name} · {human(os.path.getsize(dest))}')
            job.note(f'saved {name} in {took} s')
            return name
        finally:
            shutil.rmtree(work, ignore_errors=True)
            for fn in os.listdir(BACKUP_DIR):
                if fn.endswith('.partial') and fn.startswith(name):
                    os.unlink(os.path.join(BACKUP_DIR, fn))

    def _pg_dump(self, job, dest, tables, snapshot=None):
        args = ['pg_dump', '-Fc', '-Z', '6', '--verbose', '-f', dest] + (['--snapshot', snapshot] if snapshot else []) + [DB]
        p = subprocess.Popen(args, stderr=subprocess.PIPE, text=True)
        done = 0
        errors = []
        for line in p.stderr:
            line = line.strip()
            m = re.search(r'dumping contents of table "(?:public\.)?([^"]+)"', line)
            if m:
                done += 1
                job.sub(done / max(1, tables), f'{done} of {tables} tables · {m.group(1)}')
            elif 'error' in line.lower():
                errors.append(line)
        p.stderr.close()
        if p.wait() != 0:
            raise RuntimeError('pg_dump failed: ' + ' '.join(errors)[-400:])

    def _collect_setup(self, work, include_env):
        out = []
        for rel in SETUP_FILES:
            if rel == '.env' and not include_env:
                continue
            path = os.path.join(PROJECT_DIR, rel)
            if os.path.isfile(path):
                out.append(('setup/' + rel, path))
        return out

    def _collect_host(self, work):
        host, docker = [], []
        try:
            files = json.loads(_monitor('/v1/hostfiles', timeout=20)).get('files', {})
            base = os.path.join(work, 'host')
            for rel, content in files.items():
                rel = rel.lstrip('/')
                if '..' in rel.split('/'):
                    continue
                path = os.path.join(base, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w', encoding='utf-8') as fh:
                    fh.write(content)
                host.append(('host/' + rel, path))
        except Exception as exc:
            log.info('host files from the monitor: %s', exc)
        try:
            ov = json.loads(_monitor('/v1/overview', timeout=10))
            docker = [{k: c.get(k) for k in ('name', 'service', 'image', 'state', 'mem_limit', 'restart_policy', 'restart_count')}
                      for c in ov.get('containers', [])]
            path = os.path.join(work, 'docker-containers.json')
            with open(path, 'w') as fh:
                json.dump(docker, fh, indent=1)
            host.append(('host/docker-containers.json', path))
        except Exception as exc:
            log.info('containers from the monitor: %s', exc)
        return host, docker

    def prune(self, which, keep):
        items = [b for b in self.backups() if (which == 'auto' and b['auto']) or (which == 'safety' and b['origin'] == 'safety')]
        for b in items[keep:]:
            self.delete(b['name'])

    def delete(self, name):
        if not NAME_RX.match(name):
            raise ValueError('bad name')
        for p in (os.path.join(BACKUP_DIR, name), meta_path(name)):
            if os.path.exists(p):
                os.unlink(p)

    def note_download(self, name):
        meta = read_meta(name) or {}
        meta.setdefault('downloads', []).append(now())
        meta['downloads'] = meta['downloads'][-20:]
        write_meta(name, meta)

    # ───────── what a restore would change ─────────
    def analyze(self, name):
        path = self._path(name)
        manifest = read_manifest(path)
        bdb = manifest.get('database') or {}
        out = {'name': name, 'manifest': {k: v for k, v in manifest.items() if k not in ('checksums',)}, 'size': os.path.getsize(path),
               'tables': [], 'migrations': [], 'setup': [], 'warnings': []}
        if bdb:
            try:
                cur = db_facts()
                now_rows = {t['table']: t for t in cur['tables']}
                for t in bdb.get('tables', []):
                    c = now_rows.get(t['table'])
                    out['tables'].append({'table': t['table'], 'label': FRIENDLY.get(t['table'], ''), 'backup': t['rows'],
                                          'now': c['rows'] if c else None, 'exact': t['exact'] and bool(c and c['exact']),
                                          'key': t['table'] in KEY_TABLES})
                only_now = [t['table'] for t in cur['tables'] if t['table'] not in {x['table'] for x in bdb.get('tables', [])}]
                out['tables_only_now'] = only_now
                for app in sorted(set(cur['migrations']) | set(bdb.get('migrations', {}))):
                    b, c = bdb.get('migrations', {}).get(app), cur['migrations'].get(app)
                    state = 'same' if b and c and b['last'] == c['last'] else ('older' if (b and c and b['last'] < c['last']) or (c and not b)
                                                                              else 'newer')
                    out['migrations'].append({'app': app, 'backup': b and b['last'], 'now': c and c['last'], 'state': state})
                if any(m['state'] == 'older' for m in out['migrations']):
                    out['warnings'].append('This backup is from an older TapTap version. After restoring, restart the web container '
                                           '(docker compose restart web): it brings the database up to date by itself.')
                if any(m['state'] == 'newer' for m in out['migrations']):
                    out['warnings'].append('This backup was made by a NEWER TapTap than the one running. Update the code first '
                                           '(git pull, docker compose up -d --build), then restore.')
                out['database_now'] = {'size': cur['size'], 'rows': cur['rows'], 'tables': len(cur['tables'])}
                need = int(bdb.get('size', 0) * 1.3) + out['size']
                free = shutil.disk_usage(BACKUP_DIR).free
                out['space'] = {'free': free, 'need': need, 'ok': free > need}
                if free <= need:
                    out['warnings'].append(f'Only {human(free)} free; restoring needs about {human(need)}. Delete old backups '
                                           'or kept databases first.')
            except Exception as exc:
                out['warnings'].append(f'Could not read the current database to compare: {exc}')
        if manifest.get('setup_files'):
            with tarfile.open(path, 'r:') as tar:
                for rel in manifest['setup_files']:
                    try:
                        new = tar.extractfile('setup/' + rel).read().decode('utf-8', 'replace')
                    except (KeyError, AttributeError):
                        continue
                    cur_path = os.path.join(PROJECT_DIR, rel)
                    old = ''
                    if os.path.isfile(cur_path):
                        with open(cur_path, encoding='utf-8', errors='replace') as fh:
                            old = fh.read()
                    if rel == '.env':
                        new, old = mask_env(new), mask_env(old)
                    diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), f'now/{rel}', f'backup/{rel}', lineterm='', n=2))
                    out['setup'].append({'file': rel, 'same': old == new, 'exists_now': os.path.isfile(cur_path),
                                         'added': sum(1 for d in diff if d.startswith('+') and not d.startswith('+++')),
                                         'removed': sum(1 for d in diff if d.startswith('-') and not d.startswith('---')),
                                         'diff': '\n'.join(diff[:400])})
        out['can_restore_setup'] = os.access(PROJECT_DIR, os.W_OK)
        return out

    def _path(self, name):
        if not NAME_RX.match(name or ''):
            raise ValueError('bad backup name')
        path = os.path.join(BACKUP_DIR, name)
        if not os.path.isfile(path):
            raise FileNotFoundError(name)
        return path

    # ───────── restore / test restore ─────────
    def _extract_dump(self, job, path, manifest, work):
        dest = os.path.join(work, 'database.dump')
        with tarfile.open(path, 'r:') as tar:
            member = tar.getmember('database.dump')
            src = tar.extractfile(member)
            h, done = hashlib.sha256(), 0
            with open(dest, 'wb') as out:
                for chunk in iter(lambda: src.read(1024 * 1024), b''):
                    out.write(chunk)
                    h.update(chunk)
                    done += len(chunk)
                    job.sub(done / max(1, member.size), f'{human(done)} of {human(member.size)}')
        want = (manifest.get('checksums') or {}).get('database.dump')
        if want and h.hexdigest() != want:
            raise RuntimeError('The database copy inside this file is damaged (checksum does not match).')
        return dest

    def _load(self, job, dump, target):
        items = sum(1 for line in subprocess.run(['pg_restore', '--list', dump], capture_output=True, text=True,
                                                 timeout=600).stdout.splitlines() if ' TABLE DATA ' in line)
        p = subprocess.Popen(['pg_restore', '--verbose', '--no-owner', '--no-privileges', '--exit-on-error',
                              '--jobs', str(RESTORE_JOBS), '--dbname', target, dump], stderr=subprocess.PIPE, text=True)
        done, last = 0, []
        for line in p.stderr:
            line = line.strip()
            last.append(line)
            last = last[-6:]
            m = re.search(r'(?:finished item \d+ TABLE DATA \S+ (\S+)|processing data for table "(?:public\.)?([^"]+)")', line)
            if m:
                done += 1
                job.sub(done / max(1, items), f'{done} of {items} tables · {m.group(1) or m.group(2)}')
        p.stderr.close()
        if p.wait() != 0:
            raise RuntimeError('Loading failed: ' + ' / '.join(last)[-500:])
        job.sub(0.99, 'Updating the planner statistics')
        psql('ANALYZE', db=target, timeout=3600)

    def _verify(self, manifest, target):
        expected = {t['table']: t['rows'] for t in (manifest.get('database') or {}).get('tables', []) if t.get('exact')}
        got = db_facts(target)
        have = {t['table']: t['rows'] for t in got['tables']}
        missing = [t for t in expected if t not in have]
        wrong = [{'table': t, 'expected': n, 'got': have.get(t)} for t, n in expected.items() if t in have and have[t] != n]
        return {'tables': len(have), 'expected_tables': len((manifest.get('database') or {}).get('tables', [])),
                'checked': len(expected), 'missing': missing, 'mismatches': wrong[:20], 'rows': got['rows'],
                'ok': not missing and not wrong}

    def start_test(self, name):
        path = self._path(name)
        manifest = read_manifest(path)
        if not manifest.get('database'):
            raise ValueError('This backup has no database to test.')
        job = Job('test', 'Test restore', [('extract', 'Taking the database out of the file'), ('create', 'Making a scratch database'),
                                           ('load', 'Loading every table'), ('verify', 'Counting rows against the backup'),
                                           ('cleanup', 'Removing the scratch database')])
        return self.jobs.start(job, self._test, name, path, manifest)

    def _test(self, job, name, path, manifest):
        t0 = now()
        work = os.path.join(BACKUP_DIR, 'work', 'test-' + job.id)
        os.makedirs(work, exist_ok=True)
        scratch = f'{DB}_test_{stamp()}'
        try:
            job.step('extract')
            dump = self._extract_dump(job, path, manifest, work)
            job.step('extract', 'done', human(os.path.getsize(dump)))
            job.step('create')
            create_like_live(scratch)
            job.step('create', 'done', scratch)
            job.step('load')
            self._load(job, dump, scratch)
            job.step('load', 'done')
            job.step('verify')
            v = self._verify(manifest, scratch)
            job.step('verify', 'done' if v['ok'] else 'failed', f'{v["checked"]} tables counted · {v["rows"]:,} rows' +
                     ('' if v['ok'] else f' · {len(v["mismatches"]) + len(v["missing"])} differ'))
        finally:
            job.step('cleanup')
            try:
                drop_database(scratch)
            except Exception:
                log.exception('drop scratch')
            shutil.rmtree(work, ignore_errors=True)
        took = round(now() - t0, 1)
        meta = read_meta(name) or {}
        meta['tested'] = {'at': now(), 'ok': v['ok'], 'seconds': took, 'rows': v['rows'], 'checked': v['checked'],
                          'mismatches': v['mismatches'][:5], 'missing': v['missing'][:5]}
        write_meta(name, meta)
        job.step('cleanup', 'done')
        if not v['ok']:
            raise RuntimeError(f'The test restore did not match the backup: {v["mismatches"][:3] or v["missing"][:3]}')
        return {'tested': meta['tested']}

    def start_restore(self, name, database=True, setup=(), routers=False, safety=True, confirm=''):
        path = self._path(name)
        manifest = read_manifest(path)
        database = bool(database and manifest.get('database'))
        setup = [f for f in (setup or []) if f in (manifest.get('setup_files') or [])]
        routers = bool(routers and manifest.get('router_files'))
        if not (database or setup or routers):
            raise ValueError('Choose what to restore.')
        if database and confirm != DB:
            raise ValueError(f'Type the database name ({DB}) to confirm.')
        if setup and not os.access(PROJECT_DIR, os.W_OK):
            raise ValueError('The project folder is mounted read-only: setup files cannot be restored here.')
        steps = [('check', 'Checking the file and the space')]
        if database:
            steps += [('extract', 'Taking the database out of the file')]
            if safety:
                steps += [('safety', 'Safety backup of the current data')]
            steps += [('create', 'Making a new database'), ('load', 'Loading every table'), ('verify', 'Counting rows against the backup'),
                      ('switch', 'Switching TapTap to the restored data')]
        if setup:
            steps += [('setup', 'Putting the setup files back')]
        if routers:
            steps += [('routers', 'Putting router backups back')]
        job = Job('restore', 'Restore', steps)
        return self.jobs.start(job, self._restore, name, path, manifest, database, setup, routers, safety)

    def _restore(self, job, name, path, manifest, database, setup, routers, safety):
        ts = stamp()
        result = {'backup': name}
        work = os.path.join(BACKUP_DIR, 'work', 'restore-' + job.id)
        os.makedirs(work, exist_ok=True)
        incoming = f'{DB}_restore_{ts}'
        try:
            job.step('check')
            if database:
                need = int((manifest['database'].get('size') or 0) * 1.3) + os.path.getsize(path)
                free = shutil.disk_usage(BACKUP_DIR).free
                if free < need:
                    raise RuntimeError(f'Not enough disk space: {human(free)} free, about {human(need)} needed.')
                now_mig = db_facts(exact=False)['migrations']
                old_mig = manifest['database'].get('migrations') or {}
                if any(m['last'] > (old_mig.get(app) or {}).get('last', '') for app, m in now_mig.items()):
                    result['after'] = ('This backup is from an older TapTap: restart the web container once '
                                       '(docker compose restart web) to bring the database up to date.')
            job.step('check', 'done')
            if database:
                job.step('extract')
                dump = self._extract_dump(job, path, manifest, work)
                job.step('extract', 'done', 'checksum OK' if (manifest.get('checksums') or {}).get('database.dump') else '')
                if safety:
                    job.step('safety')
                    sub = Job('backup', 'safety', [('check', ''), ('facts', ''), ('dump', ''), ('verify', ''), ('pack', '')])
                    sub.sub = lambda f, d='': job.sub(f, d)          # noqa: E731 — show the inner progress on this job
                    result['safety_backup'] = self.make_backup(sub, 'database', origin='safety')
                    self.prune('safety', SAFETY_KEEP)
                    job.step('safety', 'done', result['safety_backup'])
                job.step('create')
                create_like_live(incoming)
                job.step('create', 'done', incoming)
                job.step('load')
                self._load(job, dump, incoming)
                job.step('load', 'done')
                job.step('verify')
                v = self._verify(manifest, incoming)
                result['verify'] = v
                if not v['ok']:
                    raise RuntimeError(f'The loaded data does not match the backup ({v["mismatches"][:3] or v["missing"][:3]}); '
                                       'TapTap was not switched.')
                job.step('verify', 'done', f'{v["checked"]} tables counted · {v["rows"]:,} rows')
                job.step('switch')
                result['sessions_kept'] = self._carry_sessions(work, incoming)
                previous = f'{DB}_prev_{ts}'
                swap(DB, incoming, previous)
                result['previous_database'] = previous
                job.step('switch', 'done', f'the old data is kept as {previous}')
            if setup:
                job.step('setup')
                written = []
                with tarfile.open(path, 'r:') as tar:
                    for rel in setup:
                        data = tar.extractfile('setup/' + rel).read()
                        dest = os.path.join(PROJECT_DIR, rel)
                        if os.path.isfile(dest):
                            shutil.copy2(dest, f'{dest}.before-restore-{ts}')
                        os.makedirs(os.path.dirname(dest) or PROJECT_DIR, exist_ok=True)
                        tmp = dest + '.restoring'
                        with open(tmp, 'wb') as fh:
                            fh.write(data)
                        if os.path.isfile(dest):
                            shutil.copymode(dest, tmp)
                        os.replace(tmp, dest)
                        written.append(rel)
                result['setup_restored'] = written
                result['setup_note'] = (f'The previous versions are kept next to them as *.before-restore-{ts}. '
                                        'Apply them on the server: cd /opt/taptap && docker compose up -d --build')
                job.step('setup', 'done', ', '.join(written))
            if routers:
                job.step('routers')
                if not os.access(ROUTER_DIR, os.W_OK):
                    raise RuntimeError('The router backups folder is not writable here.')
                n = 0
                with tarfile.open(path, 'r:') as tar:
                    for m in tar.getmembers():
                        if not m.isfile() or not m.name.startswith('routers/') or '..' in m.name.split('/'):
                            continue
                        dest = os.path.join(ROUTER_DIR, m.name[len('routers/'):])
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        with open(dest, 'wb') as fh:
                            shutil.copyfileobj(tar.extractfile(m), fh)
                        n += 1
                result['router_files'] = n
                job.step('routers', 'done', f'{n} files')
            return result
        finally:
            if database and db_exists(incoming):
                try:
                    drop_database(incoming)           # still there = never switched in: remove the half-loaded copy
                except Exception:
                    log.exception('drop incoming')
            shutil.rmtree(work, ignore_errors=True)
            self.db_cache = (0, None)

    def _carry_sessions(self, work, incoming):
        """Who is signed in now stays signed in: current sign-in sessions are copied into the restored data (Django
        still signs out anyone whose password differs in the backup)."""
        path = os.path.join(work, 'sessions.tsv')
        try:
            q = "SELECT session_key, session_data, expire_date FROM django_session WHERE expire_date > now()"
            subprocess.run(['psql', '-X', '-q', '-v', 'ON_ERROR_STOP=1', '-d', DB, '-c', f"\\copy ({q}) TO '{path}'"],
                           check=True, capture_output=True, timeout=300)
            subprocess.run(['psql', '-X', '-q', '-v', 'ON_ERROR_STOP=1', '-d', incoming,
                            '-c', 'CREATE TEMP TABLE carry (session_key varchar(40), session_data text, expire_date timestamptz)',
                            '-c', f"\\copy carry FROM '{path}'",
                            '-c', 'INSERT INTO django_session (session_key, session_data, expire_date) SELECT * FROM carry '
                                  'ON CONFLICT (session_key) DO UPDATE SET session_data = EXCLUDED.session_data, '
                                  'expire_date = EXCLUDED.expire_date'], check=True, capture_output=True, timeout=300)
            with open(path) as fh:
                return sum(1 for _ in fh)
        except Exception as exc:
            log.info('sessions not carried over: %s', getattr(exc, 'stderr', exc))
            return 0

    def start_switch(self, target, confirm=''):
        m = KEPT_RX.match(target or '')
        if not m or m.group('db') != DB or m.group('why') != 'prev':
            raise ValueError('Only a database kept by a restore can be switched back to.')
        if confirm != DB:
            raise ValueError(f'Type the database name ({DB}) to confirm.')
        if not db_exists(target):
            raise FileNotFoundError(target)
        job = Job('switch', 'Switch back', [('switch', f'Switching TapTap to {target}')])
        return self.jobs.start(job, self._switch, target)

    def _switch(self, job, target):
        job.step('switch')
        psql(f'ALTER DATABASE {qident(target)} WITH ALLOW_CONNECTIONS true', db='postgres')
        previous = f'{DB}_prev_{stamp()}'
        swap(DB, target, previous)
        self.db_cache = (0, None)
        job.step('switch', 'done', f'the data it replaced is kept as {previous}')
        return {'live_from': target, 'previous_database': previous}

    def drop_kept(self, name):
        m = KEPT_RX.match(name or '')
        if not m or m.group('db') != DB:
            raise ValueError('Not a kept database.')
        if self.jobs.busy():
            raise Busy('A job is running.')
        drop_database(name)

    def cleanup_leftovers(self):
        """At start: scratch and half-loaded databases from a job that never finished (the container stopped)."""
        try:
            for d in kept_databases():
                if d['kind'] in ('test', 'restore'):
                    log.info('dropping leftover database %s', d['name'])
                    drop_database(d['name'])
        except Exception as exc:
            log.info('leftover check: %s', exc)
        for fn in os.listdir(os.path.join(BACKUP_DIR, 'work')):
            shutil.rmtree(os.path.join(BACKUP_DIR, 'work', fn), ignore_errors=True)
        for fn in os.listdir(os.path.join(BACKUP_DIR, 'uploads')):
            p = os.path.join(BACKUP_DIR, 'uploads', fn)
            if now() - os.path.getmtime(p) > 86400:
                os.unlink(p)

    # ───────── uploads (in pieces, so no proxy size limit gets in the way) ─────────
    def upload_part(self, upload_id, offset, stream, length):
        if not re.fullmatch(r'[a-f0-9]{16,40}', upload_id or ''):
            raise ValueError('bad upload id')
        path = os.path.join(BACKUP_DIR, 'uploads', upload_id + '.part')
        size = os.path.getsize(path) if os.path.exists(path) else 0
        if offset != size:
            return {'ok': False, 'size': size, 'error': 'offset'}
        if size + length > MAX_UPLOAD:
            raise ValueError('The file is larger than BACKUP_MAX_UPLOAD_MB.')
        if shutil.disk_usage(BACKUP_DIR).free < length + 200 * 1024 * 1024:
            raise ValueError('Not enough disk space for the upload.')
        with open(path, 'ab') as fh:
            left = length
            while left > 0:
                chunk = stream.read(min(1024 * 1024, left))
                if not chunk:
                    break
                fh.write(chunk)
                left -= len(chunk)
        return {'ok': True, 'size': os.path.getsize(path)}

    def upload_finish(self, upload_id, filename):
        if not re.fullmatch(r'[a-f0-9]{16,40}', upload_id or ''):
            raise ValueError('bad upload id')
        part = os.path.join(BACKUP_DIR, 'uploads', upload_id + '.part')
        if not os.path.exists(part):
            raise FileNotFoundError('upload')
        try:
            manifest = read_manifest(part)
        except Exception as exc:
            os.unlink(part)
            raise ValueError(f'This is not a TapTap backup file ({exc}).')
        base = re.sub(r'[^A-Za-z0-9._-]+', '-', os.path.basename(filename or ''))[:120].strip('.-') or 'backup.tar'
        if not base.endswith('.tar'):
            base += '.tar'
        name = base if base.startswith('taptap-') else 'taptap-' + base
        if os.path.exists(os.path.join(BACKUP_DIR, name)):
            name = name[:-4] + f'-uploaded-{stamp()}.tar'
        if not NAME_RX.match(name):
            name = f'taptap-uploaded-{stamp()}.tar'
        dest = os.path.join(BACKUP_DIR, name)
        os.replace(part, dest)
        write_meta(name, {'manifest': manifest, 'origin': 'uploaded', 'auto': False, 'verified': self.check_sums(dest, manifest),
                          'downloads': [], 'uploaded_at': now()})
        return name

    @staticmethod
    def check_sums(path, manifest):
        """Every file inside against the checksums written when the backup was made (one read through the file)."""
        want = manifest.get('checksums') or {}
        if not want:
            return None
        seen = 0
        with tarfile.open(path, 'r:') as tar:
            for m in tar:
                if m.name not in want or not m.isfile():
                    continue
                h, src = hashlib.sha256(), tar.extractfile(m)
                for chunk in iter(lambda: src.read(1024 * 1024), b''):
                    h.update(chunk)
                if h.hexdigest() != want[m.name]:
                    return False
                seen += 1
        return seen == len(want)

    # ───────── nightly ─────────
    def scheduler(self):
        while True:
            time.sleep(30)
            if BACKUP_HOUR < 0:
                continue
            try:
                lt = time.localtime()
                if lt.tm_hour != BACKUP_HOUR or self.jobs.busy():
                    continue
                today = time.strftime('%Y-%m-%d', lt)
                if any(b['auto'] and time.strftime('%Y-%m-%d', time.localtime(b['created'])) == today for b in self.backups()):
                    continue
                if any(h.get('title') == 'Nightly backup' and time.strftime('%Y-%m-%d', time.localtime(h['started'])) == today
                       for h in self.jobs.history):
                    continue                                        # tried today already (and failed): not again every 30 s
                log.info('nightly backup')
                self.start_backup('full', auto=True)
            except Exception:
                log.exception('scheduler')


# ─────────────────────────────────────────── HTTP API ───────────────────────────────────────────

def make_handler(svc):
    class Handler(BaseHTTPRequestHandler):
        server_version = f'taptap-backup/{VERSION}'
        protocol_version = 'HTTP/1.0'      # one request per connection: an unread upload body never leaks

        def log_message(self, fmt, *args):
            log.debug('%s %s', self.address_string(), fmt % args)

        def _json(self, code, payload):
            body = json.dumps(payload, default=str, separators=(',', ':')).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get('Content-Length') or 0)
            if n > 1024 * 1024:
                raise ValueError('body too large')
            return json.loads(self.rfile.read(n) or b'{}') if n else {}

        def _auth(self):
            if not TOKEN:
                return True
            given = (self.headers.get('Authorization') or '').removeprefix('Bearer ').strip()
            if hmac.compare_digest(given.encode(), TOKEN.encode()):
                return True
            self._json(401, {'ok': False, 'error': 'token required'})
            return False

        def _route(self, method):
            url = urllib.parse.urlparse(self.path)
            q = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
            parts = [urllib.parse.unquote(p) for p in url.path.strip('/').split('/')]
            if url.path == '/health':
                return self._json(200, {'ok': True, 'version': VERSION})
            if not self._auth():
                return
            try:
                if method == 'GET' and parts == ['v1', 'status']:
                    return self._json(200, svc.status())
                if method == 'POST' and parts == ['v1', 'backups']:
                    b = self._body()
                    job = svc.start_backup(b.get('kind', 'full'), bool(b.get('include_env', True)), str(b.get('label', '')))
                    return self._json(202, {'ok': True, 'job': job.as_dict()})
                if method == 'GET' and len(parts) == 3 and parts[:2] == ['v1', 'jobs']:
                    j = svc.jobs.get(parts[2])
                    return self._json(200 if j else 404, j or {'ok': False, 'error': 'no such job'})
                if len(parts) >= 3 and parts[:2] == ['v1', 'backups']:
                    name = parts[2]
                    if method == 'GET' and len(parts) == 4 and parts[3] == 'file':
                        return self._download(name)
                    if method == 'GET' and len(parts) == 4 and parts[3] == 'analyze':
                        return self._json(200, svc.analyze(name))
                    if method == 'POST' and len(parts) == 4 and parts[3] == 'restore':
                        b = self._body()
                        job = svc.start_restore(name, b.get('database', True), b.get('setup') or [], b.get('routers', False),
                                                b.get('safety', True), str(b.get('confirm', '')))
                        return self._json(202, {'ok': True, 'job': job.as_dict()})
                    if method == 'POST' and len(parts) == 4 and parts[3] == 'test':
                        return self._json(202, {'ok': True, 'job': svc.start_test(name).as_dict()})
                    if method == 'DELETE' and len(parts) == 3:
                        if svc.jobs.busy():
                            raise Busy('A job is running.')
                        svc._path(name)
                        svc.delete(name)
                        return self._json(200, {'ok': True})
                if len(parts) >= 3 and parts[:2] == ['v1', 'databases']:
                    if method == 'POST' and len(parts) == 4 and parts[3] == 'switch':
                        b = self._body()
                        return self._json(202, {'ok': True, 'job': svc.start_switch(parts[2], str(b.get('confirm', ''))).as_dict()})
                    if method == 'DELETE' and len(parts) == 3:
                        svc.drop_kept(parts[2])
                        return self._json(200, {'ok': True})
                if len(parts) >= 3 and parts[:2] == ['v1', 'uploads']:
                    if method == 'PUT' and len(parts) == 3:
                        n = int(self.headers.get('Content-Length') or 0)
                        res = svc.upload_part(parts[2], int(q.get('offset', 0) or 0), self.rfile, n)
                        return self._json(200 if res['ok'] else 409, res)
                    if method == 'POST' and len(parts) == 4 and parts[3] == 'finish':
                        name = svc.upload_finish(parts[2], str(self._body().get('filename', '')))
                        return self._json(200, {'ok': True, 'name': name, 'analysis': svc.analyze(name)})
                return self._json(404, {'ok': False, 'error': 'not found'})
            except Busy as exc:
                return self._json(409, {'ok': False, 'error': str(exc)})
            except FileNotFoundError as exc:
                return self._json(404, {'ok': False, 'error': f'not found: {exc}'})
            except (ValueError, PgError) as exc:
                return self._json(400, {'ok': False, 'error': str(exc)})
            except Exception as exc:
                log.exception('%s %s', method, url.path)
                return self._json(500, {'ok': False, 'error': str(exc)[:400]})

        def _download(self, name):
            path = svc._path(name)
            size = os.path.getsize(path)
            self.send_response(200)
            self.send_header('Content-Type', 'application/x-tar')
            self.send_header('Content-Length', str(size))
            self.send_header('Content-Disposition', f'attachment; filename="{name}"')
            self.end_headers()
            with open(path, 'rb') as fh:
                shutil.copyfileobj(fh, self.wfile, 1024 * 1024)
            svc.note_download(name)

        def do_GET(self):  # noqa: N802
            self._route('GET')

        def do_POST(self):  # noqa: N802
            self._route('POST')

        def do_PUT(self):  # noqa: N802
            self._route('PUT')

        def do_DELETE(self):  # noqa: N802
            self._route('DELETE')

    return Handler


def main():
    logging.basicConfig(level=os.getenv('BACKUP_LOG_LEVEL', 'INFO'), format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    svc = Service()
    for _ in range(60):
        try:
            psql('SELECT 1', db='postgres', timeout=10)
            break
        except Exception as exc:
            log.info('waiting for the database: %s', str(exc)[:120])
            time.sleep(5)
    svc.cleanup_leftovers()
    threading.Thread(target=svc.scheduler, name='nightly', daemon=True).start()
    host, _, port = LISTEN.rpartition(':')
    srv = ThreadingHTTPServer((host or '0.0.0.0', int(port)), make_handler(svc))
    srv.daemon_threads = True
    log.info('TapTap backup helper %s — database %s, nightly at %s:00, keeping %s; token %s', VERSION, DB,
             BACKUP_HOUR if BACKUP_HOUR >= 0 else 'off', BACKUP_KEEP, 'required' if TOKEN else 'not set')
    srv.serve_forever()


if __name__ == '__main__':
    main()
