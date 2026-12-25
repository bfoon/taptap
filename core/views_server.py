"""Platform › Server — the Debian host and its Docker containers, for platform staff (superusers) only.

The page is static HTML; static/js/server-monitor.js fills it from /platform/server/api/<kind>/, which relays the
host monitor agent (core/server_monitor.py) and adds the Celery task telemetry (core/task_telemetry.py).
"""
import csv
import time

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from . import server_monitor as sm
from .views_platform import audit, superuser_required

# kind -> (agent path, seconds of shared cache, allowed query parameters)
RELAY = {
    'overview': ('/v1/overview', 2, ()),
    'history': ('/v1/history', 20, ('range',)),
    'incidents': ('/v1/incidents', 15, ('days', 'kind')),
    'security': ('/v1/security', 30, ('hours',)),
    'checks': ('/v1/checks', 60, ()),
    'alerts': ('/v1/alerts', 15, ()),
    'processes': ('/v1/processes', 3, ()),
}


@superuser_required
def server(request):
    return render(request, 'core/platform/server.html', {'monitor_url': sm.base_url()})


def _unavailable(exc):
    return JsonResponse({'ok': False, 'unavailable': True, 'error': str(exc), 'monitor_url': sm.base_url()}, status=503)


@superuser_required
def server_api(request, kind):
    if kind == 'tasks':
        from .task_telemetry import snapshot
        return JsonResponse({'ok': True, **snapshot(), 't': time.time()})
    if kind == 'logs':
        container = (request.GET.get('container') or '').strip()[:80]
        try:
            tail = max(10, min(int(request.GET.get('tail') or 300), 2000))
        except ValueError:
            tail = 300
        try:
            data = sm.fetch('/v1/logs', {'container': container, 'tail': tail, 'since': request.GET.get('since') or ''}, timeout=20)
        except sm.MonitorUnavailable as exc:
            return _unavailable(exc)
        if not request.GET.get('follow'):
            # Container logs can contain customer details: every opening is in the support log (refreshes are not).
            audit(request, None, 'Server: viewed container logs', f'{container} (last {tail} lines)')
        return JsonResponse(data, status=200 if data.get('lines') is not None else 404)
    if kind not in RELAY:
        return JsonResponse({'ok': False, 'error': 'unknown'}, status=404)
    path, seconds, allowed = RELAY[kind]
    params = {k: (request.GET.get(k) or '')[:20] for k in allowed}
    try:
        data = sm.fetch(path, params, timeout=8 if kind in ('history', 'incidents', 'security') else 4, cache_seconds=seconds)
    except sm.MonitorUnavailable as exc:
        return _unavailable(exc)
    if kind == 'history' and request.GET.get('format') == 'csv':
        return _history_csv(data)
    if kind in ('alerts', 'overview'):
        from .server_backup import alerts as backup_alerts
        extra = backup_alerts()
        try:
            from .disk_care import alerts as disk_alerts
            extra = extra + disk_alerts()
        except Exception:                          # the disk helper never breaks the server page
            pass
        try:
            from .views_mobile_reports import alerts as app_alerts
            extra = extra + app_alerts()
        except Exception:                          # the app's reports never break the server page
            pass
        if extra:
            data = {**data, 'alerts': list(data.get('alerts') or []) + extra}
    return JsonResponse(data)


def _history_csv(data):
    resp = HttpResponse(content_type='text/csv')
    resp['Content-Disposition'] = f'attachment; filename="server-history-{data.get("range", "24h")}.csv"'
    w = csv.writer(resp)
    host = data.get('host') or {}
    cols = [c for c in ('cpu', 'cpu_max', 'iowait', 'mem', 'mem_max', 'mem_total', 'cache', 'swap', 'load1', 'rx', 'tx', 'dr', 'dw',
                        'disk_pct', 'psi_mem', 'oom') if c in host]
    names = sorted((data.get('containers') or {}).keys())
    w.writerow(['time_utc'] + [f'host_{c}' for c in cols] + [f'{n}_mem_bytes' for n in names] + [f'{n}_cpu_pct' for n in names])
    for i, t in enumerate(data.get('t') or []):
        row = [time.strftime('%Y-%m-%d %H:%M', time.gmtime(t))]
        row += [host[c][i] if host[c][i] is not None else '' for c in cols]
        row += [(data['containers'][n]['mem'][i] if data['containers'][n]['mem'][i] is not None else '') for n in names]
        row += [(data['containers'][n]['cpu'][i] if data['containers'][n]['cpu'][i] is not None else '') for n in names]
        w.writerow(row)
    return resp


@superuser_required
@require_POST
def server_tasks_reset(request):
    from .task_telemetry import reset
    reset()
    audit(request, None, 'Server: reset task statistics', '')
    return JsonResponse({'ok': True})


# ─────────────────────────── Backups (tools/backup) ───────────────────────────
import json as _json
import re as _re

from django.http import StreamingHttpResponse
from django.views.decorators.http import require_GET

from . import server_backup as sb

_BACKUP_NAME = _re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.tar$')
_DB_NAME = _re.compile(r'^[A-Za-z0-9_]{1,63}$')


def _backup_unavailable(exc):
    return JsonResponse({'ok': False, 'unavailable': True, 'error': str(exc), 'backup_url': sb.base_url()}, status=503)


def _relay(method, path, payload=None, timeout=30):
    try:
        code, data = sb.call(method, path, payload, timeout=timeout)
    except sb.BackupUnavailable as exc:
        return _backup_unavailable(exc)
    return JsonResponse(data, status=code, safe=False)


def _payload(request):
    try:
        return _json.loads(request.body or b'{}')
    except ValueError:
        return {}


@superuser_required
@require_GET
def backup_status(request):
    return _relay('GET', '/v1/status', timeout=30)


@superuser_required
@require_POST
def backup_create(request):
    p = _payload(request)
    kind = p.get('kind') if p.get('kind') in ('full', 'database', 'setup') else 'full'
    resp = _relay('POST', '/v1/backups', {'kind': kind, 'include_env': bool(p.get('include_env', True)),
                                          'label': str(p.get('label', ''))[:120]})
    if resp.status_code == 202:
        audit(request, None, 'Server: backup started', f'{kind}' + ('' if p.get('include_env', True) else ' (without .env)'))
    return resp


@superuser_required
@require_GET
def backup_job(request, job_id):
    return _relay('GET', f'/v1/jobs/{job_id}')


@superuser_required
def backup_file(request, name, action):
    if not _BACKUP_NAME.match(name):
        return JsonResponse({'ok': False, 'error': 'bad name'}, status=400)
    quoted = sb.urllib.parse.quote(name)
    if action == 'download' and request.method == 'GET':
        try:
            upstream = sb.open_request('GET', f'/v1/backups/{quoted}/file', timeout=120)
        except sb.BackupUnavailable as exc:
            return _backup_unavailable(exc)
        if upstream.status != 200:
            body = upstream.read()
            upstream.close()
            return HttpResponse(body, status=upstream.status, content_type='application/json')

        def stream():
            try:
                while True:
                    chunk = upstream.read(1024 * 1024)
                    if not chunk:
                        break
                    yield chunk
            finally:
                upstream.close()
        resp = StreamingHttpResponse(stream(), content_type='application/x-tar')
        if upstream.getheader('Content-Length'):
            resp['Content-Length'] = upstream.getheader('Content-Length')
        resp['Content-Disposition'] = f'attachment; filename="{name}"'
        resp['Cache-Control'] = 'no-store'
        resp['X-Accel-Buffering'] = 'no'
        audit(request, None, 'Server: downloaded a backup', name)
        return resp
    if action == 'analyze' and request.method == 'GET':
        return _relay('GET', f'/v1/backups/{quoted}/analyze', timeout=180)
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'method'}, status=405)
    if action == 'test':
        resp = _relay('POST', f'/v1/backups/{quoted}/test')
        if resp.status_code == 202:
            audit(request, None, 'Server: test restore', name)
        return resp
    if action == 'restore':
        p = _payload(request)
        body = {'database': bool(p.get('database')), 'setup': [str(x)[:80] for x in (p.get('setup') or [])][:20],
                'routers': bool(p.get('routers')), 'safety': bool(p.get('safety', True)), 'confirm': str(p.get('confirm', ''))[:80]}
        resp = _relay('POST', f'/v1/backups/{quoted}/restore', body)
        if resp.status_code == 202:
            parts = (['database'] if body['database'] else []) + body['setup'] + (['router backups'] if body['routers'] else [])
            audit(request, None, 'Server: RESTORE started', f'{name}: ' + ', '.join(parts))
        return resp
    if action == 'delete':
        resp = _relay('DELETE', f'/v1/backups/{quoted}')
        if resp.status_code == 200:
            audit(request, None, 'Server: deleted a backup', name)
        return resp
    return JsonResponse({'ok': False, 'error': 'unknown action'}, status=404)


@superuser_required
@require_POST
def backup_database(request, name, action):
    if not _DB_NAME.match(name):
        return JsonResponse({'ok': False, 'error': 'bad name'}, status=400)
    if action == 'switch':
        resp = _relay('POST', f'/v1/databases/{name}/switch', {'confirm': str(_payload(request).get('confirm', ''))[:80]})
        if resp.status_code == 202:
            audit(request, None, 'Server: switched the database back', name)
        return resp
    if action == 'delete':
        resp = _relay('DELETE', f'/v1/databases/{name}', timeout=600)
        if resp.status_code == 200:
            audit(request, None, 'Server: deleted a kept database', name)
        return resp
    return JsonResponse({'ok': False, 'error': 'unknown action'}, status=404)


@superuser_required
@require_POST
def backup_upload(request, upload_id):
    """One piece of a backup file coming from the browser (raw bytes, a few MB each): relayed without being held in
    memory or parsed, so no request-size limit of Django applies."""
    if not _re.fullmatch(r'[a-f0-9]{16,40}', upload_id):
        return JsonResponse({'ok': False, 'error': 'bad upload id'}, status=400)
    try:
        offset = int(request.GET.get('offset', '0'))
        length = int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        return JsonResponse({'ok': False, 'error': 'bad request'}, status=400)
    if length <= 0 or length > 64 * 1024 * 1024:
        return JsonResponse({'ok': False, 'error': 'pieces must be 1 byte to 64 MB'}, status=400)

    class Body:
        def __init__(self):
            self.left = length

        def read(self, n=65536):
            if self.left <= 0:
                return b''
            data = request.read(min(n, self.left, 1024 * 1024))
            self.left -= len(data)
            return data
    try:
        upstream = sb.open_request('PUT', f'/v1/uploads/{upload_id}?offset={offset}', body=Body(),
                                   headers={'Content-Length': str(length), 'Content-Type': 'application/octet-stream'}, timeout=120)
        data = upstream.read()
        upstream.close()
    except sb.BackupUnavailable as exc:
        return _backup_unavailable(exc)
    return HttpResponse(data, status=upstream.status, content_type='application/json')


@superuser_required
@require_POST
def backup_upload_finish(request, upload_id):
    if not _re.fullmatch(r'[a-f0-9]{16,40}', upload_id):
        return JsonResponse({'ok': False, 'error': 'bad upload id'}, status=400)
    filename = str(_payload(request).get('filename', ''))[:200]
    resp = _relay('POST', f'/v1/uploads/{upload_id}/finish', {'filename': filename}, timeout=300)
    if resp.status_code == 200:
        audit(request, None, 'Server: uploaded a backup', filename)
    return resp


# ─────────────────────────── Disk (core/disk_care.py, tools/janitor) ───────────────────────────
import urllib.parse

from django.core.cache import cache

from . import disk_care as dc


@superuser_required
@require_GET
def disk_status(request):
    return JsonResponse(dc.overview(fresh=bool(request.GET.get('fresh'))))


@superuser_required
@require_GET
def disk_biggest(request):
    path = (request.GET.get('path') or '/')[:300]
    try:
        q = {'path': path} | ({'fresh': '1'} if request.GET.get('fresh') else {})
        code, data = dc.call('GET', '/v1/biggest?' + urllib.parse.urlencode(q), timeout=45)
    except dc.JanitorUnavailable as exc:
        return JsonResponse({'ok': False, 'unavailable': True, 'error': str(exc)}, status=503)
    return JsonResponse(data, status=code)


@superuser_required
@require_POST
def disk_clean(request):
    b = _payload(request)
    rid = str(b.get('recipe', ''))[:40]
    dry = bool(b.get('dry_run', True))
    who = request.user.get_full_name() or request.user.get_username()
    try:
        if rid in dc.RECIPES:
            data = dc.preview(rid) if dry else dc.clean(rid, by=who)
            code = 200
        else:
            code, data = dc.call('POST', '/v1/clean', {'recipe': rid, 'dry_run': dry, 'by': who}, timeout=900)
    except dc.JanitorUnavailable as exc:
        return JsonResponse({'ok': False, 'unavailable': True, 'error': str(exc)}, status=503)
    except ValueError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
    except RuntimeError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=409)
    if not dry and code == 200:
        cache.delete('tt:disk:facts')
        audit(request, None, 'Server: disk clean-up', f"{data.get('title', rid)}: freed {dc.human(data.get('freed'))}, "
                                                      f"{data.get('count', 0)} item(s)")
    return JsonResponse(data, status=code)


@superuser_required
@require_POST
def disk_auto(request):
    b = _payload(request)
    s = dc.save_auto(b)
    audit(request, None, 'Server: disk auto-clean', f"{'on' if s.get('enabled') else 'off'} at {s.get('at')}% → {s.get('to')}%")
    return JsonResponse({'ok': True, **s})


@superuser_required
@require_POST
def disk_trash(request):
    b = _payload(request)
    try:
        res = dc.put_back(str(b.get('kind', '')), str(b.get('stamp', ''))[:20])
    except (FileNotFoundError, KeyError):
        return JsonResponse({'ok': False, 'error': 'That trash batch is gone.'}, status=404)
    cache.delete('tt:disk:facts')
    audit(request, None, 'Server: disk trash put back', f"{b.get('kind')} {b.get('stamp')}: {res['back']} file(s)")
    return JsonResponse({'ok': True, **res})
