"""Wi-Fi router lock for members (core/member_wifi_lock.py).

A member can be locked to the Wi-Fi router(s) they connect through: the router's MAC address, IP address
(an IP, a network such as 10.5.60.0/24 or a range 10.5.50.10-10.5.50.20), or both. Logins from anywhere else
are refused on the portal and disconnected by live sync — so a member's username and password are useless
to the friends they share them with.
"""
from django.conf import settings
from django.db import models


MATCH_CHOICES = [
    ('mac', 'MAC address (recommended)'),
    ('mac_ip', 'MAC and IP address'),
    ('ip', 'IP address only'),
]


class MemberWifiLock(models.Model):
    member = models.OneToOneField('core.Voucher', on_delete=models.CASCADE, related_name='wifi_lock')
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='member_wifi_locks')
    enabled = models.BooleanField(default=True)
    match = models.CharField(max_length=8, choices=MATCH_CHOICES, default='mac',
                             help_text='What a learned router is recognised by')
    learn = models.BooleanField(default=False, help_text='Lock to the next router(s) the member logs in from')
    max_places = models.PositiveSmallIntegerField(default=1, help_text='How many routers learning may add')
    from_plan = models.BooleanField(default=False, help_text='Made by the plan rule (lock new members to their first router)')
    refused = models.PositiveIntegerField(default=0, help_text='Logins from other places refused or disconnected')
    last_refused_at = models.DateTimeField(null=True, blank=True)
    last_refused_mac = models.CharField(max_length=17, blank=True)
    last_refused_ip = models.CharField(max_length=45, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'core'

    def __str__(self):
        return f'{self.member.code} Wi-Fi lock'


class MemberWifiPlace(models.Model):
    """One router a locked member may use. Every filled field must match."""
    lock = models.ForeignKey(MemberWifiLock, on_delete=models.CASCADE, related_name='places')
    label = models.CharField(max_length=60, blank=True)
    mac = models.CharField(max_length=17, blank=True)
    ip = models.CharField(max_length=64, blank=True, help_text='IP, network (a.b.c.0/24) or range (a.b.c.10-a.b.c.20)')
    learned = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_ok_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        app_label = 'core'
        ordering = ['created_at', 'pk']


class MemberWifiSighting(models.Model):
    """Where a member's sessions came from (MAC/IP the router saw) — to pick a router and to spot sharing."""
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='+')
    member = models.ForeignKey('core.Voucher', on_delete=models.CASCADE, related_name='wifi_sightings')
    router = models.ForeignKey('core.Router', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    mac = models.CharField(max_length=17)
    ip = models.CharField(max_length=45, blank=True)
    host = models.CharField(max_length=80, blank=True)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(db_index=True)
    seen = models.PositiveIntegerField(default=1)

    class Meta:
        app_label = 'core'
        constraints = [models.UniqueConstraint(fields=['member', 'mac'], name='member_wifi_sighting_once')]
        ordering = ['-last_seen']


class PlanWifiLock(models.Model):
    """Member Plan rule: lock every member of the plan to the first router(s) they log in from."""
    plan = models.OneToOneField('core.MemberPlan', on_delete=models.CASCADE, related_name='wifi_lock_rule')
    learn_first = models.BooleanField(default=False)
    match = models.CharField(max_length=8, choices=MATCH_CHOICES, default='mac')
    places = models.PositiveSmallIntegerField(default=1)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'core'
