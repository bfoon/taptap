from .permissions import ROLES
from .team import accessible_businesses


def business_context(request):
    authenticated = bool(
        getattr(request, 'user', None)
        and request.user.is_authenticated
    )

    business = (
        getattr(request, 'tt_business', None)
        if authenticated
        else None
    )

    # Fall back to the request-scoped user.business cache for compatibility.
    if authenticated and business is None:
        business = getattr(request.user, 'business', None)

    role = getattr(request, 'tt_role', None)

    choices = []
    if authenticated and not getattr(request, 'tt_view_as', None):
        for option_business, membership in accessible_businesses(request.user):
            option_role = 'owner' if membership is None else membership.role
            choices.append(
                {
                    'id': option_business.pk,
                    'name': option_business.business_name,
                    'role': option_role,
                    'role_label': (
                        ROLES[option_role][0]
                        if option_role in ROLES
                        else 'Staff'
                    ),
                    'current': bool(
                        business
                        and option_business.pk == business.pk
                    ),
                }
            )

    from .features import ALL as _ALL_FEATURES, request_features
    features_on = request_features(request) if authenticated and business is not None else _ALL_FEATURES

    from . import platform_staff
    return {
        'pf': platform_staff.areas(request.user) if authenticated else frozenset(),
        'pf_label': platform_staff.label(request.user) if authenticated else '',
        'current_business': business,
        'tt_features': features_on,
        'tt_perms': getattr(request, 'tt_perms', frozenset()),
        'tt_role': role,
        'tt_role_label': (
            ROLES[role][0]
            if role in ROLES
            else ''
        ),
        'tt_member': getattr(request, 'tt_member', None),
        'tt_view_as': getattr(request, 'tt_view_as', None),
        'tt_businesses': choices,
        'tt_can_switch_business': len(choices) > 1,
        'tt_community_unread': _community_unread(request) if authenticated else 0,
        **_partner_context(request, business),
    }


def _partner_context(request, business):
    """Agents and resellers get their own portal frame (core/partners.py); Wi-Fi owners a badge for agent requests."""
    kind = getattr(business, 'account_kind', 'wifi') if business is not None else 'wifi'
    if kind in ('agent', 'reseller'):
        return {'tt_partner': kind, 'tt_base': 'core/partner/base.html'}
    out = {'tt_partner': '', 'tt_base': 'core/base.html', 'tt_agent_waiting': 0}
    if business is not None and getattr(request, 'tt_role', None) in ('owner', 'admin', 'finance'):
        from django.core.cache import cache
        key = f'agentnet:waiting:{business.pk}'
        n = cache.get(key)
        if n is None:
            try:
                from .partners import owner_counts
                c = owner_counts(business)
                n = c['applications'] + c['topups']
            except Exception:
                n = 0
            cache.set(key, n, 60)
        out['tt_agent_waiting'] = n
    return out


def _community_unread(request):
    """Notices waiting in TapTap Community (replies, mentions, answers) — one cached number per person."""
    try:
        from .community import unread
        return unread(request.user)
    except Exception:
        return 0
