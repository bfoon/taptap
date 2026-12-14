"""EasyHotSpot fleet (core/ehs_fleet.py): every EasyHotSpot box that checks in — connected to an account or not —
with where it is (from its internet address), whether it works and whether it is up to date; and the help requests
people send from their boxes to TapTap support.
"""
from django.contrib.auth.models import User
from django.db import models


class EhsBox(models.Model):
    """One EasyHotSpot box, as it last checked in. It proves who it is with the Ed25519 key pinned at its first
    check-in (``pub``)."""
    VERDICTS = [('current', 'Up to date'), ('ready', 'Update downloaded'), ('installing', 'Updating now'),
                ('behind', 'Behind'), ('failed', 'Update failed'), ('off', 'Updates off'), ('unknown', 'Unknown')]
    appliance_id = models.CharField(max_length=32, unique=True)
    pub = models.CharField(max_length=64, help_text='The key the box signs with (pinned at its first check-in)')
    key_changed_at = models.DateTimeField(null=True, blank=True, help_text='The box came back with a new key (reinstalled)')
    name = models.CharField(max_length=120, blank=True)
    hostname = models.CharField(max_length=63, blank=True)
    owner_name = models.CharField(max_length=120, blank=True, help_text="The business name set on the box")
    router = models.ForeignKey('core.Router', null=True, blank=True, on_delete=models.SET_NULL, related_name='ehs_boxes')
    business = models.ForeignKey('core.Business', null=True, blank=True, on_delete=models.SET_NULL, related_name='ehs_boxes')
    private = models.BooleanField(default=False, help_text='The owner switched the check-in off: only help requests come')
    version = models.CharField(max_length=40, blank=True)
    commit = models.CharField(max_length=40, blank=True, db_index=True)
    update = models.JSONField(default=dict, blank=True, help_text="What the box says about its updates")
    verdict = models.CharField(max_length=12, choices=VERDICTS, default='unknown', db_index=True)
    stats = models.JSONField(default=dict, blank=True, help_text='uptime, load, memory, disk, links, sessions, …')
    ip = models.CharField(max_length=64, blank=True)
    geo_ip = models.CharField(max_length=64, blank=True, help_text='The address the location below is for')
    geo_lat = models.FloatField(null=True, blank=True)
    geo_lng = models.FloatField(null=True, blank=True)
    geo_city = models.CharField(max_length=120, blank=True)
    geo_region = models.CharField(max_length=120, blank=True)
    geo_country = models.CharField(max_length=80, blank=True)
    geo_cc = models.CharField(max_length=2, blank=True)
    geo_isp = models.CharField(max_length=160, blank=True)
    geo_source = models.CharField(max_length=20, blank=True, help_text='ipwho / maxmind / ipinfo / country')
    geo_at = models.DateTimeField(null=True, blank=True)
    pin_lat = models.FloatField(null=True, blank=True, help_text='Placed by hand by TapTap staff (wins over the address)')
    pin_lng = models.FloatField(null=True, blank=True)
    pin_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    pin_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True, help_text="TapTap staff's own note")
    wants_update_check = models.BooleanField(default=False, help_text='Ask the box to look for updates at its next check-in')
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(db_index=True)
    went_offline_at = models.DateTimeField(null=True, blank=True)
    checkins = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-last_seen']

    def __str__(self):
        return f'{self.name or self.hostname or self.appliance_id} ({self.appliance_id})'


class EhsBoxHelp(models.Model):
    """A help request someone wrote on a box (Help › Ask TapTap support). The box's own id keeps it once."""
    STATUS = [('new', 'New'), ('open', 'Answered — waiting for the box'), ('waiting', 'Box replied'), ('solved', 'Solved')]
    CATEGORIES = [('internet', 'Internet / WAN links'), ('vouchers', 'Vouchers & customers'), ('payments', 'Payments & sales'),
                  ('updates', 'Updates'), ('hardware', 'The box itself'), ('taptap', 'TapTap connection'),
                  ('other', 'Something else')]
    box = models.ForeignKey(EhsBox, on_delete=models.CASCADE, related_name='help_requests')
    box_ref = models.CharField(max_length=36, help_text="The request's id on the box")
    ref = models.CharField(max_length=12, unique=True)
    business = models.ForeignKey('core.Business', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    category = models.CharField(max_length=12, choices=CATEGORIES, default='other')
    urgent = models.BooleanField(default=False)
    message = models.TextField(max_length=4000)
    contact_name = models.CharField(max_length=120, blank=True)
    contact_phone = models.CharField(max_length=40, blank=True)
    contact_email = models.CharField(max_length=254, blank=True)
    sent_by = models.CharField(max_length=150, blank=True, help_text='Who was signed in on the box')
    page = models.CharField(max_length=300, blank=True)
    health = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default='new', db_index=True)
    assigned_to = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    asked_at = models.DateTimeField(help_text='When it was written on the box')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)
    solved_at = models.DateTimeField(null=True, blank=True)
    chat_thread = models.ForeignKey('core.ChatThread', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                    help_text="The business's support chat it was noted in (connected boxes)")

    class Meta:
        ordering = ['-updated_at']
        constraints = [models.UniqueConstraint(fields=['box', 'box_ref'], name='ehs_help_once_per_box')]

    def __str__(self):
        return f'{self.ref} · {self.message[:40]}'


class EhsBoxHelpMessage(models.Model):
    """One message of a help conversation. Support's messages go to the box until it confirms it got them."""
    help = models.ForeignKey(EhsBoxHelp, on_delete=models.CASCADE, related_name='messages')
    from_support = models.BooleanField(default=False)
    author = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    author_name = models.CharField(max_length=150, blank=True)
    box_ref = models.CharField(max_length=36, blank=True, help_text="The message's id on the box (the box's messages)")
    body = models.TextField(max_length=4000)
    delivered_at = models.DateTimeField(null=True, blank=True, help_text='The box confirmed it got it (support messages)')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['help', 'box_ref'], condition=~models.Q(box_ref=''),
                                               name='ehs_help_message_once')]
