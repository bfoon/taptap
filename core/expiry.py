"""Strict voucher expiry and automatic router cleanup.

When a voucher's time runs out:
1. TapTap marks it Expired.
2. It is disabled immediately on MikroTik and active sessions are dropped.
3. After the business retention policy from Settings (default 7 days), TapTap removes the HotSpot
   user from MikroTik.
4. The TapTap voucher record is NOT deleted.  Its status becomes Archived.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger('taptap.expiry')
LINK_REQUEUE_SECONDS = 600
API_RETRY_SECONDS = 60
LINK_BATCH = 100


def _seconds(value):
    from .sync import _routeros_seconds
    return _routeros_seconds(value)


def uptime_used_up(row):
    """True when RouterOS says the HotSpot user used all limit-uptime."""
    limit = _seconds((row or {}).get('limit-uptime', ''))
    return (
        limit > 0
        and _seconds((row or {}).get('uptime', '')) >= limit
    )


def fill_missing_ends(qs):
    """Store first-use + duration when an old used voucher has no expires_at."""
    from .models import Voucher

    count = 0
    rows = qs.filter(
        expires_at__isnull=True,
        used_at__isnull=False,
        duration_minutes__gt=0,
    ).only(
        'pk',
        'used_at',
        'duration_minutes',
    )[:5000]

    for voucher in rows:
        count += Voucher.objects.filter(
            pk=voucher.pk,
            expires_at__isnull=True,
        ).update(
            expires_at=(
                voucher.used_at
                + timedelta(minutes=voucher.duration_minutes)
            )
        )

    return count


def _running(qs):
    return qs.filter(
        status='active',
        frozen_at__isnull=True,
    )


def mark_expired(vouchers, now, why, via, detail=''):
    """Set status=expired and record the automatic expiry event."""
    from .live import push_event
    from .models import Voucher
    from .voucher_history import record

    changed = []

    for voucher in vouchers:
        # router_removal starts afresh: a voucher that was once in the bin (or re-sent after an earlier
        # removal) must not look "already removed from the router" now (core/expiry_purge.py).
        if not Voucher.objects.filter(
            pk=voucher.pk,
            status='active',
            frozen_at__isnull=True,
        ).update(status='expired', router_removal='', router_removal_note=''):
            continue

        before = 'active'
        voucher.status = 'expired'

        record(
            voucher,
            'time_up',
            source='auto',
            via=via,
            reason=why,
            status_before=before,
            status_after='expired',
            router_result=(
                ('Switching off on the router' if voucher.is_member
                 else 'Removing it from the router; its devices are released')
                if voucher.router_id
                else 'No router — marked expired in TapTap'
            ),
            text=detail,
        )
        changed.append(voucher)

    if changed:
        business_id = changed[0].business_id
        names = ', '.join(v.code for v in changed[:5])
        if len(changed) > 5:
            names += f' and {len(changed) - 5} more'

        push_event(
            business_id,
            f'Time ran out: {names} — switched off',
            'fix',
        )

    return changed


def voucher_macs(voucher, macs=()):
    """Every MAC the voucher's devices were seen with — so their phones can be freed even when the router
    already dropped the session itself (uptime limit reached) and no cookie is left. Sources: the device
    lock, the last live reading, and the per-device traffic of the last 3 days."""
    import re
    from datetime import timedelta
    from .models import DeviceAppUsage, VoucherDeviceBinding
    ok = re.compile(r'^([0-9A-F]{2}:){5}[0-9A-F]{2}$')
    known = set()

    def add(m):
        h = ''.join(c for c in str(m or '').upper() if c in '0123456789ABCDEF')
        m = ':'.join(h[i:i + 2] for i in range(0, 12, 2)) if len(h) == 12 else ''
        if ok.match(m):
            known.add(m)
    for m in macs or ():
        add(m)
    for current, previous in VoucherDeviceBinding.objects.filter(voucher=voucher).values_list('current_mac', 'previous_mac'):
        add(current); add(previous)
    if voucher.router_id:
        snap = cache.get(f'tt:tr:users:{voucher.router_id}') or {}
        for row in (snap.get('users') or {}).get(voucher.code.upper(), []):
            add(row.get('mac'))
    for m in (DeviceAppUsage.objects.filter(business_id=voucher.business_id, username__iexact=voucher.code,
                                            hour__gte=timezone.now() - timedelta(days=3))
              .values_list('mac', flat=True).distinct()[:10]):
        add(m)
    return sorted(known)[:10]


def on_another_voucher(business_id, macs, codes=()):
    """MACs a LIVE voucher of this business holds right now (other than ``codes``) — phones that must not be
    thrown off Wi-Fi by the clean-up of an old voucher.

    What people saw: "the voucher shows a device on it; the customer types it, it says valid, but they cannot
    connect". The phone's OLD voucher had just run out. The customer bought a new one and typed it: TapTap locked
    the phone to it (the device shown) and sent it to the login. Meanwhile the old voucher's clean-up reached the
    router and freed "its" phones — every MAC it had seen in 3 days. The phone had no session yet (it was still
    at the login page), so the router's "is it online?" guard let it through: the phone was dropped from Wi-Fi in
    the middle of its login. TapTap knows better than the router here: a phone locked to a live voucher is kept."""
    want = {str(m).upper() for m in macs or () if m}
    if not want:
        return set()
    from .models import VoucherDeviceBinding
    skip = {str(c).upper() for c in codes or ()}
    rows = (VoucherDeviceBinding.objects.filter(business_id=business_id, voucher__deleted_at__isnull=True)
            .exclude(voucher__status__in=('expired', 'archived', 'disabled'))
            .filter(current_mac__in=want).values_list('current_mac', 'voucher__code'))
    return {m.upper() for m, code in rows if str(code).upper() not in skip}


def spare_macs(voucher, macs):
    """``macs`` without the phones another live voucher holds (see on_another_voucher)."""
    keep = on_another_voucher(voucher.business_id, macs, [voucher.code])
    return [m for m in macs if str(m).upper() not in keep]


def _free_devices(svc, voucher, macs=()):
    """Drop sessions/cookies/hosts so customers get the login page again."""
    known = set(spare_macs(voucher, voucher_macs(voucher, macs)))

    release = getattr(svc, 'release_devices', None)
    if release:
        return release(voucher.code, known)

    svc.reset_active_by_name(voucher.code)
    return 0


def enforce_on_router(router, svc, users, active, now, fresh=True):
    """Expire and disable vouchers using fresh rows from a live API router.

    ``fresh=False`` (a light live pass, core/router_load.py): ``users`` is TapTap's own copy of the router's table.
    Calendar expiry and switching off work the same; the router-time repair and "uptime used up on the router"
    wait for the next full read, which has the router's real counters."""
    from .models import RouterHotspotUser, Voucher
    from .voucher_history import channel

    via = channel(router)

    rows = {
        str(row.get('name', '')).strip().upper(): row
        for row in users
        if row.get('name')
    }
    online = {
        str(session.get('user', '')).strip().upper()
        for session in active
        if session.get('user')
    }

    base = Voucher.objects.filter(
        business=router.business
    )
    fill_missing_ends(
        base.filter(router=router)
    )

    # Calendar expiry.
    due = list(
        _running(
            base.filter(
                router=router,
                expires_at__lte=now,
            )
        )
    )
    newly = mark_expired(
        due,
        now,
        'Time ran out',
        via,
        f'on {router.name}',
    )

    # TapTap's clock decides: correct every TapTap voucher whose router limit disagrees (would cut it
    # early, or has no limit at all) before anything is concluded from the router's counters.
    try:
        if fresh:
            from .router_time import repair_api
            repair_api(router, svc, users, now)
    except Exception:
        logger.exception('router time repair on %s', router)

    # Router uptime reached limit. Only router-made vouchers end because of the router's counter:
    # a TapTap voucher with time left was just given a correct limit instead (core/router_time.py).
    from .router_time import platform_owned, remaining_s
    # Only a fresh read has the router's real counters, and only rows at their limit need the "does TapTap still
    # give it time?" check — so the router's active vouchers are read just then, and only the columns it needs
    # (it used to read every active voucher of the router, whole, on every light pass too).
    at_limit = [name for name, row in rows.items() if fresh and uptime_used_up(row)]
    owned_with_time = set()
    if at_limit:
        owned_with_time = {
            v.code.upper()
            for v in base.filter(router=router, status='active').only(
                'pk', 'code', 'source', 'login_type', 'expires_at', 'duration_minutes', 'used_at')
            if platform_owned(v) and (remaining_s(v, None, now) is None or remaining_s(v, None, now) > 0)
        }
    used_up = [name for name in at_limit if name.upper() not in owned_with_time]

    if used_up:
        codes = {
            code.upper(): code
            for code in used_up
        }
        candidates = [
            voucher
            for voucher in _running(
                base.filter(
                    Q(router=router)
                    | Q(router__isnull=True)
                )
            ).filter(
                code__in=(
                    list(codes)
                    + [name.lower() for name in codes]
                )
            )
            if voucher.code.upper() in rows
        ]

        newly += mark_expired(
            candidates,
            now,
            'Used all its time on the router (uptime limit reached)',
            via,
            f'on {router.name}',
        )

    # Keep expired vouchers disabled until archive cleanup removes them.
    switched = set()

    expired_rows = list(base.filter(
        router=router,
        status='expired',
        frozen_at__isnull=True,
    ).only(
        'pk',
        'code',
        'business_id',
    ))
    # Vouchers already off whose phones were freed in the last 3 days: one Redis round trip per 500 instead of one
    # per expired voucher on every pass (thousands of SETNX calls a minute on a busy router).
    freed_before = set()
    idle_keys = [f'tt:exp:freed:{router.pk}:{v.code.upper()}' for v in expired_rows]
    for i in range(0, len(idle_keys), 500):
        try:
            freed_before.update(cache.get_many(idle_keys[i:i + 500]))
        except Exception:
            pass

    for voucher in expired_rows:
        key = voucher.code.upper()
        row = rows.get(key)

        enabled = (
            row is not None
            and str(
                row.get('disabled', 'false')
            ).lower() not in ('true', 'yes')
        )

        if not enabled and key not in online:
            # already off on the router — free its phones once more if that never happened with a MAC
            freed_key = f'tt:exp:freed:{router.pk}:{key}'
            if freed_key not in freed_before and cache.add(freed_key, 1, 86400 * 3):
                try:
                    _free_devices(svc, voucher, [])
                    switched.add(key)
                except Exception:
                    pass
            continue

        try:
            if enabled:
                svc.disable_voucher(voucher.code)
                RouterHotspotUser.objects.filter(
                    router=router,
                    username__iexact=voucher.code,
                ).update(disabled=True)

            macs = [
                session.get('mac-address')
                for session in active
                if str(
                    session.get('user', '')
                ).strip().upper() == key
            ]

            _free_devices(
                svc,
                voucher,
                macs,
            )
            switched.add(key)

        except Exception as exc:
            logger.warning(
                'expiry: could not switch off %s on %s: %s',
                voucher.code,
                router.name,
                exc,
            )

    # Clear stale cookies of expired vouchers.
    if (
        hasattr(svc, 'release_devices')
        and cache.add(
            f'tt:exp:cookies:{router.pk}',
            1,
            60,
        )
    ):
        try:
            with_cookie = {
                str(cookie.get('user', '')).strip().upper()
                for cookie in (
                    svc.resource('/ip/hotspot/cookie').get()
                )
            }
        except Exception:
            with_cookie = set()

        if with_cookie:
            for voucher in base.filter(
                router=router,
                status='expired',
            ).only(
                'pk',
                'code',
            ):
                if (
                    voucher.code.upper() in with_cookie
                    and voucher.code.upper() not in switched
                ):
                    try:
                        _free_devices(
                            svc,
                            voucher,
                        )
                        switched.add(
                            voucher.code.upper()
                        )
                    except Exception as exc:
                        logger.info(
                            'expiry: could not free devices of %s: %s',
                            voucher.code,
                            exc,
                        )

    return switched, len(newly)


def _confirmed_key(router_id, code):
    return (
        f'tt:exp:done:{router_id}:'
        f'{code.upper()}'
    )


def _needs_router_action(voucher, mirror):
    mirror_row = mirror.get(
        (
            voucher.router_id,
            voucher.code.upper(),
        )
    )

    if mirror_row is not None:
        return (
            mirror_row.is_present
            and not mirror_row.disabled
        )

    return not cache.get(
        _confirmed_key(
            voucher.router_id,
            voucher.code,
        )
    )


def sweep(
    business=None,
    now=None,
    watched=(),
    recheck=False,
):
    """Expire due vouchers, enforce RouterOS shutdown, then archive old ones."""
    from .linkops import uses_link
    from .models import (
        Router,
        RouterHotspotUser,
        Voucher,
    )
    from .voucher_history import channel

    now = now or timezone.now()

    qs = (
        Voucher.objects.all()
        if business is None
        else Voucher.objects.filter(
            business=business
        )
    )

    fill_missing_ends(qs)

    summary = {
        'expired': 0,
        'pushed': 0,
        'queued': 0,
        'archive_eligible': 0,
        'archived': 0,
        'archive_healed': 0,
    }

    # 1. Mark calendar-expired vouchers.
    due = list(
        _running(
            qs.filter(
                expires_at__lte=now,
            )
        ).select_related(
            'router',
            'business',
        ).defer(
            'business__logo_data',     # the logo (a data: URL, up to 400 KB) is not needed to expire a voucher
        )[:5000]
    )

    by_router = {}
    for voucher in due:
        by_router.setdefault(
            voucher.router_id,
            [],
        ).append(voucher)

    for router_id, vouchers in by_router.items():
        via = (
            channel(vouchers[0].router)
            if router_id
            else 'TapTap only'
        )
        summary['expired'] += len(
            mark_expired(
                vouchers,
                now,
                'Time ran out',
                via,
            )
        )

    # 2. Vouchers (not members) whose time ran out leave the router at once: switched off, sessions and cookies
    #    ended, phones freed, user deleted — and TapTap lets go of their devices, keeping them in the history.
    try:
        from .expiry_purge import run as purge

        done = purge(qs=qs, now=now)
        summary['removed'] = done.get('sent', 0)
        summary['archived'] += done.get('archived', 0)
    except Exception:
        logger.exception('expired voucher removal failed')

    # 3. Make sure every expired router voucher that is still there stays disabled (members, and vouchers whose
    #    removal has not got through yet — e.g. the router is offline).
    pending = (
        qs.filter(
            status='expired',
            frozen_at__isnull=True,
            router__isnull=False,
        )
        .exclude(
            router_id__in=list(watched)
        )
        .exclude(
            # a removal still on its way does not free the phones in time: they are freed here at once, and the
            # per-code gate (LINK_REQUEUE_SECONDS) keeps it to one switch-off per voucher
            router_removal='removed',
        )
    )

    gate = (
        f'tt:exp:recheck:'
        f'{business.pk if business else "all"}'
    )

    if (
        not recheck
        and not cache.add(
            gate,
            1,
            60,
        )
    ):
        pending = pending.filter(
            pk__in=[voucher.pk for voucher in due]
        )

    mirror = {
        (
            row.router_id,
            row.username.upper(),
        ): row
        for row in RouterHotspotUser.objects.filter(
            router_id__in=pending.values(
                'router_id'
            ),
            username__in=pending.values(
                'code'
            ),
        ).only(
            # _needs_router_action reads these two flags; the rest (raw_data above all) stays in the database
            'pk', 'router_id', 'username', 'is_present', 'disabled',
        )
    }

    todo = {}

    for voucher in pending.only(
        'pk',
        'code',
        'router_id',
    )[:20000]:
        if _needs_router_action(
            voucher,
            mirror,
        ):
            todo.setdefault(
                voucher.router_id,
                [],
            ).append(voucher)

    for router in Router.objects.filter(
        pk__in=list(todo)
    ):
        vouchers = todo[router.pk]

        if uses_link(router):
            summary['queued'] += _queue_link(
                router,
                vouchers,
            )
        else:
            summary['pushed'] += _push_api(
                router,
                vouchers,
            )

    # 3. Retention cleanup:
    #    Expired -> remove from MikroTik -> Archived in TapTap.
    #    Retention is counted in days, so this runs every ARCHIVE_SWEEP_SECONDS (5 min), not on every 15 s pass:
    #    it reads every business's expired and archived vouchers and was the heaviest part of the live worker.
    archive_gate = f'tt:archive:sweep:{business.pk if business else "all"}'
    if not recheck and not cache.add(
        archive_gate,
        1,
        int(getattr(settings, 'ARCHIVE_SWEEP_SECONDS', 300)),
    ):
        return summary
    try:
        from .voucher_archive import cleanup

        result = cleanup(
            qs=qs,
            now=now,
        )
        summary['archive_eligible'] = result.get(
            'eligible',
            0,
        )
        summary['archived'] += result.get(
            'archived',
            0,
        )
        summary['archive_healed'] = result.get(
            'healed',
            0,
        )

    except Exception:
        # Archiving must never interrupt strict expiry enforcement.
        logger.exception(
            'expired voucher archive cleanup failed'
        )

    return summary


def _queue_link(router, vouchers, macs=None):
    """TapTap Link batch disable for newly/previously expired vouchers. ``macs``: {voucher pk: [MAC]} read before
    the voucher's devices were forgotten (core/expiry_purge.py); otherwise read now."""
    from .linkops import send

    names = [
        voucher.code
        for voucher in vouchers
        if cache.add(
            (
                f'tt:exp:link:{router.pk}:'
                f'{voucher.code.upper()}'
            ),
            1,
            LINK_REQUEUE_SECONDS,
        )
    ]

    queued = 0

    for start in range(
        0,
        len(names),
        LINK_BATCH,
    ):
        part = names[
            start:start + LINK_BATCH
        ]

        try:
            send(
                router,
                'hotspot_users_disable',
                {
                    'names': part,
                    'disabled': True,
                    'reason': 'expired',
                    # phones to free even when the router already dropped the session (no active / cookie left)
                    # (never a phone already locked to a NEW voucher — it may be at the login page right now)
                    'macs': sorted({m for v in vouchers if v.code in part
                                    for m in spare_macs(v, (macs or {}).get(v.pk) if macs and v.pk in macs else voucher_macs(v))})[:300],
                },
                label=(
                    f'Switch off {len(part)} voucher'
                    f'{"s" if len(part) != 1 else ""} '
                    f'whose time ran out'
                ),
            )
            queued += len(part)

        except ValueError as exc:
            logger.info(
                'expiry (link) %s: %s',
                router.name,
                exc,
            )

            for name in part:
                cache.delete(
                    (
                        f'tt:exp:link:{router.pk}:'
                        f'{name.upper()}'
                    )
                )
            break

    return queued


def _push_api(router, vouchers):
    """Disable expired vouchers on Direct API/Tunnel routers."""
    from .mikrotik import MikroTikService
    from .models import RouterHotspotUser

    if not cache.add(
        f'tt:exp:api:{router.pk}',
        1,
        API_RETRY_SECONDS,
    ):
        return 0

    done = 0

    try:
        svc = MikroTikService(
            router,
            timeout=getattr(
                settings,
                'MIKROTIK_LIVE_TIMEOUT',
                5,
            ),
        ).connect()

    except Exception as exc:
        logger.info(
            'expiry (api) %s offline: %s',
            router.name,
            exc,
        )
        return 0

    try:
        for voucher in vouchers:
            try:
                svc.disable_voucher(
                    voucher.code
                )
                _free_devices(
                    svc,
                    voucher,
                )

                RouterHotspotUser.objects.filter(
                    router=router,
                    username__iexact=voucher.code,
                ).update(
                    disabled=True,
                )

                cache.set(
                    _confirmed_key(
                        router.pk,
                        voucher.code,
                    ),
                    1,
                    86400,
                )
                done += 1

            except Exception as exc:
                logger.warning(
                    'expiry: could not switch off %s '
                    'on %s: %s',
                    voucher.code,
                    router.name,
                    exc,
                )

    finally:
        svc.close()

    return done


def link_ack(cmd, ok):
    """TapTap Link confirmed/refused an expired-voucher disable."""
    from .models import RouterHotspotUser

    names = [
        str(name)
        for name in cmd.params.get(
            'names',
            [],
        )
    ]

    if ok and names:
        for name in names:
            RouterHotspotUser.objects.filter(
                router=cmd.router,
                username__iexact=name,
            ).update(
                disabled=True,
            )

            cache.set(
                _confirmed_key(
                    cmd.router_id,
                    name,
                ),
                1,
                86400,
            )

    elif not ok:
        for name in names:
            cache.delete(
                (
                    f'tt:exp:link:{cmd.router_id}:'
                    f'{name.upper()}'
                )
            )
