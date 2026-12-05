"""TapTap's Wave for every business.

One Wave Business account — TapTap's — takes the payments (Online sales, the Market, hotspot leases). Its keys live
on **Platform › Wave** (encrypted; the ``TAPTAP_WAVE_*`` environment still works as before when the page was never
saved). A business only says where its money goes: one Wave number, or two with a share each (e.g. 70 % / 30 %).

After a payment is confirmed by Wave's signed webhook, TapTap pays the business out with the Wave Payout API — the
engine the Market already uses (core/market_wave.py): each payout is recorded first, keeps ONE idempotency key for
all its retries (a timeout can never pay twice) and is followed until Wave says it succeeded. TapTap's fee (Platform
› Wave, 0 % by default) is kept back; amounts are whole units, any remainder goes to the first number.

* ``payouts_on`` (Platform › Wave): Online sales are paid out only once the platform owner switched it on — before
  that nothing changes for anyone.
* The **house business** (the platform owner's own) is never paid out: its money simply stays in the account.
* While payouts are on, Wave is offered on a business's Online sales page only when it has a Wave number to be paid
  to — a customer's money never waits for an owner who cannot receive it.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from urllib.error import HTTPError, URLError

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Sum
from django.db.models.signals import post_delete, post_save
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

logger = logging.getLogger('taptap.wave')

MAX_NUMBERS = 2
FEE_MAX = Decimal('20')
_row = {'conf': None, 'at': 0.0}
TTL = 5.0                  # seconds a process keeps the saved settings before reading them again


class WaveSetupError(ValueError):
    pass


# ═══════════════════════════ the platform's settings ═══════════════════════════

def reset(*_args, **_kwargs):
    _row.update(conf=None, at=0.0)


def _saved():
    """The Platform › Wave row, decrypted ({} when it was never saved). Kept for a few seconds per process."""
    now = time.monotonic()
    if _row['conf'] is not None and now - _row['at'] < TTL:
        return _row['conf']
    from .models_wave_pay import PlatformWave
    from .tunnel import decrypt_secret
    try:
        r = PlatformWave.objects.filter(pk=1).first()
    except Exception:          # tables not there yet (migrations)
        r = None
    c = {}
    if r is not None:
        c = {k: decrypt_secret(getattr(r, k)) for k in ('api_key', 'webhook_secret', 'signing_secret', 'payout_key', 'payout_signing_secret')}
        c.update(currency=(r.currency or '').upper(), restrict_payer=r.restrict_payer, fee=Decimal(r.fee_percent or 0),
                 payouts_on=r.payouts_on, house_id=r.house_business_id)
    _row.update(conf=c, at=now)
    return c


def _env(name):
    return os.environ.get(name, '').strip()


def _env_fee():
    try:
        return Decimal(str(getattr(settings, 'MARKET_PAYOUT_FEE_PERCENT', 0) or 0))
    except (InvalidOperation, ValueError):
        return Decimal('0')


def conf():
    """What TapTap's Wave runs with: the saved platform settings, else the TAPTAP_WAVE_* environment."""
    s = _saved()
    pick = lambda key, env: s.get(key) or _env(env)          # noqa: E731
    api = pick('api_key', 'TAPTAP_WAVE_API_KEY')
    fee = s['fee'] if s else _env_fee()
    return {
        'api_key': api,
        'webhook_secret': pick('webhook_secret', 'TAPTAP_WAVE_WEBHOOK_SECRET'),
        'signing_secret': pick('signing_secret', 'TAPTAP_WAVE_SIGNING_SECRET'),
        'payout_key': pick('payout_key', 'TAPTAP_WAVE_PAYOUT_KEY') or api,
        'payout_signing_secret': pick('payout_signing_secret', 'TAPTAP_WAVE_PAYOUT_SIGNING_SECRET'),
        'currency': (s.get('currency') or _env('TAPTAP_WAVE_CURRENCY')).upper(),
        'restrict_payer': s['restrict_payer'] if s else _env('TAPTAP_WAVE_RESTRICT_PAYER').lower() in {'1', 'true', 'yes', 'on'},
        'fee': max(Decimal('0'), min(FEE_MAX, fee)),
        'payouts_on': bool(s and s.get('payouts_on')),
        'house_id': s.get('house_id') if s else None,
        'saved': bool(s),
    }


def checkout_ready():
    c = conf()
    return bool(c['api_key'] and c['webhook_secret'] and len(c['currency']) == 3)


def is_house(business):
    return bool(business is not None and conf()['house_id'] == getattr(business, 'pk', None))


def can_take(business):
    """(ok, reason): may this business's Online sales take Wave through TapTap's account right now?"""
    c = conf()
    if not c['payouts_on'] or business is None or is_house(business):
        return True, ''
    if business.payout_numbers.exists():
        return True, ''
    return False, 'Add the Wave number your money is paid to (Online sales › Where your money goes).'


# ═══════════════════════════ where a business's money goes ═══════════════════════════

def e164(number, country='GM'):
    from .market_wave import e164 as _e164
    return _e164(number, country)


def numbers(business):
    return list(business.payout_numbers.all())


def save_numbers(business, rows):
    """rows: [{number, name, percent}] — one or two. Validated as a whole; replaces what was there."""
    from .models_wave_pay import PayoutNumber
    clean, seen = [], set()
    for r in rows:
        raw = str(r.get('number') or '').strip()
        if not raw:
            continue
        n = e164(raw, getattr(business, 'country', '') or 'GM')
        if not n or not re.fullmatch(r'\+\d{8,15}', n):
            raise WaveSetupError(f'{raw} is not a full Wave number — type it with the country code, e.g. +220 700 1234.')
        if n in seen:
            raise WaveSetupError('The two numbers are the same.')
        seen.add(n)
        try:
            pct = int(str(r.get('percent') or '0').strip().rstrip('%'))
        except ValueError:
            raise WaveSetupError('The share must be a whole number of percent.')
        clean.append({'number': n, 'name': str(r.get('name') or '').strip()[:120], 'percent': pct})
    if len(clean) > MAX_NUMBERS:
        raise WaveSetupError('At most two Wave numbers.')
    if len(clean) == 1:
        clean[0]['percent'] = 100
    if clean and (sum(c['percent'] for c in clean) != 100 or any(not 1 <= c['percent'] <= 99 for c in clean if len(clean) > 1)):
        raise WaveSetupError('The two shares must add up to 100 % (for example 70 and 30).')
    with transaction.atomic():
        PayoutNumber.objects.filter(business=business).delete()
        for i, c in enumerate(clean, 1):
            PayoutNumber.objects.create(business=business, position=i, **c)
    return clean


def split(amount, shares):
    """Whole units for each share; whatever rounding leaves goes to the first (largest) share."""
    amount = int(amount)
    parts = [amount * int(p) // 100 for p in shares]
    if parts:
        parts[0] += amount - sum(parts)
    return parts


def targets(business, wallet=None):
    """[(mobile, name, percent)] the business is paid to: its Wave numbers, else the Market wallet's number."""
    rows = [(n.number, n.name, n.percent) for n in numbers(business)]
    if rows:
        return rows
    if wallet is not None:
        return [(e164(wallet.number, getattr(business, 'country', '') or 'GM'), wallet.holder or '', 100)]
    return []


def payout(business, received, currency, *, purchase=None, order=None, deal=None, lease=None, wallet=None, reason='TapTap'):
    """Record what ``business`` is owed for money TapTap's Wave received — call it inside the paying transaction; the
    payouts are sent after commit. Returns the payouts made ([] for the house business, whose money stays)."""
    from .market_wave import send_payout
    from .models_market import MarketPayout
    if is_house(business):
        return []
    c = conf()
    received = Decimal(str(received))
    net = (received * (Decimal('100') - c['fee']) / Decimal('100')).quantize(Decimal('1'), rounding=ROUND_DOWN)
    links = dict(business=business, purchase=purchase, order=order, deal=deal, lease=lease, currency=(currency or '')[:3],
                 reason=(reason or 'TapTap')[:40])
    tg = targets(business, wallet)
    if not tg:
        return [MarketPayout.objects.create(mobile='', amount=net, received=received, status='stuck',
                                            error='No Wave number to pay out to — the business has not added one yet.', **links)]
    out = []
    for (mobile, name, pct), amount in zip(tg, split(net, [t[2] for t in tg])):
        if amount <= 0:
            continue
        p = MarketPayout.objects.create(mobile=mobile, name=(name or '')[:120], amount=amount, share=pct,
                                        received=(received * pct / 100).quantize(Decimal('0.01')), **links)
        if not mobile:
            p.status, p.error = 'stuck', 'The Wave number is not a full international number (+220…).'
            p.save(update_fields=['status', 'error', 'updated_at'])
        else:
            transaction.on_commit(lambda pk=p.pk: send_payout(pk))
        out.append(p)
    return out


def release_waiting(business):
    """Payouts that were waiting only because the business had no Wave number: send them now to its numbers.
    (They were never sent — no Wave call, no key — so they are simply replaced.) Returns (count, amount)."""
    from .models_market import MarketPayout
    if not numbers(business):
        return 0, Decimal('0')
    n, total = 0, Decimal('0')
    with transaction.atomic():
        for p in MarketPayout.objects.select_for_update().filter(business=business, status='stuck', mobile='', wave_id='', attempts=0):
            made = payout(business, p.received, p.currency, purchase=p.purchase, order=p.order, deal=p.deal, lease=p.lease,
                          reason=p.reason or 'TapTap')
            p.delete()
            n += 1
            total += sum((m.amount for m in made), Decimal('0'))
    return n, total


def retry(ids):
    """Platform › Wave: send failed / stuck payouts again. A payout that had a number keeps its idempotency key, so
    Wave answers with the payout it may already have made instead of paying twice."""
    from .models_market import MarketPayout
    from .market_wave import send_payout
    n = 0
    rows = MarketPayout.objects.filter(pk__in=ids, status__in=('failed', 'stuck')).select_related('business')
    for b in {p.business for p in rows if not p.mobile}:
        n += release_waiting(b)[0]
    for p in rows.exclude(mobile=''):
        MarketPayout.objects.filter(pk=p.pk, status__in=('failed', 'stuck')).update(status='queued' if p.status == 'stuck' else 'failed',
                                                                                    attempts=0)
        send_payout(p.pk)
        n += 1
    return n


# ═══════════════════════════ Platform › Wave ═══════════════════════════

def _test_key(key, path='/v1/balance'):
    """(ok, text) — ask Wave something harmless with this key."""
    from urllib.request import Request, urlopen
    if not key:
        return False, 'No key saved.'
    req = Request('https://api.wave.com' + path, headers={'Authorization': f'Bearer {key}', 'Accept': 'application/json'})
    try:
        with urlopen(req, timeout=10) as r:
            data = json.loads(r.read().decode() or '{}')
    except HTTPError as e:
        detail = e.read().decode(errors='replace')[:200]
        return False, f'Wave answered {e.code}: {detail or e.reason}'
    except (URLError, TimeoutError, ValueError) as e:
        return False, f'Wave could not be reached: {e}'
    amount = data.get('amount')
    return True, (f'Balance {data.get("currency", "")} {amount}' if amount is not None else 'The key works.')


def _summary():
    from .models_collaboration_buy import OnlineVoucherPurchase
    from .models_market import MarketPayout
    since = timezone.now() - timedelta(days=30)
    pays = MarketPayout.objects.filter(created_at__gte=since)
    by = {x['status']: x for x in pays.values('status').annotate(n=Count('id'), v=Sum('amount'))}
    online = OnlineVoucherPurchase.objects.filter(status='issued', provider='wave', issued_at__gte=since).aggregate(n=Count('id'), v=Sum('amount'))
    return {'paid_n': (by.get('succeeded') or {}).get('n', 0), 'paid_v': (by.get('succeeded') or {}).get('v') or 0,
            'waiting_n': sum((by.get(s) or {}).get('n', 0) for s in ('queued', 'processing', 'failed')),
            'waiting_v': sum(((by.get(s) or {}).get('v') or 0) for s in ('queued', 'processing', 'failed')),
            'stuck_n': (by.get('stuck') or {}).get('n', 0), 'stuck_v': (by.get('stuck') or {}).get('v') or 0,
            'online_n': online['n'] or 0, 'online_v': online['v'] or 0}


KEY_FIELDS = (
    ('api_key', 'TAPTAP_WAVE_API_KEY', 'Checkout API key', 'Wave Business › Developers › API keys', True),
    ('webhook_secret', 'TAPTAP_WAVE_WEBHOOK_SECRET', 'Webhook signing secret', 'The secret Wave shows for the webhook address on the right', True),
    ('signing_secret', 'TAPTAP_WAVE_SIGNING_SECRET', 'Request signing secret', 'Only when request signing is on for the checkout key', False),
    ('payout_key', 'TAPTAP_WAVE_PAYOUT_KEY', 'Payout API key', 'Empty: the checkout key also sends payouts (needs the Payouts permission)', False),
    ('payout_signing_secret', 'TAPTAP_WAVE_PAYOUT_SIGNING_SECRET', 'Payout signing secret', 'Only when request signing is on for the payout key', False),
)


def platform_wave(request):
    from .models import Business
    from .models_market import MarketPayout
    from .models_wave_pay import PayoutNumber, PlatformWave
    from .tunnel import encrypt_secret
    from .views_platform import audit
    if not request.user.is_superuser:
        return HttpResponseForbidden('Platform staff only.')
    row, _ = PlatformWave.objects.get_or_create(pk=1) if request.method == 'POST' else (PlatformWave.objects.filter(pk=1).first(), False)
    if request.method == 'POST':
        act = request.POST.get('action', 'save')
        if act == 'test':
            c = conf()
            ok1, t1 = _test_key(c['api_key'])
            ok2, t2 = _test_key(c['payout_key']) if c['payout_key'] != c['api_key'] else (ok1, t1)
            (messages.success if ok1 and ok2 else messages.warning)(request, f'Checkout key: {t1} · Payout key: {t2}')
            return redirect('platform_wave')
        if act == 'retry':
            try:
                n = retry([int(x) for x in request.POST.getlist('ids') if x.isdigit()])
            except Exception:
                logger.exception('payout retry')
                n = 0
            messages.success(request, f'{n} payout(s) sent again.')
            return redirect('platform_wave')
        changed = []
        for f in ('api_key', 'webhook_secret', 'signing_secret', 'payout_key', 'payout_signing_secret'):
            v = (request.POST.get(f) or '').strip()
            if request.POST.get(f'clear_{f}'):
                setattr(row, f, '')
                changed.append(f)
            elif v:
                setattr(row, f, encrypt_secret(v))
                changed.append(f)
        cur = re.sub(r'[^A-Za-z]', '', request.POST.get('currency') or '')[:3].upper()
        if cur and len(cur) != 3:
            messages.error(request, 'The currency is a 3-letter code, e.g. GMD or XOF.')
            return redirect('platform_wave')
        row.currency = cur
        try:
            fee = Decimal(str(request.POST.get('fee_percent') or '0').replace(',', '.'))
        except InvalidOperation:
            fee = Decimal('-1')
        if not Decimal('0') <= fee <= FEE_MAX:
            messages.error(request, f'TapTap’s fee must be between 0 and {FEE_MAX} %.')
            return redirect('platform_wave')
        row.fee_percent = fee
        row.restrict_payer = request.POST.get('restrict_payer') == '1'
        row.payouts_on = request.POST.get('payouts_on') == '1'
        hb = request.POST.get('house_business') or ''
        row.house_business = Business.objects.filter(pk=hb).first() if hb.isdigit() else None
        row.updated_by = request.user
        row.save()
        reset()
        audit(request, None, 'Platform Wave saved', f'changed: {", ".join(changed) or "no keys"}; currency {row.currency}; fee {fee}%; '
                                                     f'payouts {"on" if row.payouts_on else "off"}; house {row.house_business_id or "-"}')
        messages.success(request, 'Wave settings saved.')
        return redirect('platform_wave')
    c = conf()
    site = (getattr(settings, 'SITE_URL', '') or request.build_absolute_uri('/')).rstrip('/')
    payouts = list(MarketPayout.objects.select_related('business').order_by('-created_at')[:40])
    owners = PayoutNumber.objects.values('business').distinct().count()
    return render(request, 'core/platform/wave.html', {
        'row': row, 'c': c, 'webhook': site + reverse('online_buy_webhook', args=['wave']),
        'checkout_ok': checkout_ready(), 'payout_ok': bool(c['payout_key']),
        'key_rows': [{'f': f, 'label': label, 'hint': hint, 'required': req, 'saved': bool(row and getattr(row, f)), 'env': bool(_env(e))}
                     for f, e, label, hint, req in KEY_FIELDS],
        'businesses': Business.objects.order_by('business_name').only('pk', 'business_name')[:2000],
        'payouts': payouts, 'owners': owners, 'sum': _summary(),
    })


# ═══════════════════════════ the business's side: Online sales › Where your money goes ═══════════════════════════

@require_POST
def payout_numbers_save(request):
    from .online_buy import _actual_owner, _business
    business = _business(request)
    if not _actual_owner(request, business):
        messages.error(request, 'Only the business owner can change where the money goes.')
        return redirect('online_buy_admin')
    rows = [{'number': request.POST.get(f'number{i}'), 'name': request.POST.get(f'name{i}'), 'percent': request.POST.get(f'percent{i}')}
            for i in (1, 2)]
    try:
        clean = save_numbers(business, rows)
    except WaveSetupError as e:
        messages.error(request, str(e))
        return redirect(reverse('online_buy_admin') + '#get-paid')
    from .utils import log
    log(business, 'Wave payout numbers', ' + '.join(f'{c["number"][:-3]}••• {c["percent"]}%' for c in clean) or 'removed')
    n, total = release_waiting(business)
    messages.success(request, 'Saved. Your online sales are paid to ' + (' and '.join(f'{c["number"]} ({c["percent"]} %)' for c in clean)
                                                                         if clean else 'nobody yet — add a Wave number') + '.'
                     + (f' {n} payment(s) that were waiting for a number ({business.currency}{total:,.0f}) are on their way.' if n else ''))
    return redirect(reverse('online_buy_admin') + '#get-paid')


def business_payouts(business, limit=15):
    from .models_market import MarketPayout
    return list(MarketPayout.objects.filter(business=business).order_by('-created_at')[:limit])


# ═══════════════════════════ install ═══════════════════════════

_INSTALLED = False


def install():
    global _INSTALLED
    if _INSTALLED:
        return
    from django.contrib.auth.decorators import login_required
    from . import permissions, urls
    from .models_wave_pay import PlatformWave
    post_save.connect(reset, sender=PlatformWave, dispatch_uid='tt-wave-reset')
    post_delete.connect(reset, sender=PlatformWave, dispatch_uid='tt-wave-reset-del')
    names = {getattr(p, 'name', None) for p in urls.urlpatterns}
    for route, view, name, perm in (('platform/wave/', login_required(platform_wave), 'platform_wave', None),
                                    ('online-sales/get-paid/', login_required(payout_numbers_save), 'online_payout_numbers', 'settings.manage')):
        if perm:
            permissions.URL_PERMS[name] = perm
        if name not in names:
            urls.urlpatterns.append(path(route, view, name=name))
    _INSTALLED = True
