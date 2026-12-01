"""Instant saves: creating or editing a voucher or a member never waits for the router.

What people saw
---------------
Pressing Create, Disable, Add time, Block, Reset devices, a new password or a new profile kept the page spinning
while TapTap opened an API connection to the router, wrote the change and read it back — seconds on a good line,
up to the connection timeout when the router was slow or offline. New vouchers and members were even sent twice:
once by the fast lane when they were saved (core/voucher_fastlane.py) and once more by the page itself.

What this module does
---------------------
* For a staff member's POST on a business page (the website and the phone app — see ``InstantMiddleware``), the
  steps that talk to a router directly are **queued instead of run**: the page answers at once and the voucher
  worker does the router part a moment later. Nothing changes for customers' login pages, router check-ins or
  background jobs: they still run every step themselves (the login guarantee depends on that).
* Router steps run **one at a time per voucher, in the order they were asked for** (disable → enable never ends
  disabled on the router), on the ``vouchers`` queue; without a worker they run in a background thread.
* Every step is kept for a while: ``state()`` says what the router has for a voucher right now and what is still
  being sent, and ``/vouchers/<id>/live/`` serves it to the pages (static/js/router-live.js shows it as a badge
  that turns "On the router ✓" by itself).
* The voucher's history line written with "sending" is corrected with the router's real answer when it comes.

New vouchers and members, plan changes and edits that only change TapTap's own record are sent by the fast lane
when they are saved — the pages no longer push them a second time.
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager

from django.core.cache import cache
from django.db import transaction

logger = logging.getLogger('taptap.instant')

SENDING = 'Sending to the router now'      # history lines say this until the router answers
JOB_TTL = 3600                             # how long a step's outcome is kept for the pages
LOCK_TTL = 120
KEEP = 7 * 86400                           # a voucher's step counter is kept this long after its last change
MAX_WAIT_LOCK = 40                         # seconds a second worker waits for the first one of the same voucher
_local = threading.local()

# What may be queued: name → (module, function). Arguments are plain values (ids, text, numbers).
STEPS = {
    'apply': ('core.voucher_history', '_router_apply'),       # disable · enable (+time) · reset session
    'password': ('core.members', '_push_password'),            # a member's new password
    'heal': ('core.voucher_fastlane', '_heal_api'),            # reset devices: the exact router user, sessions cleared
    'profile': ('core.voucher_push', 'set_router_profile'),    # move a hotspot user onto another profile
    'rename': ('core.voucher_codes', '_rename_on_router'),     # a new code / username
    'push': ('core.views_agents', 'push_one'),                 # "Send to the router again" / Fix on router (members)
    'sync': ('core.instant', 'sync_after'),                    # the fast lane's send, kept AFTER the steps above
    'freeze': ('core.voucher_freeze', '_router_set_job'),      # pause / unpause (one call for all on the router)
}
LABELS = {'apply': {'disable': 'Switch off on the router', 'enable': 'Switch on on the router', 'reset': 'Sign out on the router'},
          'freeze': {'freeze': 'Pause on the router', 'unfreeze': 'Unpause on the router'},
          'password': 'New password on the router', 'heal': 'Reset devices on the router', 'profile': 'New profile on the router',
          'rename': 'New name on the router', 'push': 'Send to the router', 'sync': 'Bring the router up to date'}


# ─────────────────────────────── when steps are queued ───────────────────────────────

def deferring():
    """True while a staff save is being handled: router steps are queued instead of run."""
    return getattr(_local, 'on', 0) > 0 and not getattr(_local, 'inside', False)


@contextmanager
def deferred():
    """Router steps asked for inside are queued; they start when the block ends without an error (the page has
    written everything, including the history line that says "sending"). After an error they are cancelled."""
    outer = getattr(_local, 'on', 0) == 0
    if outer:
        _local.queued = []
    _local.on = getattr(_local, 'on', 0) + 1
    ok = False
    try:
        yield
        ok = True
    finally:
        _local.on -= 1
        if outer:
            todo, _local.queued = getattr(_local, 'queued', []), []
            for pk, n in todo:
                if not ok:
                    _cancel(pk, n)
            if ok:
                for pk in dict.fromkeys(pk for pk, _ in todo):
                    transaction.on_commit(lambda pk=pk: kick(pk))


def _cancel(pk, n):
    job = cache.get(_k(pk, 'j', n))
    if job and job.get('state') == 'queued':
        job.update(state='cancelled', text='The change was not saved', done=time.time())
        cache.set(_k(pk, 'j', n), job, JOB_TTL)


class InstantMiddleware:
    """Staff POSTs on business pages (website and phone app) answer without waiting for routers."""

    SKIP = ('/p/', '/b/', '/n/', '/ag/', '/agent/', '/platform/', '/admin/')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (request.method == 'POST' and getattr(request, 'tt_business', None) is not None
                and getattr(request.user, 'is_authenticated', False) and not request.path.startswith(self.SKIP)):
            try:
                with deferred():
                    response = self.get_response(request)
                    if response.status_code >= 500:
                        raise _Failed(response)       # the save failed: its router steps are cancelled
            except _Failed as failed:
                return failed.response
            return response
        return self.get_response(request)


class _Failed(Exception):
    def __init__(self, response):
        self.response = response


# ─────────────────────────────── queueing a step ───────────────────────────────

def _k(pk, part, n=''):
    return f'tt:rjob:{part}:{pk}' + (f':{n}' if n != '' else '')


def later(voucher, step, *args, action='', also=(), **kwargs):
    """Queue a router step for this voucher; the worker runs it after the current transaction commits.
    ``also``: other vouchers the same step is for (one router call for many) — their history is corrected too.
    Returns the job number."""
    if step not in STEPS:
        raise ValueError(f'unknown router step {step}')
    pk = voucher.pk
    cache.add(_k(pk, 'n'), 0, KEEP)
    try:
        n = cache.incr(_k(pk, 'n'))
    except ValueError:                        # the counter expired between add and incr
        cache.set(_k(pk, 'n'), 1, KEEP)
        n = 1
    label = LABELS[step].get(action, 'Router update') if isinstance(LABELS[step], dict) else LABELS[step]
    cache.set(_k(pk, 'j', n), {'n': n, 'step': step, 'action': action, 'args': list(args), 'kwargs': kwargs,
                               'label': label, 'state': 'queued', 'text': '', 'at': time.time(), 'done': None, 'also': list(also),
                               'router': getattr(voucher.router, 'name', '') if voucher.router_id else ''}, JOB_TTL)
    if getattr(_local, 'on', 0) > 0:
        _local.queued.append((pk, n))         # started when the page is done (deferred())
    else:
        transaction.on_commit(lambda: kick(pk))
    return n


def kick(pk):
    """Start the worker for this voucher's queue (the voucher worker; a thread when there is none)."""
    from django.conf import settings
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        run_queue(pk)                          # tests / no-Redis setups: right here, after the commit
        return
    try:
        from .tasks import instant_router_task
        instant_router_task.delay(pk)
    except Exception:                          # broker unreachable: still never block the page
        logger.warning('instant: no worker queue — running %s in a thread', pk)
        threading.Thread(target=run_queue, args=(pk,), daemon=True, name=f'instant-{pk}').start()


# ─────────────────────────────── running the queue (worker) ───────────────────────────────

def run_queue(pk):
    """Run every step still queued for this voucher, oldest first. One runner per voucher at a time."""
    waited = 0.0
    while not cache.add(_k(pk, 'lock'), 1, LOCK_TTL):
        if waited >= MAX_WAIT_LOCK:
            return 0                           # the runner that holds the lock does these steps too
        time.sleep(0.5)
        waited += 0.5
    done = 0
    try:
        while True:
            last = int(cache.get(_k(pk, 'd')) or 0)
            top = int(cache.get(_k(pk, 'n')) or 0)
            if last > top:                     # the counter expired and started again: so does the pointer
                last = 0
            if last >= top:
                break
            n = last + 1
            job = cache.get(_k(pk, 'j', n))
            if job and job.get('state') == 'queued':
                _run(pk, job)
                done += 1
            cache.set(_k(pk, 'd'), n, KEEP)
    finally:
        cache.delete(_k(pk, 'lock'))
    return done


def _run(pk, job):
    from importlib import import_module
    from .models import Voucher
    job['state'] = 'running'
    cache.set(_k(pk, 'j', job['n']), job, JOB_TTL)
    t0 = time.time()
    v = Voucher.all_objects.filter(pk=pk).select_related('router', 'business').first()
    ok, text = False, 'The voucher no longer exists'
    if v is not None:
        mod, name = STEPS[job['step']]
        fn = getattr(import_module(mod), name)
        kwargs = dict(job.get('kwargs') or {})
        if 'user' in kwargs:
            kwargs['user'] = _user(kwargs['user'])
        _local.inside = True
        try:
            res = fn(v, *job.get('args') or [], **kwargs)
            ok, text = _outcome(job['step'], res)
        except Exception as exc:              # noqa: BLE001 — the router answered with an error / is offline
            logger.info('instant: %s for voucher %s failed: %s', job['step'], pk, exc)
            ok, text = False, f'Router update failed: {exc}'
        finally:
            _local.inside = False
    job.update(state='done' if ok else 'failed', text=str(text)[:300], done=time.time(), took=round(time.time() - t0, 2))
    cache.set(_k(pk, 'j', job['n']), job, JOB_TTL)
    _correct_history(pk, job)
    return ok


def _user(pk):
    if not pk:
        return None
    from django.contrib.auth import get_user_model
    return get_user_model().objects.filter(pk=pk).first()


def _outcome(step, res):
    """Every queued function returns its own shape: make it (ok, text)."""
    if step == 'heal':                         # _heal_api returns the text; failures raise
        return True, res
    if step == 'push':                         # True, or the router's error
        return (True, 'On the router') if res is True else (False, str(res))
    if step == 'sync':
        return True, res
    if step == 'profile':                      # (ok, message)
        return bool(res[0]), res[1]
    return bool(res[2]), res[1]                # (via, text, ok)


def _correct_history(pk, job):
    """The history line written while the step was still queued now says what the router answered."""
    try:
        from datetime import datetime, timedelta, timezone as dt_tz
        from .models import VoucherEvent
        since = datetime.fromtimestamp(job['at'], tz=dt_tz.utc) - timedelta(seconds=10)
        for vid in [pk, *(job.get('also') or [])]:
            ev = (VoucherEvent.objects.filter(voucher_id=vid, router_result=SENDING, created_at__gte=since)
                  .order_by('pk').first())
            if ev is not None:
                VoucherEvent.objects.filter(pk=ev.pk).update(router_result=job['text'][:255])
    except Exception:
        logger.exception('instant: history line for voucher %s', pk)


# ─────────────────────────────── the fast lane, in order ───────────────────────────────

def queued_here():
    """Voucher ids that got router steps queued by the save being handled right now."""
    return {pk for pk, _ in getattr(_local, 'queued', None) or []} if getattr(_local, 'on', 0) > 0 else set()


def sync_later(pk):
    """The fast lane's send of this voucher goes into its step queue, after the steps already there — so an
    'add time' step (relative to the router's own counter) always runs BEFORE the full user is written, exactly as
    when the page did it itself. Without the order the time could be added twice."""
    from .models import Voucher
    v = Voucher.all_objects.filter(pk=pk).select_related('router').first()
    if v is not None:
        later(v, 'sync')


def sync_after(voucher):
    from .voucher_fastlane import sync_now
    out = sync_now([voucher.pk], force=True)
    return '; '.join(f'{k}: {v}' for k, v in out.items()) or 'Nothing to send'


# ─────────────────────────────── what the pages show ───────────────────────────────

def jobs(pk, limit=6):
    top = int(cache.get(_k(pk, 'n')) or 0)
    out = []
    for n in range(top, max(0, top - limit), -1):
        j = cache.get(_k(pk, 'j', n))
        if j:
            out.append({k: j.get(k) for k in ('n', 'label', 'state', 'text', 'at', 'done', 'took', 'router')})
    return out


def state(voucher):
    """What the router has for this voucher right now, in one line, and whether that is still changing."""
    from .voucher_history import channel
    router = voucher.router if voucher.router_id else None
    recent = jobs(voucher.pk)
    busy_jobs = [j for j in recent if j['state'] in ('queued', 'running')]
    failed = next((j for j in recent if j['state'] == 'failed'), None)
    sync = voucher.mikrotik_sync_status or ''
    name = router.name if router else ''
    via = channel(router) if router else ''
    if not router:
        level, line, busy = 'mute', 'No router chosen — it works once a router is picked', False
    elif busy_jobs:
        level, line, busy = 'wait', f'{busy_jobs[-1]["label"]}: sending to {name}…', True
    elif sync in ('Pending', 'Queued'):
        level, busy = 'wait', True
        line = (f'Waiting for {name} to check in (a few seconds)…' if via == 'TapTap Link'
                else f'Sending to {name}…')
    elif failed and failed.get('done') and time.time() - failed['done'] < 600 and sync != 'Synced':
        level, line, busy = 'warn', f'{name} did not take it yet ({failed["text"][:120]}) — TapTap keeps trying', False
    elif sync == 'Error' or (voucher.mikrotik_sync_error and sync != 'Synced'):
        level, line, busy = 'warn', f'{name}: {(voucher.mikrotik_sync_error or "not confirmed yet")[:140]} — TapTap keeps trying', False
    elif sync == 'Held':
        level, line, busy = 'mute', f'Held for {name} — your Sync control sends it later', False
    else:
        done = next((j for j in recent if j['state'] == 'done'), None)
        level, busy = 'good', False
        line = f'On {name}' + (f' · {done["label"].lower()} done in {done["took"]:.1f} s' if done and done.get('took') is not None
                               and done.get('done') and time.time() - done['done'] < 120 else '')
    return {'ok': True, 'id': voucher.pk, 'code': voucher.code, 'router': name, 'via': via, 'sync': sync,
            'level': level, 'line': line, 'busy': busy, 'jobs': recent}
