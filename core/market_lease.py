"""TapTap Market › Hotspots for lease — rent a whole hotspot for a while and earn its online sales.

A vetted owner lists one hotspot (router) for lease: a price per period (e.g. 30 days) and how many periods can be
taken at once. Another business leases it and pays with Wave, through TapTap's Wave account; the owner is paid out to
their Wave number(s) at once (core/wave_pay.py).

While the lease runs, every **online** sale on that hotspot (Online sales, paid by mobile money) is the lessee's:
TapTap's Wave takes the payment and pays it out to the lessee's Wave number(s). The voucher still runs on the
owner's network as always; the owner's books show the sale at 0 with a note, the lessee's books show the money.
Cash and agent sales cannot be redirected — they stay the owner's (the listing says so).

Light: the only check on a sale is one indexed read (router, status, time window). Leases start and end on time in
the Online sales tick (every 3 minutes); unpaid ones are released after ``PAY_HOURS``.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

logger = logging.getLogger('taptap.lease')

PAY_HOURS = 2                 # an unpaid lease keeps the hotspot reserved this long
MAX_DAYS = 365
REMIND_DAYS = 3


class LeaseError(ValueError):
    pass


# ═══════════════════════════ reading ═══════════════════════════

def active_lease(router, now=None):
    """The lease running on this hotspot right now (or None) — one indexed read."""
    from .models_wave_pay import HotspotLease
    if router is None or not getattr(router, 'pk', None):
        return None
    now = now or timezone.now()
    return (HotspotLease.objects.filter(router_id=router.pk, status='active', starts_at__lte=now, ends_at__gt=now)
            .select_related('lessee').order_by('starts_at').first())


def busy(router):
    """Why this hotspot cannot be listed for lease right now ('' when it can)."""
    from .models_market import MarketDeal
    from .models_wave_pay import LeaseListing
    if LeaseListing.objects.filter(router=router).exclude(status='withdrawn').exists():
        return 'This hotspot is already listed for lease.'
    if MarketDeal.objects.filter(listing__router=router, status__in=('awaiting_payment', 'claimed', 'active', 'completed')).exists():
        return 'Batches sold on the Market still run on this hotspot — lease it once they are finished.'
    return ''


def online_sales(router, days=30):
    """Online sales on this hotspot (what a lessee would get): count, value, per day."""
    from .models_collaboration_buy import OnlineVoucherPurchase
    since = timezone.now() - timedelta(days=days)
    agg = OnlineVoucherPurchase.objects.filter(router=router, status='issued', issued_at__gte=since).aggregate(n=Count('id'), v=Sum('amount'))
    v = agg['v'] or Decimal('0')
    return {'n': agg['n'] or 0, 'v': v, 'per_day': (v / days).quantize(Decimal('0.01')), 'days': days}


def _money(business, v):
    return f'{business.currency}{Decimal(v or 0):,.2f}'.replace('.00', '')


def _requirements(business):
    """'' when this business can lease out / lease a hotspot, else what is missing."""
    from .market_wave import platform_ready
    from .wave_pay import conf, numbers
    if not conf()['payouts_on'] or not platform_ready():
        return 'Hotspot leases need TapTap’s Wave payouts, which are not switched on yet.'
    if not numbers(business):
        return 'Add the Wave number you are paid to first (Online sales › Where your money goes).'
    return ''


# ═══════════════════════════ the owner lists a hotspot ═══════════════════════════

def create_listing(business, user, data):
    from .market_vetting import is_vetted
    from .models_wave_pay import LeaseListing
    from .wave_pay import can_take
    why = _requirements(business)
    if why:
        raise LeaseError(why)
    if not is_vetted(business):
        raise LeaseError('Only owners vetted by TapTap can lease out a hotspot (Market › Selling).')
    rid = str(data.get('router') or '')
    router = business.routers.filter(pk=int(rid)).first() if rid.isdigit() else None
    if not router:
        raise LeaseError('Choose the hotspot to lease out.')
    why = busy(router)
    if why:
        raise LeaseError(why)
    store = getattr(business, 'online_storefront', None) if hasattr(business, 'online_storefront') else None
    if store is None or not store.enabled:
        raise LeaseError('Switch on Online sales first: a lessee earns your hotspot’s online sales.')
    ok, why = can_take(business)
    if not ok:
        raise LeaseError(why)
    try:
        days = int(data.get('days') or 30)
        periods = int(data.get('max_periods') or 1)
        price = Decimal(str(data.get('price') or '').replace(',', '').strip())
    except (ValueError, InvalidOperation):
        raise LeaseError('Type the price and the length as numbers.')
    if not 1 <= days <= MAX_DAYS:
        raise LeaseError(f'One period is between 1 and {MAX_DAYS} days.')
    if not 1 <= periods <= 12:
        raise LeaseError('A lessee can take between 1 and 12 periods at once.')
    if price <= 0:
        raise LeaseError('Set a price for one period.')
    area = str(data.get('area') or '').strip()[:80]
    if len(area) < 3:
        raise LeaseError('Say where the hotspot is (an area, not an address), e.g. "Serekunda, near the market".')
    listing = LeaseListing.objects.create(business=business, router=router, days=days, price=price.quantize(Decimal('0.01')),
                                          max_periods=periods, title=str(data.get('title') or '').strip()[:120], area=area,
                                          pitch=str(data.get('pitch') or '').strip()[:400],
                                          show_name=data.get('show_name') in ('1', 'on', True), created_by=user)
    _log(business, 'Hotspot for lease', f'{listing.code}: {router.name} — {_money(business, price)} per {days} days')
    return listing


def withdraw(listing):
    if listing.status == 'leased':
        raise LeaseError('The hotspot is leased right now: it can be withdrawn when the lease ends.')
    from .models_wave_pay import HotspotLease
    if HotspotLease.objects.filter(listing=listing, status__in=HotspotLease.OPEN).exists():
        raise LeaseError('Someone is paying for this lease right now — try again in a few minutes.')
    listing.status = 'withdrawn'
    listing.save(update_fields=['status', 'updated_at'])
    return listing


# ═══════════════════════════ a business leases it ═══════════════════════════

@transaction.atomic
def rent(listing_id, lessee, periods, user):
    """Reserve the hotspot for ``lessee`` (the payment starts right after). An active lessee may extend."""
    from .models_wave_pay import HotspotLease, LeaseListing
    listing = LeaseListing.objects.select_for_update().select_related('business', 'router').get(pk=listing_id)
    if listing.business_id == lessee.pk:
        raise LeaseError('This is your own hotspot.')
    why = _requirements(lessee)
    if why:
        raise LeaseError(why)
    try:
        periods = int(periods or 1)
    except ValueError:
        periods = 0
    if not 1 <= periods <= listing.max_periods:
        raise LeaseError(f'Choose between 1 and {listing.max_periods} period(s).')
    now = timezone.now()
    running = HotspotLease.objects.filter(listing=listing, status='active', ends_at__gt=now).order_by('-ends_at').first()
    if listing.status == 'withdrawn':
        raise LeaseError('This hotspot is no longer for lease.')
    if listing.status == 'leased' and not (running and running.lessee_id == lessee.pk):
        raise LeaseError('Someone else leases this hotspot right now.')
    if HotspotLease.objects.filter(listing=listing, status__in=HotspotLease.OPEN, created_at__gte=now - timedelta(hours=PAY_HOURS)).exclude(lessee=lessee).exists():
        raise LeaseError('Someone else is paying for this hotspot right now.')
    HotspotLease.objects.filter(listing=listing, lessee=lessee, status='awaiting_payment').update(status='cancelled', note='Replaced by a new try')
    from .wave_pay import conf
    lease = HotspotLease.objects.create(listing=listing, seller=listing.business, lessee=lessee, router=listing.router, periods=periods,
                                        days=listing.days * periods, amount=listing.price * periods, currency=conf()['currency'],
                                        route='platform', paid_with='wave', created_by=user)
    if listing.status == 'open':
        listing.status = 'leased'        # held for this lessee while they pay (released if they do not)
        listing.save(update_fields=['status', 'updated_at'])
    return lease


def checkout(lease, request):
    """Start the Wave payment for a lease on TapTap's Wave account."""
    if lease.status != 'awaiting_payment':
        raise LeaseError('This lease is not waiting for a payment.')
    from .market_wave import _site, checkout_provider
    base = checkout_provider('platform')

    def return_urls(self, thing, req):
        page = _site(req) + reverse('market_lease', args=[thing.reference])
        return page, page + '?payment=error'
    provider = type('LeaseWave', (type(base),), {'return_urls': return_urls})()
    try:
        return provider.create_checkout(lease, request)
    except Exception as exc:
        logger.warning('lease checkout %s failed: %s', lease.reference, exc)
        raise LeaseError('Wave could not start the payment. Try again in a moment.')


@transaction.atomic
def settle(event, route='platform'):
    """A verified Wave event for a lease (reference MKT-L…) on TapTap's account."""
    from .market import _check_event
    from .models_wave_pay import HotspotLease
    ref = str(event.get('reference') or '').strip()
    lease = HotspotLease.objects.select_for_update().filter(reference=ref).first()
    if lease is None or route != 'platform':
        raise LeaseError('Unknown lease reference.')
    if lease.status not in HotspotLease.OPEN + ('cancelled',):
        return lease                                    # already running / over: Wave retries are harmless
    why = _check_event(lease, event)
    lease.provider_payload = event.get('raw') or {}
    if why:
        lease.note = ('Wave: ' + why)[:255]
        lease.save(update_fields=['provider_payload', 'note', 'updated_at'])
        return lease
    lease.payment_ref = str(event.get('transaction_id') or '')[:80]
    if lease.status == 'cancelled':
        # paid after it was released (or cancelled in another tab): it still starts if the hotspot is free
        now = timezone.now()
        clash = (HotspotLease.objects.filter(router=lease.router_id).exclude(pk=lease.pk).exclude(lessee=lease.lessee_id)
                 .filter(Q(status='awaiting_payment', created_at__gte=now - timedelta(hours=PAY_HOURS)) | Q(status='active', ends_at__gt=now)).exists())
        if clash or lease.listing.status == 'withdrawn':
            lease.note = 'Paid after the hotspot was released — TapTap support refunds this payment.'
            lease.save(update_fields=['provider_payload', 'payment_ref', 'note', 'updated_at'])
            logger.error('lease %s paid after release (%s) — refund needed', lease.reference, lease.payment_ref)
            return lease
    lease.save(update_fields=['provider_payload', 'payment_ref', 'updated_at'])
    activate(lease, via=f'Wave {lease.payment_ref}'.strip())
    lease.refresh_from_db()
    return lease


def activate(lease, via=''):
    """Paid: the lease runs (after the lessee's current one, for an extension); books and payout for the owner."""
    from .market import _tell
    from .models import Expense, VoucherSale
    from .models_wave_pay import HotspotLease, LeaseListing
    from .wave_pay import payout
    now = timezone.now()
    prev = (HotspotLease.objects.filter(router=lease.router, lessee=lease.lessee, status='active', ends_at__gt=now)
            .exclude(pk=lease.pk).order_by('-ends_at').first())
    start = max(now, prev.ends_at) if prev else now
    lease.status, lease.starts_at, lease.ends_at = 'active', start, start + timedelta(days=lease.days)
    lease.claimed_at = now
    lease.save(update_fields=['status', 'starts_at', 'ends_at', 'claimed_at', 'updated_at'])
    LeaseListing.objects.filter(pk=lease.listing_id).update(status='leased', updated_at=now)
    seller, lessee = lease.seller, lease.lessee
    label = f'Hotspot lease {lease.days} days ({lease.listing.code})'
    VoucherSale.objects.create(business=seller, router=lease.router, plan_name=label[:120], amount=lease.amount, payment_method='wave',
                               reference=lease.reference, customer_name=lessee.business_name[:120],
                               notes=f'Hotspot {lease.router.name} leased to {lessee.business_name} — {via or "paid"}'[:255], sold_at=now)
    Expense.objects.create(business=lessee, category='rent', amount=lease.amount, payment_method='wave', reference=lease.reference,
                           description=label[:200], vendor=seller.business_name[:120], paid_at=now)
    from .market import best_wallet
    payout(seller, lease.amount, lease.currency, lease=lease, wallet=best_wallet(seller, 'wave'), reason='TapTap hotspot lease')
    when = timezone.localtime(lease.ends_at).strftime('%d %b %Y %H:%M')
    link = reverse('market_lease', args=[lease.reference])
    _tell(lessee, f'Hotspot leased: online sales on {lease.listing.area} are yours',
          f'Wave confirmed your payment. {"Your extension starts when your current lease ends" if prev else "From now"} until {when}, every '
          'online sale on this hotspot is paid out to your Wave number.', link)
    _tell(seller, f'{lessee.business_name} leased {lease.router.name}',
          f'{_money(seller, lease.amount)} for {lease.days} days ({via}). It is paid out to your Wave number. Until {when}, online sales on '
          f'{lease.router.name} are paid to {lessee.business_name}; cash and agent sales stay yours.', link)
    _log(seller, 'Hotspot leased', f'{lease.reference}: {lease.router.name} to {lessee.business_name} until {when}')
    return lease


def book_sale(lease, purchase, voucher, now):
    """An online sale on a leased hotspot: the lessee's books get the money (the owner's sale is recorded at 0)."""
    from .models import VoucherSale
    from .online_buy import _payment_method
    VoucherSale.objects.create(
        business=lease.lessee, router=None, plan_name=(purchase.plan.name if purchase.plan_id else voucher.plan_name)[:120],
        voucher_code=voucher.code, amount=purchase.amount, payment_method=_payment_method(purchase.provider),
        customer_name=purchase.customer_name[:120], customer_phone=purchase.customer_phone[:60],
        reference=(purchase.provider_transaction_id or purchase.reference)[:120],
        notes=f'Leased hotspot {lease.listing.area} ({lease.reference}) · online {purchase.reference}'[:255], sold_at=now)


# ═══════════════════════════ on time ═══════════════════════════

def tick(now=None):
    """Release unpaid leases, end finished ones, remind lessees a few days before the end."""
    from .market import _tell
    from .models_wave_pay import HotspotLease, LeaseListing
    now = now or timezone.now()
    out = {'released': 0, 'ended': 0}
    for lease in HotspotLease.objects.filter(status='awaiting_payment', created_at__lt=now - timedelta(hours=PAY_HOURS)):
        if HotspotLease.objects.filter(pk=lease.pk, status='awaiting_payment').update(status='cancelled', note='Not paid in time', updated_at=now):
            out['released'] += 1
            _reopen(lease.listing_id, now)
    for lease in HotspotLease.objects.filter(status='active', ends_at__lte=now).select_related('listing', 'lessee', 'seller', 'router'):
        if HotspotLease.objects.filter(pk=lease.pk, status='active').update(status='ended', updated_at=now):
            out['ended'] += 1
            _reopen(lease.listing_id, now)
            link = reverse('market_lease', args=[lease.reference])
            _tell(lease.lessee, f'Your lease of the hotspot in {lease.listing.area} has ended',
                  'Online sales there are the owner’s again. Lease it again from Market › Hotspots if it is still offered.', link)
            _tell(lease.seller, f'The lease of {lease.router.name} has ended',
                  f'Online sales on {lease.router.name} are yours again. The hotspot is back on the market — withdraw it if you prefer.', link)
    soon = now + timedelta(days=REMIND_DAYS)
    for lease in HotspotLease.objects.filter(status='active', ends_at__gt=now, ends_at__lte=soon).select_related('listing', 'lessee'):
        if cache.add(f'tt:lease:remind:{lease.pk}', 1, REMIND_DAYS * 86400):
            if not HotspotLease.objects.filter(router=lease.router_id, lessee=lease.lessee_id, status='active', starts_at__gte=lease.ends_at).exists():
                _tell(lease.lessee, f'Your hotspot lease ends {timezone.localtime(lease.ends_at):%d %b}',
                      'Extend it from the lease page to keep the online sales.', reverse('market_lease', args=[lease.reference]))
    LeaseListing.objects.filter(status='leased').exclude(leases__status__in=('active', 'awaiting_payment')).update(status='open', updated_at=now)
    return out


def _reopen(listing_id, now):
    from .models_wave_pay import HotspotLease, LeaseListing
    if not HotspotLease.objects.filter(listing_id=listing_id, status__in=('active', 'awaiting_payment')).filter(
            Q(status='awaiting_payment') | Q(ends_at__gt=now)).exists():
        LeaseListing.objects.filter(pk=listing_id, status='leased').update(status='open', updated_at=now)


def _log(business, what, details):
    try:
        from .utils import log
        log(business, what, details[:255])
    except Exception:
        pass


# ═══════════════════════════ pages ═══════════════════════════

def _business(request):
    return getattr(request, 'tt_business', None) or request.user.business


def _owner(request):
    return getattr(request, 'tt_role', None) == 'owner' and not getattr(request, 'tt_view_as', None)


def _card(listing):
    s = online_sales(listing.router) if listing.router_id else {'n': 0, 'v': Decimal('0'), 'per_day': Decimal('0'), 'days': 30}
    return {'l': listing, 'sales': s, 'per_period': (s['per_day'] * listing.days).quantize(Decimal('1')),
            'name': listing.business.business_name if listing.show_name else ''}


@login_required
def hotspots(request):
    from .models_wave_pay import HotspotLease, LeaseListing
    business = _business(request)
    tick()
    tab = request.GET.get('tab') or 'browse'
    q = (request.GET.get('q') or '').strip()
    from .market_vetting import vetted_q
    qs = (LeaseListing.objects.filter(status='open').filter(vetted_q()).exclude(business=business)
          .select_related('business', 'router').order_by('-created_at'))
    if q:
        qs = qs.filter(Q(area__icontains=q) | Q(title__icontains=q) | Q(code__iexact=q))
    cards = [_card(x) for x in qs[:60]]
    cards.sort(key=lambda c: -(c['sales']['per_day'] * c['l'].days - c['l'].price))
    mine = list(business.lease_listings.select_related('router').order_by('-created_at'))
    held = list(HotspotLease.objects.filter(lessee=business).select_related('listing', 'seller', 'router').order_by('-created_at')[:30])
    given = list(HotspotLease.objects.filter(seller=business).select_related('listing', 'lessee', 'router').order_by('-created_at')[:30])
    return render(request, 'core/market_hotspots.html', {
        'tab': tab, 'q': q, 'cards': cards, 'mine': mine, 'held': held, 'given': given, 'is_owner': _owner(request),
        'routers': business.routers.order_by('name'), 'needs': _requirements(business), 'now': timezone.now(),
    })


@login_required
def listing_page(request, code):
    from .market_vetting import is_vetted
    from .models_wave_pay import HotspotLease, LeaseListing
    business = _business(request)
    listing = get_object_or_404(LeaseListing.objects.select_related('business', 'router'), code=code)
    own = listing.business_id == business.pk
    running = HotspotLease.objects.filter(listing=listing, status='active', ends_at__gt=timezone.now()).select_related('lessee').order_by('-ends_at').first()
    mine_running = bool(running and running.lessee_id == business.pk)
    if not own and not mine_running and (listing.status != 'open' or not is_vetted(listing.business)):
        raise Http404
    if not own and cache.add(f'tt:lease:view:{listing.pk}:{request.user.pk}', 1, 3600):
        LeaseListing.objects.filter(pk=listing.pk).update(views=F('views') + 1)
    return render(request, 'core/market_hotspot.html', {
        'mode': 'listing', 'card': _card(listing), 'l': listing, 'own': own, 'is_owner': _owner(request), 'running': running,
        'extend': mine_running, 'needs': '' if own else _requirements(business), 'periods': range(1, listing.max_periods + 1),
        'leases': listing.leases.select_related('lessee').order_by('-created_at')[:20] if own else None,
    })


@login_required
@require_POST
def listing_new(request):
    if not _owner(request):
        messages.error(request, 'Only the business owner can lease out a hotspot.')
        return redirect(reverse('market_hotspots') + '?tab=mine')
    try:
        listing = create_listing(_business(request), request.user, request.POST)
    except LeaseError as e:
        messages.error(request, str(e))
        return redirect(reverse('market_hotspots') + '?tab=mine#new')
    messages.success(request, f'{listing.router.name} is on the market for lease ({listing.code}).')
    return redirect('market_hotspot', code=listing.code)


@login_required
@require_POST
def listing_action(request, code):
    from .models_wave_pay import LeaseListing
    listing = get_object_or_404(LeaseListing, code=code, business=_business(request))
    if not _owner(request):
        messages.error(request, 'Only the business owner can do this.')
        return redirect('market_hotspot', code=code)
    act = request.POST.get('action')
    try:
        if act == 'withdraw':
            withdraw(listing)
            messages.success(request, 'Withdrawn from the market.')
        elif act == 'reopen' and listing.status == 'withdrawn':
            why = _requirements(listing.business) or busy_other(listing)
            if why:
                raise LeaseError(why)
            listing.status = 'open'
            listing.save(update_fields=['status', 'updated_at'])
            messages.success(request, 'Back on the market.')
    except LeaseError as e:
        messages.error(request, str(e))
    return redirect('market_hotspot', code=code)


def busy_other(listing):
    from .models_market import MarketDeal
    from .models_wave_pay import LeaseListing
    if LeaseListing.objects.filter(router=listing.router_id).exclude(pk=listing.pk).exclude(status='withdrawn').exists():
        return 'This hotspot is listed again under another code.'
    if MarketDeal.objects.filter(listing__router=listing.router_id, status__in=('awaiting_payment', 'claimed', 'active', 'completed')).exists():
        return 'Batches sold on the Market run on this hotspot now.'
    return ''


@login_required
@require_POST
def listing_rent(request, code):
    from .models_wave_pay import LeaseListing
    listing = get_object_or_404(LeaseListing, code=code)
    if not _owner(request):
        messages.error(request, 'Only the business owner can lease a hotspot.')
        return redirect('market_hotspot', code=code)
    try:
        lease = rent(listing.pk, _business(request), request.POST.get('periods'), request.user)
        return redirect(checkout(lease, request))
    except LeaseError as e:
        messages.error(request, str(e))
        return redirect('market_hotspot', code=code)


@login_required
def lease_page(request, reference):
    from .models_wave_pay import HotspotLease
    business = _business(request)
    lease = get_object_or_404(HotspotLease.objects.select_related('listing', 'seller', 'lessee', 'router'), reference=reference)
    if business.pk not in (lease.seller_id, lease.lessee_id):
        raise Http404
    if request.method == 'POST':
        if not _owner(request) or business.pk != lease.lessee_id:
            messages.error(request, 'Only the lessee’s owner can do this.')
            return redirect('market_lease', reference=reference)
        try:
            if request.POST.get('action') == 'cancel' and lease.status == 'awaiting_payment':
                HotspotLease.objects.filter(pk=lease.pk, status='awaiting_payment').update(status='cancelled', note='Cancelled by the lessee')
                _reopen(lease.listing_id, timezone.now())
                messages.success(request, 'Cancelled — nothing was paid.')
                return redirect('market_hotspots')
            return redirect(checkout(lease, request))
        except LeaseError as e:
            messages.error(request, str(e))
            return redirect('market_lease', reference=reference)
    if request.GET.get('format') == 'json':
        return JsonResponse({'status': lease.status})
    sales = lease.purchases.filter(status='issued').aggregate(n=Count('id'), v=Sum('amount'))
    payouts = list(lease.payouts.filter(business=business).order_by('-created_at')[:20])
    now = timezone.now()
    left = (lease.ends_at - now) if lease.status == 'active' and lease.ends_at and lease.ends_at > now else None
    total = (lease.ends_at - lease.starts_at).total_seconds() if lease.starts_at and lease.ends_at else 0
    return render(request, 'core/market_hotspot.html', {
        'mode': 'lease', 'lease': lease, 'l': lease.listing, 'is_lessee': business.pk == lease.lessee_id, 'is_owner': _owner(request),
        'sales': {'n': sales['n'] or 0, 'v': sales['v'] or Decimal('0')}, 'payouts': payouts,
        'left_days': left.days if left else None, 'left_hours': (left.seconds // 3600) if left else None,
        'done_pct': min(100, max(0, round((now - lease.starts_at).total_seconds() * 100 / total))) if total and lease.starts_at <= now else 0,
        'waiting': lease.status == 'awaiting_payment', 'gave_up': request.GET.get('payment') == 'error',
    })


URLS = [
    ('market/hotspots/', hotspots, 'market_hotspots'),
    ('market/hotspots/new/', listing_new, 'market_hotspot_new'),
    ('market/hotspots/<str:code>/', listing_page, 'market_hotspot'),
    ('market/hotspots/<str:code>/action/', listing_action, 'market_hotspot_action'),
    ('market/hotspots/<str:code>/lease/', listing_rent, 'market_hotspot_rent'),
    ('market/lease/<str:reference>/', lease_page, 'market_lease'),
]


# ═══════════════════════════ wiring ═══════════════════════════

def _settle_hook():
    """Lease payments arrive on TapTap's Wave webhook as MKT-L… references, through the Market's settle()."""
    from . import market
    original = market.settle
    if getattr(original, '_tt_lease', False):
        return

    @wraps(original)
    def settle_any(event, wallet=None, route='own'):
        if str(event.get('reference') or '').startswith('MKT-L'):
            try:
                return settle(event, route=route)
            except LeaseError as e:
                raise market.MarketError(str(e))
        return original(event, wallet=wallet, route=route)
    settle_any._tt_lease = True
    market.settle = settle_any


def _listing_hook():
    """No new Market batch on a hotspot that is leased or listed for lease (its online sales are promised)."""
    from . import market
    original = market.create_listing
    if getattr(original, '_tt_lease', False):
        return

    @wraps(original)
    def create_listing_checked(business, user, data):
        from .models_wave_pay import LeaseListing
        rid = str(data.get('router') or '')
        if rid.isdigit() and LeaseListing.objects.filter(router_id=int(rid), business=business).exclude(status='withdrawn').exists():
            raise market.MarketError('This hotspot is listed for lease: its online sales are promised to a lessee. Choose another '
                                     'router or withdraw the lease listing first.')
        return original(business, user, data)
    create_listing_checked._tt_lease = True
    market.create_listing = create_listing_checked


_INSTALLED = False


def install():
    global _INSTALLED
    if _INSTALLED:
        return
    from . import permissions, urls
    names = {getattr(p, 'name', None) for p in urls.urlpatterns}
    for route, view, name in URLS:
        permissions.URL_PERMS[name] = ('finance.view',)
        if name not in names:
            urls.urlpatterns.append(path(route, view, name=name))
    _settle_hook()
    _listing_hook()
    _INSTALLED = True
