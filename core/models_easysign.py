"""EasySign sentinel network (core/easysign.py): the ledgers of the EasyHotSpot boxes that sign documents.

TapTap keeps the header of every block a box seals (signed by the box's key), witness signatures that other boxes
give each other's blocks (and TapTap's own), the fingerprints of the documents they completed — never the documents,
never names — and the alarms. Blocks, witnesses and document proofs are only ever added: the database refuses to
change or remove them (migration 0161).
"""
from django.db import models


class Locked(RuntimeError):
    pass


class AppendOnly(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise Locked(f'{type(self).__name__} rows are never changed')
        kwargs['force_insert'] = True
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise Locked(f'{type(self).__name__} rows are never removed')


class EasySignSettings(models.Model):
    """One row: how many boxes witness each block, and TapTap's own key (its receipts)."""
    on = models.BooleanField(default=True, help_text='Take blocks from boxes and hand them out to be witnessed')
    witnesses = models.PositiveSmallIntegerField(default=3, help_text='Other boxes that witness each block')
    sign_key = models.TextField(blank=True, help_text='Ed25519 private key, encrypted')
    pub = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class EasySignServer(models.Model):
    """A box in the EasySign network, as it last synced (the one table here that changes)."""
    box = models.OneToOneField('core.EhsBox', on_delete=models.CASCADE, related_name='easysign')
    epoch = models.PositiveSmallIntegerField(default=1, help_text='Starts again when the box was reinstalled')
    pub = models.CharField(max_length=64, blank=True, help_text='The key its blocks of this epoch are signed with')
    height = models.PositiveIntegerField(default=0)
    head = models.CharField(max_length=64, blank=True)
    head_at = models.DateTimeField(null=True, blank=True)
    sentinel = models.BooleanField(default=True, help_text='The box witnesses others')
    witnessed = models.PositiveIntegerField(default=0, help_text='Blocks of other boxes it signed for')
    docs = models.PositiveIntegerField(default=0)
    version = models.CharField(max_length=40, blank=True)
    first_sync = models.DateTimeField(auto_now_add=True)
    last_sync = models.DateTimeField(null=True, blank=True, db_index=True)
    syncs = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-last_sync']

    def __str__(self):
        return f'EasySign {self.box}'


class EasySignBlock(AppendOnly):
    box = models.ForeignKey('core.EhsBox', on_delete=models.PROTECT, related_name='easysign_blocks')
    epoch = models.PositiveSmallIntegerField(default=1)
    height = models.PositiveIntegerField()
    hash = models.CharField(max_length=64, db_index=True)
    prev = models.CharField(max_length=64)
    root = models.CharField(max_length=64)
    at = models.DateTimeField(help_text='When the box sealed it')
    at_text = models.CharField(max_length=40, help_text='The time exactly as the box hashed it')
    first_seq = models.PositiveBigIntegerField()
    last_seq = models.PositiveBigIntegerField()
    pub = models.CharField(max_length=64)
    sig = models.CharField(max_length=128)
    received = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['box', 'epoch', 'height']
        constraints = [models.UniqueConstraint(fields=['box', 'epoch', 'height'], name='easysign_block_once')]

    def __str__(self):
        return f'{self.box_id} #{self.height}'


class EasySignWitness(AppendOnly):
    """A signature that someone saw a block with this hash: another box, or TapTap (witness = None)."""
    block = models.ForeignKey(EasySignBlock, on_delete=models.PROTECT, related_name='witnesses')
    witness = models.ForeignKey('core.EhsBox', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    aid = models.CharField(max_length=32, help_text='Who: an appliance id, or TAPTAP')
    name = models.CharField(max_length=120, blank=True)
    pub = models.CharField(max_length=64)
    sig = models.CharField(max_length=128)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['block', 'aid'], name='easysign_witness_once')]


class EasySignDoc(AppendOnly):
    """A completed document's fingerprints, proven to be in one of the box's blocks (the Merkle path)."""
    box = models.ForeignKey('core.EhsBox', on_delete=models.PROTECT, related_name='easysign_docs')
    block = models.ForeignKey(EasySignBlock, on_delete=models.PROTECT, related_name='docs')
    ref = models.CharField(max_length=16, db_index=True)
    final_sha = models.CharField(max_length=64, db_index=True)
    original_sha = models.CharField(max_length=64, db_index=True)
    entry = models.CharField(max_length=64)
    path = models.JSONField(default=list)
    signers = models.PositiveSmallIntegerField(default=0)
    pages = models.PositiveIntegerField(default=0)
    completed_at = models.DateTimeField()
    received = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-completed_at']
        constraints = [models.UniqueConstraint(fields=['box', 'ref'], name='easysign_doc_once')]


class EasySignAlarm(AppendOnly):
    """Something that must never happen did — a box that rewrote its history, two different blocks at one height,
    a ledger that does not add up. Reported by a box, or found by TapTap itself (reporter = None)."""
    KINDS = [('chain', "A box's ledger does not add up"), ('rewrite', 'A box rewrote its history'),
             ('fork', 'Two different blocks at one height'), ('key', 'Signed with another key'),
             ('rollback', 'A box went back in its history'), ('reset', 'A box started a new ledger (reinstalled)')]
    reporter = models.ForeignKey('core.EhsBox', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    about = models.ForeignKey('core.EhsBox', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    about_aid = models.CharField(max_length=32, blank=True)
    kind = models.CharField(max_length=10, choices=KINDS)
    detail = models.TextField()
    at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-at']
