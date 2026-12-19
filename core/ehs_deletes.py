"""Deleted on an EasyHotSpot box → deleted here, the way TapTap deletes (apps/taptap/deletions.py on the box).

The other way already works: a plan deleted here is deleted on the box (ehs_fleet.plans_for), a voucher or member
deleted here is removed from the box like from any router (voucher_bin). With every check-in a box now also sends
``deletes``: the plans, vouchers and members its owner deleted there. Each is done with TapTap's own rules:

  voucher / member   unused → TapTap's bin (voucher_bin.delete_vouchers: off its routers, its sale out of the books,
                     kept in the bin with the reason). Used → never deleted (real history): switched off instead.
  plan               no live vouchers → TapTap's bin (voucher_bin.delete_plan). Still has codes in use → switched
                     off (not sold, not shown) and answered so; the box sends it again when it deletes the plan for
                     good, after its codes went.
  not here           answered "absent": nothing to do.

The answer goes back in ``acked.deletes`` ({id: {status, text}}); the box shows it on its TapTap page. A private box,
or one no business has claimed, deletes nothing here.
"""
import logging

from django.utils import timezone

log = logging.getLogger('taptap.ehs')
PERMS = frozenset({'plans.manage', 'plans.delete_used'})
MAX = 500


def _reason(box, row):
    by = str(row.get('by') or '').strip()[:60]
    return f"Deleted on the EasyHotSpot box {box.name or box.appliance_id}" + (f" by {by}" if by and by != 'the box' else '')


def apply(box, rows, router=None):
    """→ {id: {"status": "done|kept|absent", "text": ...}} for the box's ``acked.deletes``."""
    if box.private or not box.business_id or not isinstance(rows, list):
        return {}
    out = {}
    for row in rows[:MAX]:
        if not isinstance(row, dict) or not row.get('id'):
            continue
        try:
            kind = row.get('kind')
            if kind in ('voucher', 'member'):
                out[str(row['id'])] = _voucher(box, row)
            elif kind == 'plan':
                out[str(row['id'])] = _plan(box, row)
        except Exception as e:                             # one bad row never stops the others; asked again later
            log.exception('EasyHotSpot deletion %s from %s', row.get('id'), box.appliance_id)
            out[str(row['id'])] = {'status': 'kept', 'text': f'TapTap could not delete it: {e}'[:300]}
    return out


def _voucher(box, row):
    from .models import Voucher
    from .voucher_bin import delete_vouchers
    code = str(row.get('key') or row.get('name') or '').strip()
    v = Voucher.all_objects.filter(business_id=box.business_id, code=code).first()
    if v is None:
        return {'status': 'absent', 'text': 'Not in TapTap.'}
    if v.deleted_at:
        return {'status': 'done', 'text': 'Already in TapTap’s bin.'}
    what = 'member' if getattr(v, 'is_member', False) else 'code'
    if v.used_at:
        if v.status != 'disabled':
            v.status = 'disabled'
            v.save(update_fields=['status'])
        return {'status': 'kept', 'text': f'Used, so TapTap keeps the {what} (its history) — switched off there.'}
    s = delete_vouchers(box.business, [v], reason=_reason(box, row))
    if s.get('deleted'):
        return {'status': 'done', 'text': f'In TapTap’s bin.' + (' Its sale left the books there.' if s.get('sales_removed') else '')}
    why = '; '.join(w for _, w in s.get('skipped') or []) or 'not deleted'
    return {'status': 'kept', 'text': f'TapTap kept it: {why}.'}


def _plan(box, row):
    from .models import VoucherPlan
    from .voucher_bin import BinError, can_delete_plan, delete_plan
    key, name = str(row.get('key') or ''), str(row.get('name') or '')
    qs = VoucherPlan.all_objects if hasattr(VoucherPlan, 'all_objects') else VoucherPlan.objects
    p = None
    if key.isdigit():
        p = qs.filter(business_id=box.business_id, pk=int(key)).first()
    if p is None:
        p = qs.filter(business_id=box.business_id, name=name).first() or \
            qs.filter(business_id=box.business_id, mikrotik_profile_name=name).first()
    if p is None:
        return {'status': 'absent', 'text': 'No such plan in TapTap.'}
    if p.deleted_at:
        return {'status': 'done', 'text': 'Already in TapTap’s bin.'}
    ok, why = can_delete_plan(p, PERMS)
    if ok:
        try:
            s = delete_plan(p, reason=_reason(box, row), perms=PERMS)
            return {'status': 'done', 'text': f"In TapTap’s bin ({s.get('deleted', 0)} unused code(s) with it"
                                              f"{', ' + str(s.get('kept_used')) + ' used kept' if s.get('kept_used') else ''})."}
        except BinError as e:
            why = str(e)
    if p.active:
        p.active = False
        p.save(update_fields=['active'])
    return {'status': 'kept', 'text': f'Switched off in TapTap, not deleted: {why}'[:300]}
