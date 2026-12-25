#!/usr/bin/env python3
"""TapTap disk helper ("janitor") — the engine behind Platform › Server › Disk.

The monitor agent only reads; this small container is the one that may clear space on the server, and only in the
ways listed below (RECIPES). It answers the web app on the internal Docker network only (http://janitor:9300), with
MONITOR_TOKEN. Standard-library Python, nothing else.

What it measures                                  What it can clear (each one previewed first: dry_run)
  the host's filesystems                            build-cache        Docker build cache unused for a day       safe
  Docker: images, build cache, containers,          dangling-images    images no tag points at, unused           safe
    volumes (/system/df), container log files       container-logs     old rotated container logs; current ones
  the system journal, other logs in /var/log                           over JANITOR_LOG_MAX_MB emptied           safe
  apt's package cache, crash dumps                  journal            archived journal files beyond
  the biggest folders anywhere (read-only walk)                        JANITOR_JOURNAL_MB, or older than 30 days safe
                                                    old-logs           rotated /var/log files older than 7 days  safe
                                                    apt-cache          downloaded .deb packages                  safe
                                                    core-dumps         crash dumps older than a day              safe
                                                    unused-images      images no container uses, over 7 days old careful
                                                    stopped-containers stopped containers that are not compose
                                                                       services, over 3 days old                 careful
                                                    anonymous-volumes  unnamed volumes no container uses, over
                                                                       7 days old                                careful

Never: a named volume (the database, backups, CDN files), an image or container in use, a running container's
current log above the limit only, anything outside the folders mounted for it. The Docker socket is reached through
an allow-list (Docker.ALLOWED): the helper can list, prune and remove unnamed volumes — not start, create or exec.

Auto-clean (settings in /data/janitor.json, changed from the page): every 5 minutes, when a filesystem is at or above
`at` % (85), it runs the safe recipes chosen, in order, until it is under `to` % (75) — at most once an hour. Every
clean, by hand or automatic, goes into /data/history.json.
"""
from __future__ import annotations

import hmac
import http.client
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = '1.0.0'
log = logging.getLogger('janitor')


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return int(default)


LISTEN = os.getenv('JANITOR_LISTEN', '0.0.0.0:9300')
TOKEN = (os.getenv('JANITOR_TOKEN') or os.getenv('MONITOR_TOKEN') or '').strip()
DOCKER_SOCK = os.getenv('DOCKER_SOCK', '/var/run/docker.sock')
ROOT = os.getenv('JANITOR_ROOT', '/host/root')                 # the whole host, read-only: measuring only
LOGS = os.getenv('JANITOR_LOGS', '/host/var/log')              # writable: the host's /var/log
APT = os.getenv('JANITOR_APT', '/host/var/cache/apt')          # writable: the host's /var/cache/apt
COREDUMP = os.getenv('JANITOR_COREDUMP', '/host/coredump')     # writable: /var/lib/systemd/coredump
CONTAINERS = os.getenv('JANITOR_CONTAINERS', '/host/docker-containers')   # writable: <docker root>/containers
DOCKER_ROOT = os.getenv('DOCKER_ROOT', '/var/lib/docker')      # the host path of Docker's own folder
DATA = os.getenv('JANITOR_DATA', '/data')
LOG_MAX = _int('JANITOR_LOG_MAX_MB', 100) * 1024 * 1024
JOURNAL_KEEP = _int('JANITOR_JOURNAL_MB', 500) * 1024 * 1024
DAY = 86400
GB = 1024 ** 3

DEFAULT_AUTO = {'enabled': os.getenv('JANITOR_AUTO', '1') not in ('0', 'false', 'off', ''),
                'at': _int('JANITOR_AUTO_AT', 85), 'to': _int('JANITOR_AUTO_TO', 75),
                'recipes': ['build-cache', 'dangling-images', 'apt-cache', 'core-dumps', 'old-logs', 'journal',
                            'container-logs']}


def now():
    return time.time()


def human(n):
    n = float(n or 0)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if abs(n) < 1024 or unit == 'TB':
            return f'{n:.0f} {unit}' if unit in ('B', 'KB') else f'{n:.1f} {unit}'
        n /= 1024
    return f'{n:.1f} TB'


def allocated(st):
    """Bytes a file really takes on disk (sparse files and small files count right)."""
    return getattr(st, 'st_blocks', 0) * 512 or st.st_size


# ───────────────────────── Docker, through an allow-list ─────────────────────────
class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=30):
        super().__init__('localhost', timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


class DockerRefused(RuntimeError):
    pass


class Docker:
    """Only what the recipes need. Anything else is refused here, before it reaches Docker."""
    ALLOWED = [
        ('GET', re.compile(r'^/(version|info|system/df|containers/json|images/json)(\?.*)?$')),
        ('POST', re.compile(r'^/(build|images|containers)/prune(\?.*)?$')),
        ('DELETE', re.compile(r'^/volumes/[0-9a-f]{64}$')),            # unnamed volumes only
    ]

    def __init__(self, sock=DOCKER_SOCK):
        self.sock = sock

    def available(self):
        return os.path.exists(self.sock)

    def check(self, method, path):
        if not any(m == method and rx.match(path) for m, rx in self.ALLOWED):
            raise DockerRefused(f'{method} {path} is not something the disk helper does')

    def call(self, method, path, timeout=60):
        self.check(method, path)
        return self.send(method, path, timeout)

    def send(self, method, path, timeout=60):
        conn = UnixHTTPConnection(self.sock, timeout=timeout)
        try:
            conn.request(method, path, headers={'Host': 'docker'})
            resp = conn.getresponse()
            body = resp.read()
            if resp.status >= 400:
                raise RuntimeError(f'Docker {method} {path.split("?")[0]}: HTTP {resp.status} {body[:200]!r}')
            return json.loads(body) if body.strip() else None
        finally:
            conn.close()

    def df(self):
        return self.call('GET', '/system/df', timeout=120) or {}

    def containers(self):
        return self.call('GET', '/containers/json?all=1') or []

    def prune(self, what, filters):
        q = urllib.parse.urlencode({'filters': json.dumps(filters)} | ({'all': 'true'} if what == 'build' else {}))
        return self.call('POST', f'/{what}/prune?{q}', timeout=600) or {}

    def remove_volume(self, name):
        return self.call('DELETE', f'/volumes/{name}', timeout=120)


def _ts(text):
    """Docker's RFC 3339 times ("2026-12-24T08:01:02.123456789Z") → epoch seconds; 0 when unknown."""
    if not text:
        return 0
    if isinstance(text, (int, float)):
        return float(text)
    m = re.match(r'(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)', str(text))
    if not m:
        return 0
    import calendar
    return calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0))


ANON = re.compile(r'^[0-9a-f]{64}$')


def unique_size(img):
    shared = img.get('SharedSize', -1)
    return max(0, (img.get('Size') or 0) - (shared if shared and shared > 0 else 0))


def is_dangling(img):
    tags = img.get('RepoTags') or []
    return not tags or all(t == '<none>:<none>' for t in tags)


def docker_facts(df, t=None):
    """What /system/df says, as sizes and what each Docker recipe would clear."""
    t = t or now()
    images = df.get('Images') or []
    cache = df.get('BuildCache') or []
    ctrs = df.get('Containers') or []
    vols = df.get('Volumes') or []
    out = {
        'images': df.get('LayersSize') or (sum(unique_size(i) for i in images)
                                            + max(0, max((i.get('SharedSize') or 0 for i in images), default=0))),
        'images_count': len(images),
        'dangling': [i for i in images if is_dangling(i) and not i.get('Containers')],
        'unused': [i for i in images if not is_dangling(i) and not i.get('Containers') and t - (i.get('Created') or t) > 7 * DAY],
        'build_cache': sum(c.get('Size') or 0 for c in cache if not c.get('Shared')),
        'cache_old': [c for c in cache if not c.get('InUse') and not c.get('Shared')
                      and t - (_ts(c.get('LastUsedAt')) or _ts(c.get('CreatedAt')) or t) > DAY],
        'containers': sum(c.get('SizeRw') or 0 for c in ctrs),
        'stopped': [c for c in ctrs if c.get('State') in ('exited', 'created', 'dead')
                    and t - (c.get('Created') or t) > 3 * DAY and not compose_service(c)],
        'volumes': [{'name': v.get('Name'), 'size': max(0, (v.get('UsageData') or {}).get('Size') or 0),
                     'used_by': (v.get('UsageData') or {}).get('RefCount', 0),
                     'anonymous': bool(ANON.match(v.get('Name') or '')) and not (v.get('Labels') or {}).get('com.docker.compose.volume'),
                     'created': _ts(v.get('CreatedAt')), 'project': (v.get('Labels') or {}).get('com.docker.compose.project', '')}
                    for v in vols],
    }
    out['anonymous'] = [v for v in out['volumes'] if v['anonymous'] and not v['used_by'] and t - (v['created'] or t) > 7 * DAY]
    return out


def compose_service(c):
    """A container docker compose manages (not a one-off `compose run`): never pruned."""
    lb = c.get('Labels') or {}
    return bool(lb.get('com.docker.compose.service')) and lb.get('com.docker.compose.oneoff', 'False') != 'True'


def cname(c):
    names = c.get('Names') or []
    return (names[0] if names else c.get('Id', '')[:12]).lstrip('/')


# ───────────────────────── files ─────────────────────────
def walk_files(top, skip=()):
    """(path, stat) of every regular file under top, without following links or leaving its filesystem."""
    try:
        dev = os.lstat(top).st_dev
    except OSError:
        return
    stack = [top]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if e.is_dir(follow_symlinks=False):
                    if st.st_dev == dev and e.name not in skip:
                        stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    yield e.path, st


ROTATED = re.compile(r'(\.\d+(\.(gz|xz|bz2|zst))?|\.(gz|xz|bz2|zst)|\.old|-\d{8}(\.(gz|xz|zst))?)$')


def journal_files(root=None):
    """(path, size, mtime, archived) of the journal's files, oldest first. Active files ("system.journal") stay."""
    root = os.path.join(root or LOGS, 'journal')
    out = []
    for p, st in walk_files(root):
        n = os.path.basename(p)
        if n.endswith(('.journal', '.journal~')):
            out.append((p, allocated(st), st.st_mtime, '@' in n or n.endswith('~')))
    out.sort(key=lambda x: x[2])
    return out


def container_logs(t=None, names=None):
    """(path, size, what, container) for every container log file: rotated ones, and current ones over the limit."""
    out = []
    for p, st in walk_files(CONTAINERS):
        n = os.path.basename(p)
        m = re.match(r'^([0-9a-f]{64})-json\.log(\.\d+)?$', n)
        if not m:
            continue
        who = (names or {}).get(m.group(1), m.group(1)[:12])
        out.append((p, allocated(st), 'rotated' if m.group(2) else 'current', who))
    return out


def dir_size(top, skip=()):
    total = 0
    for _p, st in walk_files(top, skip):
        total += allocated(st)
    return total


def statfs(path):
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
    used = total - st.f_bfree * st.f_frsize
    if total <= 0:
        return None
    return {'total': total, 'used': used, 'free': free, 'used_pct': round(100.0 * used / max(1, used + free), 1)}


def filesystems():
    """The host's root filesystem, and Docker's folder when it is on another one."""
    out, seen = [], set()
    for mount, path in (('/', ROOT), (DOCKER_ROOT, ROOT + DOCKER_ROOT)):
        try:
            dev = os.stat(path).st_dev
        except OSError:
            continue
        if dev in seen:
            continue
        seen.add(dev)
        fs = statfs(path)
        if fs:
            out.append({'mount': mount, **fs})
    return out


# ───────────────────────── the recipes ─────────────────────────
def _item(name, size, note=''):
    return {'name': name, 'size': int(size or 0), 'note': note}


class Janitor:
    def __init__(self, docker=None):
        self.docker = docker or Docker()
        self.lock = threading.Lock()
        self.cache = (0, None)
        self.last_auto = 0
        self.auto_note = ''
        os.makedirs(DATA, exist_ok=True)

    # settings and history
    def settings(self):
        try:
            with open(os.path.join(DATA, 'janitor.json')) as fh:
                s = json.load(fh)
        except (OSError, ValueError):
            s = {}
        out = dict(DEFAULT_AUTO)
        out.update({k: v for k, v in s.items() if k in DEFAULT_AUTO})
        return out

    def save_settings(self, body):
        s = self.settings()
        if 'enabled' in body:
            s['enabled'] = bool(body['enabled'])
        for k, lo, hi in (('at', 50, 99), ('to', 30, 98)):
            if k in body:
                s[k] = max(lo, min(hi, int(body[k])))
        if s['to'] >= s['at']:
            s['to'] = max(30, s['at'] - 5)
        if 'recipes' in body:
            s['recipes'] = [r for r in body['recipes'] if r in RECIPES and RECIPES[r]['safe']]
        tmp = os.path.join(DATA, 'janitor.json.tmp')
        with open(tmp, 'w') as fh:
            json.dump(s, fh)
        os.replace(tmp, os.path.join(DATA, 'janitor.json'))
        return s

    def history(self):
        try:
            with open(os.path.join(DATA, 'history.json')) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return []

    def remember(self, entry):
        h = (self.history() + [entry])[-300:]
        tmp = os.path.join(DATA, 'history.json.tmp')
        with open(tmp, 'w') as fh:
            json.dump(h, fh)
        os.replace(tmp, os.path.join(DATA, 'history.json'))

    # measuring
    def facts(self, fresh=False):
        t = now()
        at, data = self.cache
        if data is not None and not fresh and t - at < 60:
            return data
        data = {'t': t, 'docker': None, 'docker_error': ''}
        names = {}
        if self.docker.available():
            try:
                df = self.docker.df()
                data['docker'] = docker_facts(df, t)
                names = {c.get('Id'): cname(c) for c in df.get('Containers') or []}
            except Exception as exc:                 # noqa: BLE001
                data['docker_error'] = str(exc)[:300]
        else:
            data['docker_error'] = 'The Docker socket is not mounted.'
        data['names'] = names
        logs = container_logs(t, names)
        data['container_logs'] = logs
        data['journal'] = journal_files()
        data['old_logs'] = [(p, allocated(st), st.st_mtime) for p, st in walk_files(LOGS, skip=('journal',))
                            if ROTATED.search(p) and t - st.st_mtime > 7 * DAY]
        data['logs_total'] = dir_size(LOGS, skip=('journal',))
        data['apt'] = [(p, allocated(st)) for p, st in walk_files(os.path.join(APT, 'archives'))
                       if p.endswith('.deb') or '/partial/' in p]
        data['apt_total'] = dir_size(APT)
        data['cores'] = [(p, allocated(st), st.st_mtime) for p, st in walk_files(COREDUMP)]
        self.cache = (t, data)
        return data

    def overview(self, fresh=False):
        f = self.facts(fresh)
        d = f['docker'] or {}
        journal = f['journal']
        cats = []
        if d:
            cats += [{'key': 'images', 'title': 'Docker images', 'size': d['images']},
                     {'key': 'build_cache', 'title': 'Build cache', 'size': d['build_cache']},
                     {'key': 'volumes', 'title': 'Volumes (data)', 'size': sum(v['size'] for v in d['volumes'])},
                     {'key': 'containers', 'title': 'Containers', 'size': d['containers']}]
        cats += [{'key': 'container_logs', 'title': 'Container logs', 'size': sum(x[1] for x in f['container_logs'])},
                 {'key': 'system_logs', 'title': 'System logs', 'size': sum(x[1] for x in journal) + f['logs_total']},
                 {'key': 'packages', 'title': 'Package cache & crash dumps',
                  'size': f['apt_total'] + sum(x[1] for x in f['cores'])}]
        recipes = []
        for rid, r in RECIPES.items():
            try:
                items = r['plan'](self, f)
            except Exception as exc:                 # noqa: BLE001
                items, err = [], str(exc)[:200]
            else:
                err = ''
            recipes.append({'id': rid, 'title': r['title'], 'what': r['what'], 'safe': r['safe'], 'source': 'janitor',
                            'size': sum(i['size'] for i in items), 'count': len(items), 'error': err,
                            'needs_docker': r.get('docker', False)})
        return {'ok': True, 'version': VERSION, 't': f['t'], 'filesystems': filesystems(), 'categories': cats,
                'volumes': sorted(d.get('volumes', []), key=lambda v: -v['size'])[:20] if d else [],
                'docker_error': f['docker_error'], 'recipes': recipes, 'auto': self.settings() | {
                    'last_run': self.last_auto, 'note': self.auto_note}, 'history': self.history()[-30:]}

    def preview(self, rid):
        r = RECIPES.get(rid)
        if not r:
            raise ValueError(f'unknown recipe {rid!r}')
        items = r['plan'](self, self.facts(fresh=True))
        shown = [{k: i[k] for k in ('name', 'size', 'note')} for i in sorted(items, key=lambda i: -i['size'])[:300]]
        return {'ok': True, 'recipe': rid, 'title': r['title'], 'dry_run': True, 'size': sum(i['size'] for i in items),
                'items': shown, 'count': len(items)}

    def clean(self, rid, by='', auto=False):
        r = RECIPES.get(rid)
        if not r:
            raise ValueError(f'unknown recipe {rid!r}')
        if not self.lock.acquire(blocking=False):
            raise Busy('A clean-up is running.')
        try:
            t0 = now()
            before = worst_pct()
            f = self.facts(fresh=True)
            freed, items, errors = r['run'](self, f)
            self.cache = (0, None)
            entry = {'t': t0, 'recipe': rid, 'title': r['title'], 'by': by or ('auto' if auto else ''), 'auto': auto,
                     'freed': int(freed), 'count': len(items), 'errors': errors[:5], 'took': round(now() - t0, 1),
                     'before_pct': before, 'after_pct': worst_pct()}
            self.remember(entry)
            log.info('%s: freed %s (%d items)%s', rid, human(freed), len(items), f' by {by}' if by else '')
            return {'ok': not errors or bool(items), **entry,
                    'items': [{k: i.get(k, '') for k in ('name', 'size', 'note')} for i in items[:300]]}
        finally:
            self.lock.release()

    # auto-clean
    def auto_tick(self, t=None):
        t = t or now()
        s = self.settings()
        pct = worst_pct()
        if not s['enabled'] or pct is None or pct < s['at'] or t - self.last_auto < 3600:
            return None
        self.last_auto = t
        done = []
        for rid in s['recipes']:
            if rid not in RECIPES or not RECIPES[rid]['safe']:
                continue
            try:
                res = self.clean(rid, by='auto', auto=True)
                if res['freed']:
                    done.append((rid, res['freed']))
            except Busy:
                break
            except Exception as exc:                 # noqa: BLE001
                log.warning('auto %s: %s', rid, exc)
            pct = worst_pct()
            if pct is not None and pct < s['to']:
                break
        freed = sum(x[1] for x in done)
        self.auto_note = (f'Freed {human(freed)} at {time.strftime("%H:%M", time.gmtime(t))} UTC; the disk is at '
                          f'{pct}%' + ('' if pct is None or pct < s['at'] else ' — still high: nothing more is safe to '
                                       'clear by itself, look at the careful clean-ups and the biggest folders'))
        return {'pct': pct, 'done': done}

    def scheduler(self):
        while True:
            time.sleep(300)
            try:
                self.auto_tick()
            except Exception:                        # noqa: BLE001
                log.exception('auto-clean')


class Busy(RuntimeError):
    pass


def worst_pct():
    fs = filesystems()
    return max((x['used_pct'] for x in fs), default=None)


def _rm(path, errors):
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        errors.append(f'{os.path.basename(path)}: {exc.strerror or exc}')
        return False


def _files_run(items, errors):
    freed, done = 0, []
    for it in items:
        if _rm(it['path'], errors):
            freed += it['size']
            done.append(_item(it['name'], it['size'], it.get('note', '')))
    return freed, done


# each recipe: plan(janitor, facts) → items (no change); run(janitor, facts) → (freed, items, errors)
def _plan_build(j, f):
    return [_item(f"{c.get('Type', 'cache')} {c.get('ID', '')[:12]}", c.get('Size'), c.get('Description', '')[:80])
            for c in (f['docker'] or {}).get('cache_old', [])]


def _run_build(j, f):
    res = j.docker.prune('build', {'until': ['24h']})
    return res.get('SpaceReclaimed') or 0, [_item(x[:12], 0) for x in res.get('CachesDeleted') or []], []


def _plan_dangling(j, f):
    return [_item(i.get('Id', '')[7:19], unique_size(i), time.strftime('%Y-%m-%d', time.gmtime(i.get('Created') or 0)))
            for i in (f['docker'] or {}).get('dangling', [])]


def _deleted(res):
    """Docker's list of what an image prune did: the images it deleted (untagging alone frees nothing)."""
    out = []
    for x in res.get('ImagesDeleted') or []:
        if isinstance(x, dict) and x.get('Deleted'):
            out.append(_item(x['Deleted'].split(':')[-1][:12], 0))
        elif isinstance(x, dict) and x.get('Untagged'):
            out.append(_item(x['Untagged'][:80], 0, 'untagged'))
    return out


def _run_dangling(j, f):
    res = j.docker.prune('images', {'dangling': ['true']})
    return res.get('SpaceReclaimed') or 0, _deleted(res), []


def _plan_unused(j, f):
    return [_item(', '.join(i.get('RepoTags') or [])[:80], unique_size(i),
                  'made ' + time.strftime('%Y-%m-%d', time.gmtime(i.get('Created') or 0)))
            for i in (f['docker'] or {}).get('unused', [])]


def _run_unused(j, f):
    res = j.docker.prune('images', {'dangling': ['false'], 'until': ['168h']})
    return res.get('SpaceReclaimed') or 0, _deleted(res), []


def _plan_stopped(j, f):
    return [_item(cname(c), c.get('SizeRw') or 0, f"{c.get('State')} · {c.get('Image', '')[:40]}")
            for c in (f['docker'] or {}).get('stopped', [])]


def _run_stopped(j, f):
    freed, done = 0, []
    for flt in ({'until': ['72h'], 'label!': ['com.docker.compose.project']},
                {'until': ['72h'], 'label': ['com.docker.compose.oneoff=True']}):
        res = j.docker.prune('containers', flt)
        freed += res.get('SpaceReclaimed') or 0
        done += [_item(x[:12], 0) for x in res.get('ContainersDeleted') or []]
    return freed, done, []


def _plan_anon(j, f):
    return [_item(v['name'][:12], v['size'], 'made ' + time.strftime('%Y-%m-%d', time.gmtime(v['created'] or 0)))
            for v in (f['docker'] or {}).get('anonymous', [])]


def _run_anon(j, f):
    freed, done, errors = 0, [], []
    for v in (f['docker'] or {}).get('anonymous', []):
        try:
            j.docker.remove_volume(v['name'])
            freed += v['size']
            done.append(_item(v['name'][:12], v['size']))
        except Exception as exc:                     # noqa: BLE001 — in use after all: Docker refuses, that is fine
            errors.append(f"{v['name'][:12]}: {str(exc)[:120]}")
    return freed, done, errors


def _plan_clogs(j, f):
    out = []
    for p, size, what, who in f['container_logs']:
        if what == 'rotated':
            out.append({**_item(f'{who} (older log)', size, 'rotated'), 'path': p, 'how': 'delete'})
        elif size > LOG_MAX:
            out.append({**_item(f'{who} (current log)', size, f'over {human(LOG_MAX)}: emptied'), 'path': p,
                        'how': 'truncate'})
    return out


def _run_clogs(j, f):
    freed, done, errors = 0, [], []
    for it in _plan_clogs(j, f):
        try:
            if it['how'] == 'truncate':
                os.truncate(it['path'], 0)           # Docker keeps writing to the same open file
            else:
                os.remove(it['path'])
            freed += it['size']
            done.append(_item(it['name'], it['size'], it['note']))
        except FileNotFoundError:
            pass
        except OSError as exc:
            errors.append(f"{it['name']}: {exc.strerror or exc}")
    return freed, done, errors


def _plan_journal(j, f):
    files = f['journal']
    total = sum(x[1] for x in files)
    out, t = [], f['t']
    for p, size, mtime, archived in files:                # oldest first
        if not archived:
            continue
        if total > JOURNAL_KEEP or t - mtime > 30 * DAY:
            out.append({**_item(os.path.basename(p)[:80], size, time.strftime('%Y-%m-%d', time.gmtime(mtime))), 'path': p})
            total -= size
    return out


def _run_journal(j, f):
    errors = []
    freed, done = _files_run(_plan_journal(j, f), errors)
    return freed, done, errors


def _plan_oldlogs(j, f):
    return [{**_item(os.path.relpath(p, LOGS), size, time.strftime('%Y-%m-%d', time.gmtime(m))), 'path': p}
            for p, size, m in f['old_logs']]


def _run_oldlogs(j, f):
    errors = []
    freed, done = _files_run(_plan_oldlogs(j, f), errors)
    return freed, done, errors


def _plan_apt(j, f):
    return [{**_item(os.path.basename(p), size), 'path': p} for p, size in f['apt']]


def _run_apt(j, f):
    errors = []
    freed, done = _files_run(_plan_apt(j, f), errors)
    return freed, done, errors


def _plan_cores(j, f):
    return [{**_item(os.path.basename(p)[:80], size, time.strftime('%Y-%m-%d', time.gmtime(m))), 'path': p}
            for p, size, m in f['cores'] if f['t'] - m > DAY]


def _run_cores(j, f):
    errors = []
    freed, done = _files_run(_plan_cores(j, f), errors)
    return freed, done, errors


RECIPES = {
    'build-cache': {'title': 'Docker build cache', 'safe': True, 'docker': True, 'plan': _plan_build, 'run': _run_build,
                    'what': 'Left over from building TapTap\'s images. Not used in the last day; the next build makes '
                            'what it needs again.'},
    'dangling-images': {'title': 'Untagged images', 'safe': True, 'docker': True, 'plan': _plan_dangling,
                        'run': _run_dangling, 'what': 'Old versions of TapTap\'s images that a newer build replaced. '
                                                      'No container uses them.'},
    'container-logs': {'title': 'Container logs', 'safe': True, 'plan': _plan_clogs, 'run': _run_clogs,
                       'what': f'Older rotated log files, and any current log over {human(LOG_MAX)} (emptied). '
                               'Recent lines are in Platform › Server › Docker until then.'},
    'journal': {'title': 'System journal', 'safe': True, 'plan': _plan_journal, 'run': _run_journal,
                'what': f'Archived journal files beyond {human(JOURNAL_KEEP)}, and any older than 30 days. The '
                        'journal being written now stays.'},
    'old-logs': {'title': 'Rotated system logs', 'safe': True, 'plan': _plan_oldlogs, 'run': _run_oldlogs,
                 'what': 'syslog.2.gz, nginx access.log.3 … in /var/log, older than 7 days. Current logs stay.'},
    'apt-cache': {'title': 'Downloaded packages', 'safe': True, 'plan': _plan_apt, 'run': _run_apt,
                  'what': 'The .deb files apt keeps after installing updates (apt-get clean).'},
    'core-dumps': {'title': 'Crash dumps', 'safe': True, 'plan': _plan_cores, 'run': _run_cores,
                   'what': 'Memory dumps of programs that crashed, older than a day.'},
    'unused-images': {'title': 'Images no container uses', 'safe': False, 'docker': True, 'plan': _plan_unused,
                      'run': _run_unused, 'what': 'Tagged images over 7 days old that no container uses (also '
                                                  'stopped services\' images). Docker downloads or builds them again '
                                                  'when they are needed.'},
    'stopped-containers': {'title': 'Stopped containers', 'safe': False, 'docker': True, 'plan': _plan_stopped,
                           'run': _run_stopped, 'what': 'Containers stopped for over 3 days that docker compose does '
                                                        'not manage (one-off runs, tests). Compose services are never '
                                                        'touched.'},
    'anonymous-volumes': {'title': 'Unnamed volumes', 'safe': False, 'docker': True, 'plan': _plan_anon,
                          'run': _run_anon, 'what': 'Volumes without a name that no container uses, over 7 days old. '
                                                    'Named volumes (database, backups, CDN files) are never touched.'},
}


# ───────────────────────── the biggest folders ─────────────────────────
SKIP_TOP = {'proc', 'sys', 'dev', 'run'}
_big_cache = {}


def biggest(path='/', budget=25.0, t=None, fresh=False):
    """The children of a host folder by size (read-only walk of the host root, one filesystem). Docker's own storage
    is shown as one entry: its size comes from Docker."""
    t = t or now()
    rel = '/' + '/'.join(p for p in str(path or '/').split('/') if p not in ('', '.', '..'))
    hit = _big_cache.get(rel)
    if hit and t - hit[0] < 600 and not fresh:
        return hit[1]
    top = ROOT + (rel if rel != '/' else '')
    try:
        dev = os.lstat(top).st_dev
        entries = list(os.scandir(top))
    except OSError as exc:
        raise FileNotFoundError(rel) from exc
    deadline = time.monotonic() + budget
    kids, partial = [], False
    for e in entries:
        if rel == '/' and e.name in SKIP_TOP:
            continue
        child = (rel.rstrip('/') + '/' + e.name)
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        if e.is_symlink():
            continue
        if e.is_file(follow_symlinks=False):
            kids.append({'name': e.name, 'path': child, 'size': allocated(st), 'dir': False})
            continue
        if not e.is_dir(follow_symlinks=False):
            continue
        if st.st_dev != dev:
            kids.append({'name': e.name, 'path': child, 'size': 0, 'dir': True, 'note': 'another filesystem'})
            continue
        if child.startswith(DOCKER_ROOT.rstrip('/') + '/') and e.name in ('overlay2', 'image', 'buildkit', 'volumes'):
            kids.append({'name': e.name, 'path': child, 'size': 0, 'dir': True, 'docker': True,
                         'note': "Docker's own storage: see images, build cache and volumes above"})
            continue
        holds_docker = child == DOCKER_ROOT or DOCKER_ROOT.startswith(child.rstrip('/') + '/')
        size = 0
        for _p, fst in walk_files(e.path, skip=('overlay2',) if holds_docker else ()):
            size += allocated(fst)
            if time.monotonic() > deadline:
                partial = True
                break
        kids.append({'name': e.name, 'path': child, 'size': size, 'dir': True,
                     **({'note': "without Docker's images (see above)"} if holds_docker else {})})
        if partial:
            break
    kids.sort(key=lambda k: -k['size'])
    res = {'ok': True, 'path': rel, 'children': kids[:40], 'more': max(0, len(kids) - 40), 'partial': partial,
           'total': sum(k['size'] for k in kids), 't': t}
    if not partial:
        _big_cache[rel] = (t, res)
    return res


# ───────────────────────── HTTP ─────────────────────────
def make_handler(j):
    class Handler(BaseHTTPRequestHandler):
        server_version = f'taptap-janitor/{VERSION}'
        protocol_version = 'HTTP/1.0'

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
            if n > 64 * 1024:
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
            if url.path == '/health':
                return self._json(200, {'ok': True, 'version': VERSION})
            if not self._auth():
                return
            try:
                if method == 'GET' and url.path == '/v1/disk':
                    return self._json(200, j.overview(fresh=bool(q.get('fresh'))))
                if method == 'GET' and url.path == '/v1/biggest':
                    return self._json(200, biggest(q.get('path', '/'), fresh=bool(q.get('fresh'))))
                if method == 'GET' and url.path == '/v1/history':
                    return self._json(200, {'ok': True, 'history': j.history()})
                if method == 'GET' and url.path == '/v1/auto':
                    return self._json(200, {'ok': True, **j.settings()})
                if method == 'POST' and url.path == '/v1/auto':
                    return self._json(200, {'ok': True, **j.save_settings(self._body())})
                if method == 'POST' and url.path == '/v1/clean':
                    b = self._body()
                    rid = str(b.get('recipe', ''))
                    if b.get('dry_run', True):
                        return self._json(200, j.preview(rid))
                    return self._json(200, j.clean(rid, by=str(b.get('by', ''))[:80]))
                return self._json(404, {'ok': False, 'error': 'not found'})
            except Busy as exc:
                return self._json(409, {'ok': False, 'error': str(exc)})
            except FileNotFoundError as exc:
                return self._json(404, {'ok': False, 'error': f'not found: {exc}'})
            except (ValueError, DockerRefused) as exc:
                return self._json(400, {'ok': False, 'error': str(exc)})
            except Exception as exc:                 # noqa: BLE001
                log.exception('%s %s', method, url.path)
                return self._json(500, {'ok': False, 'error': str(exc)[:400]})

        def do_GET(self):  # noqa: N802
            self._route('GET')

        def do_POST(self):  # noqa: N802
            self._route('POST')

    return Handler


def main():
    logging.basicConfig(level=os.getenv('JANITOR_LOG_LEVEL', 'INFO'), format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    j = Janitor()
    threading.Thread(target=j.scheduler, name='auto-clean', daemon=True).start()
    host, _, port = LISTEN.rpartition(':')
    srv = ThreadingHTTPServer((host or '0.0.0.0', int(port)), make_handler(j))
    srv.daemon_threads = True
    s = j.settings()
    log.info('TapTap disk helper %s — auto-clean %s (at %s%%, down to %s%%); Docker %s; token %s', VERSION,
             'on' if s['enabled'] else 'off', s['at'], s['to'], 'found' if j.docker.available() else 'not mounted',
             'required' if TOKEN else 'not set')
    srv.serve_forever()


if __name__ == '__main__':
    main()
