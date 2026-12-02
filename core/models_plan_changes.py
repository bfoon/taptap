"""What changed on a voucher plan, who changed it, and how its routers took it (core/plan_edit.py)."""
from django.conf import settings
from django.db import models


class PlanChange(models.Model):
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='plan_changes')
    plan = models.ForeignKey('core.VoucherPlan', on_delete=models.CASCADE, related_name='changes')
    # Only the fields that changed: {"price": ["120.00", "150.00"], "max_devices": [1, 2], ...}
    fields = models.JSONField(default=dict, blank=True)
    # The choices made when saving ({"reprice_unsold": true, "retime_unused": false}) and what they did.
    options = models.JSONField(default=dict, blank=True)
    summary = models.JSONField(default=list, blank=True)
    # The router side: {"profile": ..., "shared": 2, "rate": "5M/5M", "routers": [{"id", "name", "state", "text"}]}
    rollout = models.JSONField(default=dict, blank=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    changed_by_label = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['plan', '-created_at'], name='planchange_plan_idx')]

    def __str__(self):
        return f'{self.plan_id}: {", ".join(self.fields)}'
