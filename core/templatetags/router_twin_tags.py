"""{% twin_role router as role %} → {'role': 'main'|'standby', 'other': <name>, 'pk': <twin id>, 'cold': bool} or None,
and {% twin_note router %} → '' or ' · standby of Main — only its own vouchers until you switch' for router lists
(one query per page)."""
from django import template

register = template.Library()


def _roles(context, router):
    key = 'tt_twin_roles'
    roles = context.render_context.get(key)
    if roles is None:
        roles = {}
        try:
            from core.models_router_twin import RouterTwin
            for t in RouterTwin.objects.filter(business_id=router.business_id).select_related('primary', 'standby'):
                cold = t.copy_when == 'switch'
                roles[t.primary_id] = {'role': 'main', 'other': t.standby.name, 'pk': t.pk, 'failover': bool(t.failover_since),
                                       'cold': cold}
                roles[t.standby_id] = {'role': 'standby', 'other': t.primary.name, 'pk': t.pk, 'failover': bool(t.failover_since),
                                       'cold': cold}
        except Exception:
            roles = {}
        context.render_context[key] = roles
    return roles


@register.simple_tag(takes_context=True)
def twin_role(context, router):
    return _roles(context, router).get(getattr(router, 'pk', None))


@register.simple_tag(takes_context=True)
def twin_note(context, router):
    r = _roles(context, router).get(getattr(router, 'pk', None))
    if not r:
        return ''
    if r['role'] == 'standby':
        return f" · standby of {r['other']}" + (' — only its own vouchers until you switch' if r['cold'] else ' — also holds its vouchers')
    return f" · main router (standby {r['other']})"
