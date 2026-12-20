"""Change plan — the batch page and a voucher's page (core/plan_swap.py does the work)."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_GET, require_POST

from . import plan_swap as PS


def _opts(data):
    in_use = data.get('in_use') if data.get('in_use') in PS.IN_USE else 'stay'
    return in_use, str(data.get('reprice', '1')).lower() not in ('0', '', 'false', 'off', 'no')


def _plan(business, data):
    pk = str(data.get('to') or '')
    return business.plans.filter(pk=pk).first() if pk.isdigit() else None


def _batch(request, pk):
    b = get_object_or_404(request.user.business.batches.select_related('plan'), pk=pk)
    return b, list(request.user.business.vouchers.filter(batch=b, deleted_at__isnull=True).select_related('router'))


def _voucher(request, pk):
    v = get_object_or_404(request.user.business.vouchers.select_related('router', 'batch'), pk=pk)
    return v


def _said(sw, dst):
    c = sw.counts
    parts = [p for p in (f"{c['unused']} not used yet" if c.get('unused') else '', f"{c['in_use']} in use" if c.get('in_use') else '') if p]
    skipped = ', '.join(f'{n} {PS.SKIP_WORDS.get(w, w)}' for w, n in (c.get('skipped') or {}).items())
    routers = ' '.join(r['text'] + '.' for r in sw.routers or [])
    return (f"{sw.moved} voucher{'s' if sw.moved != 1 else ''} now on {dst.name}" + (f" ({' and '.join(parts)})" if parts else '')
            + (f"; {c['repriced']} took its price" if c.get('repriced') else '') + '.'
            + (f' Left as they were: {skipped}.' if skipped else '') + (f' {routers}' if routers else ''))


@login_required
@require_GET
def batch_plan_preview(request, pk):
    b, vouchers = _batch(request, pk)
    dst = _plan(request.user.business, request.GET)
    if dst is None:
        return JsonResponse({'ok': False, 'error': 'Choose a plan.'}, status=400)
    in_use, reprice = _opts(request.GET)
    return JsonResponse({'ok': True, **PS.preview(request.user.business, vouchers, dst, in_use, reprice)})


@login_required
@require_POST
def batch_plan_change(request, pk):
    b, vouchers = _batch(request, pk)
    dst = _plan(request.user.business, request.POST)
    if dst is None:
        messages.error(request, 'Choose the plan to move to.')
        return redirect('batch_detail', pk=pk)
    in_use, reprice = _opts(request.POST)
    try:
        sw = PS.apply(request.user.business, vouchers, dst, request.user, in_use=in_use, reprice=reprice, batch=b)
    except PS.SwapError as e:
        messages.error(request, str(e))
        return redirect('batch_detail', pk=pk)
    messages.success(request, _said(sw, dst))
    return redirect('batch_detail', pk=pk)


@login_required
@require_GET
def voucher_plan_preview(request, pk):
    v = _voucher(request, pk)
    dst = _plan(request.user.business, request.GET)
    if dst is None:
        return JsonResponse({'ok': False, 'error': 'Choose a plan.'}, status=400)
    in_use, reprice = _opts(request.GET)
    return JsonResponse({'ok': True, **PS.preview(request.user.business, [v], dst, in_use, reprice)})


@login_required
@require_POST
def voucher_plan_change(request, pk):
    v = _voucher(request, pk)
    dst = _plan(request.user.business, request.POST)
    if dst is None:
        messages.error(request, 'Choose the plan to move to.')
        return redirect('voucher_detail', pk=pk)
    in_use, reprice = _opts(request.POST)
    try:
        sw = PS.apply(request.user.business, [v], dst, request.user, in_use=in_use, reprice=reprice)
    except PS.SwapError as e:
        messages.error(request, str(e))
        return redirect('voucher_detail', pk=pk)
    messages.success(request, _said(sw, dst))
    return redirect('voucher_detail', pk=pk)


@login_required
@require_POST
def plan_swap_undo(request, pk):
    from .models import PlanSwap
    sw = get_object_or_404(PlanSwap.objects.filter(business=request.user.business), pk=pk)
    back = ('voucher_detail', sw.voucher_id) if sw.voucher_id else (('batch_detail', sw.batch_id) if sw.batch_id else ('vouchers', None))
    try:
        n = PS.undo(sw, request.user)
    except PS.SwapError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, f"Undone: {n} voucher{'s' if n != 1 else ''} back on {sw.from_name}."
                         + (f' {sw.moved - n} changed since and stay as they are.' if sw.moved > n else ''))
    return redirect(back[0], pk=back[1]) if back[1] else redirect(back[0])
