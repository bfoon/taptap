"""EasyHotSpot as the brain: TapTap's changes to a MikroTik go through the box that manages it.

An EasyHotSpot box can be the brain of MikroTiks (hotspot mode on the box): it answers their logins, keeps every
version of their configuration and repairs them. When TapTap also manages such a router (its own TapTap Link script
on it), two managers change one router — the box can't keep versions of what it never saw, and a TapTap change can
undo the box's work. So, for a router a box says it is the brain of (its check-in's ``brains``):

  * **voucher work goes straight to the router**, as always — codes, kicks, extensions, a customer waiting;
  * **everything else is handed to the box** (``handed``): plans, speeds, ports, firewall, the login page, reboots…
    The box applies it through its own connection to the router, keeps a version before and after, and may ask its
    owner first or refuse (its setting per router). Its answer comes back at its next check-in and becomes the
    command's result here, as if the router had answered.

The link between a TapTap router and a box lasts 30 minutes from the box's last check-in: a box that goes silent
lets TapTap reach the router directly again, so nothing ever waits on a dead box.
"""
import logging
import re

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

MAP_KEY = 'tt:ehs:brain:{}'          # TapTap router pk → {"box": box pk, "brain": the box's id for the router}
MAP_TTL = 30 * 60
PASS_KINDS = frozenset({
    # vouchers and customers: straight to the router
    'hotspot_users', 'hotspot_user_set', 'hotspot_user_remove', 'hotspot_users_remove', 'hotspot_user_rename',
    'hotspot_users_repass', 'hotspot_users_disable', 'hotspot_user_extend', 'hotspot_user_mac', 'hotspot_mac_unlock_all',
    'hotspot_kick', 'hotspot_kick_mac', 'disconnect', 'hotspot_users_limit', 'hotspot_users_time', 'hotspot_users_profile',
    'hotspot_users_heal', 'hotspot_user_profile', 'voucher_unstick', 'hotspot_users_plan',
    # TapTap reading the router, and its own Link
    'ping', 'inventory_piece', 'self_update', 'backup', 'site_probe', 'nettest',
    # a standby's switch for the box's vouchers (core/twin_watch.py): it is sent exactly when the box may be down
    'twin_arm',
})
RESULT_STATES = {'done', 'failed', 'held', 'refused'}
MAX_OUT = 20


def _norm(s):
    return re.sub(r'\s+', ' ', str(s or '').strip().lower())


def _is_box(router):
    """A TapTap router that IS an EasyHotSpot box (its Link heartbeat carries the box's ``uv``)."""
    try:
        from .ehs_sync import SEEN_KEY
        return cache.get(SEEN_KEY.format(router.pk)) is not None
    except Exception:
        return False


def note_brains(box, brains, now=None):
    """Find the business's TapTap routers among the box's brains (by name / identity) and remember the link.
    → {router pk: brain id}"""
    if box.business_id is None or box.private or not brains:
        return {}
    from .models import Router
    routers = list(Router.objects.filter(business_id=box.business_id))
    out = {}
    for b in brains:
        names = {_norm(b.get('identity')), _norm(b.get('name'))} - {''}
        for r in routers:
            if _norm(r.name) in names and not _is_box(r):
                out[r.pk] = b.get('id') or ''
                cache.set(MAP_KEY.format(r.pk), {'box': box.pk, 'brain': out[r.pk], 'name': b.get('name') or r.name},
                          MAP_TTL)
    return out


def brain_for(router):
    return cache.get(MAP_KEY.format(router.pk)) if router is not None and router.pk else None


def box_answers(link, router=None):
    """The box that is the router's brain is there to take a change: its TapTap Link answers, and the router is not
    standing in for it (core/twin_watch.py). A change for a router whose box is down goes to the router itself."""
    try:
        from .twin_watch import carrying
        if router is not None and carrying(router):
            return False
        from .models_fleet import EhsBox
        box = EhsBox.objects.filter(pk=link.get('box')).select_related('router').first()
        if box is not None and box.router_id and str(box.router.status or '').lower() == 'offline':
            return False
    except Exception:
        logger.debug('brain liveness', exc_info=True)
    return True


def maybe_hand(cmd):
    """Right after queue() made a command: hand it to the box when the box is the router's brain. → True if handed."""
    if cmd.kind in PASS_KINDS:
        return False
    link = brain_for(cmd.router)
    if not link or not box_answers(link, cmd.router):
        return False
    from .models import AgentCommand
    AgentCommand.objects.filter(pk=cmd.pk).update(status='handed', result="Handed to the EasyHotSpot box that manages "
                                                  "this router — it applies it and keeps a version")
    cmd.status = 'handed'
    return True


def out_for(box, now=None):
    """The handed commands for the routers this box is the brain of → the check-in answer's ``handoffs``."""
    from .agent import command_body
    from .models import AgentCommand
    now = now or timezone.now()
    mapped = {}
    for pk in (box.stats or {}).get('brain_map') or {}:
        link = cache.get(MAP_KEY.format(pk))
        if link and link.get('box') == box.pk:
            mapped[int(pk)] = link
    if not mapped:
        return []
    out = []
    for cmd in AgentCommand.objects.filter(router_id__in=list(mapped), status='handed').order_by('created_at')[:MAX_OUT]:
        if cmd.expires_at and cmd.expires_at < now:
            AgentCommand.objects.filter(pk=cmd.pk).update(status='expired', done_at=now,
                                                          result='The box did not take it in time')
            continue
        try:
            body = command_body(cmd)
        except Exception as e:
            AgentCommand.objects.filter(pk=cmd.pk).update(status='failed', done_at=now, result=f'Could not prepare it: {e}'[:500])
            continue
        if not body or body == ':nothing':
            AgentCommand.objects.filter(pk=cmd.pk).update(status='done', done_at=now, result='Nothing to change')
            continue
        out.append({'id': cmd.pk, 'brain': mapped[cmd.router_id]['brain'], 'kind': cmd.kind, 'label': cmd.label[:200],
                    'body': body, 'by': (cmd.created_by.get_full_name() or cmd.created_by.username)[:80]
                    if cmd.created_by_id else 'TapTap'})
        if not cmd.sent_at:
            AgentCommand.objects.filter(pk=cmd.pk).update(sent_at=now, attempts=(cmd.attempts or 0) + 1)
    return out


def take_results(box, items, now=None):
    """The box's answers (its check-in's ``handoffs``) → the commands' results. → ids acknowledged"""
    from .models import AgentCommand
    now = now or timezone.now()
    if not isinstance(items, list):
        return []
    mapped = {int(pk) for pk in ((box.stats or {}).get('brain_map') or {})}
    acked = []
    for it in items[:100]:
        if not isinstance(it, dict) or it.get('status') not in RESULT_STATES:
            continue
        try:
            cid = int(it.get('id'))
        except (TypeError, ValueError):
            continue
        cmd = AgentCommand.objects.filter(pk=cid, router_id__in=mapped).first()
        if cmd is None:
            acked.append(cid)                       # not ours (or gone): stop sending it
            continue
        result = str(it.get('result') or '')[:1500]
        st = it['status']
        if st == 'held':
            if cmd.status == 'handed':
                AgentCommand.objects.filter(pk=cid).update(result=f"Waiting for the box's owner to approve it. {result}".strip())
        elif cmd.status in ('handed', 'sent', 'queued'):
            AgentCommand.objects.filter(pk=cid).update(
                status='done' if st == 'done' else 'failed', done_at=now,
                result=(f'Done by the EasyHotSpot box. {result}' if st == 'done' else
                        f'The EasyHotSpot box refused it: {result}' if st == 'refused' else
                        f'The EasyHotSpot box could not do it: {result}').strip()[:2000])
        acked.append(cid)
    return acked


def waiting(box):
    """Handed commands for this box's routers that it has not answered yet (the box then checks in every minute)."""
    from .models import AgentCommand
    pks = [int(pk) for pk in ((box.stats or {}).get('brain_map') or {})]
    return bool(pks) and AgentCommand.objects.filter(router_id__in=pks, status='handed').exists()


def housekeeping(now=None):
    """Every 5 minutes: a handed command nobody took before it expired is expired; one whose router has no box
    any more (the box went silent for 30 minutes, or stopped being its brain) goes to the router directly."""
    from .models import AgentCommand
    now = now or timezone.now()
    expired = AgentCommand.objects.filter(status='handed', expires_at__lt=now).update(
        status='expired', done_at=now, result='The EasyHotSpot box did not take it in time')
    back = 0
    for cmd in AgentCommand.objects.filter(status='handed').select_related('router')[:2000]:
        if not brain_for(cmd.router):
            back += AgentCommand.objects.filter(pk=cmd.pk, status='handed').update(
                status='queued', result='Its EasyHotSpot box is silent: sent to the router directly')
    return {'expired': expired, 'back_to_router': back}
