"""Platform › EasyHotSpot boxes › CDN (core/cdn.py): the boxes lending space, the files, routing, payouts, partners."""
import re
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import cdn as N
from . import cdn_pay as P
from .cdn_api import new_partner_key, partner_usage
from .models_cdn import CdnCandidate, CdnNode, CdnObject, CdnPayout, CdnProvider, CdnSettings
from .views_fleet import _audit, agent_required

TABS = [('overview', 'bi-diagram-3', 'Overview'), ('boxes', 'bi-hdd-network', 'Boxes'), ('files', 'bi-files', 'Files'),
        ('public', 'bi-patch-check', 'Public updates'), ('payouts', 'bi-cash-coin', 'Payouts'),
        ('partners', 'bi-building', 'Partners & mirrors'), ('settings', 'bi-sliders', 'Settings')]
MONEY_TABS = {'payouts', 'partners', 'settings'}


def _dec(v, default='0'):
    try:
        return Decimal(str(v if v not in (None, '') else default).replace(',', '.'))
    except InvalidOperation:
        return Decimal(default)


def _regions(text):
    return [r for r in re.split(r'[\s,]+', (text or '').upper()) if re.match(r'^[A-Z]{2}$', r)][:60]


@agent_required
def cdn(request):
    tab = request.GET.get('t') or 'overview'
    if tab not in dict((k, v) for k, _i, v in TABS):
        tab = 'overview'
    if (tab in MONEY_TABS or request.method == 'POST') and not request.user.is_superuser:
        return HttpResponseForbidden('TapTap superusers only.')
    if request.method == 'POST':
        return _post(request, tab)
    now = timezone.now()
    ctx = {'tab': 'cdn', 'cdn_tab': tab, 'tabs': TABS, 'ov': N.overview(now), 'st': CdnSettings.get(),
           'pub': N.public_key(), 'today': timezone.localdate(now).replace(day=1)}
    if tab == 'overview':
        nodes = list(N.online(now).order_by('box__geo_country', 'box__geo_city'))
        ctx.update(nodes=nodes, objects=CdnObject.objects.filter(status='ready').order_by('-priority', 'name')[:200])
        obj = CdnObject.objects.filter(pk=request.GET.get('obj') or 0, status='ready').first()
        node = CdnNode.objects.filter(pk=request.GET.get('node') or 0).select_related('box').first()
        if obj and node:
            ctx['route'] = {'obj': obj, 'node': node, 'sources': N.sources(obj, node, dry=True),
                            'has': node.replicas.filter(obj=obj, state='ready').exists()}
    elif tab == 'boxes':
        rows = []
        for n in CdnNode.objects.select_related('box').annotate(
                files=Count('replicas', filter=Q(replicas__state='ready')),
                filling=Count('replicas', filter=Q(replicas__state='filling'))).order_by('-on', '-last_sync'):
            rows.append({'n': n, 'm': N.month_info(n, now), 'online': n.last_sync and n.last_sync >= now - N.ONLINE,
                         'ssd': sum(1 for d in n.disks or [] if d.get('ssd')),
                         'filling': n.filling,
                         'pct': min(100, round(100 * n.used_bytes / (n.space_gb * N.GB))) if n.space_gb else 0,
                         'used_gb': round(n.used_bytes / N.GB, 1)})
        ctx['rows'] = rows
    elif tab == 'files':
        ctx['objects'] = (CdnObject.objects.exclude(kind='public').select_related('provider')
                          .annotate(boxes=Count('replicas', filter=Q(replicas__state='ready')))[:300])
        ctx['kinds'] = [k for k in CdnObject.KINDS if k[0] in ('taptap', 'app')]
    elif tab == 'public':
        ctx['candidates'] = CdnCandidate.objects.select_related('obj').order_by('-created_at')[:300]
        ctx['public'] = (CdnObject.objects.filter(kind='public')
                         .annotate(boxes=Count('replicas', filter=Q(replicas__state='ready')))[:300])
    elif tab == 'payouts':
        ctx['payouts'] = CdnPayout.objects.select_related('node__box', 'decided_by')[:400]
        ctx['prev_month'] = P.previous_month(timezone.localdate(now)).strftime('%Y-%m')
        ctx['to_approve'] = CdnPayout.objects.filter(status='pending', fee__gt=0).aggregate(n=Count('pk'), s=Sum('fee'))
        ctx['unpaid'] = P.unpaid_total()
        ctx['unpaid_months'] = [{'value': m.strftime('%Y-%m'), 'label': m.strftime('%B %Y')} for m in
                                CdnPayout.objects.filter(status='unpaid', fee__gt=0).order_by('-month')
                                .values_list('month', flat=True).distinct()]
    elif tab == 'partners':
        ctx['providers'] = [{'p': p, 'usage': partner_usage(p) if p.role == 'publisher' else None,
                             'files': p.files.exclude(status='retired').count()}
                            for p in CdnProvider.objects.all()]
        ctx['new_key'] = request.session.pop('cdn_new_key', None)
    elif tab == 'settings':
        fees = [Decimal(str(m['fee'])) for m in (N.month_info(n, now) for n in CdnNode.objects.filter(on=True))
                if m['fee']]
        ctx['estimate'] = {'boxes': len(fees), 'fee': sum(fees, Decimal(0))}
        ctx['tiers_text'] = '\n'.join(f'{t["gb"]} {t["fee"]}' for t in sorted(ctx['st'].tiers or [], key=lambda t: t['gb']))
    return render(request, 'core/platform/cdn.html', ctx)


def _post(request, tab):
    a = request.POST.get('action', '')
    back = redirect(f'{request.path}?t={tab}')
    if a == 'publish':
        f = request.FILES.get('file')
        url = (request.POST.get('url') or '').strip()
        if not f and not re.match(r'^https?://', url):
            messages.error(request, 'Upload a file or give the address it is at (http or https).')
            return back
        name = re.sub(r'[^A-Za-z0-9._-]+', '-', (request.POST.get('name') or (f.name if f else url.rsplit('/', 1)[-1])
                                                 or 'file'))[:200]
        kind = request.POST.get('kind') if request.POST.get('kind') in ('taptap', 'app') else 'taptap'
        o = CdnObject(kind=kind, name=name, family=(request.POST.get('family') or '').strip()[:200],
                      version=(request.POST.get('version') or '').strip()[:80], origin=url[:1000] if not f else '',
                      priority=max(1, min(100, int(request.POST.get('priority') or 50))),
                      regions=_regions(request.POST.get('regions')), created_by=request.user)
        if f:
            o.content_type = (f.content_type or '')[:120]
            o.file.save(name, f, save=False)
        o.save()
        _audit(request, None, 'CDN file published', f'{o.name} ({o.get_kind_display()})')
        messages.success(request, f'{o.name} is in the CDN: TapTap takes its fingerprint within minutes, then the '
                                  'boxes start filling at their quiet hours.')
    elif a in ('retire', 'again'):
        o = get_object_or_404(CdnObject, pk=request.POST.get('id'))
        if a == 'retire':
            o.status = 'retired'
            o.save(update_fields=['status'])
            messages.success(request, f'{o.name} retired: boxes drop it at their next sync.')
        else:
            o.status, o.error = 'new', ''
            o.save(update_fields=['status', 'error'])
            messages.success(request, f'{o.name}: its fingerprint is taken again.')
        _audit(request, None, f'CDN file {a}', o.name)
    elif a == 'close':
        try:
            y, m = (int(x) for x in request.POST.get('month', '').split('-'))
            made = P.close_month(timezone.datetime(y, m, 1).date())
        except ValueError:
            messages.error(request, 'Pick a month.')
            return back
        messages.success(request, f'{len(made)} payout{"s" if len(made) != 1 else ""} made.')
    elif a in ('approve', 'paid', 'skip', 'pay_anyway'):
        p = get_object_or_404(CdnPayout, pk=request.POST.get('id'))
        if a == 'approve':
            messages.success(request, P.approve(p, request.user))
        elif a == 'pay_anyway':
            messages.success(request, P.pay_anyway(p, request.user))
        elif a == 'paid':
            P.mark_paid(p, request.user, request.POST.get('reference'))
            messages.success(request, 'Marked paid.')
        else:
            P.skip(p, request.user, request.POST.get('why'))
            messages.success(request, 'Not paid.')
        _audit(request, p.node.box, f'CDN payout {a}', f'{p.month:%Y-%m} {p.fee} {p.currency}')
    elif a == 'approve_all':
        n = 0
        for p in CdnPayout.objects.filter(status='pending', fee__gt=0):
            P.approve(p, request.user)
            n += 1
        messages.success(request, f'{n} payout{"s" if n != 1 else ""} approved.')
    elif a == 'provider':
        p = CdnProvider.objects.filter(pk=request.POST.get('id') or 0).first() or CdnProvider()
        p.name = (request.POST.get('name') or '').strip()[:120] or 'Partner'
        p.role = request.POST.get('role') if request.POST.get('role') in ('mirror', 'publisher') else 'publisher'
        p.url_template = (request.POST.get('url_template') or '').strip()[:500]
        p.cost_per_gb, p.price_per_gb = _dec(request.POST.get('cost_per_gb')), _dec(request.POST.get('price_per_gb'))
        p.currency = (request.POST.get('currency') or 'GMD').upper()[:3]
        p.contact = (request.POST.get('contact') or '')[:200]
        p.regions = _regions(request.POST.get('regions'))
        p.active = request.POST.get('active') == 'on' or not p.pk
        made = not p.pk
        p.save()
        if made and p.role == 'publisher' or request.POST.get('new_key'):
            request.session['cdn_new_key'] = {'name': p.name, 'key': new_partner_key(p)}
        _audit(request, None, 'CDN partner saved', p.name)
        messages.success(request, f'{p.name} saved.')
    elif a == 'settings':
        st = CdnSettings.get()
        tiers = []
        for line in (request.POST.get('tiers') or '').splitlines():
            parts = line.replace(',', ' ').split()
            if len(parts) >= 2:
                try:
                    tiers.append({'gb': int(parts[0]), 'fee': int(Decimal(parts[1]))})
                except (ValueError, InvalidOperation):
                    pass
        st.tiers = sorted(tiers, key=lambda t: t['gb']) or st.tiers
        st.currency = (request.POST.get('currency') or st.currency).upper()[:3]
        st.availability = max(0, min(100, int(request.POST.get('availability') or st.availability)))
        st.min_space_gb = max(0, int(request.POST.get('min_space_gb') or st.min_space_gb))
        st.customer_cap = max(Decimal('1'), _dec(request.POST.get('customer_cap'), '1.1'))
        st.save()
        _audit(request, None, 'CDN settings', str(st.tiers))
        messages.success(request, 'Saved — boxes see the new tiers at their next sync.')
    elif a == 'payments':
        st = CdnSettings.get()
        was = st.pay_on
        st.pay_on = request.POST.get('pay_on') == 'on'
        try:
            y, m = (int(x) for x in (request.POST.get('pay_from') or '').split('-'))
            st.pay_from = timezone.datetime(y, m, 1).date()
        except ValueError:
            st.pay_from = None
        st.unpaid_note = (request.POST.get('unpaid_note') or '').strip()[:200]
        st.save(update_fields=['pay_on', 'pay_from', 'unpaid_note', 'updated_at'])
        _audit(request, None, 'CDN payments', f'on={st.pay_on} from={st.pay_from}')
        if st.pay_on and not was:
            owed = P.unpaid_total()
            more = ''.join(f' {n} month{"s" if n != 1 else ""} counted while payments were off ({amt} {c}) can be '
                           f'paid from Payouts.' for c, (n, amt) in owed.items())
            messages.success(request, 'Boxes are paid for the CDN again from this month.' + more)
        elif was and not st.pay_on:
            messages.success(request, 'Payments are off. Boxes keep delivering and every month is still counted — '
                                      'you can pay any of it later.')
        else:
            messages.success(request, 'Saved — boxes see it at their next sync.')
    elif a == 'node_pay':
        node = get_object_or_404(CdnNode.objects.select_related('box'), pk=request.POST.get('id'))
        node.pay_mode = request.POST.get('pay_mode') if request.POST.get('pay_mode') in dict(CdnNode.PAY_MODE) else 'auto'
        try:
            node.bonus_pct = max(-90, min(500, int(request.POST.get('bonus_pct') or 0)))
        except ValueError:
            node.bonus_pct = 0
        node.pay_note = (request.POST.get('pay_note') or '').strip()[:200]
        node.save(update_fields=['pay_mode', 'bonus_pct', 'pay_note'])
        _audit(request, node.box, 'CDN box pay', f'{node.pay_mode} {node.bonus_pct:+d}% {node.pay_note}')
        messages.success(request, f'{node.box.name or node.box.appliance_id}: {node.get_pay_mode_display().lower()}'
                                  + (f', {node.bonus_pct:+d} %' if node.bonus_pct else '') + '.')
    elif a == 'pay_unpaid':
        try:
            y, m = (int(x) for x in request.POST.get('month', '').split('-'))
            month = timezone.datetime(y, m, 1).date()
        except ValueError:
            messages.error(request, 'Pick a month.')
            return back
        done = [P.pay_anyway(p, request.user) for p in
                CdnPayout.objects.filter(month=month, status='unpaid', fee__gt=0).select_related('node__box')]
        _audit(request, None, 'CDN pay unpaid month', f'{month:%Y-%m} {len(done)}')
        messages.success(request, f'{len(done)} box{"es" if len(done) != 1 else ""} paid for {month:%B %Y}.'
                         if done else 'Nothing counted and unpaid that month.')
    return back
