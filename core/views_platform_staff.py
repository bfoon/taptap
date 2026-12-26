"""Platform › Platform accounts, My account and Support inbox — pages that stay on the platform."""
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.core.mail import send_mail
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from . import chat
from . import platform_staff as P
from .auth_security import trusted_device
from .models import TrustedDevice
from .models_mobile import MobileDevice
from .models_team import PlatformStaff
from .views_platform import audit, superuser_required

logger = logging.getLogger('taptap.platform_staff')


@superuser_required
@never_cache
def accounts(request):
    if request.method == 'POST':
        act = request.POST.get('action', '')
        try:
            if act == 'add':
                r = P.create(request.POST.get('email'), request.POST.get('name'), request.POST.get('role', ''), request.POST.getlist('areas'),
                             request.POST.get('title'), request.user)
                audit(request, None, 'Platform account made', f'{r.user.email}: {P.ROLES[r.role][0]}')
                _invite(request, r)
            else:
                r = get_object_or_404(PlatformStaff.objects.select_related('user'), pk=request.POST.get('id') or 0)
                _change(request, r, act)
        except P.StaffError as e:
            messages.error(request, str(e))
        return redirect('platform_accounts')
    rows = list(PlatformStaff.objects.select_related('user', 'created_by'))
    return render(request, 'core/platform/accounts.html', {
        'rows': [{'r': r, 'areas': [P.AREAS[a] for a in P.AREAS if a in P.areas_of(r)], 'have': P.areas_of(r), 'role': P.ROLES.get(r.role, ('?',))[0],
                  'waiting': not r.user.has_usable_password(), 'online': chat.online(r.user_id)} for r in rows],
        'roles': [(k, v[0], [P.AREAS[a][0] for a in v[1]]) for k, v in P.ROLES.items()], 'areas': P.AREAS.items(),
        'link': request.session.pop('tt_staff_link', None)})


def _change(request, r, act):
    who = r.user.email
    if act == 'save':
        role = request.POST.get('role', '')
        r.areas, r.role = P.clean_areas(role, request.POST.getlist('areas')), role
        r.title = request.POST.get('title', '').strip()[:60] or 'TapTap Support'
        r.save(update_fields=['role', 'areas', 'title'])
        P.sync_agent(r)
        audit(request, None, 'Platform account changed', f'{who}: {P.ROLES[role][0]} ({", ".join(sorted(P.areas_of(r)))})')
        messages.success(request, f'{who} is saved. It counts from their next click.')
    elif act in ('pause', 'resume'):
        r.active = act == 'resume'
        r.save(update_fields=['active'])
        P.sync_agent(r)
        if not r.active:
            P.sign_out(r.user)
        audit(request, None, f'Platform account {"resumed" if r.active else "paused"}', who)
        messages.success(request, f'{who} is {"back" if r.active else "paused and can’t open anything"}.')
    elif act == 'link':
        P.lock(r.user)
        audit(request, None, 'New sign-in link for a platform account', who)
        _invite(request, r)
    elif act == 'remove':
        user = r.user
        r.active = False
        P.sync_agent(r)
        r.delete()
        P.lock(user)
        user.is_active = False                      # it had no other side; its name stays in the log
        user.save(update_fields=['is_active'])
        audit(request, None, 'Platform account removed', who)
        messages.success(request, f'{who} is removed.')
    else:
        messages.error(request, 'Unknown action.')


def _invite(request, r):
    link = P.welcome_link(request, r.user)
    days = max(1, settings.PASSWORD_RESET_TIMEOUT // 86400)
    sent = 0
    try:
        sent = send_mail('Your TapTap platform account', f'Hello {r.user.first_name},\n\nYou have an account on the TapTap platform. Choose your password here '
                         f'(the link works once, for {days} days):\n\n{link}\n\nThen sign in with {r.user.email}.\n\nDidn’t expect this? You can ignore it.\n',
                         None, [r.user.email])
    except Exception:
        logger.exception('platform account mail')
    request.session['tt_staff_link'] = {'email': r.user.email, 'url': link, 'sent': bool(sent), 'days': days}


@sensitive_post_parameters()
@never_cache
def welcome(request, uid, token):
    """The person chooses their own password: nobody at TapTap ever knows it."""
    user = P.from_link(uid, token)
    if user is None:
        return render(request, 'core/staff_welcome.html', {'bad': True}, status=404)
    form = SetPasswordForm(user, request.POST or None)
    for f in form.fields.values():
        f.widget.attrs['class'] = 'form-control'
    if request.method == 'POST' and form.is_valid():
        form.save()
        logout(request)                              # somebody else may be signed in on this browser
        messages.success(request, 'Your password is saved. Sign in with it now.')
        return redirect('login')
    return render(request, 'core/staff_welcome.html', {'form': form, 'who': user})


@login_required
@never_cache
@sensitive_post_parameters()
def account(request):
    """My account, on the platform: name, password, devices. For superusers too, also when they own a business."""
    if not P.is_platform(request.user):
        return redirect('account_password')
    user = request.user
    act = request.POST.get('action', '') if request.method == 'POST' else ''
    form = PasswordChangeForm(user, request.POST if act == 'password' else None)
    for f in form.fields.values():
        f.widget.attrs['class'] = 'form-control'
    if act == 'password' and form.is_valid():
        update_session_auth_hash(request, form.save())
        messages.success(request, 'Your password was changed. Other browsers are signed out.')
        return redirect('platform_account')
    if act == 'name':
        first, _, last = request.POST.get('name', '').strip()[:140].partition(' ')
        if first:
            user.first_name, user.last_name = first, last.strip()
            user.save(update_fields=['first_name', 'last_name'])
            messages.success(request, 'Your name is saved.')
        else:
            messages.error(request, 'Enter your name.')
        return redirect('platform_account')
    if act == 'device':
        TrustedDevice.objects.filter(user=user, pk=request.POST.get('id') or 0).update(revoked_at=timezone.now())
        messages.success(request, 'That browser needs an emailed code next time.')
        return redirect('platform_account')
    if act == 'phone':
        from .mobile_auth import revoke
        for d in MobileDevice.objects.filter(user=user, pk=request.POST.get('id') or 0):
            revoke(d)
        messages.success(request, 'That phone is signed out.')
        return redirect('platform_account')
    current = trusted_device(request, user)
    return render(request, 'core/platform/account.html', {
        'form': form, 'role': P.label(user), 'areas': [P.AREAS[a] for a in P.AREAS if a in P.areas(user)], 'current_id': current.pk if current else None,
        'devices': TrustedDevice.objects.filter(user=user, revoked_at__isnull=True, expires_at__gt=timezone.now()),
        'phones': MobileDevice.objects.filter(user=user, revoked_at__isnull=True)})


@login_required
def inbox(request):
    """The support inbox, on the platform: only the businesses' Support conversations, never your own business's rooms."""
    if not (P.has(request.user, 'inbox') and chat.is_agent(request.user)):
        return redirect('chat_page')
    return render(request, 'core/chat_page.html', {'is_agent': True, 'base_template': 'core/platform/base.html', 'on_platform': True})
