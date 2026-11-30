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
