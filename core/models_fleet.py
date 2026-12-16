"""EasyHotSpot fleet (core/ehs_fleet.py): every EasyHotSpot box that checks in — connected to an account or not —
with where it is (from its internet address), whether it works and whether it is up to date; and the help requests
people send from their boxes to TapTap support.
"""
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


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
    RINGS = [('test', 'Test box — gets approved updates first'), ('early', 'Early — always with the early boxes'),
             ('normal', 'Normal')]
    ring = models.CharField(max_length=8, choices=RINGS, default='normal', help_text='Who gets an approved update first')
    module_overrides = models.JSONField(default=dict, blank=True,
                                        help_text='TapTap switches for this box: {module key: "free" | "off"}')
    modules_on = models.JSONField(default=list, blank=True, help_text='The modules switched on, as the box last said')
    first_used = models.JSONField(default=dict, blank=True,
                                  help_text='{module key: when TapTap first saw it on} — for modules made paid later')
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(db_index=True)
    went_offline_at = models.DateTimeField(null=True, blank=True)
    checkins = models.PositiveIntegerField(default=0)
    packages = models.JSONField(default=dict, blank=True,
                                help_text="The box's package report: what would not install and why (core/ehs_hotfix.py)")
    packages_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-last_seen']

    def __str__(self):
        return f'{self.name or self.hostname or self.appliance_id} ({self.appliance_id})'


class EhsBoxIncident(models.Model):
    """Something a box went through: its admin pages did not answer (its web guardian found why and repaired it, or
    could not), or it froze (its health watch). Sent with the check-in."""
    KINDS = [('web', 'Admin pages'), ('hardware', 'Freeze / hardware')]
    STATES = [('open', 'Being repaired'), ('fixed', 'Put right')]
    box = models.ForeignKey(EhsBox, on_delete=models.CASCADE, related_name='incidents')
    ref = models.CharField(max_length=40, help_text="Its id on the box")
    kind = models.CharField(max_length=10, choices=KINDS, default='web')
    state = models.CharField(max_length=6, choices=STATES, default='open', db_index=True)
    stuck = models.BooleanField(default=False, help_text='The box could not repair it by itself')
    title = models.CharField(max_length=200)
    cause = models.CharField(max_length=300, blank=True)
    hw = models.CharField(max_length=12, blank=True, help_text='lockup, stall, io, disk, oom, protect, …')
    steps = models.JSONField(default=list, blank=True, help_text='What the box did, in order')
    log = models.TextField(blank=True, help_text='The last lines of the log that told why')
    started_at = models.DateTimeField(db_index=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    first_seen = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-started_at']
        constraints = [models.UniqueConstraint(fields=['box', 'ref'], name='ehs_incident_box_ref')]

    def __str__(self):
        return f'{self.box_id}: {self.title}'

    @property
    def minutes(self):
        end = self.ended_at or timezone.now()
        return max(0, int((end - self.started_at).total_seconds() // 60))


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


class EhsModule(models.Model):
    """One module of the EasyHotSpot box as TapTap offers it (core/ehs_store.py). Boxes tell TapTap which modules they
    have; the platform decides: included in every box, paid (monthly / yearly), or not offered — and what an unpaid
    paid module still does: nothing (locked), or everything on the box but nothing through TapTap (the relay)."""
    ACCESS = [('included', 'Included — free on every box'), ('paid', 'Paid — needs a subscription'),
              ('off', 'Not offered — boxes cannot use it')]
    UNPAID = [('lock', 'Locked until it is paid'), ('local', 'Works on the box; the TapTap relay only when paid')]
    KINDS = [('module', 'Module'), ('shell', 'Terminal level')]
    key = models.CharField(max_length=32, unique=True)
    label = models.CharField(max_length=120, blank=True)
    icon = models.CharField(max_length=40, blank=True)
    description = models.TextField(blank=True, max_length=2000)
    kind = models.CharField(max_length=8, choices=KINDS, default='module')
    access = models.CharField(max_length=10, choices=ACCESS, default='included')
    default_on = models.BooleanField(null=True, blank=True,
                                     help_text='Switched on by itself on boxes that never chose (empty: the box decides)')
    unpaid = models.CharField(max_length=6, choices=UNPAID, default='lock')
    uses_relay = models.BooleanField(default=False, help_text='Reaches other places through the TapTap relay')
    monthly = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    yearly = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, default='GMD')
    country_prices = models.JSONField(default=dict, blank=True,
                                      help_text='{"SN": {"monthly": "5000", "yearly": "50000", "currency": "XOF"}}')
    trial_days = models.PositiveSmallIntegerField(default=0, help_text='A free try, once per box (0 = none)')
    grace_days = models.PositiveSmallIntegerField(default=7, help_text='Days it keeps working after the subscription ends')
    paid_since = models.DateTimeField(null=True, blank=True, help_text='When it became paid')
    free_until = models.DateTimeField(null=True, blank=True,
                                      help_text='Boxes that used it before it became paid keep it free until then')
    pitch = models.CharField(max_length=300, blank=True, help_text='One line for box owners: what they get')
    position = models.PositiveSmallIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['position', 'label', 'key']

    def __str__(self):
        return self.label or self.key


class EhsModuleOrder(models.Model):
    """A box owner's order for a module — a month or a year, a free trial, or a gift from TapTap. Wave orders are
    confirmed by Wave's signed webhook; QMoney, Afrimoney, cash or bank by TapTap staff with the transaction id the owner
    gave. A paid order extends the box's subscription: from the end of the one running, or from when it is confirmed."""
    STATUS = [('pending', 'Waiting for payment'), ('paid', 'Paid'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled')]
    PERIODS = [('month', '1 month'), ('year', '1 year'), ('trial', 'Free trial'), ('gift', 'Given by TapTap')]
    METHODS = [('wave', 'Wave'), ('qmoney', 'QMoney'), ('afrimoney', 'Afrimoney'), ('cash', 'Cash'),
               ('bank', 'Bank transfer'), ('other', 'Other'), ('taptap', 'TapTap'), ('cdn', 'TapTap CDN credit')]
    ref = models.CharField(max_length=16, unique=True)
    box = models.ForeignKey(EhsBox, on_delete=models.CASCADE, related_name='module_orders')
    module = models.ForeignKey(EhsModule, on_delete=models.PROTECT, related_name='orders')
    box_ref = models.CharField(max_length=36, blank=True, help_text="The order's id on the box")
    period = models.CharField(max_length=6, choices=PERIODS, default='month')
    days = models.PositiveSmallIntegerField(default=30)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default='GMD')
    method = models.CharField(max_length=10, choices=METHODS, default='wave')
    reference = models.CharField(max_length=120, blank=True, help_text='The transaction id the owner gave')
    payer_phone = models.CharField(max_length=40, blank=True)
    by = models.CharField(max_length=150, blank=True, help_text='Who ordered it on the box')
    status = models.CharField(max_length=10, choices=STATUS, default='pending', db_index=True)
    wave_session = models.CharField(max_length=120, blank=True)
    pay_url = models.URLField(max_length=500, blank=True)
    wave_txn = models.CharField(max_length=120, blank=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    confirmed_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True, help_text='Why it was rejected, or a word from TapTap')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['box', 'box_ref'], condition=~models.Q(box_ref=''),
                                               name='ehs_order_once_per_box')]

    def __str__(self):
        return f'{self.ref} · {self.module_id} · {self.get_status_display()}'


class EhsRelease(models.Model):
    """One commit of EasyHotSpot. Boxes install only what TapTap approved — first the test boxes, then the early ones,
    then every box — and a rollout pauses by itself when boxes report failed installs."""
    KINDS = [('hotfix', 'Hotfix'), ('security', 'Security fix'), ('update', 'Update'), ('patch', 'Patch'),
             ('other', 'Other')]
    STATUS = [('new', 'Waiting for review'), ('approved', 'Approved'), ('paused', 'Paused'), ('held', 'Held back'),
              ('recalled', 'Recalled')]
    RINGS = [('test', 'Test boxes'), ('early', 'Test and early boxes'), ('all', 'Every box')]
    sha = models.CharField(max_length=40, unique=True)
    title = models.CharField(max_length=200, blank=True)
    message = models.TextField(blank=True, max_length=4000)
    author = models.CharField(max_length=120, blank=True)
    committed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    kind = models.CharField(max_length=8, choices=KINDS, default='update')
    kind_suggested = models.CharField(max_length=8, choices=KINDS, blank=True)
    files = models.JSONField(default=dict, blank=True, help_text='What it changes: count, migrations, areas …')
    status = models.CharField(max_length=8, choices=STATUS, default='new', db_index=True)
    ring = models.CharField(max_length=5, choices=RINGS, default='test')
    early_percent = models.PositiveSmallIntegerField(default=10)
    notes = models.TextField(blank=True, max_length=4000, help_text='What changed, in words for box owners')
    decided_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    paused_reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-committed_at', '-id']

    def __str__(self):
        return f'{self.sha[:8]} · {self.title[:40]}'


class EhsReleaseReport(models.Model):
    """What one box says about installing one release."""
    STATES = [('installing', 'Installing'), ('installed', 'Installed'), ('failed', 'Failed'),
              ('rolled_back', 'Rolled back')]
    release = models.ForeignKey(EhsRelease, on_delete=models.CASCADE, related_name='reports')
    box = models.ForeignKey(EhsBox, on_delete=models.CASCADE, related_name='release_reports')
    state = models.CharField(max_length=12, choices=STATES)
    error = models.CharField(max_length=300, blank=True)
    at = models.DateTimeField()

    class Meta:
        ordering = ['-at']
        constraints = [models.UniqueConstraint(fields=['release', 'box'], name='ehs_release_report_once')]


class EhsInstall(models.Model):
    """An EasyHotSpot install that could not finish (a package the box cannot run without would not install): its
    "lifeline" (packaging/ehs-pkg.py lifeline on the box) checks in every 5 minutes with the package report, so
    support — or the playbook — can send a hotfix and the box finishes by itself (core/ehs_hotfix.py)."""
    install_id = models.CharField(max_length=32, unique=True, help_text="sha256 of the box's lifeline token (32 hex)")
    machine = models.CharField(max_length=32, blank=True, help_text='sha256 of its /etc/machine-id (32 hex)')
    hostname = models.CharField(max_length=63, blank=True)
    os = models.JSONField(default=dict, blank=True)
    stage = models.CharField(max_length=20, blank=True, help_text='packages · app · configured')
    report = models.JSONField(default=dict, blank=True)
    ip = models.CharField(max_length=64, blank=True)
    note = models.CharField(max_length=300, blank=True)
    checkins = models.PositiveIntegerField(default=0)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ['-last_seen']

    def __str__(self):
        return f'{self.hostname or self.install_id[:12]} (install)'

    @property
    def os_name(self):
        return (self.os or {}).get('name') or f"{(self.os or {}).get('id', '')} {(self.os or {}).get('version', '')}"


class EhsHotfix(models.Model):
    """A package fix TapTap sends a box (or an install on its lifeline): declared operations — never a script —
    signed with TapTap's hotfix key, applied by packaging/ehs-pkg.py, which reports back how it went."""
    STATES = [('pending', 'Waiting for the box'), ('applying', 'The box is applying it'), ('applied', 'Applied'),
              ('failed', 'Failed on the box'), ('refused', 'Refused by the box'), ('cancelled', 'Cancelled'),
              ('expired', 'Expired before the box took it')]
    ref = models.CharField(max_length=16, unique=True)
    box = models.ForeignKey(EhsBox, null=True, blank=True, on_delete=models.CASCADE, related_name='hotfixes')
    install = models.ForeignKey(EhsInstall, null=True, blank=True, on_delete=models.CASCADE, related_name='hotfixes')
    title = models.CharField(max_length=160)
    ops = models.JSONField(default=list)
    payload = models.JSONField(default=dict, help_text='Exactly what the box gets, signed')
    packages = models.JSONField(default=list, blank=True, help_text='The packages it is for')
    state = models.CharField(max_length=10, choices=STATES, default='pending', db_index=True)
    detail = models.CharField(max_length=500, blank=True)
    steps = models.JSONField(default=list, blank=True)
    still_failed = models.JSONField(default=list, blank=True)
    auto = models.BooleanField(default=False, help_text="Sent by TapTap's playbook, not by a person")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True, help_text='First sent with an answer to the box')
    done_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.ref}: {self.title}'

    @property
    def open(self):
        return self.state in ('pending', 'applying')


class EhsHotfixKey(models.Model):
    """TapTap's Ed25519 hotfix signing key, made on first use when EHS_HOTFIX_SIGNING_KEY is not set. Boxes pin its
    public half; changing it means every box must be told the new one (ship packaging/taptap-hotfix.pub)."""
    private = models.CharField(max_length=64)
    public = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
