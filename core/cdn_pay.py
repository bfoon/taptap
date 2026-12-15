"""TapTap CDN — paying the boxes (core/cdn.py).

At the start of a month TapTap closes the month before: for every box in the CDN, what it delivered that TapTap can
prove (customer downloads against TapTap's tickets, box-to-box fills against the receiving box's signed receipt), the
tier that reaches (Platform › EasyHotSpot boxes › CDN › Settings), and whether the box was there enough
(availability: its syncs against the ones expected) and lent enough space. That makes one payout per box, waiting
for TapTap to approve it. Approved, it goes the way the owner chose on the box:

* **TapTap credit** — added at once; it pays the box's module orders as they come (core/cdn.py).
* **Wave** — through TapTap's Wave payouts when the box belongs to a TapTap business (core/wave_pay.py's engine,
  MarketPayout), else marked to pay by hand; staff then write the transaction id."""
import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, F, Sum
from django.utils import timezone

from .cdn import GB, SYNCS_PER_DAY, tier_for
from .models_cdn import CdnNode, CdnPayout, CdnSettings


def _first(d):
    return d.replace(day=1)


def previous_month(today):
    return _first(_first(today) - timedelta(days=1))


def paying(node, month=None, s=None):
    """(paid?, why not) for `node` in `month`: its own setting first (always / never), else the platform's switch and
    the month payments start from."""
    s = s or CdnSettings.get()
    month = _first(month or timezone.localdate())
    if node.pay_mode == 'off':
        return False, node.pay_note or 'This box is not paid for the CDN.'
    if node.pay_mode == 'on':
        return True, ''
    if not s.pay_on:
        return False, s.unpaid_note or 'TapTap is not paying for the CDN right now.'
    if s.pay_from and month < _first(s.pay_from):
        return False, s.unpaid_note or f'Payments start with {s.pay_from:%B %Y}.'
    return True, ''


def with_bonus(fee, node):
    if not node.bonus_pct:
        return fee
    return (Decimal(fee) * (100 + node.bonus_pct) / 100).quantize(Decimal('0.01'))


def close_month(month, now=None):
    """Payouts for `month` (its first day) for every box in the CDN that month. Safe to run again: a box already
    closed for that month is left as it is. → the payouts made now."""
    now = now or timezone.now()
    s = CdnSettings.get()
    month = _first(month)
    last = month.replace(day=calendar.monthrange(month.year, month.month)[1])
    made = []
    for node in CdnNode.objects.filter(days__day__gte=month, days__day__lte=last).distinct().select_related('box'):
        if CdnPayout.objects.filter(node=node, month=month).exists():
            continue
        agg = node.days.filter(day__gte=month, day__lte=last).aggregate(
            c=Sum('customer_bytes'), p=Sum('peer_bytes'), s=Sum('syncs'))
        delivered = (agg['c'] or 0) + (agg['p'] or 0)
        gb = Decimal(delivered) / Decimal(GB)
        tier, _nxt = tier_for(float(gb), s.tiers or [])
        since = max(month, timezone.localdate(node.joined_at)) if node.joined_at else month
        expected = max(1, ((last - since).days + 1) * SYNCS_PER_DAY)
        avail = min(100, round(100 * (agg['s'] or 0) / expected))
        p = CdnPayout(node=node, month=month, gb=gb.quantize(Decimal('0.01')), tier_gb=(tier or {}).get('gb', 0),
                      currency=s.currency, availability=avail, method=node.payout)
        if tier is None:
            p.status, p.note = 'skipped', f'Delivered {gb:.2f} GB — the first tier starts at {min(t["gb"] for t in s.tiers)} GB.' \
                if s.tiers else 'No tiers set.'
        elif avail < s.availability:
            p.status, p.note = 'skipped', f'There {avail} % of the month — {s.availability} % needed.'
        elif node.space_gb < s.min_space_gb:
            p.status, p.note = 'skipped', f'Lent {node.space_gb} GB — at least {s.min_space_gb} GB needed.'
        else:
            p.fee = with_bonus(Decimal(str(tier['fee'])), node)
            paid, why = paying(node, month, s)
            if not paid:                        # counted all the same: it can be paid later (pay_anyway)
                p.status, p.note = 'unpaid', why
            elif node.bonus_pct:
                p.note = f"Tier fee {tier['fee']} {s.currency} + {node.bonus_pct} %."
        p.save()
        made.append(p)
    return made


def pay_anyway(p, user, now=None):
    """A month counted while payments were off: paid now, the way its box's owner chose."""
    n = CdnPayout.objects.filter(pk=p.pk, status='unpaid', fee__gt=0).update(
        status='pending', note=f'Counted while payments were off; paid later by {user}.'[:300])
    if not n:
        return 'Nothing to pay.'
    return approve(CdnPayout.objects.get(pk=p.pk), user, now)


def unpaid_total():
    """{currency: (count, amount)} of the months counted, not paid."""
    out = {}
    for c, n, a in CdnPayout.objects.filter(status='unpaid', fee__gt=0).values_list('currency') \
            .annotate(n=Count('id'), a=Sum('fee')).values_list('currency', 'n', 'a'):
        out[c] = (n, Decimal(a or 0).quantize(Decimal('0.01')))
    return out


def close_due(now=None):
    """From the 1st of a month on, the month before is closed once (housekeeping calls this every few minutes)."""
    now = now or timezone.now()
    month = previous_month(timezone.localdate(now))
    if CdnPayout.objects.filter(month=month).exists():
        return []
    return close_month(month, now)


def approve(p, user, now=None):
    """Pay a payout the way its box's owner chose. → what happened, in words."""
    now = now or timezone.now()
    with transaction.atomic():
        p = CdnPayout.objects.select_for_update(of=('self',)).select_related('node__box__business').get(pk=p.pk)
        if p.status != 'pending' or p.fee <= 0:
            return 'Nothing to pay.'
        p.decided_by, p.decided_at = user, now
        node = p.node
        if p.method == 'credit':
            CdnNode.objects.filter(pk=node.pk).update(credit=F('credit') + p.fee)
            p.status, p.note = 'credited', 'Added to the box\'s TapTap credit.'
            p.save()
            return f'{p.fee} {p.currency} added to the box\'s TapTap credit.'
        business = node.box.business
        if business is not None and node.wave_number:
            from .market_wave import send_payout
            from .models_market import MarketPayout
            mp = MarketPayout.objects.create(business=business, mobile=node.wave_number, name=node.wave_name[:120],
                                             amount=p.fee, received=p.fee, currency=p.currency,
                                             reason='TapTap CDN')
            p.market_payout, p.status, p.note = mp, 'sent', f'Wave payout {mp.reference}'
            p.save()
            transaction.on_commit(lambda pk=mp.pk: send_payout(pk))
            return f'Sent by Wave to {node.wave_number}.'
        p.status = 'approved'
        p.note = (f'Pay {p.fee} {p.currency} by hand to {node.wave_number}' if node.wave_number else
                  'No Wave number on the box: ask the owner') + ', then mark it paid.'
        p.save()
        return p.note


def mark_paid(p, user, reference, now=None):
    now = now or timezone.now()
    if p.status not in ('approved', 'sent', 'failed'):
        return False
    p.status, p.reference, p.decided_by, p.decided_at = 'paid', (reference or '')[:120], user, now
    p.save(update_fields=['status', 'reference', 'decided_by', 'decided_at'])
    return True


def skip(p, user, why, now=None):
    if p.status != 'pending':
        return False
    p.status, p.note, p.decided_by, p.decided_at = 'skipped', (why or 'Not paid.')[:300], user, now or timezone.now()
    p.save(update_fields=['status', 'note', 'decided_by', 'decided_at'])
    return True


def recent(node, n=6):
    return [{'month': p.month.isoformat(), 'gb': str(p.gb), 'fee': str(p.fee), 'currency': p.currency,
             'status': p.get_status_display(), 'note': p.note} for p in node.payouts.all()[:n]]


def month_label(d):
    return date(d.year, d.month, 1).strftime('%B %Y')
