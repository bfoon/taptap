"""Platform › Server › Backups: talks to the backup helper (tools/backup, the "backup" service in docker-compose.yml).

The helper does the work (pg_dump / pg_restore in a container that matches the database); this module relays the
web app's requests to it on the internal Docker network, streams backup files to the browser and uploads from it,
and turns "no recent backup" into a server alert (banner and email).
"""
from __future__ import annotations

import http.client
import json
import time
import urllib.parse

from django.conf import settings
from django.core.cache import cache


class BackupUnavailable(Exception):
    """The helper did not answer (not started, wrong BACKUP_URL / MONITOR_TOKEN)."""


def _target():
    url = urllib.parse.urlparse((getattr(settings, 'BACKUP_URL', '') or 'http://backup:9200').rstrip('/'))
    return url.hostname or 'backup', url.port or 80


def base_url():
    host, port = _target()
    return f'http://{host}:{port}'


def _headers(extra=None):
    h = {'Accept': 'application/json'}
    token = getattr(settings, 'MONITOR_TOKEN', '')
    if token:
        h['Authorization'] = f'Bearer {token}'
    h.update(extra or {})
    return h


def open_request(method, path, body=None, headers=None, timeout=30):
    """Send one request; returns the live http.client response (the caller reads or streams it)."""
    host, port = _target()
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=_headers(headers))
        return conn.getresponse()
    except (OSError, http.client.HTTPException) as exc:
        conn.close()
        raise BackupUnavailable(f'No answer from the backup helper at {base_url()} ({exc}).')


def call(method, path, payload=None, timeout=30):
    """(status, json) for one JSON request."""
    body = json.dumps(payload).encode() if payload is not None else None
    resp = open_request(method, path, body=body, headers={'Content-Type': 'application/json'} if body else None, timeout=timeout)
    try:
        raw = resp.read()
    finally:
        resp.close()
    if resp.status == 401:
        raise BackupUnavailable('The backup helper refused the token: MONITOR_TOKEN must be the same for web and backup.')
    try:
        return resp.status, json.loads(raw or b'{}')
    except ValueError:
        return resp.status, {'ok': False, 'error': f'HTTP {resp.status}'}


def status(cache_seconds=0):
    if cache_seconds:
        hit = cache.get('tt:backup:status')
        if hit is not None:
            return hit
    code, data = call('GET', '/v1/status', timeout=20)
    if code == 200 and cache_seconds:
        cache.set('tt:backup:status', data, cache_seconds)
    return data


def alerts(now=None):
    """Server alerts about backups: none recently, or the last nightly one failed. [] when the helper is not set up."""
    now = now or time.time()
    if cache.get('tt:backup:away'):
        return []
    try:
        st = status(cache_seconds=120)
    except BackupUnavailable:
        cache.set('tt:backup:away', 1, 60)       # not set up (yet): do not knock on every page refresh
        return []
    out = []
    sched = st.get('schedule') or {}
    with_db = [b for b in st.get('backups', []) if b.get('kind') in ('full', 'database') and not b.get('problem')]
    newest = max((b['created'] for b in with_db), default=0)
    if sched.get('hour', -1) >= 0 and now - newest > 36 * 3600:
        since = newest or now - 36 * 3600
        out.append({'key': 'backup:stale', 'severity': 'warning', 'since': since,
                    'title': 'No database backup in the last 36 hours' if newest else 'No database backup yet',
                    'detail': 'Platform › Server › Backups › Back up now. Nightly backups run at '
                              f'{sched.get("hour", 3):02d}:00 {sched.get("tz", "")}.'.strip()})
    nightly = [j for j in st.get('jobs', []) if j.get('title') == 'Nightly backup']
    if nightly and nightly[-1].get('state') == 'failed' and now - (nightly[-1].get('finished') or 0) < 36 * 3600:
        out.append({'key': 'backup:failed', 'severity': 'warning', 'since': nightly[-1].get('finished') or now,
                    'title': 'Last night\'s backup failed', 'detail': (nightly[-1].get('error') or '')[:200]})
    return out
