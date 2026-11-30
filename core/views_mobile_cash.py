"""Agents and their cash in the TapTap mobile app — /api/mobile/v1/agents/…

Collecting from agents on the phone goes through exactly the same code as the website's agent page
(core/cash_collections.py): the same balance, the same oldest-batch-first allocation, the same receipt number.
So the phone can never do more than the person may do on the web:

    GET  agents/                     who owes what, most first; what YOU collected today   agents.view · finance.agents
                                                                                            · finance.view · finance.collect
    GET  agents/<id>/                one agent: balance, batches still to hand in, recent   (same)
                                     collections with their receipts, how to reach them
    GET  agents/<id>/?preview=<amt>  where that amount would go (oldest batch first)        (same)
    POST agents/<id>/collect/        record cash handed in                                  finance.collect
    GET  collections/<id>/           one receipt again (to share it later)                  (same as viewing)

A slow line must never record the same cash twice: the app sends a random "key" with every collection, and the same
key within a day returns the first receipt instead of writing a second one.
"""
import re
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.utils import timezone

from .views_mobile import _body, _business, _err, _feature, _perms, _signed_in, clean

VIEW = frozenset({'agents.view', 'finance.agents', 'finance.view', 'finance.collect'})
COLLECT = 'finance.collect'
KEY_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
KEY_TTL = 86400
SLOW_DAYS = 14                       # no hand-in for this long while owing: the list flags the agent


def rights(request):
    """(may see agents, may collect) for this person in this business."""
    b, perms = _business(request), _perms(request)
    if b is None or not _feature(b, 'agents'):
        return False, False
    return bool(VIEW & perms), COLLECT in perms


def _need(request, collect=False):
    b = _business(request)
    if b is None:
        return None, _err('This login is not linked to a TapTap business.', 403)
    see, can_collect = rights(request)
    if not see or (collect and not can_collect):
        return None, _err('Your role cannot collect cash from agents.' if collect else 'Your role cannot see agents.', 403)
    return b, None


def _money(v):
    try:
        d = Decimal(str(v).replace(',', '').strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d.quantize(Decimal('0.01')) if d.is_finite() else None


def _methods():
    from .models import PAYMENT_METHODS
    return [{'key': k, 'label': v} for k, v in PAYMENT_METHODS if k != 'auto']


def _wa(phone):
    digits = re.sub(r'\D', '', phone or '')
    return '220' + digits if len(digits) == 7 else digits


def _day_start():
    return timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)


def _who(user):
    if user is None:
        return ''
    return user.get_full_name() or user.first_name or user.email or user.username


# ─────────────────────────────── receipts ───────────────────────────────

RESULT_LABEL = {'due': 'Balance due', 'partial': 'Part paid', 'uptodate': 'Up to date', 'complete': 'Collection complete',
                'prepaid': 'Paid upfront'}


def receipt(collection):
    """One collection as the app shows and shares it (same numbers as the printed receipt on the website)."""
    from .cash_collections import collection_receipt_context
    rc = collection_receipt_context(collection)
    c, detail = rc['collection'], rc['detail']
    cur = c.business.currency or 'D'
    allocations = [{'batch': a.batch_name, 'batch_id': a.batch_id, 'amount': a.amount, 'before': a.balance_before,
                    'after': a.balance_after, 'result': a.result, 'label': RESULT_LABEL.get(a.result, a.result)}
                   for a in rc['allocations']]
    out = {
        'id': c.pk, 'number': rc['number'], 'amount': c.amount, 'words': rc['amount_words'], 'at': c.collected_at,
        'method': c.payment_method, 'method_label': c.get_payment_method_display(), 'reference': c.reference, 'note': c.note,
        'by': _who(c.recorded_by), 'agent': {'id': c.agent_id, 'name': c.agent.name, 'phone': c.agent.phone},
        'scope': detail.scope, 'scope_label': rc['scope_label'], 'before': detail.agent_balance_before,
        'after': detail.agent_balance_after, 'general': detail.unallocated_amount, 'allocations': allocations,
    }
    out['text'] = share_text(out, c.business.business_name, cur)
    return out


def share_text(r, business_name, cur):
    """The receipt as a message (WhatsApp / SMS) for the agent: short, every number they need to check it."""
    def m(v):
        return f'{cur}{Decimal(v):,.2f}'
    at = timezone.localtime(r['at']).strftime('%a %d %b %Y, %H:%M')
    lines = [f'🧾 {business_name} — cash receipt {r["number"]}',
             f'Received {m(r["amount"])} from {r["agent"]["name"]} ({r["method_label"]}) on {at}.',
             f'({r["words"]})']
    for a in r['allocations']:
        lines.append(f'• {a["batch"]}: {m(a["amount"])} — {a["label"]}')
    if r['general'] and Decimal(r['general']) > 0:
        lines.append(f'• General balance: {m(r["general"])}')
    lines.append(f'Balance before {m(r["before"])} → now {m(r["after"])}.')
    if r['by']:
        lines.append(f'Collected by {r["by"]}. Thank you!')
    return '\n'.join(lines)


# ─────────────────────────────── list ───────────────────────────────

def _mine_today(b, user):
    """What this person collected today — the cash they should have in hand, by method."""
    qs = b.collections.filter(recorded_by=user, collected_at__gte=_day_start())
    rows = list(qs.values('payment_method').annotate(v=Sum('amount'), n=Count('id')))
    labels = {m['key']: m['label'] for m in _methods()}
    return {'total': sum((r['v'] or 0 for r in rows), Decimal('0')), 'count': sum(r['n'] for r in rows),
            'agents': qs.values('agent').distinct().count(),
            'by_method': [{'key': r['payment_method'], 'label': labels.get(r['payment_method'], r['payment_method']),
                           'amount': r['v'], 'count': r['n']} for r in sorted(rows, key=lambda r: -(r['v'] or 0))]}


@_signed_in
def agents(request):
    b, refused = _need(request)
    if refused:
        return refused
    from .finance import agent_balances
    now = timezone.now()
    rows = []
    for r in agent_balances(b):
        a = r['agent']
        last = r['last_collection']
        days = (now - last).days if last else None
        rows.append({
            'id': a.pk, 'name': a.name, 'phone': a.phone, 'location': a.location, 'active': a.active,
            'commission': a.commission_label, 'sold': r['sold'], 'gross': r['gross'], 'owed': r['owed'],
            'collected': r['collected'], 'outstanding': r['outstanding'], 'rate': r['collection_rate'],
            'last': last, 'days': days, 'holding': r['holding'], 'holding_value': r['holding_value'],
            'slow': r['outstanding'] > 0 and (days is None or days >= SLOW_DAYS),
        })
    owing = [r for r in rows if r['outstanding'] > 0]
    today = b.collections.filter(collected_at__gte=_day_start()).aggregate(v=Sum('amount'), n=Count('id'))
    see, can_collect = rights(request)
    return JsonResponse(clean({
        'ok': True, 'currency': b.currency or 'D', 'can_collect': can_collect, 'agents': rows,
        'totals': {'outstanding': sum((r['outstanding'] for r in owing), Decimal('0')), 'owing': len(owing),
                   'slow': sum(1 for r in owing if r['slow']), 'holding_value': sum((r['holding_value'] for r in rows), Decimal('0')),
                   'today': today['v'] or 0, 'today_count': today['n'] or 0},
        'mine_today': _mine_today(b, request.user),
        'methods': _methods(),
    }))


# ─────────────────────────────── one agent ───────────────────────────────

def _batches(agent):
    from .cash_collections import batch_progress
    batches = list(agent.batches.select_related('plan').annotate(
        left=Count('vouchers', filter=Q(vouchers__sold_at__isnull=True, vouchers__used_at__isnull=True,
                                        vouchers__status='active', vouchers__deleted_at__isnull=True)),
    ).order_by('issued_at', 'created_at', 'pk'))
    out = []
    for batch in batches:
        p = batch_progress(batch, agent)
        if not (p['remaining'] > 0 or batch.left):
            continue                                   # settled and empty: history, not work
        out.append({'id': batch.pk, 'name': batch.name, 'plan': batch.plan.name if batch.plan_id else '',
                    'issued': batch.issued_at or batch.created_at, 'settlement': batch.settlement,
                    'total': p['total'], 'sold': p['sold'], 'left': batch.left, 'due': p['due'], 'collected': p['collected'],
                    'remaining': p['remaining'], 'expected': p['expected'], 'status': p['status'], 'label': p['label'],
                    'rate': p['rate'], 'can_collect': p['can_collect']})
    return out


def preview(agent, amount, batch=None):
    """Where ``amount`` would go if collected now: batch by batch, oldest first (or the one batch), then the rest."""
    from .cash_collections import agent_balance, batch_progress, outstanding_batches
    owed = agent_balance(agent)['outstanding']
    left = min(amount, owed) if owed > 0 else Decimal('0')
    rows = []
    if batch is not None:
        p = batch_progress(batch, agent)
        take = min(left, p['remaining']) if p['can_collect'] else Decimal('0')
        rows.append({'batch': batch.name, 'amount': take, 'after': p['remaining'] - take,
                     'clears': take > 0 and take >= p['remaining']})
        left -= take
    else:
        for r in outstanding_batches(agent):
            if left <= 0:
                break
            take = min(left, r['remaining'])
            rows.append({'batch': r['batch'].name, 'amount': take, 'after': r['remaining'] - take, 'clears': take >= r['remaining']})
            left -= take
    return {'amount': amount, 'owed': owed, 'too_much': amount > owed, 'rows': rows, 'general': left if batch is None else Decimal('0'),
            'after': max(Decimal('0'), owed - amount)}


@_signed_in
def agent(request, pk):
    b, refused = _need(request)
    if refused:
        return refused
    a = b.agents.filter(pk=pk).first()
    if a is None:
        return _err('This agent is no longer in the business.', 404)
    from .cash_collections import agent_balance
    if request.GET.get('preview') not in (None, ''):
        amount = _money(request.GET.get('preview'))
        if amount is None or amount <= 0:
            return _err('Enter an amount above zero.')
        batch = a.batches.filter(pk=request.GET.get('batch') or 0).first() if request.GET.get('batch') else None
        return JsonResponse(clean({'ok': True, 'preview': preview(a, amount, batch)}))
    bal = agent_balance(a)
    held = b.vouchers.filter(agent=a, status='active', sold_at__isnull=True, used_at__isnull=True).aggregate(n=Count('id'), v=Sum('price'))
    last = list(b.collections.filter(agent=a).select_related('recorded_by').order_by('-collected_at', '-pk')[:12])
    see, can_collect = rights(request)
    return JsonResponse(clean({
        'ok': True, 'currency': b.currency or 'D', 'can_collect': can_collect,
        'agent': {'id': a.pk, 'name': a.name, 'phone': a.phone, 'whatsapp': _wa(a.phone), 'location': a.location,
                  'active': a.active, 'commission': a.commission_label},
        'balance': bal, 'holding': held['n'] or 0, 'holding_value': held['v'] or 0,
        'batches': _batches(a),
        'collections': [{'id': c.pk, 'amount': c.amount, 'at': c.collected_at, 'method': c.get_payment_method_display(),
                         'by': _who(c.recorded_by), 'note': c.note,
                         'number': f'CRC-{timezone.localtime(c.collected_at):%Y%m%d}-{c.pk:06d}'} for c in last],
        'methods': _methods(),
    }))


@_signed_in
def collect(request, pk):
    if request.method != 'POST':
        return _err('Use POST.', 405)
    b, refused = _need(request, collect=True)
    if refused:
        return refused
    a = b.agents.filter(pk=pk).first()
    if a is None:
        return _err('This agent is no longer in the business.', 404)
    d = _body(request)
    amount = _money(d.get('amount'))
    if amount is None or amount <= 0:
        return _err('Enter the amount collected.')
    key = str(d.get('key') or '')
    ck = f'tt:mcollect:{b.pk}:{key}' if KEY_RE.match(key) else None
    if ck:
        seen = cache.get(ck)
        if isinstance(seen, int):                    # the same collection sent again (slow line): its first receipt
            c = b.collections.filter(pk=seen).select_related('agent', 'business', 'recorded_by').first()
            if c is not None:
                return JsonResponse(clean({'ok': True, 'repeat': True, 'receipt': receipt(c)}))
        elif seen is not None or not cache.add(ck, 'saving', 120):
            return _err('This collection is still being saved — wait a moment.', 409)
    batch = None
    if d.get('batch'):
        batch = a.batches.filter(pk=d.get('batch')).first()
        if batch is None:
            if ck:
                cache.delete(ck)
            return _err('That batch is no longer held by this agent.')
    from .cash_collections import collect as record
    from .models import PAYMENT_METHODS
    method = str(d.get('method') or 'cash')
    if method not in dict(PAYMENT_METHODS) or method == 'auto':
        method = 'cash'
    try:
        res = record(agent=a, batch=batch, amount=amount, method=method, reference=str(d.get('reference') or '')[:120],
                     note=str(d.get('note') or '')[:255], user=request.user)
    except ValueError as e:
        if ck:
            cache.delete(ck)
        return _err(str(e))
    except Exception:
        if ck:
            cache.delete(ck)                         # nothing was recorded: a retry may go ahead at once
        raise
    c = res['collection']
    if ck:
        cache.set(ck, c.pk, KEY_TTL)
    from .utils import log
    cur = b.currency or 'D'
    log(b, 'Cash Collected', f'{a.name}: {cur}{c.amount:,.2f}' + (f' · {batch.name}' if batch else ' · general collection') + ' · phone app')
    c = b.collections.select_related('agent', 'business', 'recorded_by').get(pk=c.pk)
    return JsonResponse(clean({'ok': True, 'receipt': receipt(c)}))


@_signed_in
def collection(request, pk):
    b, refused = _need(request)
    if refused:
        return refused
    c = b.collections.filter(pk=pk).select_related('agent', 'business', 'recorded_by').first()
    if c is None:
        return _err('This collection is not in the business.', 404)
    return JsonResponse(clean({'ok': True, 'receipt': receipt(c)}))
