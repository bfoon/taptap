"""Home + Roam family plans (core/family_roam.py).

A Member Plan can carry a roaming data allowance: MB the family may use anywhere your Wi-Fi reaches. Data used
through the member's own Wi-Fi router (their Wi-Fi router lock, core/member_wifi_lock.py) is home and never counts.
When the roaming data is used up, devices away from home stop (they buy a voucher like everybody else) and the
home share of the plan's devices keeps working — at home only.
"""
from django.conf import settings
from django.db import models


PERIODS = [
    ('plan', 'Each paid period'),
    ('month', 'Calendar month'),
    ('week', 'Week (Monday to Sunday)'),
    ('day', 'Day'),
]


class PlanRoamRule(models.Model):
    """Member Plan rule: how much roaming data the family gets, and what happens when it is used up."""
    plan = models.OneToOneField('core.MemberPlan', on_delete=models.CASCADE, related_name='roam_rule')
    enabled = models.BooleanField(default=True)
    roam_mb = models.PositiveIntegerField(default=1024, help_text='MB the family may use away from home in each period')
    period = models.CharField(max_length=8, choices=PERIODS, default='plan')
    home_share = models.PositiveSmallIntegerField(
        default=50, help_text="% of the plan's devices that keep working at home once the roaming data is used up")
    away_at_once = models.PositiveSmallIntegerField(
        default=0, help_text='Devices online away from home at the same time (0 = no limit)')
    warn_at = models.PositiveSmallIntegerField(default=80, help_text='% of the roaming data at which the member is told')
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'core'

    def __str__(self):
        return f'{self.plan} · {self.roam_mb} MB roaming'


class MemberRoamUsage(models.Model):
    """Data one member used at home and away in one period, plus roaming data added (top-ups)."""
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='+')
    member = models.ForeignKey('core.Voucher', on_delete=models.CASCADE, related_name='roam_usage')
    period_key = models.CharField(max_length=24)
    period_start = models.DateTimeField()
    away_bytes = models.BigIntegerField(default=0)
    home_bytes = models.BigIntegerField(default=0)
    topup_mb = models.PositiveIntegerField(default=0)
    used_up_at = models.DateTimeField(null=True, blank=True)
    warned_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'core'
        constraints = [models.UniqueConstraint(fields=['member', 'period_key'], name='member_roam_usage_once')]
        ordering = ['-period_start']


class MemberRoamSetting(models.Model):
    """Per member: which device slots stay on at home once the roaming data is used up (empty = automatic)."""
    member = models.OneToOneField('core.Voucher', on_delete=models.CASCADE, related_name='roam_setting')
    home_slots = models.JSONField(default=list, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'core'
