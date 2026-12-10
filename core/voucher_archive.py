"""Expired voucher retention and archive cleanup.

Lifecycle:
    Active -> Expired -> retention period -> removed from MikroTik -> Archived

The TapTap voucher row is never deleted by this feature.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

from .models_archive import VoucherArchivePolicy

logger = logging.getLogger('taptap.archive')

RETRY_SECONDS = 600


def policy_for(business):
    policy, _ = VoucherArchivePolicy.objects.get_or_create(
        business=business,
        defaults={
            'enabled': True,
            'retention_days': 7,
        },
    )
    return policy


def _mark_archived(vouchers, now, via='Automatic cleanup', reason='Expired voucher retention period ended', removed_text=''):
    from .models import Voucher
    from .voucher_history import record

    changed = 0

    for voucher in vouchers:
        updated = Voucher.objects.filter(
            pk=voucher.pk,
            status='expired',
        ).update(
            status='archived',
            mikrotik_sync_status='Synced',
            mikrotik_sync_error='',
        )
        if not updated:
            continue

        before = voucher.status
        voucher.status = 'archived'
        voucher.mikrotik_sync_status = 'Synced'
        voucher.mikrotik_sync_error = ''

        try:
            record(
                voucher,
                'archived',
                source='auto',
                via=via,
                reason=reason,
                status_before=before,
                status_after='archived',
                router_result=removed_text or (
                    'Removed from MikroTik; kept permanently in TapTap'
                    if voucher.router_id
                    else 'No router copy; kept permanently in TapTap'
                ),
                text=f'Archived automatically at {timezone.localtime(now):%Y-%m-%d %H:%M}',
            )
        except Exception:
            logger.exception(
                'Could not record archive history for %s',
                voucher.code,
            )

        changed += 1

    return changed


def _remove_group(router, vouchers):
    """Use TapTap's existing API/Tunnel/Link removal path."""
    from .voucher_bin import remove_from_router

    try:
        ok, message = remove_from_router(
            router,
            vouchers,
            user=None,
        )
        logger.info(
            'archive cleanup %s: ok=%s %s',
            router.name,
            ok,
            message,
        )
        return ok
    except Exception:
        logger.exception(
            'archive cleanup failed on %s',
            router.name,
        )
        return False


# Columns the archive paths never read: a business's logo is a data: URL of up to 400 KB in its own row, and
# select_related('business') copied it onto every voucher read here — thousands of vouchers every few seconds.
LIGHT = ('business__logo_data',)
# Vouchers read per router per cleanup pass.
BATCH = 5000


def _policy(business_id):
    policy, _ = VoucherArchivePolicy.objects.get_or_create(
        business_id=business_id,
        defaults={
            'enabled': True,
            'retention_days': 7,
        },
    )
    return policy


def cleanup(qs=None, now=None):
    """Archive expired vouchers whose retention ended, after removing them from their router.

    Built to be cheap when there is nothing to do, because it runs from the live loop: per business it counts,
    then reads only the vouchers it will act on, router by router, and only once that router's retry window
    (RETRY_SECONDS) is open. Vouchers waiting for an unreachable router are no longer re-read in full (with
    their router and business) on every pass just to be skipped."""
    from .models import Router, RouterHotspotUser, Voucher

    now = now or timezone.now()
    base = qs if qs is not None else Voucher.objects.all()

    summary = {
        'eligible': 0,
        'queued_or_removed': 0,
        'archived': 0,
        'healed': 0,
    }

    # Only businesses that have expired or archived vouchers have anything to do here.
    business_ids = list(
        base.filter(status__in=['expired', 'archived'])
        .order_by()
        .values_list('business_id', flat=True)
        .distinct()
    )

    for business_id in business_ids:
        business_rows = base.filter(
            business_id=business_id,
        )

        policy = _policy(business_id)
        if not policy.enabled:
            continue

        days = max(1, min(int(policy.retention_days or 7), 3650))
        cutoff = now - timedelta(days=days)

        eligible = business_rows.filter(
            status='expired',
            expires_at__isnull=False,
            expires_at__lte=cutoff,
            frozen_at__isnull=True,
        )

        waiting = eligible.count()
        summary['eligible'] += waiting
        if waiting:
            full = eligible.select_related('router', 'business').defer(*LIGHT)

            # No router means there is nothing to remove first.
            no_router = list(full.filter(router__isnull=True)[:BATCH])
            if no_router:
                summary['archived'] += _mark_archived(
                    no_router,
                    now,
                    via='TapTap only',
                )

            # Direct API/Tunnel or a previous Link ACK confirmed removal.
            confirmed = list(
                full.filter(
                    router__isnull=False,
                    router_removal='removed',
                )[:BATCH]
            )
            if confirmed:
                summary['archived'] += _mark_archived(
                    confirmed,
                    now,
                )

            pending = (
                eligible
                .filter(router__isnull=False)
                .exclude(router_removal__in=['removed', 'queued'])
            )
            router_ids = list(pending.order_by().values_list('router_id', flat=True).distinct())

            for router in Router.objects.filter(pk__in=router_ids):
                key = f'tt:archive:remove:{router.pk}'
                if not cache.add(key, 1, RETRY_SECONDS):
                    continue

                # Removal needs the code and id only.
                vouchers = list(pending.filter(router_id=router.pk).only('pk', 'code', 'router_id', 'status')[:BATCH])
                if not vouchers:
                    continue

                if _remove_group(router, vouchers):
                    summary['queued_or_removed'] += len(vouchers)

                # Direct API/Tunnel removal may have completed in this call.
                ids = [voucher.pk for voucher in vouchers]
                ready = list(
                    Voucher.objects.filter(
                        pk__in=ids,
                        status='expired',
                        router_removal='removed',
                    ).select_related(
                        'router',
                        'business',
                    ).defer(*LIGHT)
                )
                if ready:
                    summary['archived'] += _mark_archived(
                        ready,
                        now,
                    )

        # Self-heal archived codes that somebody manually recreates in WinBox.
        archived = business_rows.filter(
            status='archived',
            router__isnull=False,
        )
        archived_routers = list(archived.order_by().values_list('router_id', flat=True).distinct())
        if not archived_routers:
            continue

        for router in Router.objects.filter(pk__in=archived_routers):
            # Names the router has right now (TapTap's copy), as upper case — two columns, no raw_data.
            present = {
                str(username).upper()
                for username in RouterHotspotUser.objects.filter(
                    router_id=router.pk,
                    is_present=True,
                ).values_list('username', flat=True)
            }
            if not present:
                continue

            vouchers = []
            for voucher in archived.filter(router_id=router.pk).only('pk', 'code', 'router_id').iterator(chunk_size=2000):
                if voucher.code.upper() in present:
                    vouchers.append(voucher)
                    if len(vouchers) >= BATCH:
                        break
            if not vouchers:
                continue

            key = f'tt:archive:heal:{router.pk}'
            if not cache.add(key, 1, RETRY_SECONDS):
                continue

            Voucher.objects.filter(
                pk__in=[v.pk for v in vouchers]
            ).update(
                router_removal='failed',
                router_removal_note=(
                    'Archived code reappeared on the router; removing it again'
                ),
            )

            if _remove_group(router, vouchers):
                summary['healed'] += len(vouchers)

    return summary
