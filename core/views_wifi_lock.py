"""Members › Wi-Fi router lock: plan rules, the sharing radar and every locked member (core/member_wifi_lock.py)."""
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.shortcuts import redirect, render
from django.utils import timezone

from . import member_wifi_lock as wl


def _can(request, perm):
    perms = getattr(request, 'tt_perms', None)
    return perms is None or perm in perms


@login_required
def member_wifi_lock(request):
    from .models import MemberWifiLock, PlanWifiLock, Voucher
    from .models_member_plans import MemberPlan
    business = request.user.business
    if request.method == 'POST':
        act = request.POST.get('action', '')
        try:
            if act == 'plan_rule':
                if not _can(request, 'vouchers.create'):
                    raise wl.LockError('Your role cannot change Member Plans.')
                plan = MemberPlan.objects.filter(business=business, pk=request.POST.get('plan') or 0).first()
                if not plan:
                    raise wl.LockError('Choose a Member Plan.')
                on = bool(request.POST.get('learn_first'))
                rule, added = wl.set_plan_rule(plan, on, request.POST.get('match', 'mac'), request.POST.get('places') or 1,
                                               user=request.user, apply_now=bool(request.POST.get('apply_now')))
                if on:
                    messages.success(request, f'{plan.name}: every member is locked to the router of their first login'
                                              + (f' — {added} current member{"s" if added != 1 else ""} too, at their next login.' if added else '.'))
                else:
                    messages.success(request, f'{plan.name}: new members are no longer locked automatically (existing locks stay).')
            elif act == 'roam_rule':          # Home + Roam family plans (core/family_roam.py)
                from . import family_roam as fr
                if not _can(request, 'vouchers.create'):
                    raise wl.LockError('Your role cannot change Member Plans.')
                plan = MemberPlan.objects.filter(business=business, pk=request.POST.get('plan') or 0).first()
                if not plan:
                    raise wl.LockError('Choose a Member Plan.')
                try:
                    rule, added = fr.save_plan_rule(plan, request.POST, user=request.user)
                except fr.RoamError as exc:
                    raise wl.LockError(str(exc))
                if rule.enabled:
                    away = (f' · {rule.away_at_once} device{"s" if rule.away_at_once != 1 else ""} away at once'
                            if rule.away_at_once else '')
                    messages.success(request, f'{plan.name} is Home + Roam: {fr.mb_text(rule.roam_mb)} of roaming data '
                                              f'({rule.get_period_display().lower()}){away}; home stays unlimited and '
                                              f'{rule.home_share} % of the devices keep working at home when it runs out.'
                                     + (f' {added} member{"s" if added != 1 else ""} will have their home router learned at their next login.'
                                        if added else ''))
                else:
                    messages.success(request, f'{plan.name}: Home + Roam is off — its members are back to the Wi-Fi router lock as before.')
            elif act == 'learn':
                if not _can(request, 'vouchers.support'):
                    raise wl.LockError('Your role cannot change the Wi-Fi router lock.')
                v = Voucher.objects.filter(business=business, login_type='member', pk=request.POST.get('member') or 0).first()
                if not v:
                    raise wl.LockError('That member is gone.')
                lock, _ = MemberWifiLock.objects.get_or_create(member=v, defaults={'business': business})
                lock.enabled, lock.learn, lock.from_plan = True, True, False
                lock.max_places = lock.places.count() + 1
                lock.updated_by = request.user
                lock.save()
                from .voucher_history import record
                record(v, 'device', user=request.user, text='Wi-Fi router lock on: learning the router of the next login (from the sharing radar)')
                messages.success(request, f'{v.code} is locked to the router of their next login.')
            else:
                messages.error(request, 'Unknown action.')
        except wl.LockError as exc:
            messages.error(request, str(exc))
        return redirect('member_wifi_lock')

    locks = (MemberWifiLock.objects.filter(business=business, enabled=True).select_related('member')
             .prefetch_related('places').order_by('-last_refused_at', '-updated_at'))
    rules = {r.plan_id: r for r in PlanWifiLock.objects.filter(plan__business=business)}
    plans = list(business.member_plans.filter(active=True).order_by('name'))
    for p in plans:
        p.wl_rule = rules.get(p.pk)
    week = timezone.now() - timedelta(days=7)
    from .models import PlanRoamRule
    from .models_family_roam import PERIODS
    from . import family_roam as fr
    roam_rules = {r.plan_id: r for r in PlanRoamRule.objects.filter(plan__business=business)}
    for p in plans:
        p.roam = roam_rules.get(p.pk)
        if p.roam:
            mb = int(p.roam.roam_mb or 0)
            p.roam_amount, p.roam_unit = (mb // 1024, 'GB') if mb and mb % 1024 == 0 else (mb, 'MB')
            p.roam_text = fr.mb_text(mb)
    try:
        roam = fr.overview(business)
    except Exception:
        roam = {'members': [], 'used_up': 0, 'roaming': 0, 'away_total': '0 MB', 'no_home': 0}
    return render(request, 'core/member_wifi_lock.html', {
        'roam': roam, 'roam_members': roam['members'][:100], 'roam_periods': PERIODS,
        'locks': locks[:200], 'locked': locks.count(),
        'stopped': locks.aggregate(n=Sum('refused'))['n'] or 0,
        'stopped_week': locks.filter(last_refused_at__gte=week).count(),
        'radar': wl.radar(business)[:50], 'plans': plans,
        'can_support': _can(request, 'vouchers.support'), 'can_create': _can(request, 'vouchers.create'),
        'max_places': wl.MAX_PLACES,
    })
