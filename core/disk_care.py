"""Platform › Server › Disk — where the server's disk goes, and clearing space safely.

Two kinds of clean-up meet on one page:

* the server's (the disk helper, tools/janitor — the "janitor" service): Docker build cache and images, container
  logs, the system journal, rotated logs, apt's cache, crash dumps. This module is its client.
* TapTap's own, done here by the web app, in the folders and the database it owns:

    cdn-orphans      files in the CDN folder no CDN object points at (over 2 days old)        → the trash   safe
    router-orphans   files in the router backup folder no backup points at (over 2 days old) → the trash   safe
    trash            what has been in the trash for over 7 days                                deleted     safe
    trash-all        everything in the trash now                                               deleted     careful
    cdn-retired      the files of CDN objects retired over 14 days ago (the row stays)         deleted     careful
    kept-databases   databases kept by restores, over 7 days old (the backup helper)           dropped     careful
    old-backups      backups made by hand or uploaded, over 30 days old — never the newest 3  deleted     careful

The trash is a ".trash" folder in each of those folders (same disk: moving is instant and undoable): a file moved
there by mistake goes back with "Put back".

Auto-clean (the helper's settings, shown on the page): the Celery task disk_care_tick runs TapTap's safe clean-ups
too when the disk is at or above the threshold, at most once an hour. Every clean is in the support log.
"""
from __future__ import annotations

import calendar
import http.client
import json
import logging
import os
import shutil
import time
import urllib.parse
from pathlib import Path

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger('taptap.disk')

HISTORY_KEY = 'tt:disk:history'
AUTO_KEY = 'tt:disk:auto'
LAST_AUTO_KEY = 'tt:disk:last-auto'
TRASH = '.trash'
DAY = 86400
TAPTAP_SAFE = ['trash', 'cdn-orphans', 'router-orphans']
DEFAULT_AUTO = {'enabled': True, 'at': 85, 'to': 75}


class JanitorUnavailable(Exception):
    """The disk helper did not answer (not started, wrong JANITOR_URL / MONITOR_TOKEN)."""


def base_url():
    return (getattr(settings, 'JANITOR_URL', '') or 'http://janitor:9300').rstrip('/')


def call(method, path, payload=None, timeout=30):
    """(status, json) from the helper. Raises JanitorUnavailable."""
    url = urllib.parse.urlparse(base_url())
    conn = http.client.HTTPConnection(url.hostname or 'janitor', url.port or 80, timeout=timeout)
    headers = {'Accept': 'application/json', 'User-Agent': 'TapTap-platform'}
    token = getattr(settings, 'MONITOR_TOKEN', '')
    if token:
        headers['Authorization'] = f'Bearer {token}'
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers['Content-Type'] = 'application/json'
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
    except (OSError, http.client.HTTPException) as exc:
        raise JanitorUnavailable(f'No answer from the disk helper at {base_url()} ({exc}).')
    finally:
        conn.close()
    if resp.status == 401:
        raise JanitorUnavailable('The disk helper refused the token: MONITOR_TOKEN must be the same for web and janitor.')
    try:
        return resp.status, json.loads(raw or b'{}')
    except ValueError:
        return resp.status, {'ok': False, 'error': f'HTTP {resp.status}'}


def human(n):
    n = float(n or 0)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if abs(n) < 1024 or unit == 'TB':
            return f'{n:.0f} {unit}' if unit in ('B', 'KB') else f'{n:.1f} {unit}'
        n /= 1024
    return f'{n:.1f} TB'


# ───────────────────────── TapTap's own folders ─────────────────────────
def cdn_root():
    return Path(os.getenv('CDN_FILES_DIR') or str(settings.BASE_DIR / 'cdn_files'))


def router_root():
    return Path(os.getenv('ROUTER_BACKUP_ROOT') or str(getattr(settings, 'BASE_DIR', Path('/app')) / 'router_backups'))


def _files(root, skip_trash=True):
    """(relative path, size, mtime) of every file under root (no links followed)."""
    root = Path(root)
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        if skip_trash and Path(dirpath) == root and TRASH in dirnames:
            dirnames.remove(TRASH)
        for n in filenames:
            p = Path(dirpath) / n
            try:
                st = p.lstat()
            except OSError:
                continue
            if p.is_symlink():
                continue
            yield str(p.relative_to(root)), st.st_size, st.st_mtime


def folder_size(root):
    return sum(s for _r, s, _m in _files(root, skip_trash=False))


def referenced_cdn():
    from .models_cdn import CdnObject
    return {str(n) for n in CdnObject.objects.exclude(file='').values_list('file', flat=True)}


def referenced_router():
    from .models_backup_storage import RouterBackupStorage
    out = set()
    for a, b in RouterBackupStorage.objects.values_list('backup_path', 'export_path'):
        out.update(x for x in (a, b) if x)
    return out


def orphans(root, referenced, t=None, min_age=2 * DAY):
    t = t or time.time()
    return [(rel, size, m) for rel, size, m in _files(root) if rel not in referenced and t - m > min_age]


def to_trash(root, rel, t=None):
    """Move one file into root/.trash/<when>/<its path>: same disk, instant, undoable."""
    root = Path(root)
    stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime(t or time.time()))
    dest = root / TRASH / stamp / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(root / rel, dest)
    return dest


def trash_batches(t=None):
    """Every batch in the two trashes: [{root, kind, stamp, at, size, files}] newest first."""
    out = []
    for kind, root in (('cdn', cdn_root()), ('router', router_root())):
        tr = Path(root) / TRASH
        if not tr.is_dir():
            continue
        for b in tr.iterdir():
            if not b.is_dir():
                continue
            try:
                at = calendar.timegm(time.strptime(b.name, '%Y%m%d-%H%M%S'))
            except ValueError:
                at = b.stat().st_mtime
            files = list(_files(b, skip_trash=False))
            out.append({'kind': kind, 'stamp': b.name, 'at': at, 'size': sum(f[1] for f in files), 'files': len(files),
                        'sample': [f[0] for f in files[:5]]})
    out.sort(key=lambda x: -x['at'])
    return out


def put_back(kind, stamp):
    """Every file of one trash batch back where it was (unless something new is there now)."""
    root = Path({'cdn': cdn_root(), 'router': router_root()}[kind])
    batch = root / TRASH / stamp
    if not stamp or '/' in stamp or '..' in stamp or not batch.is_dir():
        raise FileNotFoundError(stamp)
    back, kept = 0, 0
    for rel, _s, _m in list(_files(batch, skip_trash=False)):
        dest = root / rel
        if dest.exists():
            kept += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(batch / rel, dest)
        back += 1
    if not list(_files(batch, skip_trash=False)):
        shutil.rmtree(batch, ignore_errors=True)
    return {'back': back, 'kept_in_trash': kept}


# ───────────────────────── the recipes ─────────────────────────
def _item(name, size, note=''):
    return {'name': name, 'size': int(size or 0), 'note': note}


def _when(t):
    return time.strftime('%Y-%m-%d', time.gmtime(t)) if t else ''


def _plan_cdn_orphans(t):
    return [_item(rel, s, f'not in the CDN catalogue · {_when(m)}') for rel, s, m in orphans(cdn_root(), referenced_cdn(), t)]


def _run_cdn_orphans(t):
    done = []
    for rel, s, m in orphans(cdn_root(), referenced_cdn(), t):
        to_trash(cdn_root(), rel, t)
        done.append(_item(rel, s, 'moved to the trash'))
    return 0, done, []                          # nothing freed yet: the trash empties in 7 days


def _plan_router_orphans(t):
    return [_item(rel, s, f'no backup record · {_when(m)}') for rel, s, m in orphans(router_root(), referenced_router(), t)]


def _run_router_orphans(t):
    done = []
    for rel, s, m in orphans(router_root(), referenced_router(), t):
        to_trash(router_root(), rel, t)
        done.append(_item(rel, s, 'moved to the trash'))
    return 0, done, []


def _plan_trash(t, older=7 * DAY):
    return [_item(f"{b['kind']} trash · {b['stamp']}", b['size'], f"{b['files']} file(s)")
            for b in trash_batches(t) if t - b['at'] > older]


def _run_trash(t, older=7 * DAY):
    freed, done = 0, []
    for b in trash_batches(t):
        if t - b['at'] <= older:
            continue
        root = {'cdn': cdn_root(), 'router': router_root()}[b['kind']]
        shutil.rmtree(Path(root) / TRASH / b['stamp'], ignore_errors=True)
        freed += b['size']
        done.append(_item(f"{b['kind']} trash · {b['stamp']}", b['size'], f"{b['files']} file(s)"))
    return freed, done, []


def _retired(t):
    from datetime import timedelta

    from django.db.models import Q
    from django.utils import timezone

    from .models_cdn import CdnObject
    cut = timezone.now() - timedelta(days=14)
    return (CdnObject.objects.exclude(file='').filter(Q(status='retired') | Q(expires_at__lte=cut))
            .filter(created_at__lte=cut))


def _plan_cdn_retired(t):
    out = []
    for o in _retired(t):
        try:
            size = o.file.size
        except (OSError, ValueError):
            size = 0
        out.append(_item(f'{o.name} {o.version}'.strip(), size, o.get_kind_display()))
    return out


def _run_cdn_retired(t):
    freed, done, errors = 0, [], []
    for o in _retired(t):
        try:
            size = o.file.size
        except (OSError, ValueError):
            size = 0
        try:
            o.file.delete(save=False)
        except OSError as exc:
            errors.append(f'{o.name}: {exc}')
            continue
        o.file = ''
        o.save(update_fields=['file'])
        freed += size
        done.append(_item(f'{o.name} {o.version}'.strip(), size, 'file deleted, the record stays'))
    return freed, done, errors


def _backup_status():
    from . import server_backup as sb
    try:
        return sb.status(cache_seconds=30)
    except sb.BackupUnavailable:
        return None


def _kept(t):
    st = _backup_status() or {}
    return [d for d in st.get('kept_databases', []) if t - (d.get('at') or t) > 7 * DAY]


def _plan_kept(t):
    return [_item(d['name'], d.get('size'), f"kept by a {d.get('kind') or 'restore'} on {_when(d.get('at'))}") for d in _kept(t)]


def _run_kept(t):
    from . import server_backup as sb
    freed, done, errors = 0, [], []
    for d in _kept(t):
        code, data = sb.call('DELETE', f"/v1/databases/{urllib.parse.quote(d['name'])}", timeout=120)
        if code == 200:
            freed += d.get('size') or 0
            done.append(_item(d['name'], d.get('size'), 'dropped'))
        else:
            errors.append(f"{d['name']}: {data.get('error') or code}")
    cache.delete('tt:backup:status')
    return freed, done, errors


def _old_backups(t):
    st = _backup_status() or {}
    items = sorted(st.get('backups', []), key=lambda b: -(b.get('created') or 0))
    with_db = [b['name'] for b in items if b.get('kind') in ('full', 'database') and not b.get('problem')][:3]
    return [b for b in items if not b.get('auto') and b['name'] not in with_db and t - (b.get('created') or t) > 30 * DAY]


def _plan_backups(t):
    return [_item(b['name'], b.get('size'), f"{b.get('origin', 'made')} {_when(b.get('created'))}"
                  + (' · downloaded' if b.get('downloads') else ' · never downloaded')) for b in _old_backups(t)]


def _run_backups(t):
    from . import server_backup as sb
    freed, done, errors = 0, [], []
    for b in _old_backups(t):
        code, data = sb.call('DELETE', f"/v1/backups/{urllib.parse.quote(b['name'])}", timeout=60)
        if code == 200:
            freed += b.get('size') or 0
            done.append(_item(b['name'], b.get('size'), 'deleted'))
        else:
            errors.append(f"{b['name']}: {data.get('error') or code}")
    cache.delete('tt:backup:status')
    return freed, done, errors


RECIPES = {
    'trash': {'title': 'Trash older than 7 days', 'safe': True, 'plan': _plan_trash, 'run': _run_trash,
              'what': 'Files the clean-ups below moved to the trash a week ago or more.'},
    'cdn-orphans': {'title': 'Stray CDN files', 'safe': True, 'plan': _plan_cdn_orphans, 'run': _run_cdn_orphans,
                    'what': 'Files in the CDN folder that no CDN object points at (an upload that never finished, a '
                            'replaced file). Moved to the trash first: nothing is lost for 7 days.'},
    'router-orphans': {'title': 'Stray router backup files', 'safe': True, 'plan': _plan_router_orphans,
                       'run': _run_router_orphans,
                       'what': 'Router backup files with no backup record (a copy that failed half-way). Moved to the '
                               'trash first.'},
    'trash-all': {'title': 'Empty the trash now', 'safe': False, 'plan': lambda t: _plan_trash(t, older=-1),
                  'run': lambda t: _run_trash(t, older=-1), 'what': 'Everything in the trash, however recent.'},
    'cdn-retired': {'title': 'Retired CDN files', 'safe': False, 'plan': _plan_cdn_retired, 'run': _run_cdn_retired,
                    'what': 'The files of CDN objects retired (a newer version replaced them) or expired over 14 days '
                            'ago. Boxes no longer get them; the record stays for the history.'},
    'kept-databases': {'title': 'Databases kept by restores', 'safe': False, 'plan': _plan_kept, 'run': _run_kept,
                       'what': 'Each restore keeps the database it replaced, so it can be undone. Those over 7 days '
                               'old: after that, switching back would lose a week of data anyway.'},
    'old-backups': {'title': 'Old backups made by hand', 'safe': False, 'plan': _plan_backups, 'run': _run_backups,
                    'what': 'Backups made by hand or uploaded, over 30 days old. Nightly ones rotate by themselves; '
                            'the newest 3 with a database always stay. Download first any you want to keep.'},
}


def history():
    return list(cache.get(HISTORY_KEY) or [])


def remember(entry):
    cache.set(HISTORY_KEY, (history() + [entry])[-200:], None)


def preview(rid, t=None):
    r = RECIPES.get(rid)
    if not r:
        raise ValueError(f'unknown recipe {rid!r}')
    items = sorted(r['plan'](t or time.time()), key=lambda i: -i['size'])
    return {'ok': True, 'recipe': rid, 'title': r['title'], 'dry_run': True, 'size': sum(i['size'] for i in items),
            'count': len(items), 'items': items[:300]}


def clean(rid, by='', auto=False, t=None):
    r = RECIPES.get(rid)
    if not r:
        raise ValueError(f'unknown recipe {rid!r}')
    t = t or time.time()
    if not cache.add('tt:disk:running', rid, 900):
        raise RuntimeError('A clean-up is running.')
    try:
        freed, items, errors = r['run'](t)
    finally:
        cache.delete('tt:disk:running')
    entry = {'t': t, 'recipe': rid, 'title': r['title'], 'by': by or ('auto' if auto else ''), 'auto': auto,
             'freed': int(freed), 'count': len(items), 'errors': errors[:5], 'source': 'taptap',
             'moved': sum(i['size'] for i in items if i.get('note') == 'moved to the trash')}
    remember(entry)
    logger.info('disk %s: freed %s, %d item(s)', rid, human(freed), len(items))
    return {'ok': not errors or bool(items), **entry, 'items': items[:300]}


# ───────────────────────── the page's data ─────────────────────────
def _db_tables():
    from django.db import connection
    if connection.vendor != 'postgresql':
        return None, []
    with connection.cursor() as cur:
        cur.execute('SELECT pg_database_size(current_database())')
        size = cur.fetchone()[0]
        cur.execute("""SELECT c.relname, pg_total_relation_size(c.oid), c.reltuples::bigint
                       FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE c.relkind = 'r' AND n.nspname = 'public'
                       ORDER BY pg_total_relation_size(c.oid) DESC LIMIT 10""")
        tables = [{'table': a, 'size': int(b), 'rows': max(0, int(c))} for a, b, c in cur.fetchall()]
    return size, tables


def taptap_facts(t=None):
    t = t or time.time()
    hit = cache.get('tt:disk:facts')
    if hit and t - hit.get('t', 0) < 60:
        return hit
    try:
        db_size, tables = _db_tables()
    except Exception as exc:                          # noqa: BLE001
        logger.warning('table sizes: %s', exc)
        db_size, tables = None, []
    st = _backup_status()
    kept = (st or {}).get('kept_databases', [])
    out = {'t': t, 'cdn': folder_size(cdn_root()), 'router_backups': folder_size(router_root()),
           'trash': trash_batches(t), 'database': {'size': db_size, 'tables': tables},
           'backups': {'size': ((st or {}).get('disk') or {}).get('used_by_backups'), 'count': len((st or {}).get('backups', [])),
                       'helper': st is not None},
           'kept': {'size': sum(d.get('size') or 0 for d in kept), 'count': len(kept)}}
    cache.set('tt:disk:facts', out, 60)
    return out


def trend(current=None):
    """How fast the root filesystem fills, from the monitor's 7 days: {per_day, days_to_full} or {}."""
    hit = cache.get('tt:disk:trend')
    if hit is not None:
        return hit
    from . import server_monitor as sm
    try:
        h = sm.fetch('/v1/history', {'range': '7d'}, timeout=8, cache_seconds=300)
    except sm.MonitorUnavailable:
        return {}
    ts, ys = h.get('t') or [], (h.get('host') or {}).get('disk_pct') or []
    pts = [(a, b) for a, b in zip(ts, ys) if a and b is not None]
    out = {}
    if len(pts) >= 12 and pts[-1][0] - pts[0][0] > DAY / 2:
        n = len(pts)
        mx, my = sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n
        var = sum((p[0] - mx) ** 2 for p in pts)
        slope = sum((p[0] - mx) * (p[1] - my) for p in pts) / var * DAY if var else 0
        now_pct = current if current is not None else pts[-1][1]
        out = {'per_day': round(slope, 2), 'since': pts[0][0], 'now': now_pct,
               'days_to_full': round((100 - now_pct) / slope, 1) if slope > 0.05 else None}
    cache.set('tt:disk:trend', out, 600)
    return out


def auto_settings(janitor=None):
    s = dict(DEFAULT_AUTO) | {'recipes': list(TAPTAP_SAFE)} | (cache.get(AUTO_KEY) or {})
    if janitor:
        s.update({k: janitor[k] for k in ('enabled', 'at', 'to') if k in janitor})
        s['helper_recipes'] = janitor.get('recipes', [])
        s['last_run'], s['note'] = janitor.get('last_run'), janitor.get('note', '')
    return s


def save_auto(body):
    """Saves the auto-clean settings: the helper's part there, TapTap's own recipes here."""
    ours = [r for r in body.get('recipes', TAPTAP_SAFE) if r in RECIPES and RECIPES[r]['safe']]
    mine = {k: body[k] for k in ('enabled', 'at', 'to') if k in body} | {'recipes': ours}
    cache.set(AUTO_KEY, (cache.get(AUTO_KEY) or {}) | mine, None)
    payload = {k: body[k] for k in ('enabled', 'at', 'to') if k in body}
    if 'helper_recipes' in body:
        payload['recipes'] = list(body['helper_recipes'])
    try:
        code, data = call('POST', '/v1/auto', payload)
        return auto_settings(data if code == 200 else None)
    except JanitorUnavailable:
        return auto_settings()


def overview(fresh=False):
    t = time.time()
    try:
        code, j = call('GET', '/v1/disk' + ('?fresh=1' if fresh else ''), timeout=60)
        jerr = '' if code == 200 else (j.get('error') or f'HTTP {code}')
    except JanitorUnavailable as exc:
        j, jerr = None, str(exc)
    if jerr:
        j = None
    mine = []
    for rid, r in RECIPES.items():
        try:
            items = r['plan'](t)
            err = ''
        except Exception as exc:                      # noqa: BLE001 — one recipe never breaks the page
            items, err = [], str(exc)[:200]
        mine.append({'id': rid, 'title': r['title'], 'what': r['what'], 'safe': r['safe'], 'source': 'taptap',
                     'size': sum(i['size'] for i in items), 'count': len(items), 'error': err})
    fs = (j or {}).get('filesystems') or []
    root = next((f for f in fs if f.get('mount') == '/'), fs[0] if fs else None)
    hist = [h | {'source': 'janitor'} for h in (j or {}).get('history', [])] + history()
    hist.sort(key=lambda h: -(h.get('t') or 0))
    return {'ok': True, 't': t, 'helper': j is not None, 'helper_error': jerr, 'helper_url': base_url(),
            'filesystems': fs, 'categories': (j or {}).get('categories', []), 'volumes': (j or {}).get('volumes', []),
            'docker_error': (j or {}).get('docker_error', ''), 'recipes': ((j or {}).get('recipes') or []) + mine,
            'taptap': taptap_facts(t), 'trend': trend(root['used_pct'] if root else None),
            'auto': auto_settings((j or {}).get('auto')), 'history': hist[:40]}


def worst_pct():
    """The fullest filesystem, from the helper, else from the monitor agent."""
    try:
        code, j = call('GET', '/v1/disk', timeout=60)
        if code == 200 and j.get('filesystems'):
            return max(f['used_pct'] for f in j['filesystems']), j.get('auto')
    except JanitorUnavailable:
        pass
    from . import server_monitor as sm
    try:
        ov = sm.fetch('/v1/overview', timeout=6, cache_seconds=30)
    except sm.MonitorUnavailable:
        return None, None
    disks = (ov.get('host') or {}).get('disks') or []
    return (max((d.get('used_pct') or 0 for d in disks), default=None), None)


def auto_tick(t=None):
    """Celery (disk_care_tick): TapTap's own safe clean-ups when the disk runs low, at most once an hour."""
    t = t or time.time()
    pct, janitor = worst_pct()
    s = auto_settings(janitor)
    if pct is None or not s['enabled'] or pct < s['at']:
        return None
    if not cache.add(LAST_AUTO_KEY, t, 3600):
        return None
    done = []
    for rid in s['recipes']:
        if rid in RECIPES and RECIPES[rid]['safe']:
            try:
                res = clean(rid, by='auto', auto=True, t=t)
            except Exception as exc:                  # noqa: BLE001
                logger.warning('disk auto %s: %s', rid, exc)
                continue
            if res['count']:
                done.append((rid, res['freed'], res['count']))
    return {'pct': pct, 'done': done}


def alerts(now=None):
    """Server alerts: the disk is still high after auto-clean, or fills within a week."""
    now = now or time.time()
    out = []
    tr = cache.get('tt:disk:trend') or {}
    if tr.get('days_to_full') is not None and tr['days_to_full'] < 7:
        out.append({'key': 'disk:filling', 'severity': 'warning', 'since': now,
                    'title': f"The disk fills in about {tr['days_to_full']:.0f} days at this rate",
                    'detail': f"+{tr['per_day']}% a day over the last week. Platform › Server › Disk shows where it goes."})
    return out
