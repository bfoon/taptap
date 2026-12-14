"""Platform › EasyHotSpot boxes › Modules, Subscriptions and Releases (core/ehs_store.py): what boxes may use and pay
for, the payments to confirm, and which EasyHotSpot versions boxes may install. Superusers only — money and the code
every box runs. The order page (/ehs/order/<ref>/) is public: it is where Wave sends a payer back."""
from datetime import datetime, time as dtime, timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import ehs_store as S
from .models_fleet import EhsBox, EhsModule, EhsModuleOrder, EhsRelease
from .views_platform import audit, superuser_required


def _tabs(request, active):
    return {'tab': active, 'n_orders': S.pending_count(), 'n_reviews': S.review_count()}


def _country_prices(text):
    """"SN 5000 50000 XOF" lines → {"SN": {"monthly": "5000", "yearly": "50000", "currency": "XOF"}}."""
    out = {}
    for line in (text or '').splitlines():
        parts = line.replace(',', ' ').split()
        if len(parts) < 3 or len(parts[0]) != 2:
            continue
        cc, monthly, yearly = parts[0].upper(), parts[1], parts[2]
        cur = (parts[3] if len(parts) > 3 else '').upper()[:3]
        if S._dec(monthly if monthly != '-' else None) is None and S._dec(yearly if yearly != '-' else None) is None:
            continue
        out[cc] = {'monthly': monthly if monthly != '-' else '', 'yearly': yearly if yearly != '-' else '',
                   'currency': cur}
    return out


def _date(v):
    try:
        d = datetime.strptime(str(v or ''), '%Y-%m-%d').date()
    except ValueError:
        return None
    return timezone.make_aware(datetime.combine(d, dtime(23, 59)))


@superuser_required
def modules(request):
    if request.method == 'POST':
        m = get_object_or_404(EhsModule, key=request.POST.get('key'))
        before = m.access
        p = request.POST
        m.label = p.get('label', m.label)[:120]
        m.pitch = p.get('pitch', '')[:300]
        m.access = p.get('access') if p.get('access') in dict(EhsModule.ACCESS) else m.access
        m.unpaid = p.get('unpaid') if p.get('unpaid') in dict(EhsModule.UNPAID) else m.unpaid
        m.default_on = {'1': True, '0': False}.get(p.get('default_on'))
        m.uses_relay = bool(p.get('uses_relay'))
        m.monthly, m.yearly = S._dec(p.get('monthly')), S._dec(p.get('yearly'))
        m.currency = (p.get('currency') or m.currency).upper()[:3]
        m.country_prices = _country_prices(p.get('country_prices'))
        for f in ('trial_days', 'grace_days', 'position'):
            try:
                setattr(m, f, max(0, min(int(p.get(f) or 0), 3650 if f != 'position' else 999)))
            except ValueError:
                pass
        m.free_until = _date(p.get('free_until'))
        note = ''
        if m.access == 'paid' and before != 'paid':
            m.paid_since = timezone.now()
            if m.free_until is None:
                m.free_until = timezone.now() + timedelta(days=30)
                note = (' Boxes that already use it keep it free for 30 days (until '
                        f'{m.free_until:%d %b %Y}) — change "free until" to give more or less.')
        m.save()
        audit(request, None, 'ehs-module.save', f'{m.key}: {m.access}, {m.monthly}/{m.yearly} {m.currency}')
        messages.success(request, f'{m.label or m.key} saved. Boxes get it at their next check-in.{note}')
        return redirect(f'{request.path}#m-{m.key}')
    S.ensure_shell_modules()
    stats = S.module_stats()
    rows = []
    for m in EhsModule.objects.all():
        cp = '\n'.join(f'{cc} {v.get("monthly") or "-"} {v.get("yearly") or "-"} {v.get("currency") or ""}'.strip()
                       for cc, v in sorted((m.country_prices or {}).items()))
        rows.append({'m': m, 'on': stats['on'].get(m.key, 0), 'subs': stats['subs'].get(m.key, 0),
                     'trials': stats['trials'].get(m.key, 0), 'revenue': ', '.join(stats['revenue'].get(m.key, [])),
                     'cp': cp})
    return render(request, 'core/platform/ehs_modules.html', dict(
        _tabs(request, 'modules'), rows=rows, access=EhsModule.ACCESS, unpaid=EhsModule.UNPAID,
        boxes=EhsBox.objects.count()))


@superuser_required
def orders(request):
    if request.method == 'POST':
        o = get_object_or_404(EhsModuleOrder.objects.select_related('module', 'box'), pk=request.POST.get('id'))
        act = request.POST.get('action')
        if o.status != 'pending' and act in ('confirm', 'reject'):
            messages.info(request, f'{o.ref} is {o.get_status_display().lower()} already.')
        elif act == 'confirm':
            if request.POST.get('reference'):
                o.reference = request.POST['reference'][:120]
            S.activate(o, request.user, note=request.POST.get('note', ''))
            audit(request, o.box.business, 'ehs-order.confirm', f'{o.ref} {o.module.key} {o.amount} {o.currency}')
            messages.success(request, f'{o.ref} confirmed — {o.module.label or o.module.key} runs until '
                                      f'{o.ends_at:%d %b %Y}. The box turns it on within a minute.')
        elif act == 'reject':
            S.reject(o, request.user, request.POST.get('why', ''))
            audit(request, o.box.business, 'ehs-order.reject', f'{o.ref}: {o.note}')
            messages.info(request, f'{o.ref} rejected. The box shows why.')
        return redirect(request.get_full_path())
    show = request.GET.get('show', 'pending')
    q = request.GET.get('q', '').strip()
    qs = EhsModuleOrder.objects.select_related('module', 'box', 'box__business', 'confirmed_by')
    if q:
        qs = qs.filter(Q(ref__iexact=q) | Q(reference__icontains=q) | Q(box__appliance_id__icontains=q)
                       | Q(box__name__icontains=q) | Q(payer_phone__icontains=q))
    elif show in dict(EhsModuleOrder.STATUS):
        qs = qs.filter(status=show)
    page = Paginator(qs.order_by('-created_at'), 50).get_page(request.GET.get('page'))
    counts = {s: EhsModuleOrder.objects.filter(status=s).count() for s, _ in EhsModuleOrder.STATUS}
    return render(request, 'core/platform/ehs_orders.html', dict(
        _tabs(request, 'orders'), page=page, show=show, q=q, counts=counts, statuses=EhsModuleOrder.STATUS))


@superuser_required
def releases(request):
    show = request.GET.get('show', 'all')
    qs = EhsRelease.objects.all()
    if show in dict(EhsRelease.STATUS):
        qs = qs.filter(status=show)
    rows = []
    for r in qs.order_by('-committed_at', '-id')[:80]:
        rows.append({'r': r, 'h': S.health(r)})
    return render(request, 'core/platform/ehs_releases.html', dict(
        _tabs(request, 'releases'), rows=rows, show=show, statuses=EhsRelease.STATUS,
        boxes=EhsBox.objects.count(), test_boxes=EhsBox.objects.filter(ring='test').count()))


@superuser_required
def release(request, sha):
    r = get_object_or_404(EhsRelease, sha=sha)
    if request.method == 'POST':
        act = request.POST.get('action')
        try:
            S.decide(r, request.user, act, kind=request.POST.get('kind'), ring=request.POST.get('ring'),
                     early_percent=request.POST.get('early_percent') or None, notes=request.POST.get('notes'),
                     why=request.POST.get('why', ''))
        except ValueError:
            messages.error(request, 'Unknown action.')
            return redirect(request.path)
        audit(request, None, f'ehs-release.{act}', f'{r.sha[:8]} {r.kind} {r.ring} — {r.title[:80]}')
        messages.success(request, {
            'approve': f'Approved for {r.get_ring_display().lower()}. Boxes see it at their next check-in.',
            'hold': 'Held back: no box gets it.', 'pause': 'Paused: no more boxes start it.',
            'recall': 'Recalled: no more boxes get it, and the boxes that have it show a warning.',
            'review': 'Back in the review queue.', 'save': 'Saved.'}.get(act, 'Saved.'))
        return redirect(request.path)
    brings, prev = S.between(r)
    reports = r.reports.select_related('box').order_by('-at')[:60]
    early = sum(1 for b in EhsBox.objects.exclude(ring='test').only('appliance_id', 'ring')
                if b.ring == 'early' or S.bucket(b) < r.early_percent)
    return render(request, 'core/platform/ehs_release.html', dict(
        _tabs(request, 'releases'), r=r, h=S.health(r), brings=brings, prev=prev, reports=reports,
        kinds=EhsRelease.KINDS, rings=EhsRelease.RINGS, boxes=EhsBox.objects.count(),
        test_boxes=EhsBox.objects.filter(ring='test').count(), early_boxes=early))


def order_page(request, ref):
    """Where Wave sends the payer back — what was paid for, and whether it went through."""
    o = EhsModuleOrder.objects.select_related('module', 'box').filter(ref=ref.upper()).first()
    if o is None:
        raise Http404
    return render(request, 'core/ehs_order.html', {'o': o, 'error': request.GET.get('payment') == 'error'})
