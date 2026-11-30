"""The phone app reporting on itself — POST /api/mobile/v1/reports/ — and Platform › Server › Phone app.

The app keeps a short trail of what it was doing (breadcrumbs) and, after it starts again, sends:

    crash      a Java/Kotlin exception that closed it (stack trace, caught by MainActivity)
    native     Android's own record of a crash in native code (e.g. WebRTC, signal 11)
    anr        Android's record of the app freezing, with the main thread's trace
    killed     Android closed it (low memory, battery saver, excessive CPU…) — only when it mattered (during a call)
    call_lost  a call was on and the app stopped without ending it — with the call's last steps
    error      a Dart error it survived (rate-limited on the phone)
    call       after every call: how long, how good (round trip, lost audio, relay or direct), why it ended

Nothing here is needed for the app to work: a report that cannot be sent waits on the phone for the next start.
"""
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from datetime import timezone as dt_tz

from django.core.cache import cache
from django.db.models import Count
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

from .views_mobile import _body, _business, _err, _signed_in
from .views_platform import superuser_required

KINDS = {'crash', 'native', 'anr', 'killed', 'call_lost', 'error', 'call'}
PER_POST = 25
PER_DAY = 300                       # per phone: a phone stuck in a crash loop cannot flood the table
DETAIL_MAX = 20000
DATA_MAX = 24000
KEEP_DAYS = 90


def _when(v):
    now = timezone.now()
    try:
        if isinstance(v, (int, float)):
            t = datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=dt_tz.utc)
        else:
            t = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
            if timezone.is_naive(t):
                t = timezone.make_aware(t, dt_tz.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        return now
    # a phone with a wrong clock: keep it, but never in the future or before the app existed
    return min(max(t, now - timedelta(days=KEEP_DAYS)), now)


def fingerprint(kind, title, detail):
    """Same problem → same fingerprint: the kind, the title without numbers, and the first app frames of the stack."""
    import re
    norm = re.sub(r'0x[0-9a-f]+|\d+', '#', (title or '').lower())[:160]
    frames = [ln.strip() for ln in (detail or '').splitlines() if ln.strip().startswith('at ') or ln.strip().startswith('#')][:4]
    return hashlib.sha1(f'{kind}|{norm}|{"|".join(frames)}'.encode()).hexdigest()[:40]


def _prune():
    if cache.add('tt:mobrep:prune', 1, 3600):
        from .models_mobile import MobileReport
        MobileReport.objects.filter(happened_at__lt=timezone.now() - timedelta(days=KEEP_DAYS)).delete()


@_signed_in
def reports(request):
    if request.method != 'POST':
        return _err('Use POST.', 405)
    from .models_mobile import MobileReport
    d = _body(request)
    items = d.get('reports')
    if not isinstance(items, list):
        return _err('Nothing to report.')
    dev = getattr(request, 'tt_mobile', None)
    who = f'dev{dev.pk}' if dev is not None else f'user{request.user.pk}'
    day_key = f'tt:mobrep:n:{who}:{timezone.localdate():%Y%m%d}'
    cache.add(day_key, 0, 86400)
    kept, skipped = 0, 0
    b = _business(request)
    for it in items[:PER_POST]:
        if not isinstance(it, dict) or it.get('kind') not in KINDS:
            skipped += 1
            continue
        try:
            n = cache.incr(day_key)
        except ValueError:
            cache.set(day_key, 1, 86400)
            n = 1
        if n > PER_DAY:
            skipped += 1
            continue
        cid = str(it.get('id') or '')[:40]
        if cid and dev is not None and MobileReport.objects.filter(device=dev, client_id=cid).exists():
            skipped += 1                              # sent before; the phone did not hear the answer
            continue
        kind = it['kind']
        title = str(it.get('title') or kind)[:200]
        detail = str(it.get('detail') or '')[:DETAIL_MAX]
        data = it.get('data') if isinstance(it.get('data'), dict) else {}
        if len(json.dumps(data, default=str)) > DATA_MAX:
            data = {'trimmed': True, **{k: v for k, v in data.items() if k != 'trail'},
                    'trail': (data.get('trail') or [])[-30:] if isinstance(data.get('trail'), list) else []}
            if len(json.dumps(data, default=str)) > DATA_MAX:
                data = {'trimmed': True}
        MobileReport.objects.create(
            device=dev, user=request.user, business=b, kind=kind, title=title, detail=detail, data=data,
            fingerprint=fingerprint(kind, title, detail), client_id=cid,
            app_version=str(it.get('app') or (dev.app_version if dev else '') or '')[:20],
            platform=str(it.get('platform') or (dev.platform if dev else '') or '')[:10],
            device_name=str(it.get('device') or (dev.name if dev else '') or '')[:80],
            os=str(it.get('os') or '')[:60], happened_at=_when(it.get('at')))
        kept += 1
    if dev is not None and d.get('app'):
        v = str(d['app'])[:20]
        if v != dev.app_version:
            type(dev).objects.filter(pk=dev.pk).update(app_version=v)
    _prune()
    return JsonResponse({'ok': True, 'kept': kept, 'skipped': skipped})


# ─────────────────────────────── Platform › Server › Phone app ───────────────────────────────

ALERT_CRASHES = 3                    # crashes in the last hour that put the app on the server banner (and in the email)


def alerts(now=None):
    """Server-banner alerts about the phone app: a burst of crashes in the last hour (cached for a minute)."""
    cached = cache.get('tt:mobrep:alerts')
    if cached is not None:
        return cached
    from .models_mobile import MobileReport
    since = timezone.now() - timedelta(hours=1)
    rows = list(MobileReport.objects.filter(kind__in=CRASHY, happened_at__gte=since).values('title', 'device_id', 'happened_at'))
    out = []
    if len(rows) >= ALERT_CRASHES:
        top = Counter(r['title'] for r in rows).most_common(1)[0][0]
        phones = len({r['device_id'] for r in rows})
        out.append({'key': 'app:crashes', 'severity': 'warning', 'since': min(r['happened_at'] for r in rows).timestamp(),
                    'title': f'The phone app stopped {len(rows)} times in the last hour',
                    'detail': f'{phones} phone{"s" if phones != 1 else ""} · mostly: {top[:120]} · Platform › Server › Phone app'})
    cache.set('tt:mobrep:alerts', out, 60)
    return out


CRASHY = ('crash', 'native', 'anr', 'call_lost')


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def health(days=7):
    """Everything the Phone app tab shows, from the reports of the last ``days`` days."""
    from .models_mobile import MobileReport
    since = timezone.now() - timedelta(days=days)
    qs = MobileReport.objects.filter(happened_at__gte=since)
    tz = timezone.get_current_timezone()
    # calls: one row per call, plus the calls the app never finished (call_lost)
    calls = list(qs.filter(kind__in=('call', 'call_lost')).values('kind', 'happened_at', 'data', 'app_version'))
    per_day = defaultdict(lambda: {'ok': 0, 'dropped': 0, 'crashed': 0, 'failed': 0})
    rtt, loss, relay, talk, n_live = [], [], 0, 0.0, 0
    ends = Counter()
    for c in calls:
        day = c['happened_at'].astimezone(tz).date().isoformat()
        data = c['data'] or {}
        if c['kind'] == 'call_lost':
            per_day[day]['crashed'] += 1
            ends['app closed'] += 1
            continue
        why = str(data.get('end') or 'ended')
        ends[why] += 1
        if why in ('lost',):
            per_day[day]['dropped'] += 1
        elif why == 'failed':
            per_day[day]['failed'] += 1
        else:
            per_day[day]['ok'] += 1
        secs = _num(data.get('secs')) or 0
        if secs > 0:
            n_live += 1
            talk += secs
        if _num(data.get('rtt')) is not None:
            rtt.append(_num(data.get('rtt')))
        if _num(data.get('loss')) is not None:
            loss.append(_num(data.get('loss')))
        if data.get('path') == 'relay':
            relay += 1
    total_calls = len(calls)
    bad = sum(v['dropped'] + v['crashed'] + v['failed'] for v in per_day.values())
    today = timezone.localdate()
    series = []
    for i in range(days - 1, -1, -1):
        dd = (today - timedelta(days=i)).isoformat()
        series.append({'day': dd, **per_day.get(dd, {'ok': 0, 'dropped': 0, 'crashed': 0, 'failed': 0})})

    crashes = qs.filter(kind__in=CRASHY + ('killed',))
    by_kind = dict(crashes.values_list('kind').annotate(n=Count('id')))
    by_version = list(crashes.values('app_version').annotate(n=Count('id')).order_by('-n')[:8])
    by_device = list(crashes.values('device_name').annotate(n=Count('id')).order_by('-n')[:8])
    # top problems: same fingerprint grouped
    groups = list(qs.exclude(kind='call').values('fingerprint', 'kind').annotate(n=Count('id')).order_by('-n')[:12])
    top = []
    for g in groups:
        last = qs.filter(fingerprint=g['fingerprint']).order_by('-happened_at').first()
        first = qs.filter(fingerprint=g['fingerprint']).order_by('happened_at').values_list('happened_at', flat=True).first()
        versions = sorted(set(qs.filter(fingerprint=g['fingerprint']).values_list('app_version', flat=True)))
        phones = qs.filter(fingerprint=g['fingerprint']).values('device_id').distinct().count()
        top.append({'fingerprint': g['fingerprint'], 'kind': g['kind'], 'count': g['n'], 'title': last.title if last else '',
                    'first': first.timestamp() if first else None, 'last': last.happened_at.timestamp() if last else None,
                    'versions': versions, 'phones': phones, 'sample': last.pk if last else None})
    recent = []
    for r in qs.exclude(kind='call').select_related('user', 'business').order_by('-happened_at')[:60]:
        recent.append(_row(r))
    return {
        'days': days, 'now': timezone.now().timestamp(),
        'calls': {'total': total_calls, 'bad': bad, 'ok_share': round(100 * (total_calls - bad) / total_calls, 1) if total_calls else None,
                  'talk_secs': round(talk), 'avg_secs': round(talk / n_live) if n_live else 0,
                  'rtt_ms': round(sum(rtt) / len(rtt)) if rtt else None, 'loss_pct': round(sum(loss) / len(loss), 2) if loss else None,
                  'relay_share': round(100 * relay / max(1, total_calls - sum(v['crashed'] for v in per_day.values())), 1) if total_calls else None,
                  'ends': dict(ends.most_common()), 'series': series},
        'crashes': {'total': sum(by_kind.values()), 'by_kind': by_kind, 'by_version': by_version, 'by_device': by_device,
                    'phones': crashes.values('device_id').distinct().count()},
        'versions': list(qs.values('app_version').annotate(n=Count('id')).order_by('-app_version')[:10]),
        'top': top, 'recent': recent,
    }


def _row(r, full=False):
    out = {'id': r.pk, 'kind': r.kind, 'kind_label': r.get_kind_display(), 'title': r.title, 'at': r.happened_at.timestamp(),
           'app': r.app_version, 'platform': r.platform, 'device': r.device_name, 'os': r.os,
           'user': (r.user.get_full_name() or r.user.email) if r.user_id and r.user else '',
           'business': r.business.business_name if r.business_id and r.business else '', 'fingerprint': r.fingerprint}
    if full:
        out['detail'] = r.detail
        out['data'] = r.data
    return out


@superuser_required
@require_GET
def platform_app_health(request):
    """JSON for the Phone app tab (superusers only: the URL name starts with platform_)."""
    try:
        days = max(1, min(30, int(request.GET.get('days') or 7)))
    except ValueError:
        days = 7
    return JsonResponse({'ok': True, **health(days)})


@superuser_required
@require_GET
def platform_app_report(request, pk):
    from .models_mobile import MobileReport
    r = MobileReport.objects.select_related('user', 'business').filter(pk=pk).first()
    if r is None:
        return JsonResponse({'ok': False, 'error': 'Not found'}, status=404)
    return JsonResponse({'ok': True, 'report': _row(r, full=True)})
