"""A MikroTik standing by for an EasyHotSpot box — TapTap K for Kerrserign.

Why
---
The box is the main: it answers the logins (RADIUS) of the customers on the MikroTik's Wi-Fi, and TapTap's vouchers
live on it. A MikroTik checks its own hotspot users before it asks RADIUS. While the twin's copies of the box's
vouchers were live on TapTap K, TapTap K logged people in by itself: the box never saw them, both showed the same
108 people online, TapTap synced and counted TapTap K as a second router, and voucher pages offered it as a place to
make vouchers. The handover itself waited for the "router offline" e-mail (3 minutes, never while the box flapped).

Now a twin whose main router is an EasyHotSpot box (``box_led``) has three states
--------------------------------------------------------------------------------
* **standing by** (amber) — the box answers. TapTap K holds the box's vouchers *switched off*: every login goes to
  the box. TapTap does not sync it, does not list it for vouchers and keeps none of its data: it hears its check-in
  (kept fast, every 10 s) and sends it the box's vouchers — through the box when the box is its brain.
* **carrying** — the box has been silent for ``handover_after`` (two of its check-ins, at least 30 s): TapTap switches
  the copies on with one command that goes straight to TapTap K in the answer to its next check-in, opens the
  failover event and tells the owner. TapTap K is a working router again: its sessions count, vouchers that start
  there are counted, it may sync.
* **handing back** — the box has answered for ``HANDBACK`` seconds in a row: the copies go off again (whoever is online
  stays online; their next login goes to the box), the event closes, TapTap K is amber again.

TapTap K keeps watch by itself too (``reflex_body``): a small script pings its RADIUS servers — the box — every 10 s.
After 3 misses it switches the copies on; after 6 answers it switches off only what it switched on itself. So
customers carry on even when TapTap cannot reach the site. The two never fight: the router undoes only its own
switch, and TapTap says "on" again only while it says TapTap K is carrying. The script reaches TapTap K like any
other change: handed to the box when the box is its brain.

Copies TapTap does not allow online (switched off, frozen, time up) are switched off again right after "on"
(``off_names``); the router's own script cannot know them, so for those few TapTap's session check signs them out.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger('taptap.twin.watch')

ARM = 'twin_arm'                 # TapTap Link command: the standby's copies on / off (straight to the router, never handed)
REFLEX = 'twin_reflex'           # TapTap Link command: the standby's own watch script (handed to the box when it is the brain)
HANDOVER = 30                    # seconds of silence from the box, at least …
BOX_CHECKIN = 20                 # … and two of its check-ins (it checks in every 20 s)
HANDBACK = 60                    # seconds the box must answer in a row before it gets the customers back
RETRY_OFF = 600                  # copies left on (the standby didn't ask RADIUS): ask again this often
REASSERT = 300                   # while carrying, "on" is said again this often (a lost command, a reinstalled router)
REFLEX_VERSION = 1
SCRIPT = 'taptap-standby'
TWIN_RE = '\\\\(twin\\\\)\\$'    # RouterOS text: comment~"\\(twin\\)\$" — every twin copy ("TapTap voucher X (twin)")
MAX_OFF = 400


# ─────────────────────────────── which twins, which state ───────────────────────────────

def box_led(twin):
    """A twin whose main router is an EasyHotSpot box, copying all the time, not paused."""
    if twin is None or twin.paused or getattr(twin, 'copy_when', 'always') == 'switch':
        return False
    try:
        from .ehs_designs import is_box
        return is_box(twin.primary)
    except Exception:
        return False


def led(router):
    """The box-led twin ``router`` stands by in, or None."""
    from .router_twin import as_standby
    t = as_standby(router)
    return t if box_led(t) else None


def resting(router):
    """The standby of a box that answers: TapTap hears it and copies to it, nothing else."""
    try:
        t = led(router)
    except Exception:
        return False
    return t is not None and not t.failover_since


def carrying(router):
    t = led(router)
    return t is not None and bool(t.failover_since)


def heard(router):
    """When TapTap last heard the router (a TapTap Link check-in or answer; else its last live check)."""
    try:
        a = router.agent
        if a is not None and a.last_heard:
            return a.last_heard
    except Exception:
        pass
    return getattr(router, 'last_watch_at', None)


def handover_after(twin):
    """Seconds of silence from the box before the standby takes over."""
    try:
        every = max(BOX_CHECKIN, int(twin.primary.agent.poll_seconds or 0))
    except Exception:
        every = BOX_CHECKIN
    return max(HANDOVER, 2 * every)


def silent_for(router, now=None):
    h = heard(router)
    return ((now or timezone.now()) - h).total_seconds() if h else 10 ** 9


STANDBY_GAP = 30                 # TapTap K checks in every 10 s while it stands by: this long unheard is a gap
SB_SEEN = 'tt:twin:sbseen:{}'    # when TapTap K was last heard, as the watch saw it last time
SB_BACK = 'tt:twin:sbback:{}'    # when TapTap K was heard again after a gap of its own


def standby_gap(twin):
    try:
        every = int(twin.standby.agent.poll_seconds or 0)
    except Exception:
        every = 0
    return max(STANDBY_GAP, 2 * every + 5)


def box_silence(twin, now=None):
    """How long the box has been silent *while TapTap could hear its standby* — the silence that means the box is gone.

    TapTap K, 23 Dec 2026: customers on "router" sessions for hours. The site's internet (or TapTap itself) was away
    for a moment; TapTap heard neither router. When the line came back TapTap K checked in first (every 10 s, the box
    every 20 s), so the box looked silent for 40 s and TapTap switched TapTap K's copies on for the minute of the
    hand-back. Everyone who logged in in that minute got a session TapTap K made itself.

    Now: while TapTap doesn't hear TapTap K either, the box's silence doesn't count (TapTap K's own watch script pings
    the box on the LAN and takes over by itself if it is really gone). After such a gap the box's silence is counted
    from when TapTap K was heard again."""
    now = now or timezone.now()
    box = silent_for(twin.primary, now)
    sb = heard(twin.standby)
    if sb is None:
        return box
    gap = standby_gap(twin)
    seen = cache.get(SB_SEEN.format(twin.pk))
    if seen is not None and (sb - seen).total_seconds() > gap:
        cache.set(SB_BACK.format(twin.pk), sb, 3600)
    if seen is None or sb > seen:
        cache.set(SB_SEEN.format(twin.pk), sb, 3600)
    if (now - sb).total_seconds() > gap:
        return 0                                        # TapTap hears neither: the line or TapTap, not the box
    back = cache.get(SB_BACK.format(twin.pk))
    if back is not None:
        box = min(box, max(0, (now - back).total_seconds()))
    return box


def state(twin, now=None):
    """For pages: {'kind': 'standby'|'carrying'|'handing_back'|'', 'label', 'since', 'silent', 'copies_on', 'heard'}."""
    if not box_led(twin):
        return {'kind': ''}
    now = now or timezone.now()
    sb_heard = heard(twin.standby)
    out = {'copies_on': twin.copies_on, 'heard': sb_heard, 'silent': int(silent_for(twin.primary, now)),
           'heard_ago': int((now - sb_heard).total_seconds()) if sb_heard else None,
           'after': handover_after(twin), 'handback': HANDBACK, 'reflex': twin.reflex_version >= REFLEX_VERSION,
           'why': (twin.last_error or '').removeprefix('Copies left on: ') if twin.copies_on and not twin.failover_since
           and (twin.last_error or '').startswith('Copies left on') else ''}
    if not twin.failover_since:
        return {**out, 'kind': 'standby', 'label': 'Standing by', 'since': None}
    if twin.back_since:
        left = max(0, HANDBACK - int((now - twin.back_since).total_seconds()))
        return {**out, 'kind': 'handing_back', 'label': f'Handing back in {left} s', 'since': twin.failover_since}
    return {**out, 'kind': 'carrying', 'label': 'Carrying the customers', 'since': twin.failover_since}


# ─────────────────────────────── what changes state ───────────────────────────────

def evaluate(twin, now=None):
    """Look at one box-led twin: take over, keep carrying, hand back. → what happened ('' nothing)."""
    if not box_led(twin):
        return ''
    now = now or timezone.now()
    silent = silent_for(twin.primary, now)
    if not twin.failover_since:
        if twin.copies_on is None:                          # never told (a twin from before): switch the copies off once
            arm(twin, False, why='the box is the main router: every login goes to it')
        elif twin.copies_on and cache.add(f'tt:twin:retryoff:{twin.pk}', 1, RETRY_OFF):
            # left on because the standby did not ask RADIUS (its entry for the box switched off): once it does,
            # this switches them off. The router checks first, so a retry never locks anyone out.
            arm(twin, False, why='asking again: the copies were left on', quiet=True, confirm=True)
        if twin.reflex_version < REFLEX_VERSION:
            install_reflex(twin)
        silent = box_silence(twin, now)
        if silent >= handover_after(twin):
            take_over(twin, silent)
            return 'took over'
        return ''
    if silent < HANDOVER:                                   # the box answers again
        if not twin.back_since:
            from .models_router_twin import RouterTwin
            RouterTwin.objects.filter(pk=twin.pk, back_since__isnull=True).update(back_since=now)
            twin.back_since = now
        if (now - twin.back_since).total_seconds() >= HANDBACK:
            hand_back(twin)
            return 'handed back'
        return ''
    if twin.back_since:                                     # it went quiet again before the minute was over
        from .models_router_twin import RouterTwin
        RouterTwin.objects.filter(pk=twin.pk).update(back_since=None)
        twin.back_since = None
    if cache.add(f'tt:twin:reassert:{twin.pk}', 1, REASSERT):
        arm(twin, True, why='still carrying the customers', quiet=True)
    return ''


def take_over(twin, silent=0):
    """The box has stopped answering: the standby carries the customers."""
    from .models_router_twin import RouterTwin
    from .router_twin import on_down
    now = timezone.now()
    with transaction.atomic():
        t = RouterTwin.objects.select_for_update().filter(pk=twin.pk).first()
        if t is None or t.failover_since:
            return False
        RouterTwin.objects.filter(pk=t.pk).update(failover_since=now, back_since=None)
    twin.refresh_from_db()
    arm(twin, True, why=f'{twin.primary.name} has not answered for {int(silent)} s')   # first: in this very answer
    cache.set(f'tt:twin:reassert:{twin.pk}', 1, REASSERT)
    _event(twin, f'{twin.standby.name} took over: {twin.primary.name} had not answered for {int(silent)} s — its '
                 f'vouchers are switched on there.')
    try:                                                    # the failover event and the owner's message (it counts how
        from .tasks import twin_failover_notice             # ready the standby was — not inside a router's check-in)
        twin_failover_notice.delay(twin.pk)
    except Exception:
        on_down(twin.primary)
    return True


def hand_back(twin):
    """The box has answered for a minute: it gets the customers back."""
    from .models_router_twin import RouterTwin
    from .router_twin import on_back
    since = twin.failover_since
    on_back(twin.primary, since, force=True)               # closes the event, failover_since = None, the owner is told
    RouterTwin.objects.filter(pk=twin.pk).update(back_since=None, failover_since=None)
    twin.refresh_from_db()
    arm(twin, False, why=f'{twin.primary.name} answers again')
    return True


def _event(twin, text):
    try:
        from .live import push_event
        push_event(twin.business_id, text, 'bad' if twin.failover_since else 'good')
    except Exception:
        logger.debug('twin watch event', exc_info=True)


# ─────────────────────────────── commands to the standby ───────────────────────────────

def off_names(twin, now=None):
    """Copies that must stay off even while the standby carries: TapTap does not allow them online."""
    from django.db.models import Q

    from .models import RouterHotspotUser, Voucher
    now = now or timezone.now()
    names = list(Voucher.objects.filter(router=twin.primary, source='taptap', status__in=('active', 'disabled'))
                 .filter(Q(status='disabled') | Q(frozen_at__isnull=False) | Q(expires_at__lt=now))
                 .values_list('code', flat=True)[:MAX_OFF])
    if len(names) < MAX_OFF and twin.copy_router_users:
        names += list(RouterHotspotUser.objects.filter(router=twin.primary, is_present=True, disabled=True)
                      .values_list('username', flat=True)[:MAX_OFF - len(names)])
    return names


def arm_body(p, standby_name='the standby'):
    """RouterOS lines for ARM: every twin copy on (then those TapTap does not allow, off again), or every copy off."""
    from .agent import NAME_RE, rs
    find = f'[find where comment~"{TWIN_RE}"]'
    if p.get('on'):
        lines = [f'/ip hotspot user enable {find}']
        off = [n for n in (p.get('off') or []) if NAME_RE.match(str(n))][:MAX_OFF]
        if off:
            # only the twin copies of those names (as over the API, arm_api): a user that is the standby's own
            # (TapTap K's own member bfoon1, 23 Dec 2026) was switched off here and never switched on again
            lines.append(':foreach n in={' + ';'.join(rs(n) for n in off) + '} do={ /ip hotspot user disable '
                         f'[find where name=$n and comment~"{TWIN_RE}"] }}')
        lines.append(':log warning ' + rs(f'TapTap: {standby_name} carries the customers - the box\'s vouchers are on here'))
        return '; '.join(lines)
    # only where the router really asks a RADIUS server (the box) for logins: otherwise every customer would be
    # refused. It stops with an error instead, and TapTap keeps the copies on (router_twin's ack hook).
    return ('{ :if ([:len [/radius find where disabled=no and service~"hotspot"]] > 0 and '
            '[:len [/ip hotspot profile find where use-radius=yes]] > 0) do={ '
            f'/ip hotspot user disable {find}; :global ttsbOn; :set ttsbOn false; :log info '
            + rs(f'TapTap: the box answers again - its vouchers are off on {standby_name}')
            + ' } else={ :error "This router does not ask a RADIUS server (the box) for logins: the copies stay on" } }')


def arm(twin, on, why='', quiet=False, confirm=False):
    """Tell the standby to switch the twin copies on or off. Straight to it — never through the box, which may be down.
    confirm: they count as off only when the standby says so (a retry: the page goes on saying "switched on")."""
    from .models import AgentCommand
    from .models_router_twin import RouterTwin
    from .router_twin import on_link
    sb = twin.standby
    off = off_names(twin) if on else []
    label = (f'Router twin: {twin.primary.name}\'s vouchers on — {sb.name} carries the customers' if on
             else f'Router twin: {twin.primary.name}\'s vouchers off on {sb.name} — {twin.primary.name} answers the logins')
    try:
        if on_link(sb):
            AgentCommand.objects.filter(router=sb, kind=ARM, status__in=['queued', 'handed']).update(
                status='cancelled', result='Replaced by a newer switch')
            from .agent import queue
            queue(sb, ARM, {'on': bool(on), 'off': off, 'twin_id': twin.pk}, label=label[:200], minutes=60 * 6)
            try:
                from .link_breath import hold_fast
                hold_fast(sb.pk)
            except Exception:
                pass
        else:
            arm_api(sb, on, off)
    except Exception as exc:
        logger.warning('twin %s: could not switch the copies %s on %s: %s', twin.pk, 'on' if on else 'off', sb, exc)
        RouterTwin.objects.filter(pk=twin.pk).update(last_error=f'Could not switch the copies {"on" if on else "off"}: {exc}'[:300])
        return False
    if not (confirm and not on and on_link(sb)):
        RouterTwin.objects.filter(pk=twin.pk).update(copies_on=bool(on))
        twin.copies_on = bool(on)
    if not quiet:
        logger.info('twin %s: copies %s on %s (%s)', twin.pk, 'on' if on else 'off', sb, why)
    return True


def arm_api(router, on, off=()):
    """The same over the API (a Direct API / TapTap Tunnel standby)."""
    from .mikrotik import MikroTikService
    off = {str(n).upper() for n in off}
    svc = MikroTikService(router).connect()
    try:
        if not on:
            radius = [r for r in svc.resource('/radius').get() if 'hotspot' in str(r.get('service') or '')
                      and str(r.get('disabled') or 'false').lower() not in ('true', 'yes')]
            uses = [p for p in svc.resource('/ip/hotspot/profile').get()
                    if str(p.get('use-radius') or p.get('use_radius') or '').lower() in ('true', 'yes')]
            if not radius or not uses:
                raise RuntimeError('This router does not ask a RADIUS server (the box) for logins: the copies stay on')
        res = svc.resource('/ip/hotspot/user')
        for r in res.get():
            if not str(r.get('comment') or '').endswith('(twin)'):
                continue
            want_off = (not on) or str(r.get('name') or '').upper() in off
            is_off = str(r.get('disabled') or 'false').lower() in ('true', 'yes')
            if want_off != is_off:
                res.set(id=r.get('id') or r.get('.id'), disabled='yes' if want_off else 'no')
    finally:
        try:
            svc.close()
        except Exception:
            pass


REFLEX_SOURCE = r''':global ttsbMiss; :global ttsbOk; :global ttsbOn
:if ([:typeof $ttsbMiss] != "num") do={ :set ttsbMiss 0 }
:if ([:typeof $ttsbOk] != "num") do={ :set ttsbOk 0 }
:if ([:typeof $ttsbOn] != "bool") do={ :set ttsbOn false }
:local servers [/radius find where disabled=no and service~"hotspot"]
:local up ([:len $servers] = 0)
:foreach r in=$servers do={
  :if (!$up) do={
    :local a [/radius get $r address]
    :if ([/ping address=$a count=1 interval=300ms] > 0) do={ :set up true }
  }
}
:if ($up) do={ :set ttsbMiss 0; :set ttsbOk ($ttsbOk + 1) } else={ :set ttsbOk 0; :set ttsbMiss ($ttsbMiss + 1) }
:if ($ttsbMiss = 3) do={
  /ip hotspot user enable [find where comment~"\\(twin\\)\$" and disabled=yes]
  :set ttsbOn true
  :log warning "TapTap standby: the box does not answer - its vouchers are switched on here"
}
:if ($ttsbOk = 6 and $ttsbOn) do={
  /ip hotspot user disable [find where comment~"\\(twin\\)\$"]
  :set ttsbOn false
  :log info "TapTap standby: the box answers again - its vouchers are switched off here"
}'''


def reflex_body(p):
    """RouterOS lines for REFLEX: the standby's own watch (installed again in place), or taken away (``remove``)."""
    from .agent import rs
    lines = [f'/system scheduler remove [find where name="{SCRIPT}"]', f'/system script remove [find where name="{SCRIPT}"]']
    if p.get('remove'):
        return '; '.join(lines)
    lines.append(f'/system script add name="{SCRIPT}" policy=read,write,test comment='
                 + rs(f'TapTap: this router takes over when the box stops answering (v{REFLEX_VERSION})')
                 + ' source=' + rs(REFLEX_SOURCE))
    lines.append(f'/system scheduler add name="{SCRIPT}" interval=10s start-time=startup policy=read,write,test '
                 f'on-event="{SCRIPT}" comment="TapTap: standby watch"')
    return '; '.join(lines)


def install_reflex(twin, remove=False):
    """Put the standby's own watch on it (or take it away). Through the box when the box is its brain."""
    from .models_router_twin import RouterTwin
    from .router_twin import on_link
    sb = twin.standby
    if not on_link(sb) or not cache.add(f'tt:twin:reflex:{twin.pk}', 1, 600):
        return False
    try:
        from .agent import queue
        queue(sb, REFLEX, {'remove': bool(remove), 'twin_id': twin.pk},
              label=(f'Router twin: {sb.name} no longer watches {twin.primary.name}' if remove else
                     f'Router twin: {sb.name} watches {twin.primary.name} and takes over by itself'), minutes=60 * 24)
    except Exception as exc:
        logger.info('twin %s: reflex not queued: %s', twin.pk, exc)
        return False
    RouterTwin.objects.filter(pk=twin.pk).update(reflex_version=0 if remove else REFLEX_VERSION)
    twin.reflex_version = 0 if remove else REFLEX_VERSION
    return True


# ─────────────────────────────── when it runs ───────────────────────────────

def on_checkin(router, now=None):
    """A TapTap Link check-in of a twinned router (the standby or the box): look at its twin right away, so the switch
    goes out in this very answer."""
    from .router_twin import twin_id_of, twin_of
    if not twin_id_of(router.pk):
        return ''
    t = twin_of(router)
    if t is None or not box_led(t):
        return ''
    try:
        return evaluate(t, now)
    except Exception:
        logger.exception('twin watch on %s', router)
        return ''


def tick(now=None):
    """Every live beat (15 s): every box-led twin — a standby on the API, and hand-backs while nobody checks in."""
    from .models_router_twin import RouterTwin
    done = {}
    for t in RouterTwin.objects.filter(paused=False).exclude(copy_when='switch').select_related(
            'primary', 'standby', 'business', 'primary__agent', 'standby__agent'):
        if not box_led(t):
            continue
        try:
            r = evaluate(t, now)
            if r:
                done[t.pk] = r
        except Exception:
            logger.exception('twin watch tick %s', t.pk)
    return done


def hidden_from_pickers(router):
    """Not offered when making vouchers: the standby of a box (the box's vouchers reach it by themselves)."""
    try:
        return led(router) is not None
    except Exception:
        return False


def since_text(dt, now=None):
    if not dt:
        return ''
    secs = int(((now or timezone.now()) - dt).total_seconds())
    if secs < 90:
        return f'{secs} s'
    if secs < 5400:
        return f'{secs // 60} min'
    return f'{secs // 3600} h {(secs % 3600) // 60} min'


def recently(dt, seconds):
    return bool(dt) and timezone.now() - dt < timedelta(seconds=seconds)
