"""TapTap CDN (core/cdn.py): EasyHotSpot boxes that lend disk space and quiet hours become the last mile of a content
network TapTap runs — they keep files encrypted, fill each other, serve their own customers, and are paid by tier for
what they delivered."""
import os
from decimal import Decimal

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from .models_fleet import EhsBox


def cdn_storage():
    """TapTap's own CDN files and release archives: a folder every container shares (docker-compose: cdn_files)."""
    return FileSystemStorage(location=os.getenv('CDN_FILES_DIR') or str(settings.BASE_DIR / 'cdn_files'))


def default_tiers():
    return [{'gb': 10, 'fee': 250}, {'gb': 50, 'fee': 750}, {'gb': 200, 'fee': 1500}, {'gb': 500, 'fee': 3000}]


class CdnSettings(models.Model):
    """One row: how boxes are paid and TapTap's CDN signing key."""
    tiers = models.JSONField(default=default_tiers, help_text='[{"gb": delivered at least, "fee": per month}] — the '
                                                                'highest tier reached is paid')
    currency = models.CharField(max_length=3, default='GMD')
    availability = models.PositiveSmallIntegerField(default=90, help_text='% of the month a box must be there to be paid')
    min_space_gb = models.PositiveIntegerField(default=20, help_text='Space a box must lend to be paid')
    customer_cap = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('1.10'),
                                       help_text='A customer download counts at most this many times the file')
    pay_on = models.BooleanField(default=True, help_text='Boxes are paid for what they deliver. Off: every month is '
                                                         'still counted (and can be paid later), nothing is paid')
    pay_from = models.DateField(null=True, blank=True, help_text='Months before this one are counted, not paid '
                                                                 '(a free start)')
    unpaid_note = models.CharField(max_length=200, blank=True, help_text='What boxes read while they are not paid')
    sign_key = models.TextField(blank=True, help_text='Ed25519 private key, encrypted')
    pub = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class CdnProvider(models.Model):
    """Another CDN TapTap works with: a *mirror* keeps TapTap's files and is a source when no box has them; a
    *publisher* puts its own content on the boxes through the partner API and pays per GB delivered."""
    ROLES = [('mirror', 'Mirror — keeps our files, used when no box has them'),
             ('publisher', 'Publisher — its content on the boxes, pays per GB delivered')]
    name = models.CharField(max_length=120)
    role = models.CharField(max_length=10, choices=ROLES, default='publisher')
    url_template = models.CharField(max_length=500, blank=True,
                                    help_text='Mirror: where a file is, e.g. https://ours.b-cdn.net/{oid}/{name}')
    cost_per_gb = models.DecimalField(max_digits=10, decimal_places=4, default=0, help_text='What a GB from it costs us')
    price_per_gb = models.DecimalField(max_digits=10, decimal_places=4, default=0, help_text='What a publisher pays per GB')
    currency = models.CharField(max_length=3, default='GMD')
    api_key_hash = models.CharField(max_length=64, blank=True, db_index=True)
    api_key_hint = models.CharField(max_length=12, blank=True)
    contact = models.CharField(max_length=200, blank=True)
    regions = models.JSONField(default=list, blank=True, help_text='Country codes; empty = everywhere')
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class CdnObject(models.Model):
    """One file in the CDN. Its fingerprint (sizes and sha256 of every piece, plain and encrypted) is taken by TapTap
    from the origin itself — the company's file — before any box keeps or serves it."""
    KINDS = [('taptap', "TapTap's file"), ('release', 'EasyHotSpot release'), ('app', 'App'),
             ('partner', 'Partner content'), ('public', 'Public update file')]
    STATUS = [('new', 'Waiting for its fingerprint'), ('ready', 'Ready'), ('failed', 'Could not be fingerprinted'),
              ('retired', 'Retired')]
    oid = models.CharField(max_length=64, blank=True, db_index=True, help_text='sha256 of the whole file')
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=8, choices=KINDS, default='taptap', db_index=True)
    family = models.CharField(max_length=200, blank=True, db_index=True, help_text='Newer versions replace older ones')
    version = models.CharField(max_length=80, blank=True)
    size = models.BigIntegerField(default=0)
    chunk = models.PositiveIntegerField(default=1 << 20)
    plain = models.TextField(blank=True)
    cipher = models.TextField(blank=True)
    key = models.TextField(blank=True, help_text="The file's own key, encrypted")
    salt = models.CharField(max_length=16, blank=True)
    origin = models.URLField(max_length=1000, blank=True, help_text='Where the company serves it')
    file = models.FileField(upload_to='cdn/', storage=cdn_storage, blank=True, max_length=300)
    content_type = models.CharField(max_length=120, blank=True)
    meta = models.JSONField(default=dict, blank=True, help_text='Public update files: key, host, path, etag …')
    provider = models.ForeignKey(CdnProvider, null=True, blank=True, on_delete=models.SET_NULL, related_name='files')
    priority = models.PositiveSmallIntegerField(default=50, help_text='100 = every participating box keeps it')
    regions = models.JSONField(default=list, blank=True, help_text='Country codes; empty = everywhere')
    status = models.CharField(max_length=8, choices=STATUS, default='new', db_index=True)
    error = models.CharField(max_length=300, blank=True)
    requests = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    ready_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} ({self.get_kind_display()})'


class CdnNode(models.Model):
    """A box in the CDN: what it lends and how it can be reached, as it said at its last sync."""
    PAYOUT = [('wave', 'Wave'), ('credit', 'TapTap credit (pays its modules first)')]
    PAY_MODE = [('auto', 'As the platform'), ('on', 'Always paid'), ('off', 'Never paid')]
    box = models.OneToOneField(EhsBox, on_delete=models.CASCADE, related_name='cdn')
    pay_mode = models.CharField(max_length=4, choices=PAY_MODE, default='auto',
                                help_text="Paid as the platform says, always (even while payments are off), or never "
                                          "(TapTap's own and test boxes)")
    bonus_pct = models.SmallIntegerField(default=0, help_text='Added to its tier fee, %: a box where TapTap needs one')
    pay_note = models.CharField(max_length=200, blank=True, help_text='Why — its owner reads it')
    disks = models.JSONField(default=list, blank=True, help_text='The disks it lends, as it said')
    on = models.BooleanField(default=False)
    space_gb = models.PositiveIntegerField(default=0)
    used_bytes = models.BigIntegerField(default=0)
    free_bytes = models.BigIntegerField(default=0)
    port = models.PositiveIntegerField(default=7480)
    reachable = models.BooleanField(default=False, help_text='Other boxes can reach it from the internet')
    reach_how = models.CharField(max_length=20, blank=True)
    probe_ok = models.BooleanField(null=True, blank=True, help_text='TapTap reached its port itself (empty: not tried)')
    probed_at = models.DateTimeField(null=True, blank=True)
    public_ip = models.CharField(max_length=64, blank=True)
    serve_url = models.CharField(max_length=200, blank=True, help_text='How its own customers reach it')
    peers = models.BooleanField(default=True, help_text='It fills other boxes')
    quiet = models.BooleanField(default=False)
    busy = models.PositiveSmallIntegerField(default=0)
    fill_mbps = models.PositiveIntegerField(default=0)
    serve_mbps = models.PositiveIntegerField(default=0)
    serving = models.PositiveSmallIntegerField(default=0, help_text='Fills it was serving at the last sync')
    payout = models.CharField(max_length=6, choices=PAYOUT, default='credit')
    wave_number = models.CharField(max_length=20, blank=True)
    wave_name = models.CharField(max_length=120, blank=True)
    credit = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    version = models.CharField(max_length=40, blank=True)
    joined_at = models.DateTimeField(null=True, blank=True)
    last_sync = models.DateTimeField(null=True, blank=True, db_index=True)
    syncs = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-last_sync']

    def __str__(self):
        return str(self.box)


class CdnReplica(models.Model):
    STATES = [('filling', 'Filling'), ('ready', 'Ready'), ('dropped', 'Dropped')]
    node = models.ForeignKey(CdnNode, on_delete=models.CASCADE, related_name='replicas')
    obj = models.ForeignKey(CdnObject, on_delete=models.CASCADE, related_name='replicas')
    state = models.CharField(max_length=8, choices=STATES, default='filling', db_index=True)
    have = models.PositiveIntegerField(default=0, help_text='Pieces it has')
    started_at = models.DateTimeField(null=True, blank=True, help_text='When it was told to fetch it')
    updated_at = models.DateTimeField(auto_now=True)
    ready_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['node', 'obj'], name='cdn_replica_once')]


class CdnPath(models.Model):
    """How fast one box fills another (what boxes measured, newest counts most)."""
    src = models.ForeignKey(CdnNode, on_delete=models.CASCADE, related_name='paths_out')
    dst = models.ForeignKey(CdnNode, on_delete=models.CASCADE, related_name='paths_in')
    mbps = models.FloatField(default=0)
    samples = models.PositiveIntegerField(default=0)
    fails = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['src', 'dst'], name='cdn_path_once')]


class CdnTicket(models.Model):
    """What TapTap allowed: a box to serve a customer it routed there (kind serve), or to fill another box (fill).
    Only deliveries TapTap routed are paid — a box can't make tickets up."""
    KINDS = [('serve', 'Customer'), ('fill', 'Box to box'), ('origin', 'From the origin')]
    tid = models.CharField(max_length=24, unique=True)
    kind = models.CharField(max_length=6, choices=KINDS)
    obj = models.ForeignKey(CdnObject, on_delete=models.CASCADE, related_name='tickets')
    node = models.ForeignKey(CdnNode, null=True, blank=True, on_delete=models.CASCADE, related_name='tickets',
                             help_text='The box that delivers')
    to_node = models.ForeignKey(CdnNode, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    ip = models.CharField(max_length=64, blank=True)
    bytes = models.BigIntegerField(default=0, help_text='Counted for the box')
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    counted_at = models.DateTimeField(null=True, blank=True)


class CdnDay(models.Model):
    node = models.ForeignKey(CdnNode, on_delete=models.CASCADE, related_name='days')
    day = models.DateField(db_index=True)
    syncs = models.PositiveIntegerField(default=0)
    customer_bytes = models.BigIntegerField(default=0)
    peer_bytes = models.BigIntegerField(default=0, help_text='Sent to other boxes (their signed receipts)')
    fill_bytes = models.BigIntegerField(default=0, help_text='Received')
    partner_bytes = models.BigIntegerField(default=0, help_text='Of the delivered: partner content')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['node', 'day'], name='cdn_day_once')]


class CdnPayout(models.Model):
    STATUS = [('pending', 'To approve'), ('approved', 'Approved — to pay by hand'), ('sent', 'Sent by Wave'),
              ('paid', 'Paid'), ('credited', 'Added to TapTap credit'), ('skipped', 'Not paid'), ('failed', 'Failed'),
              ('unpaid', 'Counted, not paid — payments off')]
    node = models.ForeignKey(CdnNode, on_delete=models.CASCADE, related_name='payouts')
    month = models.DateField(help_text='First day of the month')
    gb = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tier_gb = models.PositiveIntegerField(default=0)
    fee = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default='GMD')
    availability = models.PositiveSmallIntegerField(default=0)
    method = models.CharField(max_length=6, default='credit')
    status = models.CharField(max_length=10, choices=STATUS, default='pending', db_index=True)
    reference = models.CharField(max_length=120, blank=True)
    note = models.CharField(max_length=300, blank=True)
    market_payout = models.ForeignKey('core.MarketPayout', null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name='+')
    decided_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-month', '-fee']
        constraints = [models.UniqueConstraint(fields=['node', 'month'], name='cdn_payout_once')]


class CdnCandidate(models.Model):
    """A public update file (Windows, Android, Apple, games) a box's update cache holds whole. TapTap downloads it from
    the vendor itself: only a file that is byte for byte the vendor's goes to other boxes."""
    STATUS = [('new', 'To check'), ('verified', 'Same as the vendor'), ('mismatch', 'Not the same as the vendor'),
              ('failed', 'Could not be checked')]
    sha256 = models.CharField(max_length=64, db_index=True)
    key = models.CharField(max_length=500)
    host = models.CharField(max_length=200)
    path = models.CharField(max_length=1000)
    size = models.BigIntegerField()
    etag = models.CharField(max_length=200, blank=True)
    last_modified = models.CharField(max_length=80, blank=True)
    content_type = models.CharField(max_length=120, blank=True)
    plain = models.TextField(blank=True)
    reporters = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=8, choices=STATUS, default='new', db_index=True)
    error = models.CharField(max_length=300, blank=True)
    obj = models.ForeignKey(CdnObject, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['sha256', 'key'], name='cdn_candidate_once')]


def site_url():
    return (getattr(settings, 'SITE_URL', '') or '').rstrip('/')
