"""TapTap's Wave for every business, who gets the money, the ready-voucher pool for online sales, hotspot leases.

* ``PlatformWave``  — the platform's own Wave Business API (one row): checkout and payout keys, currency, TapTap's fee,
  the business whose money simply stays in TapTap's Wave account. Edited on Platform › Wave (core/wave_pay.py).
* ``PayoutNumber``  — the Wave number(s) a business is paid out to, at most two, each with its share in %.
* ``PoolTicket``    — a voucher made ahead for online sales and already on the router, not yet a Voucher: invisible in
  every list, count and report until a payment takes it (core/online_pool.py).
* ``LeaseListing`` / ``HotspotLease`` — a whole hotspot leased for a period on TapTap Market: during the lease every
  online payment made on it goes to the lessee (core/market_lease.py).
"""
import secrets

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


def _code(prefix, n=8):
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    return prefix + ''.join(secrets.choice(alphabet) for _ in range(n))


def lease_listing_code():
    return _code('HSL-', 6)


def lease_reference():
    return _code('MKT-L', 8)       # MKT-: TapTap's Wave webhook hands it to the Market (core/market_owner.py)


class PlatformWave(models.Model):
    api_key = models.TextField(blank=True, help_text='Encrypted. Checkout key (scope: checkout)')
    webhook_secret = models.TextField(blank=True, help_text='Encrypted')
    signing_secret = models.TextField(blank=True, help_text='Encrypted (optional request signing)')
    payout_key = models.TextField(blank=True, help_text='Encrypted. Payout key (scope: payout); blank = the checkout key')
    payout_signing_secret = models.TextField(blank=True, help_text='Encrypted (optional)')
    currency = models.CharField(max_length=3, blank=True, help_text='ISO currency of the Wave account, e.g. GMD')
    restrict_payer = models.BooleanField(default=False, help_text="Only the customer's own number may pay")
    fee_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0, help_text="TapTap's share kept from each payout")
    payouts_on = models.BooleanField(default=True, help_text='Pay every business out automatically after each online sale')
    house_business = models.ForeignKey('core.Business', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                       help_text="Your own business: its money stays in this Wave account (no payout)")
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    def __str__(self):
        return 'TapTap Wave'


class PayoutNumber(models.Model):
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='payout_numbers')
    number = models.CharField(max_length=20, help_text='Full international number, e.g. +2207001234')
    name = models.CharField(max_length=120, blank=True, help_text='Name on the Wave account')
    percent = models.PositiveSmallIntegerField(default=100)
    position = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['position', 'pk']

    def __str__(self):
        return f'{self.business} {self.number} {self.percent}%'

    @property
    def masked(self):
        n = self.number
        return n[:4] + '•' * max(0, len(n) - 7) + n[-3:] if len(n) > 7 else n


class PoolTicket(models.Model):
    STATES = [('new', 'Made, not on the router yet'), ('sending', 'On its way to the router'), ('ready', 'On the router')]
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='+')
    router = models.ForeignKey('core.Router', on_delete=models.CASCADE, related_name='+')
    # SET_NULL: a deleted plan leaves its tickets for core/online_pool.py to take off the router (never orphaned there)
    plan = models.ForeignKey('core.VoucherPlan', on_delete=models.SET_NULL, null=True, related_name='+')
    code = models.CharField(max_length=40, unique=True)
    profile = models.CharField(max_length=120, blank=True, help_text='Hotspot profile it was sent with')
    limit = models.CharField(max_length=40, blank=True, help_text='limit-uptime it was sent with')
    state = models.CharField(max_length=10, choices=STATES, default='new')
    mikrotik_id = models.CharField(max_length=40, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=['router', 'plan', 'state', 'created_at'], name='pool_take')]

    def __str__(self):
        return f'{self.code} ({self.state})'


class LeaseListing(models.Model):
    STATUS = [('open', 'On the market'), ('leased', 'Leased'), ('withdrawn', 'Withdrawn')]
    code = models.CharField(max_length=20, unique=True, default=lease_listing_code, editable=False)
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='lease_listings')
    router = models.ForeignKey('core.Router', on_delete=models.CASCADE, related_name='lease_listings')
    days = models.PositiveSmallIntegerField(default=30, help_text='Length of one period')
    price = models.DecimalField(max_digits=12, decimal_places=2, help_text='Price of one period')
    max_periods = models.PositiveSmallIntegerField(default=1)
    title = models.CharField(max_length=120, blank=True)
    area = models.CharField(max_length=80)
    pitch = models.CharField(max_length=400, blank=True)
    show_name = models.BooleanField(default=False)
    status = models.CharField(max_length=12, choices=STATUS, default='open', db_index=True)
    views = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.code} {self.router}'


class HotspotLease(models.Model):
    STATUS = [('awaiting_payment', 'Waiting for payment'), ('claimed', 'Paid — waiting for the owner'), ('active', 'Leased'),
              ('ended', 'Ended'), ('cancelled', 'Cancelled'), ('rejected', 'Payment not received')]
    OPEN = ('awaiting_payment', 'claimed')
    reference = models.CharField(max_length=24, unique=True, default=lease_reference, editable=False)
    listing = models.ForeignKey(LeaseListing, on_delete=models.CASCADE, related_name='leases')
    seller = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='hotspots_leased_out')
    lessee = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='hotspots_leased')
    router = models.ForeignKey('core.Router', on_delete=models.CASCADE, related_name='leases')
    periods = models.PositiveSmallIntegerField(default=1)
    days = models.PositiveSmallIntegerField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=8, blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default='awaiting_payment', db_index=True)
    route = models.CharField(max_length=10, blank=True, help_text='own / platform (Wave API) or confirm')
    paid_with = models.CharField(max_length=20, blank=True)
    payment_ref = models.CharField(max_length=80, blank=True)
    provider_session_id = models.CharField(max_length=120, blank=True)
    provider_payload = models.JSONField(default=dict, blank=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True, db_index=True)
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    claimed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.reference} {self.status}'

    @property
    def business(self):
        """The business paid for the lease (the hotspot's owner) — what payment adapters expect."""
        return self.seller

    @property
    def customer_phone(self):
        return ''
