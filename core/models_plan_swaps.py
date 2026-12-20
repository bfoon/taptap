"""A change of plan for a batch or for single vouchers (core/plan_swap.py): what each voucher was before, so it can
be undone for the vouchers nothing changed since."""
from django.conf import settings
from django.db import models


class PlanSwap(models.Model):
    IN_USE = [('stay', 'Left on their plan'), ('keep', 'Moved, time left kept'), ('fresh', 'Moved, new plan from first login')]
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='plan_swaps')
    batch = models.ForeignKey('core.VoucherBatch', on_delete=models.SET_NULL, null=True, blank=True, related_name='plan_swaps')
    voucher = models.ForeignKey('core.Voucher', on_delete=models.SET_NULL, null=True, blank=True, related_name='plan_swaps',
                                help_text='Set when one voucher changed plan (its own page)')
    to_plan = models.ForeignKey('core.VoucherPlan', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    from_name = models.CharField(max_length=255, blank=True)
    to_name = models.CharField(max_length=120)
    in_use = models.CharField(max_length=6, choices=IN_USE, default='stay')
    reprice = models.BooleanField(default=True, help_text="Vouchers not sold yet took the new plan's price")
    counts = models.JSONField(default=dict, blank=True)
    before = models.JSONField(default=dict, blank=True, help_text='voucher id → what it was (plan, price, length, end)')
    batch_before = models.JSONField(default=dict, blank=True)
    routers = models.JSONField(default=list, blank=True, help_text='What each router was sent')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_by_label = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    undone_at = models.DateTimeField(null=True, blank=True)
    undone_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['batch', '-created_at'], name='planswap_batch_idx')]

    def __str__(self):
        return f'{self.from_name or "…"} → {self.to_name}'

    @property
    def moved(self):
        return int((self.counts or {}).get('moved') or 0)
