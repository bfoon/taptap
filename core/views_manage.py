"""Account Management: the business's members and plans in one place.

Members are edited on their own page (/members/<id>/) and plans on theirs (/plans/<id>/, core/plan_edit.py); the
old editors here were retired — their addresses lead to those pages.
No schema migrations. Role permissions are registered when this module is
imported from config.urls before requests are served.
"""
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from .permissions import URL_PERMS

# TeamAccessMiddleware is fail-closed for unmapped URL names. Register these
# specific new routes and enforce granular permissions in each view as well.
URL_PERMS.update({
    'catalog_manage': ('vouchers.view', 'vouchers.create', 'vouchers.support', 'plans.manage'),
    'catalog_member_edit': ('vouchers.view', 'vouchers.create', 'vouchers.support'),   # → the member page
    'catalog_plan_edit': 'plans.manage',                                                # → the plan page
})


def _business(request):
    return getattr(request, 'tt_business', None)


def _has(request, *permissions):
    return bool(set(permissions).intersection(getattr(request, 'tt_perms', frozenset())))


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
def catalog_plan_edit(request, pk):
    """Old address of the plan editor: plans are edited in place on their own page (core/plan_edit.py)."""
    business = _business(request)
    if not business or not _has(request, 'plans.manage'):
        return HttpResponseForbidden('You cannot edit plans.')
    p = get_object_or_404(business.plans, pk=pk)
    return redirect(reverse('plan_detail', args=[p.pk]) + '?edit=1#plan-settings')
