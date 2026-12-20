"""EasyHotSpot appliances: what the box makes itself reaches TapTap at once, as TapTap batches.

A MikroTik's own vouchers (Mikhmon, Winbox) reach TapTap at the next full sync. An EasyHotSpot box sells and makes
vouchers by itself all day (its own batches, the shop counter, its resellers, mobile-money sales, its phone app), so:

* **At once.** Its TapTap Link heartbeat carries ``uv``: the time of the box's last voucher change that did not come
  from TapTap. When it moves, TapTap reads the box's two voucher tables again (plans and users) — not a full sync:
  through the tunnel the next live pass (≤ 15 s) reads the user table; over TapTap Link the two tables are queued
  like the first two of a sync and arrive with the box's next check-in. Bursts are merged (one read per
  ``gap()`` seconds, longer for very big tables) and a change that has to wait is read at the first chance.
  A MikroTik never sends ``uv``: nothing changes for it.
* **As batches.** A voucher the box made carries ``ehs-batch`` / ``ehs-batch-name`` / ``ehs-batch-size`` and
  ``ehs-price`` in its /ip/hotspot/user row (fields no RouterOS has).
* **Plan changes on the box** (its batch page, a voucher's page): the row's profile is the new plan (every import
  path already follows a router-made voucher's profile), ``ehs-batch-plan`` the batch's plan — the TapTap batch
  follows — and ``ehs-plan-moved`` the time of the change: a voucher not sold yet takes the box's new price once. Every import path (full sync over the API or
  the tunnel, TapTap Link inventory, the live watch) files it under one TapTap batch per box batch, at the box's
  price. The batch is found again by its note, so a later sync never makes a second one; a batch deleted in TapTap
  stays deleted.
"""
import logging
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

NOTE = 'EasyHotSpot batch {}'
SEEN_KEY = 'tt:ehs:uv:{}'          # last uv seen from this router
DUE_KEY = 'tt:ehs:uv:due:{}'       # a box change waits to be read (ISO time it was noticed)
LAST_KEY = 'tt:ehs:uv:last:{}'     # when the voucher tables were last asked for (epoch seconds)
LOCK_KEY = 'tt:ehs:batch:{}:{}'
MOVED_KEY = 'tt:ehs:moved:{}'      # the box's last plan change of this voucher TapTap followed (its ehs-plan-moved)
TABLES = ('hotspot_user_profiles', 'hotspot_users')


# ───────────────────────────────────────── the heartbeat signal ─────────────────────────────────────────

def gap(router):
    """Seconds between two reads of the box's voucher tables: a minute, five for a box with a very big table
    (every read uploads the whole table)."""
    try:
        from .router_load import table_size
        return 300 if table_size(router) > 5000 else 60
    except Exception:
        return 60


def note_heartbeat(router, data, now=None):
    """From core.agent.handle_poll. True when TapTap asked for the box's voucher tables again."""
    raw = (data or {}).get('uv')
    if raw in (None, ''):
        return False                                   # a MikroTik, or a box without this update
    try:
        uv = int(str(raw).strip())
    except (TypeError, ValueError):
        return False
    import time
    now = now or time.time()
    seen_key, due_key, last_key = SEEN_KEY.format(router.pk), DUE_KEY.format(router.pk), LAST_KEY.format(router.pk)
    last = cache.get(seen_key)
    if last != uv:
        cache.set(seen_key, uv, None)
        if uv > 0:
            # unknown before (TapTap restarted, or the first heartbeat with this field): read once to be sure
            cache.set(due_key, timezone.now().isoformat(), 7 * 86400)
    if not cache.get(due_key):
        return False
    asked = cache.get(last_key)
    if asked is not None and now - float(asked) < gap(router):
        return False                                   # merged with the next read
    cache.set(last_key, now, 86400)
    cache.delete(due_key)
    return refresh_vouchers(router)


def refresh_vouchers(router):
    """Ask for the box's voucher tables again — not a full sync."""
    try:
        from .tunnel import tunnel_ready
        tunnel = tunnel_ready(router)
    except Exception:
        tunnel = False
    if tunnel:      # the live watch reads the box over the tunnel every few seconds: make its next pass a full read
        from . import router_load
        cache.delete(router_load._k(router.pk, 'full'))
        logger.info('%s: vouchers changed on the EasyHotSpot box — next live pass reads them', router)
        return True
    from .agent import queue
    from .agent_inventory import SOURCES
    waiting = set(router.agent_commands.filter(kind='inventory_piece', status='queued', params__kind__in=TABLES)
                  .values_list('params__kind', flat=True))
    for kind in TABLES:
        if kind in waiting:
            continue                                   # not sent yet: it will carry the change
        queue(router, 'inventory_piece', {'kind': kind, 'ehs': True},
              label=f'{SOURCES[kind]["label"]} (changed on the EasyHotSpot box)', minutes=30)
    logger.info('%s: vouchers changed on the EasyHotSpot box — voucher tables asked for', router)
    return True


def waiting(router):
    """True while a change made on the box waits to be read (for pages and tests)."""
    return bool(cache.get(DUE_KEY.format(router.pk)))


# ───────────────────────────────────────── vouchers made on the box ─────────────────────────────────────────

def is_box_row(row):
    return bool(row) and any(k in row for k in ('ehs-price', 'ehs-batch'))


def _price(value):
    try:
        p = Decimal(str(value or '').replace(',', '').strip())
    except (InvalidOperation, ValueError):
        return None
    return p if p > 0 else None


def row_price(row):
    """The price the box sells this voucher at (None for a MikroTik row or a free voucher)."""
    return _price((row or {}).get('ehs-price'))


def attach(voucher, row, router, memo=None):
    """File a voucher the box made under its TapTap batch, at the box's price. Safe on every sync: it only fills
    what is empty, never moves a voucher someone filed elsewhere, never touches a voucher TapTap made."""
    if voucher is None or not is_box_row(row):
        return False
    if voucher.business_id != router.business_id or voucher.source != 'mikrotik':
        return False
    if voucher.router_id not in (None, router.pk):
        return False
    fields = []
    price = row_price(row)
    if price and not voucher.price and not voucher.sold_at:
        voucher.price = price
        fields.append('price')
    moved = str(row.get('ehs-plan-moved') or '').strip()[:40]
    if moved and price and not voucher.sold_at and str(row.get('ehs-sold') or '').lower() not in ('true', 'yes'):
        if followed_move(voucher, moved, price, row):  # once per change on the box: TapTap may reprice it later
            voucher.price = price
            fields.append('price')
    bid = str(row.get('ehs-batch') or '').strip()[:64]
    if bid and voucher.batch_id is not None:
        follow_batch_plan(voucher, bid, row, router, memo)
    if bid and voucher.batch_id is None:
        batch = batch_for(router, bid, row, voucher, memo)
        if batch is not None:
            voucher.batch = batch
            fields.append('batch')
            if batch.agent_id and not voucher.agent_id:
                voucher.agent_id = batch.agent_id
                fields.append('agent')
    if fields:
        voucher.save(update_fields=fields)
    return bool(fields)


def followed_move(voucher, moved, price, row):
    """True the first time TapTap sees this plan change of the box (its ``ehs-plan-moved``): the voucher takes the
    box's price then, and its history says so. Remembered in the history itself, so a restart never repeats it."""
    from .models import VoucherEvent
    key = MOVED_KEY.format(voucher.pk)
    if cache.get(key) == moved or VoucherEvent.objects.filter(voucher=voucher, detail__ehs_moved=moved).exists():
        cache.set(key, moved, 90 * 86400)
        return False
    cache.set(key, moved, 90 * 86400)
    if voucher.price == price:
        return False
    from .voucher_history import record
    record(voucher, 'note', source='router', via='EasyHotSpot box',
           text=f'Plan changed on the box to {row.get("profile") or "another plan"}: price {voucher.price:.2f} → {price:.2f}',
           ehs_moved=moved)
    return True


def follow_batch_plan(voucher, bid, row, router, memo=None):
    """The box batch changed plan (``ehs-batch-plan``): its TapTap batch follows — once per sync, only the batch
    filed for that box batch, and only onto a plan of this business."""
    from .models import VoucherBatch, VoucherPlan
    name = str(row.get('ehs-batch-plan') or '').strip()
    key = ('plan', router.pk, bid)
    if not name or (memo is not None and key in memo):
        return False
    if memo is not None:
        memo[key] = True
    batch = VoucherBatch.objects.filter(pk=voucher.batch_id, note=NOTE.format(bid)).select_related('plan').first()
    if batch is None or (batch.plan and batch.plan.name.lower() == name.lower()):
        return False
    plan = (VoucherPlan.objects.filter(business=router.business, mikrotik_profile_name__iexact=name).first()
            or VoucherPlan.objects.filter(business=router.business, name__iexact=name).first())
    if plan is None or plan.pk == batch.plan_id:
        return False
    VoucherBatch.objects.filter(pk=batch.pk).update(plan=plan)
    return True


def batch_for(router, bid, row, voucher=None, memo=None):
    """The TapTap batch of one box batch: found by its note, made once. None when it was deleted in TapTap."""
    from .models import VoucherBatch, VoucherPlan
    key = (router.pk, bid)
    if memo is not None and key in memo:
        return memo[key]
    note = NOTE.format(bid)
    business = router.business

    def find():
        found = VoucherBatch.all_objects.filter(business=business, note=note).order_by('pk').first()
        if found is not None and found.deleted_at:
            return False                               # deleted in TapTap: stays deleted, vouchers stay loose
        return found

    batch = find()
    if batch is None:
        lock = LOCK_KEY.format(router.pk, bid)
        got = cache.add(lock, 1, 30)
        if not got:                                    # another sync is making it right now: give it a moment
            import time
            time.sleep(1.5)
        try:
            batch = find()                             # made by a sync running at the same time?
            if batch is None:
                profile = str((row or {}).get('profile') or (voucher.plan_name if voucher else '') or '')
                plan = VoucherPlan.objects.filter(business=business, name__iexact=profile).first() if profile else None
                try:
                    size = max(0, int(str((row or {}).get('ehs-batch-size') or 0)))
                except ValueError:
                    size = 0
                name = str((row or {}).get('ehs-batch-name') or '').strip()[:120] or f'EasyHotSpot {profile}'.strip()
                batch = VoucherBatch.objects.create(
                    business=business, name=name, plan=plan, quantity=size or 1, note=note,
                    created_by_label=f'EasyHotSpot box {router.name}'[:150])
        finally:
            if got:
                cache.delete(lock)
    if batch is False:
        batch = None
    if memo is not None:
        memo[key] = batch
    return batch


# ───────────────────────────────────────── TapTap → the box: members, plans, batches ─────────────────────────────────────────

def _q(v):
    from .agent import rs
    return rs(str(v if v is not None else ''))


def _amount(v):
    try:
        return f'{Decimal(str(v or 0)):.2f}'
    except (InvalidOperation, ValueError):
        return '0.00'


def align_lines(cmd):
    """Extra lines, for an EasyHotSpot box only, after TapTap writes hotspot users and profiles: what the box needs to
    keep them the way TapTap does — a member is a member (ehs-kind=member, their name and phone), a plan keeps
    its price and name, a voucher its batch and price (ehs-batch …). A MikroTik never gets them (no RouterOS has
    these fields); the box files them (apps/taptap/align.py there). Each line on its own: one that fails costs
    nothing else."""
    from .ehs_designs import is_box
    from .member_plan_prices import member_plan_for
    from .models import Voucher, VoucherPlan
    router = cmd.router
    if not is_box(router):
        return []
    p = cmd.params or {}
    lines = []
    for prof in p.get('profiles', []):
        name = str(prof.get('name') or '')
        if not name:
            continue
        mp = member_plan_for(router.business, name)
        if mp is not None:
            kv = {'ehs-kind': 'member', 'ehs-label': mp.name, 'ehs-price': _amount(mp.price)}
        else:
            vp = (VoucherPlan.objects.filter(business=router.business, mikrotik_profile_name=name).first()
                  or VoucherPlan.objects.filter(business=router.business, name=name).first())
            if vp is None:
                continue
            kv = {'ehs-kind': 'voucher', 'ehs-label': vp.name, 'ehs-price': _amount(vp.price)}
        lines.append(f':do {{ /ip hotspot user profile set [find name={_q(name)}] '
                     + ' '.join(f'{k}={_q(v)}' for k, v in kv.items()) + ' } on-error={}')
    codes = [str(u.get('n')) for u in p.get('users', []) if u.get('n')]
    if codes:
        vs = Voucher.objects.filter(business=router.business, code__in=codes).select_related('batch')
        for v in vs:
            kv = {'ehs-kind': 'member' if v.is_member else 'voucher', 'ehs-price': _amount(v.price)}
            if v.customer_name:
                kv['ehs-customer'] = v.customer_name[:120]
            if v.customer_phone:
                kv['ehs-phone'] = v.customer_phone[:30]
            if v.batch_id and not v.is_member:
                kv.update({'ehs-batch': v.batch_id, 'ehs-batch-name': (v.batch.name or '')[:80],
                           'ehs-batch-size': v.batch.quantity})
            lines.append(f':do {{ /ip hotspot user set [find name={_q(v.code)}] '
                         + ' '.join(f'{k}={_q(x)}' for k, x in kv.items()) + ' } on-error={}')
    return lines
