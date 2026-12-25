"""EasyHotSpot appliances connected with a TapTap account (core/appliance.py).

An appliance has one hardware identity (``EHS-XXXX-XXXX-XXXX-XXXX``). It can be connected to exactly one
TapTap account at a time, as exactly one router. Moving it to another account needs the current owner's
approval by email, or the owner disconnecting it first.
"""
from django.contrib.auth.models import User
from django.db import models
from django.db.models import Q


class ApplianceClaim(models.Model):
    STATUS = [('active', 'Connected'), ('released', 'Released')]
    appliance_id = models.CharField(max_length=32, db_index=True)
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='appliance_claims')
    # Deleting the router in TapTap frees the appliance (its claim goes with it).
    router = models.ForeignKey('core.Router', on_delete=models.CASCADE, related_name='appliance_claims')
    claimed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    status = models.CharField(max_length=10, choices=STATUS, default='active', db_index=True)
    hostname = models.CharField(max_length=120, blank=True)
    version = models.CharField(max_length=40, blank=True)
    claimed_at = models.DateTimeField(auto_now_add=True)
    claimed_ip = models.CharField(max_length=64, blank=True)
    released_at = models.DateTimeField(null=True, blank=True)
    release_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-claimed_at']
        constraints = [models.UniqueConstraint(fields=['appliance_id'], condition=Q(status='active'),
                                               name='one_active_claim_per_appliance')]

    def __str__(self):
        return f'{self.appliance_id} → {self.router}'


class ApplianceEnrollment(models.Model):
    """A sign-in from an appliance waiting for its email code."""
    STATUS = [('pending', 'Waiting for the code'), ('done', 'Connected'), ('expired', 'Expired'), ('blocked', 'Too many tries')]
    challenge = models.CharField(max_length=48, unique=True)
    appliance_id = models.CharField(max_length=32, db_index=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    business = models.ForeignKey('core.Business', on_delete=models.CASCADE, related_name='+')
    email = models.EmailField()
    router_name = models.CharField(max_length=120, blank=True)
    hostname = models.CharField(max_length=120, blank=True)
    version = models.CharField(max_length=40, blank=True)
    ip_address = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ['-created_at']


class ApplianceReleaseRequest(models.Model):
    """Someone else wants the appliance: its current owner approves or denies by email."""
    STATUS = [('pending', 'Waiting for the owner'), ('approved', 'Approved'), ('denied', 'Denied'), ('expired', 'Expired'),
              ('cancelled', 'Cancelled')]
    claim = models.ForeignKey(ApplianceClaim, on_delete=models.CASCADE, related_name='release_requests')
    appliance_id = models.CharField(max_length=32, db_index=True)
    requester = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    requester_email = models.EmailField()
    requester_business = models.CharField(max_length=180, blank=True)
    note = models.CharField(max_length=300, blank=True)
    token_hash = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=10, choices=STATUS, default='pending', db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_ip = models.CharField(max_length=64, blank=True)
    ip_address = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ['-created_at']


class LinkRelayPair(models.Model):
    """EasyHotSpot Link relay: one UDP port pair per phone paired with an appliance (core/link_relay.py).

    The relay process (manage.py run_link_relay) opens the ports; it only copies WireGuard packets between
    the phone and the box and cannot read them."""
    router = models.ForeignKey('core.Router', on_delete=models.CASCADE, related_name='link_relay_pairs')
    device = models.CharField(max_length=64, help_text="The box's name for the phone (phone-<id>)")
    phone_port = models.PositiveIntegerField(unique=True)
    box_port = models.PositiveIntegerField(unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    refreshed_at = models.DateTimeField(auto_now=True)
    last_traffic_at = models.DateTimeField(null=True, blank=True)
    bytes_to_box = models.BigIntegerField(default=0)
    bytes_to_phone = models.BigIntegerField(default=0)
    phone_seen = models.CharField(max_length=64, blank=True, help_text='Address the phone last sent from')
    box_seen = models.CharField(max_length=64, blank=True, help_text='Address the box last sent from')
    dropped = models.BigIntegerField(default=0, help_text='Packets refused: not WireGuard, or over the speed limit')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['router', 'device'], name='one_relay_pair_per_phone')]

    def __str__(self):
        return f'{self.router} · {self.device} · udp/{self.phone_port}'


class LinkRelayStatus(models.Model):
    """One row: what the relay process last reported (it writes every 5 seconds)."""
    started_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    ports = models.CharField(max_length=20, blank=True)
    kbps = models.PositiveIntegerField(default=0)
    pairs_open = models.PositiveIntegerField(default=0)
    bind_errors = models.JSONField(default=list, blank=True)
    bytes_total = models.BigIntegerField(default=0)
    dropped_total = models.BigIntegerField(default=0)

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(pk=1)[0]

    def __str__(self):
        return f'Link relay · {self.heartbeat_at}'


# ─────────────────────────── EHS Social relay (core/social_relay.py) ───────────────────────────
class SocialRelayNode(models.Model):
    """An EasyHotSpot box taking part in an EHS Social network, as it last checked in through TapTap.

    `node` is the box's ledger key; the box proves it holds the key on every check-in."""
    node = models.CharField(max_length=64, unique=True)
    router = models.ForeignKey('core.Router', on_delete=models.CASCADE, related_name='social_nodes')
    chain = models.CharField(max_length=64, db_index=True, help_text='Hash of the network\'s block 0')
    network = models.CharField(max_length=80, blank=True)
    name = models.CharField(max_length=80, blank=True)
    height = models.BigIntegerField(default=0)
    td = models.BigIntegerField(default=0, help_text='Weight of the box\'s chain (the heaviest chain wins)')
    head = models.CharField(max_length=64, blank=True)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(db_index=True)

    def __str__(self):
        return f'{self.name or self.node[:12]} · {self.network} · block {self.height}'


class SocialRelayBlock(models.Model):
    """A ledger block a box handed in. Hash and signature are checked on arrival; the boxes check the rest."""
    chain = models.CharField(max_length=64)
    hash = models.CharField(max_length=64)
    height = models.BigIntegerField()
    prev = models.CharField(max_length=64)
    body = models.TextField()
    router = models.ForeignKey('core.Router', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['chain', 'hash'], name='social_relay_block_once')]
        indexes = [models.Index(fields=['chain', 'height'], name='social_relay_block_h')]


class SocialRelayTx(models.Model):
    """A signed transaction passed from one box to the others of its network (kept a day)."""
    chain = models.CharField(max_length=64)
    hash = models.CharField(max_length=64)
    node = models.CharField(max_length=64, help_text='The box that handed it in')
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['chain', 'hash'], name='social_relay_tx_once')]
        indexes = [models.Index(fields=['chain', 'id'], name='social_relay_tx_feed')]


class AppRelaySite(models.Model):
    """A web app of an EasyHotSpot box that its owner made public (core/app_relay.py). The box holds the switch; TapTap
    staff can block one here, and the relay then drops its visitors within seconds."""
    router = models.ForeignKey('core.Router', on_delete=models.CASCADE, related_name='app_relay_sites')
    app = models.CharField(max_length=40)
    title = models.CharField(max_length=80, blank=True)
    slug = models.CharField(max_length=60, unique=True, help_text='The first part of its address')
    mode = models.CharField(max_length=6, default='site', help_text='site: the whole app; api: only /_ehs/')
    port = models.PositiveIntegerField(null=True, blank=True, unique=True, help_text='Its own port, where there is no apps domain')
    public = models.BooleanField(default=True)
    blocked = models.BooleanField(default=False)
    blocked_why = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_visit_at = models.DateTimeField(null=True, blank=True)
    visits = models.BigIntegerField(default=0)
    bytes_in = models.BigIntegerField(default=0)
    bytes_out = models.BigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['router', 'app'], name='one_app_relay_site_per_app')]

    def __str__(self):
        return self.slug
