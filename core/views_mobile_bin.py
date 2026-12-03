"""Deleting vouchers and batches in the TapTap app — the website's recycle bin, on the phone.

The website's rules, through the same code (core/voucher_bin.py), so the phone can never delete more than the web:

  * only UNUSED vouchers are deleted — a used voucher is real, earned history and stays; a reason is required
  * they leave TapTap's lists, reports and finance; a sale on one is taken out of finance and kept with it in the bin
  * they come off their routers: at once (Direct API / TapTap Tunnel) or queued (TapTap Link)
  * a batch goes to the bin once no voucher is left in it; used vouchers keep it in your batches
  * nothing in the bin is deleted again or brought back, and its codes are never issued again

Before anything is deleted the app shows what will happen (the same rule decides both):

    GET  vouchers/delete/?ids=1,2,3        what deleting these would do — nothing changes       vouchers.manage
    POST vouchers/delete/  {ids, reason}    to the bin  (= the website's "Delete selected", up to 1000)
    GET  batches/<id>/delete/               what deleting this batch would do                    vouchers.manage
    POST batches/<id>/delete/ {reason}      to the bin  (= the website's batch Delete)
    GET  bin/?tab=vouchers|batches&q=&page= the bin, read-only, with each code's removal from its router  vouchers.view
"""
from django.db.models import Q
from django.http import JsonResponse

from .views_mobile import _body, _err, _signed_in, clean
from .views_mobile_vouchers import PAGE, _need, _vouchers

MAX_IDS = 1000          # as the website's Delete selected


def _ids(request):
    raw = _body(request).get('ids') if request.method == 'POST' else request.GET.get('ids', '')
    if isinstance(raw, str):
        raw = raw.split(',')
    out = []
    for x in raw if isinstance(raw, (list, tuple)) else []:
        s = str(x).strip()
        if s.isdigit() and int(s) not in out:
            out.append(int(s))
    return out[:MAX_IDS]


def _money(b, amount):
    return f'{b.currency}{amount:,.2f}'.replace('.00', '')


def _plural(n, word):
    return f'{n} {word}' + ('' if n == 1 else 's')


def _lines(b, p, batch=None):
    """The preview in words, most important first: {text, tone, icon}. Tones: good · warn · info · mute."""
    out = []

    def line(text, tone='info', icon='info'):
        out.append({'text': text, 'tone': tone, 'icon': icon})

    if p['delete']:
        line(f'{_plural(p["delete"], "voucher")} move to the bin' + (f' from {batch.name}' if batch else '') + '.', 'warn', 'delete')
    if p['kept_used']:
        line(f'{_plural(p["kept_used"], "used voucher")} stay — used vouchers are real history and are never deleted.', 'mute', 'lock')
    other = p['kept_count'] - p['kept_used']
    if other:
        line(f'{other} already in the bin.', 'mute', 'lock')
    if p['sold']:
        line(f'{_plural(p["sold"], "sold voucher")}: {_money(b, p["sales_amount"])} is taken out of finance '
             '(kept with them in the bin).', 'warn', 'money')
    if p['with_agents']:
        line(f'{p["with_agents"]} {"is" if p["with_agents"] == 1 else "are"} with agents — they leave the agents’ stock.', 'info', 'agent')
    for r in p['routers']:
        how = 'queued for its next check-in (TapTap Link)' if r['via'] == 'TapTap Link' else f'removed at once ({r["via"]})'
        line(f'{r["name"]}: {r["count"]} {how}.', 'info', 'router')
    if p['no_router']:
        line(f'{p["no_router"]} {"is" if p["no_router"] == 1 else "are"} on no router — nothing to remove there.', 'mute', 'router')
    if batch is not None and p['delete']:
        if p['kept_count']:
            line(f'The batch stays in your batches with its {_plural(p["kept_count"], "voucher")} that cannot be deleted.', 'mute', 'batch')
        else:
            line('The batch goes to the bin too.', 'info', 'batch')
    if p['delete']:
        line('Their codes are never issued again. Nothing in the bin can be brought back.', 'mute', 'info')
    return out


def _result(b, s, what):
    """The website's delete messages (core/views_bin._report), as a message and notes."""
    msg = f'{s["deleted"]} {what} moved to the bin.' if s['deleted'] else 'Nothing was deleted.'
    if s['sales_removed']:
        msg += f' {_plural(s["sales_removed"], "sale")} worth {_money(b, s["sales_amount"])} taken out of finance.'
    notes = [text for _name, _ok, text in s['router'] if text]
    used = [c for c, why in s['skipped'] if 'used' in why]
    other = [f'{c} ({why})' for c, why in s['skipped'] if 'used' not in why]
    if used:
        notes.append(f'{len(used)} used voucher(s) kept: ' + ', '.join(used[:8]) + ('…' if len(used) > 8 else ''))
    if other:
        notes.append('Not deleted: ' + ', '.join(other[:8]) + ('…' if len(other) > 8 else ''))
    return msg, notes, any(not ok for _n, ok, _t in s['router'])


@_signed_in
def vouchers_delete(request):
    from .models import Voucher
    from .voucher_bin import BinError, delete_preview, delete_vouchers
    b, refused = _need(request, 'vouchers.manage')
    if refused:
        return refused
    ids = _ids(request)
    if not ids:
        return _err('Choose the vouchers to delete first.')
    vs = list(_vouchers(b).filter(pk__in=ids).select_related('router', 'agent', 'batch'))
    if not vs:
        return _err('Those vouchers are gone (already deleted, or in another business).', 404)
    if request.method != 'POST':
        p = delete_preview(b, vs)
        return JsonResponse(clean({'ok': True, 'preview': p, 'lines': _lines(b, p), 'can': p['delete'] > 0,
                                   'missing': len(ids) - len(vs)}))
    reason = str(_body(request).get('reason') or '').strip()[:255]
    try:
        s = delete_vouchers(b, vs, user=request.user, reason=reason)
    except BinError as e:
        return _err(str(e))
    msg, notes, router_trouble = _result(b, s, 'voucher(s)')
    gone = list(Voucher.all_objects.filter(pk__in=[v.pk for v in vs], deleted_at__isnull=False).values_list('pk', flat=True))
    return JsonResponse(clean({'ok': True, 'deleted': s['deleted'], 'ids': gone, 'message': msg, 'notes': notes,
                               'warning': router_trouble or bool(s['skipped'])}))


@_signed_in
def batch_delete(request, pk):
    from .voucher_bin import BinError, delete_batch, delete_preview
    from .views_mobile_vouchers import _batch_row
    b, refused = _need(request, 'vouchers.manage')
    if refused:
        return refused
    batch = b.batches.select_related('plan', 'agent').filter(pk=pk).first()
    if batch is None:
        return _err('That batch is gone (already in the bin, or in another business).', 404)
    vs = list(batch.vouchers.select_related('router', 'agent', 'batch'))
    if request.method != 'POST':
        p = delete_preview(b, vs)
        why = ''
        if not vs:
            why = 'This batch has no vouchers left to delete.'
        elif not p['delete']:
            why = 'Every voucher in this batch has been used, so there is nothing to delete.'
        return JsonResponse(clean({'ok': True, 'batch': _batch_row(b, batch), 'preview': p, 'lines': _lines(b, p, batch),
                                   'can': p['delete'] > 0, 'why_not': why}))
    reason = str(_body(request).get('reason') or '').strip()[:255]
    try:
        s = delete_batch(batch, user=request.user, reason=reason)
    except BinError as e:
        return _err(str(e))
    msg, notes, router_trouble = _result(b, s, f'voucher(s) from {batch.name}')
    if s.get('batch_binned'):
        msg += f' Batch {batch.name} is in the bin.'
    elif s.get('kept_used'):
        msg += f' {batch.name} stays in your batches with its {s["kept_used"]} used voucher(s).'
    return JsonResponse(clean({'ok': True, 'deleted': s['deleted'], 'batch_binned': bool(s.get('batch_binned')),
                               'message': msg, 'notes': notes, 'warning': router_trouble or bool(s['skipped'])}))


def _who(u):
    if u is None:
        return 'TapTap'
    return u.get_full_name() or u.email or u.username


REMOVAL = {'removed': 'Removed from its router', 'queued': 'Queued — removed at the router’s next check-in',
           'failed': 'Not removed yet — TapTap retries', 'not_needed': 'Was on no router'}


@_signed_in
def bin_list(request):
    """The bin, read-only: who deleted what, when and why — and whether each code is off its router yet."""
    from .models import Voucher, VoucherBatch
    from .utils import code_search_q
    b, refused = _need(request, 'vouchers.view')
    if refused:
        return refused
    g = request.GET
    tab = 'batches' if g.get('tab') == 'batches' else 'vouchers'
    q = (g.get('q') or '').strip()[:60]
    vouchers = Voucher.all_objects.binned().filter(business=b).select_related('deleted_by', 'batch').order_by('-deleted_at', '-id')
    batches = VoucherBatch.all_objects.binned().filter(business=b).select_related('deleted_by', 'plan').order_by('-deleted_at', '-id')
    if q:
        vouchers = vouchers.filter(code_search_q(q, 'code', ('plan_name', 'delete_reason', 'batch__name')))
        batches = batches.filter(Q(name__icontains=q) | Q(delete_reason__icontains=q))
    try:
        page = max(1, int(g.get('page') or 1))
    except ValueError:
        page = 1
    qs = batches if tab == 'batches' else vouchers
    rows = list(qs[(page - 1) * PAGE: page * PAGE + 1])
    out = []
    for x in rows[:PAGE]:
        info = x.delete_info or {}
        if tab == 'batches':
            out.append({'id': x.pk, 'name': x.name, 'plan': info.get('plan') or (x.plan.name if x.plan_id and x.plan else ''),
                        'deleted_at': x.deleted_at, 'by': _who(x.deleted_by), 'reason': x.delete_reason,
                        'vouchers': info.get('vouchers_deleted', 0), 'sales_removed': info.get('sales_removed', 0),
                        'sales_amount': info.get('sales_amount', 0), 'holder': info.get('agent') or 'Shop'})
        else:
            sale = info.get('sale') or {}
            out.append({'id': x.pk, 'code': x.code, 'plan': x.plan_name, 'price': x.price, 'deleted_at': x.deleted_at,
                        'by': _who(x.deleted_by), 'reason': x.delete_reason,
                        'batch': info.get('deleted_with_batch') or info.get('batch') or '',
                        'router': info.get('router', ''), 'sale': sale.get('amount'),
                        'removal': x.router_removal, 'removal_text': REMOVAL.get(x.router_removal, x.router_removal_note or ''),
                        'removal_note': x.router_removal_note})
    pending = Voucher.all_objects.binned().filter(business=b, router_removal__in=['queued', 'failed']).count()
    return JsonResponse(clean({'ok': True, 'tab': tab, 'q': q, 'page': page, 'more': len(rows) > PAGE, 'rows': out,
                               'counts': {'vouchers': vouchers.count(), 'batches': batches.count()}, 'pending': pending}))
