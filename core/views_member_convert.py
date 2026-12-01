"""Member → normal voucher, and back (core/member_convert.py). Both need "create vouchers" (permissions.py)."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from . import member_convert as mc


def _b(request):
    return getattr(request, 'tt_business', None) or request.user.business


@login_required
@require_POST
def member_to_voucher(request, pk):
    business = _b(request)
    member = get_object_or_404(business.vouchers.filter(login_type='member').select_related('router'), pk=pk)
    typed = (request.POST.get('confirm') or '').strip().lower()
    if typed != member.code.lower():
        messages.error(request, f'Type the username {member.code} to confirm.')
        return redirect('member_detail', pk=member.pk)
    try:
        mc.convert(member, user=request.user, reason=request.POST.get('reason', ''),
                   case_sensitive=bool(request.POST.get('case_sensitive')))
    except mc.ConvertError as exc:
        messages.error(request, str(exc))
        return redirect('member_detail', pk=member.pk)
    where = f' It is on its way to {member.router.name}.' if member.router_id else ''
    messages.success(request, f'{member.code} is now a normal voucher — the member is suspended (Restore as member '
                              f'undoes it). Login: {member.code}, password {member.code}. Its time, devices and speed '
                              f'are unchanged.{where}')
    return redirect('voucher_detail', pk=member.pk)


@login_required
@require_POST
def member_restore(request, pk):
    from .models_member_plans import MemberConversion
    business = _b(request)
    conv = get_object_or_404(MemberConversion.objects.filter(business=business), pk=pk)
    plan = None
    if str(request.POST.get('plan') or '').isdigit():
        plan = business.member_plans.filter(pk=int(request.POST['plan']), deleted_at__isnull=True).first()
    try:
        v = mc.restore(conv, user=request.user, plan=plan)
    except mc.ConvertError as exc:
        messages.error(request, str(exc))
        return redirect('voucher_detail', pk=conv.voucher_id)
    messages.success(request, f'{v.code} is a member again on “{v.plan_name}”, with its own password. '
                              'Its time is kept as it is now.')
    return redirect('member_detail', pk=v.pk)
