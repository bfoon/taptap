"""Platform → Public web apps: which apps of which boxes are on the internet through TapTap, and a stop for each."""
import time
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.shortcuts import get_object_or_404, redirect, render

from . import app_relay as R
from .link_relay import enabled, public_host
from .models import AppRelaySite
from .views_platform import audit, superuser_required


@superuser_required
def app_relay(request):
    if request.method == 'POST':
        s = get_object_or_404(AppRelaySite.objects.select_related('router__business'), pk=request.POST.get('site'))
        block = request.POST.get('do') == 'block'
        AppRelaySite.objects.filter(pk=s.pk).update(blocked=block, blocked_why=request.POST.get('why', '').strip()[:200] if block else '')
        audit(request, s.router.business, 'app-relay.block' if block else 'app-relay.allow', f'{s.slug} · {s.router.name}')
        messages.success(request, f'{s.slug}: ' + ('stopped. Its visitors are cut off within seconds.' if block else 'allowed again.'))
        return redirect('platform_app_relay')
    beat = cache.get(R.BEAT)
    lines = set((beat or {}).get('lines') or [])
    rows = list(AppRelaySite.objects.select_related('router__business').order_by('-public', '-last_visit_at', 'slug'))
    for s in rows:
        s.url, s.api, s.online = R.site_url(s), R.api_url(s, request), s.router_id in lines
    own = (urlsplit(getattr(settings, 'SITE_URL', '') or '').hostname or request.get_host().split(':')[0]).lower()
    d = R.domain()
    near = bool(d) and '.'.join(d.split('.')[-2:]) == '.'.join(own.split('.')[-2:])
    return render(request, 'core/platform/app_relay.html', {
        'rows': rows, 'on': enabled(), 'host': public_host(), 'domain': d, 'near': near, 'ports': R.port_range(), 'tunnel': R.tunnel_port(),
        'running': bool(beat), 'boxes': len(lines), 'age': int(time.time() - beat['started']) if beat else 0,
        'live': sum(1 for s in rows if s.public and not s.blocked and s.online)})
