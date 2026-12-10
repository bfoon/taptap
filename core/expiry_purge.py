"""A voucher whose time ran out leaves the router at once, and TapTap lets go of its devices.

What people saw
---------------
"Some expired vouchers still have a session on the router." An expired voucher was only switched OFF on the router
and kept there for the archive retention (7 days by default). In that week:
* switching off and ending the session went out as two separate commands. A phone with a login cookie signed back
  in between them, and switching a user off does not end a live session — so the session stayed;
* TapTap's copy of the router said "disabled", so the expiry pass believed it was done and never looked again;
* the voucher kept its devices (device lock / MACs), so TapTap still tied those phones to the old voucher.

What happens now (core/expiry.py runs this on every expiry pass)
---------------------------------------------------------------
1. Router — in ONE command, in this order: switch the user off, end its sessions, delete its cookies, free its
   phones (a phone already signed in with a NEW voucher, or locked to one at the login page, is left alone), then
   DELETE the user. TapTap Link: one small ``hotspot_users_remove`` at a time, behind every other voucher change;
   Direct API / Tunnel: over one connection.
2. TapTap — the voucher's sessions are forgotten (live lists, open session incidents, per-device speed lanes) and
   its devices are taken off the voucher. Before that, every device is written into the voucher's history
   (MAC, model, when it was first and last seen), so nothing about who used it is lost.
3. As soon as the router confirmed, the voucher is Archived: kept for ever with its sale and full history.
   "Add time" still works on it — TapTap sends it to the router again (core/voucher_history.enable).

Members are not touched here: a member is renewed under the same username, so their router account stays
(switched off) and their devices stay theirs; the normal expiry and archive rules apply to them.
A removal queued on TapTap Link that never came back (the command expired) is retried, instead of staying
"queued" for ever — that was the other way an expired voucher stayed on a router.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger('taptap.expiry')

LINK_CHUNK = 20                  # codes per TapTap Link command — small: it rides behind the vouchers being sold
# Clean-up is background work. At most ONE removal command per router is on its way at a time, and the Link queue
# sends it only behind every other voucher change (agent.build_response). The first version queued up to 10 big
# removal commands per router every 2 minutes; voucher commands leave oldest first, so newly sold vouchers and the
# voucher a customer was typing at the login page waited behind them ("Waiting for the router").
CLEANUP = {'kind': 'hotspot_users_remove', 'params__reason': 'expired'}
RETRY_SECONDS = 120              # per router: how often a removal that did not get through is tried again
STALE_QUEUED = timedelta(minutes=30)
BATCH = 500                      # vouchers per router per pass
REASON = 'Time ran out — removed from the router'


def _norm_mac(m):
    h = ''.join(c for c in str(m or '').upper() if c in '0123456789ABCDEF')
    return ':'.join(h[i:i + 2] for i in range(0, 12, 2)) if len(h) == 12 else ''


def candidates(qs):
    """Expired vouchers (not members, not frozen) whose router copy is not gone yet."""
    return (qs.filter(status='expired', frozen_at__isnull=True, router__isnull=False)
            .exclude(login_type='member')
            .exclude(router_removal__in=('removed', 'queued')))


# ─────────────────────────────── TapTap side ───────────────────────────────

def _drop_cached_sessions(router_id, code):
    """Take the voucher out of TapTap's live lists right away (the next router reading confirms it)."""
    up = code.upper()
    try:
        key = f'tt:linkactive:{router_id}'
        rows = cache.get(key)
        if rows:
            keep = [r for r in rows if str(r.get('user', '')).strip().upper() != up]
            if len(keep) != len(rows):
                cache.set(key, keep, 600)
        key = f'tt:tr:users:{router_id}'
        snap = cache.get(key)
        if snap and up in (snap.get('users') or {}):
            snap['users'].pop(up, None)
            cache.set(key, snap, 600)
        key = f'tt:tr:now:{router_id}'
        snap = cache.get(key)
        if snap and snap.get('sessions'):
            keep = [s for s in snap['sessions'] if str(s.get('user', '')).strip().upper() != up]
            if len(keep) != len(snap['sessions']):
                snap['sessions'] = keep
                cache.set(key, snap, 600)
        key = f'tt:tr:ipmap:{router_id}'      # "which voucher is this phone on?" — the portal must not say the old one
        ipmap = cache.get(key)
        if ipmap:
            keep = {ip: v for ip, v in ipmap.items() if str((v or ['', ''])[1]).strip().upper() != up}
            if len(keep) != len(ipmap):
                cache.set(key, keep, 3600)
    except Exception:
        logger.debug('drop cached sessions of %s', code, exc_info=True)


def forget_devices(voucher, now=None, via=''):
    """Write the voucher's devices into its history, then take them off the voucher and forget its sessions.

    Returns every MAC the voucher's phones were seen with (for the router to free them). Safe to run again: the
    history entry is written only while there is something to forget."""
    from .expiry import voucher_macs
    from .models import RouterHotspotUser, SessionIncident, VoucherDeviceBinding
    from .voucher_history import record

    now = now or timezone.now()
    bindings = list(VoucherDeviceBinding.objects.filter(voucher=voucher).order_by('slot_no'))
    macs = voucher_macs(voucher)               # read BEFORE the bindings go: they are one of its sources
    live = []
    if voucher.router_id:
        snap = cache.get(f'tt:tr:users:{voucher.router_id}') or {}
        live = (snap.get('users') or {}).get(voucher.code.upper(), [])
    if bindings or live:
        devices = []
        for b in bindings:
            permanent = False
            try:
                permanent = b.permanent_lock is not None
            except Exception:
                pass
            devices.append({k: v for k, v in {
                'slot': b.slot_no, 'mac': _norm_mac(b.current_mac), 'previous_mac': _norm_mac(b.previous_mac),
                'label': b.label, 'locked_by': b.locked_by, 'permanent': permanent or None,
                'first_seen': b.first_bound_at.isoformat() if b.first_bound_at else None,
                'last_seen': b.last_seen_at.isoformat() if b.last_seen_at else None,
            }.items() if v not in (None, '')})
        for s in live:                          # a session the router still had at the last reading
            mac = _norm_mac(s.get('mac'))
            if mac and not any(d.get('mac') == mac for d in devices):
                devices.append({'mac': mac, 'ip': s.get('ip', ''), 'uptime': s.get('uptime', ''), 'session': True})
        names = ', '.join(d.get('label') or d.get('mac') or '?' for d in devices[:4])
        record(voucher, 'mac_reset', source='auto', via=via or 'TapTap',
               reason='Time ran out — devices released from the voucher',
               status_before=voucher.status, status_after=voucher.status,
               router_result=f'{len(devices)} device(s) kept in this history, then taken off the voucher',
               text=f'Devices: {names}' + (f' and {len(devices) - 4} more' if len(devices) > 4 else ''),
               devices=devices, macs=macs or None)
    VoucherDeviceBinding.objects.filter(voucher=voucher).delete()     # its permanent device lock goes with it
    if voucher.router_id:
        RouterHotspotUser.objects.filter(router_id=voucher.router_id, username__iexact=voucher.code) \
            .exclude(mac_address='').update(mac_address='')
        _drop_cached_sessions(voucher.router_id, voucher.code)
    SessionIncident.objects.filter(voucher=voucher, status__in=('open', 'ignored')).update(
        status='ended', fixed_at=now, fixed_by='auto')
    try:
        from .models_flow import DeviceLane
        DeviceLane.objects.filter(voucher=voucher, removed_at__isnull=True).update(removed_at=now)
    except Exception:
        logger.debug('device lanes of %s', voucher.code, exc_info=True)
    return macs


# ─────────────────────────────── router side ───────────────────────────────

def cleanup_in_flight(router):
    from .models import AgentCommand
    return AgentCommand.objects.filter(router=router, status__in=('queued', 'sent'), **CLEANUP).exists()


def withdraw(voucher):
    """Take this voucher out of a removal still WAITING in the Link queue (it got time again). True when it was
    taken out (or no removal carries it): the router still has the user. False: the removal already left."""
    from .models import AgentCommand
    if not voucher.router_id:
        return True
    sent = False
    for cmd in AgentCommand.objects.filter(router_id=voucher.router_id, status__in=('queued', 'sent'), **CLEANUP):
        p = dict(cmd.params or {})
        names = [n for n in p.get('names', []) if str(n).upper() != voucher.code.upper()]
        if len(names) == len(p.get('names', [])):
            continue
        if cmd.status == 'sent':
            sent = True
            continue
        p['names'], p['ids'] = names, [i for i in p.get('ids', []) if i != voucher.pk]
        if names:
            AgentCommand.objects.filter(pk=cmd.pk, status='queued').update(params=p)
        else:
            AgentCommand.objects.filter(pk=cmd.pk, status='queued').update(
                status='cancelled', result='The voucher got time again before the removal left')
    return not sent


def _remove_link(router, vouchers, macs):
    from .agent import NAME_RE
    from .expiry import spare_macs
    from .linkops import send
    from .models import Voucher
    if cleanup_in_flight(router):
        return 0                     # one at a time — the rest go at the next passes
    ok = [v for v in vouchers if NAME_RE.match(v.code)][:LINK_CHUNK]
    odd = [v.pk for v in vouchers if not NAME_RE.match(v.code)]
    if odd:      # a code TapTap Link cannot carry safely: it stays switched off (core/expiry.py) instead
        Voucher.objects.filter(pk__in=odd).update(router_removal='failed',
                                                  router_removal_note='This code cannot be sent over TapTap Link — kept switched off')
    sent = 0
    try:
        for i in range(0, len(ok), LINK_CHUNK):
            part = ok[i:i + LINK_CHUNK]
            want = sorted({m for v in part for m in spare_macs(v, macs.get(v.pk, ()))})[:60]
            send(router, 'hotspot_users_remove',
                 {'names': [v.code for v in part], 'ids': [v.pk for v in part], 'reason': 'expired', 'macs': want},
                 label=f'Time ran out: remove {len(part)} voucher{"s" if len(part) != 1 else ""} from the router',
                 minutes=60 * 24)
            Voucher.objects.filter(pk__in=[v.pk for v in part]).update(
                router_removal='queued', router_removal_note='Time ran out — removal queued on TapTap Link')
            sent += len(part)
    except ValueError as exc:
        rest = [v.pk for v in ok][sent:]
        Voucher.objects.filter(pk__in=rest).update(router_removal='failed', router_removal_note=f'Not sent yet: {exc}'[:255])
    return sent


def _remove_api(router, vouchers, macs, via):
    from .mikrotik import MikroTikService
    from .models import RouterHotspotUser, Voucher
    from .voucher_bin import remove_with_service
    ids = [v.pk for v in vouchers]
    try:
        svc = MikroTikService(router, timeout=getattr(settings, 'MIKROTIK_LIVE_TIMEOUT', 5)).connect()
    except Exception as exc:
        Voucher.objects.filter(pk__in=ids).update(router_removal='failed',
                                                  router_removal_note=f'Router not reachable: {exc}'[:255])
        return 0
    try:
        for v in vouchers:
            try:      # off first: no cookie can sign it in again while its sessions end
                svc.disable_voucher(v.code)
            except Exception:
                pass
            try:
                release = getattr(svc, 'release_devices', None)
                if release:
                    release(v.code, macs.get(v.pk, ()), business_id=v.business_id)
                else:
                    svc.reset_active_by_name(v.code)
            except Exception:
                logger.info('expiry: could not free the devices of %s on %s', v.code, router.name, exc_info=True)
        remove_with_service(svc, [v.code for v in vouchers])
    except Exception as exc:
        Voucher.objects.filter(pk__in=ids).update(router_removal='failed',
                                                  router_removal_note=f'Router update failed: {exc}'[:255])
        return 0
    finally:
        try:
            svc.close()
        except Exception:
            pass
    Voucher.objects.filter(pk__in=ids).update(router_removal='removed', router_removal_note=f'Time ran out — removed via {via}')
    for v in vouchers:
        RouterHotspotUser.objects.filter(router=router, username__iexact=v.code).update(
            is_present=False, disabled=True, mac_address='')
    return len(ids)


def _unstick_queued(qs, now):
    """A Link removal whose command expired or was dropped never answers: try it again."""
    from .models import AgentCommand, Voucher
    stuck = qs.filter(status='expired', router__isnull=False, router_removal='queued').exclude(login_type='member')
    router_ids = list(stuck.order_by().values_list('router_id', flat=True).distinct()[:200])
    n = 0
    for rid in router_ids:
        if AgentCommand.objects.filter(router_id=rid, kind='hotspot_users_remove', status__in=('queued', 'sent')).exists():
            continue        # still on its way
        n += Voucher.objects.filter(pk__in=stuck.filter(router_id=rid).values('pk')).update(
            router_removal='failed', router_removal_note='The removal was not confirmed by the router — sending it again')
    return n


def run(qs=None, now=None):
    """Remove expired vouchers from their routers, forget their devices, archive the ones the router confirmed."""
    from .models import Router, Voucher
    from .voucher_archive import _mark_archived
    from .voucher_history import channel

    now = now or timezone.now()
    qs = qs if qs is not None else Voucher.objects.all()
    out = {'sent': 0, 'archived': 0, 'retried': 0}
    try:
        out['retried'] = _unstick_queued(qs, now)
    except Exception:
        logger.exception('expiry purge: unstick queued removals')

    todo = candidates(qs)
    for router in Router.objects.filter(pk__in=todo.order_by().values('router_id').distinct()):
        if not cache.add(f'tt:exp:purge:{router.pk}', 1, RETRY_SECONDS):
            continue
        via = channel(router)
        if via == 'TapTap Link' and cleanup_in_flight(router):
            continue                 # its devices are forgotten when its turn comes, together with the removal
        size = LINK_CHUNK if via == 'TapTap Link' else BATCH
        vouchers = list(todo.filter(router=router).select_related('router', 'business')
                        .defer('business__logo_data').order_by('expires_at', 'pk')[:size])
        if not vouchers:
            continue
        # Phones first, at once: read every MAC while the voucher still knows its devices, and free them in the fast
        # voucher lane (switch off + end sessions + drop from Wi-Fi so the login page comes back). Only DELETING the
        # user waits in the clean-up lane. The first version forgot the devices first and freed the phones only with
        # the slow removal: a phone whose session the router had already ended stayed "connected" with no internet
        # and no login page — QR code included — until the removal finally left.
        from .expiry import _queue_link, voucher_macs
        macs = {}
        for v in vouchers:
            try:
                macs[v.pk] = voucher_macs(v)
            except Exception:
                macs[v.pk] = []
        if via == 'TapTap Link':
            try:
                _queue_link(router, vouchers, macs)
            except Exception:
                logger.exception('expiry purge: free the phones on %s', router.name)
        for v in vouchers:
            try:
                macs[v.pk] = sorted(set(macs[v.pk]) | set(forget_devices(v, now, via)))
            except Exception:
                logger.exception('expiry purge: forget devices of %s', v.code)
        try:
            if via == 'TapTap Link':
                out['sent'] += _remove_link(router, vouchers, macs)
            else:
                out['sent'] += _remove_api(router, vouchers, macs, via)
        except Exception:
            logger.exception('expiry purge on %s', router.name)

    # The router confirmed (API at once, TapTap Link at its acknowledgement): archive them.
    done = list(qs.filter(status='expired', router__isnull=False, router_removal='removed', frozen_at__isnull=True)
                .exclude(login_type='member').select_related('router', 'business').defer('business__logo_data')[:2000])
    if done:
        out['archived'] = _mark_archived(done, now, via='Time ran out', reason=REASON,
                                         removed_text='Removed from the router; kept permanently in TapTap')
    return out
