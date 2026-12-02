"""The plan page's own editor (core/plan_edit.py): save, live preview, router progress, send again."""
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import plan_edit as pe

FORM_FIELDS = ('name', 'price', 'is_free', 'duration_value', 'duration_unit', 'max_devices', 'speed_limit',
               'data_limit_mb', 'active', 'reprice_unsold', 'retime_unused')


def _plan(request, pk):
    business = getattr(request, 'tt_business', None) or request.user.business
    return get_object_or_404(business.plans.select_related('business'), pk=pk)


def _options(data):
    return {k: pe._flag(data.get(k)) for k in ('reprice_unsold', 'retime_unused')}


def _back(plan, edit=False):
    return redirect(reverse('plan_detail', args=[plan.pk]) + ('?edit=1' if edit else '') + '#plan-settings')


@login_required
@require_POST
def plan_edit(request, pk):
    from .voucher_plan_lock import PlanClosedError, check_edit
    plan = _plan(request, pk)
    try:
        check_edit(plan)
    except PlanClosedError as exc:
        messages.error(request, str(exc))
        return _back(plan)
    try:
        new = pe.read(plan, request.POST)
        change, msg = pe.apply(plan, new, user=request.user, options=_options(request.POST),
                               expect=request.POST.get('version') or None)
    except pe.PlanEditError as exc:
        messages.error(request, str(exc))
        if exc.stale:
            return _back(plan)                          # their values are on the page now
        # keep what was typed: the editor opens again with it
        request.session[f'plan_draft_{plan.pk}'] = {k: request.POST.get(k, '') for k in FORM_FIELDS if k in request.POST}
        return _back(plan, edit=True)
    (messages.success if change else messages.info)(request, msg)
    return _back(plan)


@login_required
@require_GET
def plan_edit_preview(request, pk):
    """What saving these values would do — the same rules as saving, nothing written."""
    plan = _plan(request, pk)
    out = {'ok': True, 'stale': bool(request.GET.get('version')) and request.GET.get('version') != pe.version(plan)}
    try:
        new = pe.read(plan, request.GET)
    except pe.PlanEditError as exc:
        out.update(ok=False, error=str(exc), field=exc.field)
    else:
        out.update(pe.effects(plan, new, _options(request.GET)))
    resp = JsonResponse(out)
    resp['Cache-Control'] = 'no-store'
    return resp


def _latest_rollout(plan):
    ch = plan.changes.exclude(rollout={}).order_by('-created_at', '-pk').first()
    return ch, pe.rollout_state(ch)


@login_required
@require_GET
def plan_rollout(request, pk):
    plan = _plan(request, pk)
    _ch, state = _latest_rollout(plan)
    resp = JsonResponse({'ok': True, **state} if state else {'ok': True, 'routers': [], 'busy': False})
    resp['Cache-Control'] = 'no-store'
    return resp


@login_required
@require_POST
def plan_rollout_retry(request, pk):
    plan = _plan(request, pk)
    ch, state = _latest_rollout(plan)
    n = pe.retry(ch) if ch else 0
    if n:
        messages.success(request, f'Sending profile {state["profile"]} again to {n} router{"s" if n != 1 else ""}.')
    else:
        messages.info(request, 'Every router already took it.')
    return _back(plan)


def detail_context(request, plan):
    """The editor's values, the history and the router progress for templates/core/plan_detail.html."""
    from .durations import split
    from .voucher_plan_lock import is_closed
    value, unit = split(plan.duration_minutes, plan.duration_unit)
    form = {'name': plan.name, 'price': '' if not plan.price and not plan.is_free else f'{plan.price:.2f}'.rstrip('0').rstrip('.'),
            'is_free': plan.is_free, 'duration_value': value or '', 'duration_unit': unit,
            'max_devices': plan.max_devices, 'speed_limit': plan.speed_limit or '',
            'data_limit_mb': plan.data_limit_mb or '', 'active': plan.active}
    # after an error the editor opens again with what was typed (put into the fields by plan-edit.js, so the
    # saved values stay what "changed" is measured against)
    draft = request.session.pop(f'plan_draft_{plan.pk}', None)
    if draft:
        draft = {k: v for k, v in draft.items() if k in form or k in ('reprice_unsold', 'retime_unused')}
        draft['is_free'] = pe._flag(draft.get('is_free'))
        draft['active'] = pe._flag(draft.get('active'))
    history = []
    for ch in plan.changes.select_related('changed_by').order_by('-created_at', '-pk')[:6]:
        back = {}
        for k, (before, _after) in (ch.fields or {}).items():
            if k == 'duration_minutes':
                bv, bu = split(before)
                back.update(duration_value=bv or '', duration_unit=bu)
            elif k == 'price':
                back['price'] = str(before).rstrip('0').rstrip('.') if '.' in str(before) else str(before)
            elif k == 'name':
                continue                         # a rename is not put back from here
            else:
                back[k] = before if before is not None else ''
        history.append({'change': ch, 'items': pe.describe(plan, ch.fields or {}), 'back': back, 'back_json': json.dumps(back),
                        'who': ch.changed_by_label or (ch.changed_by.get_full_name() if ch.changed_by_id else 'TapTap')})
    ch, rollout = _latest_rollout(plan)
    if rollout and not rollout['busy'] and not rollout['failed'] and (timezone.now() - ch.created_at).total_seconds() > 86400:
        rollout = {}                             # a day after it all went through, it is history only
    can = 'plans.manage' in getattr(request, 'tt_perms', ()) and plan.sale_lock != 'sealed'
    return {
        'plan_edit': {'form': form, 'version': pe.version(plan), 'rename_lock': pe.can_rename(plan),
                      'draft_json': json.dumps(draft) if draft else '',
                      'duration_lock': pe.duration_lock(plan), 'open': bool(draft) or request.GET.get('edit') == '1',
                      'sealed': plan.sale_lock == 'sealed', 'closed': is_closed(plan)},
        'can_edit_plan': can, 'plan_history': history, 'plan_rollout': rollout,
        'duration_units': [('minutes', 'Minutes'), ('hours', 'Hours'), ('days', 'Days'), ('months', 'Months'), ('unlimited', 'Unlimited')],
    }
