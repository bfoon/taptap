"""Account Management: the business's members and plans in one place, and the plan editor.

Members are edited on their own page (/members/<id>/); the old member editor here (voucher plans, a
"free unlimited" member) was retired — its address now leads to the member page.
No schema migrations. Role permissions are registered when this module is
imported from config.urls before requests are served.
"""
from decimal import Decimal, InvalidOperation
import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from .durations import to_minutes
from .permissions import URL_PERMS
from .utils import log

# TeamAccessMiddleware is fail-closed for unmapped URL names. Register these
# specific new routes and enforce granular permissions in each view as well.
URL_PERMS.update({
    'catalog_manage': ('vouchers.view', 'vouchers.create', 'vouchers.support', 'plans.manage'),
    'catalog_member_edit': ('vouchers.view', 'vouchers.create', 'vouchers.support'),   # → the member page
    'catalog_plan_edit': 'plans.manage',
})

SPEED = re.compile(r'^\d+[kKmM]?(/\d+[kKmM]?)?$')


def _business(request):
    return getattr(request, 'tt_business', None)


def _has(request, *permissions):
    return bool(set(permissions).intersection(getattr(request, 'tt_perms', frozenset())))


def _money(raw):
    try:
        value = Decimal(str(raw).replace(',', '').strip())
    except (InvalidOperation, ValueError):
        raise ValueError('Enter a valid price.')
    if value < 0 or value > Decimal('99999999.99'):
        raise ValueError('Price must be between zero and 99,999,999.99.')
    return value


def _integer(raw, label, lower, upper):
    try:
        n = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f'{label} must be a whole number.')
    if not lower <= n <= upper:
        raise ValueError(f'{label} must be from {lower} to {upper}.')
    return n


@login_required
def catalog_manage(request):
    business = _business(request)
    if not business or not _has(request, 'vouchers.view', 'vouchers.create', 'vouchers.support', 'plans.manage'):
        return HttpResponseForbidden('You cannot access business management.')
    q = (request.GET.get('q') or '').strip()[:80]
    members = business.vouchers.filter(login_type='member').select_related('router').order_by('-created_at')
    plans = business.plans.select_related('imported_from_router').order_by('name')
    if q:
        members = members.filter(Q(code__icontains=q) | Q(customer_name__icontains=q) | Q(customer_phone__icontains=q))
        plans = plans.filter(Q(name__icontains=q) | Q(mikrotik_profile_name__icontains=q))
    return render(request, 'core/catalog_manage.html', {
        'members': members[:150], 'plans': plans[:150], 'q': q,
        'member_count': business.vouchers.filter(login_type='member').count(),
        'plan_count': business.plans.count(),
    })


@login_required
def catalog_member_edit(request, pk):
    """Old address of the member editor: members are edited on their own page (core/views_member_detail.py)."""
    business = _business(request)
    v = get_object_or_404(business.vouchers.filter(login_type='member'), pk=pk) if business else None
    if v is None:
        return HttpResponseForbidden('No business.')
    return redirect('member_detail', pk=v.pk)


@login_required
@require_http_methods(['GET', 'POST'])
def catalog_plan_edit(request, pk):
    business = _business(request)
    if not business or not _has(request, 'plans.manage'):
        return HttpResponseForbidden('You cannot edit plans.')
    p = get_object_or_404(business.plans, pk=pk)
    voucher_count = business.vouchers.filter(plan_name=p.name).count()
    if request.method == 'POST':
        d = request.POST
        try:
            name = (d.get('name') or '').strip()
            if not name or len(name) > 80:
                raise ValueError('Enter a plan name up to 80 characters.')
            if name.casefold() != p.name.casefold():
                if p.source == 'mikrotik':
                    raise ValueError('MikroTik-imported plan names must be renamed on the router first, then synchronized.')
                if voucher_count:
                    raise ValueError('A plan with existing vouchers cannot be renamed safely here. Create another plan instead to keep existing sales and voucher history intact.')
                if business.plans.filter(name__iexact=name).exclude(pk=p.pk).exists():
                    raise ValueError('A plan with that name already exists.')
            free = d.get('is_free') == 'on'
            price = Decimal('0') if free else _money(d.get('price', ''))
            unit = d.get('duration_unit', 'days')
            if unit not in {'minutes','hours','days','months','unlimited'}:
                raise ValueError('Choose a valid duration unit.')
            minutes = to_minutes(d.get('duration_value') or '1', unit)
            devices = _integer(d.get('max_devices'), 'Device limit', 1, 50)
            rate = (d.get('speed_limit') or '').strip()
            if len(rate) > 50 or (rate and not SPEED.fullmatch(rate)):
                raise ValueError('Speed must look like 5M/5M or 2M, or remain empty.')
            raw_data = (d.get('data_limit_mb') or '').strip()
            data_mb = _integer(raw_data, 'Data limit', 1, 100_000_000) if raw_data else None
            old_name, old_minutes = p.name, p.duration_minutes
            p.name = name
            p.price = price
            p.is_free = free
            p.price_source = 'manual'
            p.duration_minutes = minutes
            p.duration_unit = unit
            p.max_devices = devices
            p.speed_limit = rate
            p.data_limit_mb = data_mb
            p.active = d.get('active') == 'on'
            with transaction.atomic():
                p.save()
                eligible = business.vouchers.filter(
                    plan_name=old_name, used_at__isnull=True, expires_at__isnull=True,
                    frozen_at__isnull=True, sold_at__isnull=True,
                )
                updated = 0
                if d.get('apply_to_unused') == 'on':
                    ids = list(eligible.values_list('pk', flat=True))
                    updated = eligible.update(
                        duration_minutes=minutes, max_devices=devices, price=price,
                        mikrotik_sync_status='Pending', mikrotik_sync_error='',
                    )
                    try:   # just these vouchers, not a full router sync
                        from .voucher_push import push_vouchers
                        push_vouchers(list(business.vouchers.filter(pk__in=ids).select_related('router')), request.user)
                    except Exception:
                        pass
                elif old_minutes != minutes:
                    # Leave outstanding voucher duration unchanged unless asked.
                    pass
            log(business, 'Plan Edited', f'{old_name} -> {name} by {request.user}')
            from .portal_deploy import schedule_redeploy
            schedule_redeploy(business)
            msg = f'Plan {name} saved.'
            if updated:
                msg += f' {updated} unused and unsold vouchers updated and being sent to their routers.'
            if p.source == 'mikrotik':
                msg += ' Note: profile-controlled duration/devices/speed may be restored from MikroTik on the next sync.'
            messages.success(request, msg)
            return redirect('catalog_plan_edit', pk=p.pk)
        except ValueError as exc:
            messages.error(request, str(exc))
    return render(request, 'core/catalog_plan_edit.html', {
        'p': p, 'voucher_count': voucher_count,
        'eligible_count': business.vouchers.filter(
            plan_name=p.name, used_at__isnull=True, sold_at__isnull=True,
            expires_at__isnull=True, frozen_at__isnull=True,
        ).count(),
    })
