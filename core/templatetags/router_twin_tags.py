"""{% twin_role router as role %} → {'role': 'main'|'standby', 'other': <name>, 'pk': <twin id>, 'cold': bool,
'box_led': bool, 'watch': core.twin_watch.state(), 'copies': n} or None, {{ routers|for_vouchers }} (no box standby),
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
            from core import twin_watch as tww
            for t in RouterTwin.objects.filter(business_id=router.business_id).select_related(
                    'primary', 'standby', 'primary__agent', 'standby__agent'):
                cold = t.copy_when == 'switch'
                st = tww.state(t)                  # a standby for an EasyHotSpot box: standing by / carrying
                roles[t.primary_id] = {'role': 'main', 'other': t.standby.name, 'pk': t.pk, 'failover': bool(t.failover_since),
                                       'cold': cold, 'box_led': bool(st.get('kind')), 'watch': st}
                roles[t.standby_id] = {'role': 'standby', 'other': t.primary.name, 'pk': t.pk, 'failover': bool(t.failover_since),
                                       'cold': cold, 'box_led': bool(st.get('kind')), 'watch': st,
                                       'copies': t.items.filter(kind='user').count() if st.get('kind') else 0}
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
        if r.get('box_led'):
            return f" · carrying {r['other']}'s customers" if r['failover'] else f" · standby of {r['other']}"
        return f" · standby of {r['other']}" + (' — only its own vouchers until you switch' if r['cold'] else ' — also holds its vouchers')
    if r.get('box_led') and r['failover']:
        return f" · main router — offline, {r['other']} carries its customers"
    return f" · main router (standby {r['other']})"


@register.filter
def for_vouchers(routers):
    """Routers to offer when making vouchers: never the standby of an EasyHotSpot box — the box is the one that holds
    them, and they reach the standby by themselves (core/twin_watch.py)."""
    try:
        from core.twin_watch import hidden_from_pickers
        return [r for r in routers if not hidden_from_pickers(r)]
    except Exception:
        return routers
