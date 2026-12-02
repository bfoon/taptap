"""Change a member into a normal voucher — and back.

One button on the member page. The member is **suspended** and its login carries on as a **normal voucher**:

* the same record, so the sales, history, devices and time already used all stay — nothing is deleted
* the plan's time, devices and speed stay exactly as they are; the password becomes the username, like every
  voucher code (the customer types the username in the voucher box — or the username twice in the member box)
* the member side stops and is kept: the Member Plan link, expiry reminders, member-portal sign-ins and pending
  pause / unpause schedules. A MemberConversion keeps what the member had, so **Restore as member** puts it back
* the router gets the same hotspot user with password = username and an ordinary voucher profile with the same
  devices and speed (a Member Plan's router profile is for members only) — sent as it is saved, the page does not
  wait (core/voucher_fastlane.py, core/instant.py)
"""
from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from .models import Voucher


class ConvertError(ValueError):
    """A reason the change cannot be made; shown to the person as is."""


def _who(user):
    return user if getattr(user, 'is_authenticated', False) else None


def voucher_profile_for(member):
    """The ordinary voucher profile with the member's devices and speed (never a Member Plan profile, never a
    voucher plan that happens to have the same name)."""
    from .utils import voucher_profile
    probe = Voucher(code=member.code, duration_minutes=member.duration_minutes, expires_at=member.expires_at,
                    max_devices=member.max_devices, rate_limit=member.rate_limit, router_profile='')
    return voucher_profile(probe, None)


def open_conversion(voucher):
    """The conversion a voucher came from, while it can still be restored (None otherwise)."""
    from .models_member_plans import MemberConversion
    return MemberConversion.objects.filter(voucher=voucher, restored_at__isnull=True).select_related('plan').first()


def preview(member, now=None):
    """What changing this member into a voucher does, for the confirmation on the member page."""
    from . import voucher_history as vh
    from .members import plan_for_member
    from .utils import portal_is_case_sensitive
    now = now or timezone.now()
    plan = plan_for_member(member)
    profile, devices, rate = voucher_profile_for(member)
    end = vh.ends_at(member)
    if member.is_unlimited:
        time_text = 'no time limit'
    elif end and end > now:
        time_text = f'until {timezone.localtime(end):%d %b %Y %H:%M}'
    elif end:
        time_text = 'its time has run out'
    else:
        time_text = 'its plan time starts at the first login'
    warnings = []
    if member.frozen_at:
        warnings.append('It is paused — it stays paused as a voucher (Unfreeze on the voucher page).')
    if member.status == 'disabled' and not member.frozen_at:
        warnings.append('It is blocked — it stays switched off as a voucher.')
    try:
        from .member_arrears import total_arrears
        owed = total_arrears(member)
        if owed and owed > 0:
            warnings.append(f'It owes {member.business.currency}{owed:,.2f} — that stays on record; new renewals stop.')
    except Exception:
        pass
    pending = member.member_schedules.filter(status='pending').count() if hasattr(member, 'member_schedules') else 0
    if pending:
        warnings.append(f'{pending} planned pause / unpause will be cancelled.')
    if member.code != member.code.upper() and not portal_is_case_sensitive(member.business):
        warnings.append('The username has small letters and your login page writes codes in CAPITALS when TapTap '
                        'cannot be reached — tick “Make codes case-sensitive” below so it always works.')
    why_not = ''
    if member.deleted_at:
        why_not = 'This member is in the bin — restore it first.'
    elif not member.is_member:
        why_not = 'This is already a voucher.'
    return {
        'can': not why_not, 'why_not': why_not, 'code': member.code,
        'plan': plan.name if plan else member.plan_name, 'time': time_text, 'devices': devices, 'speed': rate or 'full speed',
        'profile': profile, 'router': member.router.name if member.router_id else '',
        'case_hint': member.code != member.code.upper() and not portal_is_case_sensitive(member.business),
        'warnings': warnings,
    }


@transaction.atomic
def convert(member, *, user=None, reason='', case_sensitive=False):
    """Suspend the member and carry its login on as a normal voucher. Returns the MemberConversion."""
    from .members import plan_for_member
    from .models_member_plans import MemberConversion, MemberPlanAssignment
    from .utils import log
    from .voucher_history import record

    v = Voucher.objects.select_for_update(of=('self',)).select_related('business', 'router').get(pk=member.pk)
    if v.deleted_at:
        raise ConvertError('This member is in the bin — restore it first.')
    if not v.is_member:
        raise ConvertError(f'{v.code} is already a voucher.')
    reason = (reason or '').strip()[:255]
    plan = plan_for_member(v)
    profile, _devices, _rate = voucher_profile_for(v)
    now = timezone.now()

    # 1 · what the member had — everything "Restore as member" needs
    from .members import notification_settings_for
    pref = notification_settings_for(v)
    snapshot = {
        'password': v.password, 'router_profile': v.router_profile, 'plan_id': plan.pk if plan else None,
        'plan_name': plan.name if plan else v.plan_name, 'max_devices': v.max_devices, 'rate_limit': v.rate_limit,
        'reminders': bool(pref and pref.reminders_enabled), 'schedules': [],
    }

    # 2 · the member side stops
    MemberPlanAssignment.objects.filter(member=v).delete()
    if pref is not None and pref.reminders_enabled:
        type(pref).objects.filter(pk=pref.pk).update(reminders_enabled=False)
    if hasattr(v, 'member_schedules'):
        pending = list(v.member_schedules.filter(status='pending'))
        snapshot['schedules'] = [s.pk for s in pending]
        v.member_schedules.filter(pk__in=[s.pk for s in pending]).update(
            status='cancelled', result='The member was changed into a voucher', done_at=now)
    try:                                          # every member-portal sign-in ends
        from .member_self_service import profile as portal_profile
        p = portal_profile(v)
        p.auth_version += 1
        p.save(update_fields=['auth_version', 'updated_at'])
        from .models_member_portal import MemberPortalMagicLink
        MemberPortalMagicLink.objects.filter(member=v, used_at__isnull=True, expires_at__gt=now).update(expires_at=now)
    except Exception:
        pass

    # 3 · the login carries on as a voucher: password = username, an ordinary voucher profile, same time
    v.login_type = 'voucher'
    v.password = ''
    v.router_profile = profile
    v.mikrotik_sync_status = 'Pending'
    v.mikrotik_sync_error = ''
    v.save(update_fields=['login_type', 'password', 'router_profile', 'mikrotik_sync_status', 'mikrotik_sync_error'])
    # (saved, not .update(): the fast lane sends the new password and profile to the router when this commits)

    conv = MemberConversion.objects.create(business=v.business, voucher=v, username=v.code, plan=plan,
                                           plan_name=snapshot['plan_name'], snapshot=snapshot, reason=reason,
                                           converted_by=_who(user))
    record(v, 'note', user=user, reason=reason or 'Changed into a normal voucher',
           text=(f'Member suspended; the login carries on as voucher {v.code} — password = username. '
                 f'Plan time, devices and speed kept ({snapshot["plan_name"]}). Restore as member from the voucher page.'))
    log(v.business, 'Member Changed To Voucher', f'{v.code} ({snapshot["plan_name"]})' + (f': {reason}' if reason else ''))

    if case_sensitive:
        from .utils import make_portal_case_sensitive, portal_is_case_sensitive
        if not portal_is_case_sensitive(v.business):
            transaction.on_commit(lambda: make_portal_case_sensitive(v.business))
    member.login_type, member.password, member.router_profile = v.login_type, v.password, v.router_profile
    return conv


@transaction.atomic
def restore(conversion, *, user=None, plan=None):
    """Make the voucher a member again: its password, Member Plan, reminders back. Its time is kept as it is now.
    ``plan``: a Member Plan to use when the old one is gone or locked."""
    from .members import USERNAME_RE
    from .models_member_plans import MemberConversion, MemberPlanAssignment
    from .utils import log
    from .voucher_history import record

    conv = MemberConversion.objects.select_for_update(of=('self',)).select_related('plan').get(pk=conversion.pk)
    if conv.restored_at:
        raise ConvertError('This was already restored as a member.')
    v = Voucher.objects.select_for_update(of=('self',)).select_related('business', 'router').filter(pk=conv.voucher_id).first()
    if v is None or v.deleted_at:
        raise ConvertError('The voucher is in the bin — restore it first.')
    if v.is_member:
        raise ConvertError(f'{v.code} is already a member.')
    if not USERNAME_RE.fullmatch(v.code):
        raise ConvertError(f'{v.code} cannot be a member username (3–32 small letters, numbers, dot, dash, underscore '
                           'or @). Give the voucher such a code first.')
    snap = conv.snapshot or {}
    target = plan or conv.plan
    if target is None or target.deleted_at or not target.active or getattr(target, 'lock_kind', ''):
        if plan is None:
            raise ConvertError(f'“{conv.plan_name}” is no longer available — choose another Member Plan.')
        raise ConvertError('Choose an active Member Plan.')

    v.login_type = 'member'
    v.password = snap.get('password') or ''
    v.plan_name = target.name
    v.max_devices = target.max_devices
    v.rate_limit = target.speed_limit
    v.router_profile = target.router_profile_name
    v.mikrotik_sync_status = 'Pending'
    v.mikrotik_sync_error = ''
    v.save(update_fields=['login_type', 'password', 'plan_name', 'max_devices', 'rate_limit', 'router_profile',
                          'mikrotik_sync_status', 'mikrotik_sync_error'])
    MemberPlanAssignment.objects.update_or_create(member=v, defaults={'plan': target, 'assigned_by': _who(user)})
    if snap.get('reminders'):
        try:
            from .members import notification_settings_for
            pref = notification_settings_for(v)
            if pref is not None:
                type(pref).objects.filter(pk=pref.pk).update(reminders_enabled=True)
        except Exception:
            pass
    conv.restored_at = timezone.now()
    conv.restored_by = _who(user)
    conv.save(update_fields=['restored_at', 'restored_by'])
    record(v, 'note', user=user, reason='Restored as a member',
           text=f'Member again on {target.name}; its own password is back. Time kept as it was.')
    log(v.business, 'Member Restored', f'{v.code} → {target.name}')
    return v
