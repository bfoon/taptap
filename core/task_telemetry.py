"""Background-task telemetry for Platform › Server: how often each Celery task runs, how long it takes, and how much
it grows the worker process that ran it.

Connected in config/celery.py (task_prerun / task_postrun / task_failure). Totals live in Redis (one hash per task
name, plus a short list of the latest runs), so every worker writes to the same place and the web app reads them
without touching the workers. Recording never raises: telemetry must never break a task.

What "memory growth" means: the resident memory (RSS) of the worker child after the task minus before it. Python
rarely gives memory back to the system, so a task that loads a large queryset leaves its child bigger for good —
exactly the pattern that ended in OOM kills. A task with a large total growth is the one to fix first.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time

logger = logging.getLogger('taptap.tasks')

PREFIX = 'tt:taskstat:'
NAMES_KEY = PREFIX + 'names'
RECENT_KEY = PREFIX + 'recent'
RECENT_MAX = 300
KEEP_SECONDS = 7 * 86400

_PAGE = os.sysconf('SC_PAGE_SIZE') if hasattr(os, 'sysconf') else 4096
_running = {}
_lock = threading.Lock()


def rss_kb():
    """Resident memory of this process, in KB (Linux /proc; 0 elsewhere)."""
    try:
        with open('/proc/self/statm', 'rb') as fh:
            return int(fh.read().split()[1]) * _PAGE // 1024
    except Exception:
        return 0


def _redis():
    """The raw Redis client behind Django's cache, or None (local memory cache in tests / dev)."""
    try:
        from django.core.cache import cache
        client = getattr(cache, '_cache', None)
        if client is None or not hasattr(client, 'get_client'):
            return None
        return client.get_client(write=True)
    except Exception:
        return None


def started(task_id, task):
    if not task_id:
        return
    with _lock:
        _running[task_id] = (time.monotonic(), rss_kb(), getattr(task, 'name', '') or '')


def finished(task_id, task, state='SUCCESS'):
    with _lock:
        begun = _running.pop(task_id, None)
    if not begun:
        return
    t0, rss0, name = begun
    name = name or getattr(task, 'name', '') or 'unknown'
    record(name, (time.monotonic() - t0) * 1000.0, rss0, rss_kb(), ok=(state == 'SUCCESS'))


def record(name, ms, rss_before, rss_after, ok=True):
    try:
        _record(name, ms, rss_before, rss_after, ok)
    except Exception:
        logger.debug('task telemetry for %s', name, exc_info=True)


def _record(name, ms, rss_before, rss_after, ok):
    ms = max(0.0, float(ms))
    growth = max(0, int(rss_after) - int(rss_before))
    now = time.time()
    short = name.rsplit('.', 1)[-1]
    run = {'t': round(now, 1), 'task': short, 'ms': round(ms, 1), 'rss': int(rss_after), 'grew': growth, 'ok': bool(ok),
           'worker': f'{socket.gethostname()}:{os.getpid()}'}
    r = _redis()
    if r is not None:
        key = PREFIX + short
        p = r.pipeline(transaction=False)
        p.sadd(NAMES_KEY, short)
        p.hincrby(key, 'runs', 1)
        if not ok:
            p.hincrby(key, 'failures', 1)
        p.hincrbyfloat(key, 'ms_total', ms)
        p.hincrby(key, 'grew_kb_total', growth)
        p.hset(key, mapping={'last_ms': round(ms, 1), 'last_at': round(now, 1), 'last_rss_kb': int(rss_after)})
        p.lpush(RECENT_KEY, json.dumps(run))
        p.ltrim(RECENT_KEY, 0, RECENT_MAX - 1)
        p.expire(key, KEEP_SECONDS)
        p.expire(NAMES_KEY, KEEP_SECONDS)
        p.expire(RECENT_KEY, KEEP_SECONDS)
        p.execute()
        # maxima need a read-compare-write; a lost race only under-reports a peak by one run
        cur = r.hmget(key, 'ms_max', 'grew_kb_max', 'rss_kb_max')
        upd = {}
        if ms > float(cur[0] or 0):
            upd['ms_max'] = round(ms, 1)
        if growth > int(float(cur[1] or 0)):
            upd['grew_kb_max'] = growth
        if rss_after > int(float(cur[2] or 0)):
            upd['rss_kb_max'] = int(rss_after)
        if upd:
            r.hset(key, mapping=upd)
        return
    # No Redis (tests, a laptop without it): keep the same shape in Django's cache.
    from django.core.cache import cache
    stats = cache.get(PREFIX + 'all') or {}
    s = stats.setdefault(short, {'runs': 0, 'failures': 0, 'ms_total': 0.0, 'grew_kb_total': 0, 'ms_max': 0.0,
                                 'grew_kb_max': 0, 'rss_kb_max': 0})
    s['runs'] += 1
    s['failures'] += 0 if ok else 1
    s['ms_total'] += ms
    s['grew_kb_total'] += growth
    s['ms_max'] = max(s['ms_max'], round(ms, 1))
    s['grew_kb_max'] = max(s['grew_kb_max'], growth)
    s['rss_kb_max'] = max(s['rss_kb_max'], int(rss_after))
    s.update(last_ms=round(ms, 1), last_at=round(now, 1), last_rss_kb=int(rss_after))
    cache.set(PREFIX + 'all', stats, KEEP_SECONDS)
    recent = cache.get(RECENT_KEY) or []
    cache.set(RECENT_KEY, ([run] + recent)[:RECENT_MAX], KEEP_SECONDS)


def _num(v, cast=float):
    try:
        return cast(float(v))
    except (TypeError, ValueError):
        return cast(0)


def snapshot():
    """{'tasks': [...per task, heaviest memory growth first], 'recent': [...latest runs]} for the Server page."""
    tasks, recent = [], []
    r = _redis()
    if r is not None:
        try:
            names = sorted(x.decode() if isinstance(x, bytes) else str(x) for x in (r.smembers(NAMES_KEY) or []))
            p = r.pipeline(transaction=False)
            for n in names:
                p.hgetall(PREFIX + n)
            rows = p.execute()
            for n, h in zip(names, rows):
                h = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v) for k, v in (h or {}).items()}
                if h:
                    tasks.append(_row(n, h))
            recent = [json.loads(x) for x in (r.lrange(RECENT_KEY, 0, 119) or [])]
        except Exception:
            logger.debug('task telemetry snapshot', exc_info=True)
    else:
        from django.core.cache import cache
        tasks = [_row(n, h) for n, h in sorted((cache.get(PREFIX + 'all') or {}).items())]
        recent = (cache.get(RECENT_KEY) or [])[:120]
    tasks.sort(key=lambda t: (t['grew_mb_total'], t['ms_total']), reverse=True)
    return {'tasks': tasks, 'recent': recent}


def _row(name, h):
    runs = max(1, _num(h.get('runs'), int))
    ms_total = _num(h.get('ms_total'))
    return {
        'task': name,
        'runs': _num(h.get('runs'), int),
        'failures': _num(h.get('failures'), int),
        'avg_ms': round(ms_total / runs, 1),
        'max_ms': round(_num(h.get('ms_max')), 1),
        'last_ms': round(_num(h.get('last_ms')), 1),
        'ms_total': round(ms_total, 1),
        'grew_mb_total': round(_num(h.get('grew_kb_total')) / 1024, 1),
        'grew_mb_max': round(_num(h.get('grew_kb_max')) / 1024, 1),
        'rss_mb_max': round(_num(h.get('rss_kb_max')) / 1024, 1),
        'last_rss_mb': round(_num(h.get('last_rss_kb')) / 1024, 1),
        'last_at': _num(h.get('last_at')),
    }


def reset():
    """Start counting afresh (Server page › Reset task stats)."""
    r = _redis()
    if r is not None:
        try:
            names = [x.decode() if isinstance(x, bytes) else str(x) for x in (r.smembers(NAMES_KEY) or [])]
            if names:
                r.delete(*[PREFIX + n for n in names])
            r.delete(NAMES_KEY, RECENT_KEY)
        except Exception:
            logger.debug('task telemetry reset', exc_info=True)
        return
    from django.core.cache import cache
    cache.delete_many([PREFIX + 'all', RECENT_KEY])
