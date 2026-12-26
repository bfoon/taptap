"""Platform-only accounts: people who work for TapTap, not for a business.

They sign in and are on the platform; there is no business side to fall into. A role is a named set of areas; every
platform URL belongs to an area below. A URL that is not listed is for superusers only, so a new page is closed until
somebody decides who may open it. Things that would open a customer's account without the owner agreeing (a new owner
password or email) and everything about money rules, servers and accounts stay with superusers."""
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

# key: (label, what it lets them do, icon)
AREAS = {
    'inbox': ('Support inbox', 'Read and answer every business’s Support conversation', 'bi-chat-dots'),
    'businesses': ('Businesses', 'Look up a business, write notes, sign out its owner’s devices', 'bi-buildings'),
    'access': ('Ask owners for access', 'Ask an owner to open their portal for an hour; the owner must approve', 'bi-person-video3'),
    'care': ('Change businesses', 'Longer trials, country, features, tailor-made requests, suspend and reactivate', 'bi-sliders'),
    'payments': ('Payments', 'Confirm, reject and record subscription payments', 'bi-credit-card-2-front'),
    'boxes': ('EasyHotSpot boxes', 'The map of boxes, their pages and help requests', 'bi-router'),
    'overview': ('Analytics', 'Platform numbers, money included', 'bi-speedometer'),
    'market': ('Market sellers', 'Check and approve market sellers', 'bi-shop-window'),
    'landing': ('Landing & adverts', 'The public landing page and its adverts', 'bi-megaphone'),
    'network': ('Traffic & relays', 'Traffic, the Link relay and public web apps', 'bi-activity'),
    'server': ('Server health', 'Look at the server and app reports (no changes)', 'bi-hdd-rack'),
    'log': ('Support log', 'Who did what on the platform', 'bi-journal-text'),
}
ROLES = {
    'support': ('Support', ('inbox', 'businesses', 'access', 'boxes', 'log')),
    'senior': ('Senior support', ('inbox', 'businesses', 'access', 'care', 'boxes', 'payments', 'log')),
    'billing': ('Billing', ('payments', 'businesses', 'overview')),
    'network': ('Network', ('boxes', 'network', 'server', 'businesses')),
    'marketing': ('Marketing', ('landing', 'market', 'overview')),
    'viewer': ('View only', ('overview', 'businesses')),
    'custom': ('Custom', ()),
}
# url name: (area to look, area to change things there — '' = superusers only)
URLS = {
    'platform_overview': ('overview', ''),
    'platform_businesses': ('businesses', ''), 'platform_business': ('businesses', ''),
    'platform_business_action': ('businesses', 'businesses'),          # each action again: ACTIONS
    'platform_view_as_stop': ('access', 'access'),
    'platform_subscriptions': ('payments', 'payments'), 'platform_sub_action': ('payments', 'payments'),
    'platform_audit': ('log', ''),
    'platform_boxes': ('boxes', 'boxes'), 'platform_boxes_api': ('boxes', 'boxes'), 'platform_box': ('boxes', 'boxes'),
    'platform_box_help_list': ('boxes', 'boxes'), 'platform_box_help': ('boxes', 'boxes'),
    'platform_market': ('market', 'market'), 'platform_market_seller': ('market', 'market'), 'platform_landing': ('landing', 'landing'),
    'platform_traffic': ('network', ''), 'platform_link_relay': ('network', 'network'), 'platform_link_relay_api': ('network', ''),
    'platform_link_relay_release': ('network', 'network'), 'platform_app_relay': ('network', 'network'),
    'platform_server': ('server', ''), 'platform_server_api': ('server', ''), 'platform_app_health': ('server', ''),
    'platform_app_report': ('server', ''), 'platform_disk_status': ('server', ''), 'platform_backup_status': ('server', ''),
    'platform_inbox': ('inbox', 'inbox'),
}
EVERYONE = frozenset({'platform_account'})                             # their own account
ACTIONS = {'note': 'businesses', 'revoke_devices': 'businesses', 'view_as': 'access',
           'extend_trial': 'care', 'set_country': 'care', 'features': 'care', 'enterprise_item': 'care', 'suspend': 'care', 'reactivate': 'care',
           'extend_paid': 'payments', 'record_payment': 'payments', 'confirm_sub': 'payments', 'reject_sub': 'payments'}
LANDINGS = (('inbox', 'platform_inbox'), ('overview', 'platform_overview'), ('payments', 'platform_subscriptions'), ('boxes', 'platform_boxes'),
            ('businesses', 'platform_businesses'), ('market', 'platform_market'), ('landing', 'platform_landing'), ('network', 'platform_traffic'),
            ('server', 'platform_server'), ('log', 'platform_audit'))


def row(user):
    """The active platform account of this login, or None. Read once per request."""
    if not user or not getattr(user, 'is_authenticated', False) or user.is_superuser:
        return None
    if not hasattr(user, '_tt_platform_staff'):
        from .models_team import PlatformStaff
        user._tt_platform_staff = PlatformStaff.objects.filter(user_id=user.pk, active=True).first()
    return user._tt_platform_staff


def areas_of(r):
    if r is None:
        return frozenset()
    return frozenset(a for a in (r.areas or [] if r.role == 'custom' else ROLES.get(r.role, ('', ()))[1]) if a in AREAS)


def areas(user):
    if getattr(user, 'is_authenticated', False) and user.is_superuser:
        return frozenset(AREAS)
    return areas_of(row(user))


def has(user, area):
    return bool(area) and area in areas(user)


def is_platform(user):
    """Works on the platform: a superuser or a platform-only account."""
    return bool(getattr(user, 'is_authenticated', False) and (user.is_superuser or row(user)))


def allowed(user, name, method='GET', action=''):
    """May this login open this platform page, or do this there? Superusers always; anything not listed: only they."""
    if not getattr(user, 'is_authenticated', False):
        return False
    if user.is_superuser:
        return True
    if row(user) is None:
        return False
    if name in EVERYONE:
        return True
    look, change = URLS.get(name, ('', ''))
    if not has(user, look):
        return False
    if method in ('GET', 'HEAD', 'OPTIONS'):
        return True
    if name == 'platform_business_action':
        return has(user, ACTIONS.get(action, ''))
    return has(user, change)


def landing(user):
    mine = areas(user)
    if user.is_superuser:
        return 'platform_overview'
    return next((url for area, url in LANDINGS if area in mine), 'platform_account')


def can_open_business(user):
    """May ask an owner to open their portal (core/support_access.py checks the owner's approval each time)."""
    return has(user, 'access')


def label(user):
    if user.is_superuser:
        return 'Superuser'
    r = row(user)
    return ROLES.get(r.role, ('Staff',))[0] if r else ''


# ─────────────────────────────── making and changing them ───────────────────────────────

class StaffError(ValueError):
    pass


def clean_areas(role, picked):
    if role not in ROLES:
        raise StaffError('Choose a role.')
    got = [a for a in AREAS if a in set(picked or [])] if role == 'custom' else []
    if role == 'custom' and not got:
        raise StaffError('Tick at least one area for a custom role.')
    return got


def create(email, name, role, picked, title, by):
    """A new login for the platform. A login that already works in a business is refused: it would lose that side."""
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    from .models import Business
    from .models_team import PlatformStaff, TeamMember
    email = (email or '').strip().lower()
    try:
        validate_email(email)
    except ValidationError:
        raise StaffError('Enter a valid email address.') from None
    if not (name or '').strip():
        raise StaffError('Enter the person’s name.')
    chosen = clean_areas(role, picked)
    u = User.objects.filter(username__iexact=email).first() or User.objects.filter(email__iexact=email).first()
    if u is not None:
        if u.is_superuser:
            raise StaffError('That is a superuser already: they may open everything.')
        if PlatformStaff.objects.filter(user=u).exists():
            raise StaffError('That person has a platform account already.')
        if Business.objects.filter(user=u).exists() or TeamMember.objects.filter(user=u).exists():
            raise StaffError('That login works in a business. A platform account has no business side, so use another email for it.')
        u.is_active = True
    else:
        u = User(username=email, email=email)
        u.set_unusable_password()
    first, _, last = name.strip()[:140].partition(' ')
    u.first_name, u.last_name = first, last.strip()
    u.save()
    r = PlatformStaff.objects.create(user=u, role=role, areas=chosen, title=(title or '').strip()[:60] or 'TapTap Support', created_by=by)
    sync_agent(r)
    return r


def sync_agent(r):
    """The support inbox knows people by SupportAgent: keep it in step with the account."""
    from .models_chat import SupportAgent
    if r.active and 'inbox' in areas_of(r):
        SupportAgent.objects.update_or_create(user=r.user, defaults={'title': r.title, 'active': True, 'added_by': r.created_by})
    else:
        SupportAgent.objects.filter(user=r.user).update(active=False)


def sign_out(user):
    """Every browser that signs in without a code, and every phone."""
    from .mobile_auth import revoke
    from .models import TrustedDevice
    from .models_mobile import MobileDevice
    TrustedDevice.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
    for d in MobileDevice.objects.filter(user=user, revoked_at__isnull=True):
        revoke(d)


def lock(user):
    """No password works any more, and every open session ends (Django ties sessions to the password)."""
    user.set_unusable_password()
    user.save(update_fields=['password'])
    sign_out(user)


def welcome_link(request, user):
    """Where the person chooses their own password. Works once, for the days of PASSWORD_RESET_TIMEOUT."""
    return request.build_absolute_uri(reverse('staff_welcome', args=[urlsafe_base64_encode(force_bytes(user.pk)), default_token_generator.make_token(user)]))


def from_link(uid, token):
    from .models_team import PlatformStaff
    try:
        user = User.objects.get(pk=urlsafe_base64_decode(uid).decode())
    except (TypeError, ValueError, OverflowError, UnicodeDecodeError, User.DoesNotExist):
        return None
    ok = default_token_generator.check_token(user, token) and PlatformStaff.objects.filter(user=user, active=True).exists()
    return user if ok else None
