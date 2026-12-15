"""EasySign sentinel network: EasyHotSpot boxes that sign documents watch each other's ledgers through TapTap.

Each box keeps its own ledger (every step of every document, hash-chained, sealed in blocks it signs). It syncs here
(POST /api/easysign/v1/sync, signed like the fleet check-in) and
  * gives the headers of its new blocks: TapTap checks the box's signature and that each block follows the one
    before (same height, other hash = the box rewrote its history → an alarm, the block is refused), keeps them for
    good, and signs a receipt of its own (TapTap's anchor);
  * gives the fingerprints of documents it completed, with the Merkle path into a block — so a document can be
    checked here even when its box is off, or gone;
  * gets other boxes' blocks to witness (each block until enough boxes did), and sends back what it signed;
  * gets the receipts: who witnessed its blocks.
The hashing is the box's own (apps/easysign/ledger.py), byte for byte.
"""
import datetime
import hashlib
import json
import logging
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from .models_easysign import (EasySignAlarm, EasySignBlock, EasySignDoc, EasySignServer, EasySignSettings,
                              EasySignWitness)

log = logging.getLogger(__name__)

GENESIS = '0' * 64
TAPTAP = 'TAPTAP'
HEX64, HEX128 = re.compile(r'^[0-9a-f]{64}$'), re.compile(r'^[0-9a-f]{128}$')
REF_RE = re.compile(r'^ES-[A-Z0-9]{4}-[A-Z0-9]{4}$')
ACTIVE = datetime.timedelta(days=7)          # a box synced this recently is asked to witness
BLOCKS_MAX, TASKS_MAX, RECEIPTS_MAX = 200, 100, 500


# ─────────────────────────── the box's hashing, exactly ───────────────────────────
def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def iso(dt):
    return dt.astimezone(datetime.timezone.utc).isoformat(timespec='microseconds')


def when(text):
    try:
        d = datetime.datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


def entry_hash(seq, at_text, kind, ref, data, prev):
    return sha(canonical({'seq': seq, 'at': at_text, 'kind': kind, 'ref': ref, 'data': data, 'prev': prev}))


def header(aid, b):
    return {'v': 1, 'aid': aid, 'height': b['height'], 'at': b['at'], 'first': b['first'], 'last': b['last'],
            'root': b['root'], 'prev': b['prev']}


def witness_statement(aid, height, block_hash):
    return bytes.fromhex(sha(canonical({'w': 'easysign-witness', 'aid': aid, 'height': height, 'hash': block_hash})))


def _leaf(h):
    return hashlib.sha256(b'\x00' + bytes.fromhex(h)).digest()


def _node(a, b):
    return hashlib.sha256(b'\x01' + a + b).digest()


def proof_ok(leaf_hash, path, root):
    try:
        cur = _leaf(leaf_hash)
        for side, h in path:
            cur = _node(bytes.fromhex(h), cur) if side == 'L' else _node(cur, bytes.fromhex(h))
    except (TypeError, ValueError):
        return False
    return cur.hex() == root


def ed_ok(pub, data, sig):
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub)).verify(bytes.fromhex(sig), data)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


# ─────────────────────────── TapTap's own key ───────────────────────────
def signer():
    from .tunnel import decrypt_secret, encrypt_secret
    s = EasySignSettings.get()
    if s.sign_key:
        try:
            return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(decrypt_secret(s.sign_key)))
        except ValueError:
            log.error('easysign: the anchor key could not be read — making a new one')
    k = Ed25519PrivateKey.generate()
    raw = k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    s.sign_key = encrypt_secret(raw.hex())
    s.pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    s.save(update_fields=['sign_key', 'pub', 'updated_at'])
    return k


def anchor(block, aid):
    """TapTap's own receipt for a block it took."""
    k = signer()
    EasySignWitness.objects.create(block=block, witness=None, aid=TAPTAP, name='TapTap', pub=EasySignSettings.get().pub,
                                   sig=k.sign(witness_statement(aid, block.height, block.hash)).hex())


def alarm(kind, detail, reporter=None, about=None, about_aid=''):
    about_aid = about_aid or (about.appliance_id if about else '')
    if EasySignAlarm.objects.filter(kind=kind, reporter=reporter, about_aid=about_aid, detail=detail).exists():
        return None
    log.error('easysign alarm (%s, %s): %s', kind, about_aid, detail)
    return EasySignAlarm.objects.create(kind=kind, detail=detail[:2000], reporter=reporter, about=about,
                                        about_aid=about_aid[:32])


def label(box):
    return box.name or box.hostname or box.appliance_id


# ─────────────────────────── a box syncs ───────────────────────────
def sync(box, d, now=None):
    now = now or timezone.now()
    st = EasySignSettings.get()
    srv, _ = EasySignServer.objects.get_or_create(box=box, defaults={'pub': box.pub})
    took = _blocks(box, srv, d.get('blocks'), d.get('head'))
    srv.refresh_from_db()
    witnessed = _witnesses(box, srv, d.get('witness'))
    _alarms(box, d.get('alarms'))
    docs = _docs(box, srv, d.get('docs'))
    srv.sentinel = bool(d.get('sentinel', True))
    srv.version = str(d.get('version') or '')[:40]
    srv.last_sync, srv.syncs = now, srv.syncs + 1
    srv.witnessed += witnessed
    srv.docs = EasySignDoc.objects.filter(box=box).count()
    srv.save()
    try:
        cursor = max(0, int(d.get('cursor') or 0))
    except (TypeError, ValueError):
        cursor = 0
    rs = list(EasySignWitness.objects.filter(block__box=box, block__epoch=srv.epoch, id__gt=cursor)
              .exclude(aid=box.appliance_id).select_related('block').order_by('id')[:RECEIPTS_MAX + 1])
    more = len(rs) > RECEIPTS_MAX
    rs = rs[:RECEIPTS_MAX]
    receipts = [{'id': w.id, 'height': w.block.height, 'hash': w.block.hash, 'aid': w.aid, 'name': w.name,
                 'pub': w.pub, 'sig': w.sig, 'at': iso(w.at)} for w in rs]
    tasks = to_witness(box, st, now) if (st.on and srv.sentinel) else []
    peers = EasySignServer.objects.filter(last_sync__gte=now - ACTIVE).count()
    return {'ok': True, 'have': srv.height, 'epoch': srv.epoch, 'took': took, 'receipts': receipts,
            'cursor': rs[-1].id if rs else cursor, 'tasks': tasks, 'peers': peers, 'docs': docs, 'more': more,
            'anchor': EasySignSettings.get().pub}


def _clean_block(b):
    try:
        out = {'height': int(b['height']), 'at': str(b['at']), 'first': int(b['first']), 'last': int(b['last']),
               'root': str(b['root']), 'prev': str(b['prev']), 'hash': str(b['hash']), 'sig': str(b['sig']),
               'aid': str(b.get('aid') or '')}
    except (KeyError, TypeError, ValueError):
        return None
    if not (HEX64.match(out['root']) and HEX64.match(out['prev']) and HEX64.match(out['hash'])
            and HEX128.match(out['sig']) and when(out['at']) and out['height'] >= 1 and out['last'] >= out['first']):
        return None
    return out


def _blocks(box, srv, blocks, head):
    """Take the box's new blocks, in order. → how many were taken."""
    aid, took = box.appliance_id, 0
    if not isinstance(blocks, list):
        blocks = []
    for raw in blocks[:BLOCKS_MAX]:
        b = _clean_block(raw) if isinstance(raw, dict) else None
        if b is None:
            break
        if (b['aid'] not in (aid, '') or sha(canonical(header(b['aid'], b))) != b['hash']
                or not ed_ok(box.pub, bytes.fromhex(b['hash']), b['sig'])):
            alarm('key', f"{label(box)} sent block {b['height']} that its key does not sign.", about=box)
            break
        if b['height'] == 1 and b['prev'] == GENESIS and srv.height and box.pub != srv.pub:
            first = EasySignBlock.objects.filter(box=box, epoch=srv.epoch, height=1).first()
            if first and first.hash != b['hash']:          # reinstalled: a new key, a new ledger — the old one stays
                alarm('reset', f"{label(box)} came back with a new key and a new ledger (it was reinstalled). Its "
                               f"earlier ledger ({srv.height} blocks) is kept here; documents signed before still "
                               "check.", about=box)
                srv.epoch, srv.height, srv.head, srv.pub = srv.epoch + 1, 0, '', box.pub
                srv.save(update_fields=['epoch', 'height', 'head', 'pub'])
        have = EasySignBlock.objects.filter(box=box, epoch=srv.epoch, height=b['height']).first()
        if have:
            if have.hash != b['hash']:
                alarm('rewrite', f"{label(box)} sent another block {b['height']} ({b['hash'][:16]}…) than the one "
                                 f"TapTap has had since {have.received:%d %b %Y} ({have.hash[:16]}…): it rewrote its "
                                 "history. Refused.", about=box)
                break
            continue
        if b['height'] != srv.height + 1 or b['prev'] != (srv.head or GENESIS):
            if b['height'] == srv.height + 1:
                alarm('rewrite', f"Block {b['height']} of {label(box)} does not follow its block {srv.height} "
                                 "that TapTap holds: it rewrote its history. Refused.", about=box)
            break
        try:
            with transaction.atomic():
                blk = EasySignBlock.objects.create(box=box, epoch=srv.epoch, height=b['height'], hash=b['hash'],
                                                   prev=b['prev'], root=b['root'], at=when(b['at']), at_text=b['at'],
                                                   first_seq=b['first'], last_seq=b['last'], pub=box.pub, sig=b['sig'])
                anchor(blk, aid)
        except IntegrityError:
            break
        srv.height, srv.head, srv.head_at, srv.pub = blk.height, blk.hash, blk.at, box.pub
        srv.save(update_fields=['height', 'head', 'head_at', 'pub'])
        took += 1
    if isinstance(head, dict):
        try:
            h = int(head.get('height') or 0)
        except (TypeError, ValueError):
            h = 0
        if 0 <= h < srv.height and box.pub == srv.pub:
            alarm('rollback', f"{label(box)} says its ledger ends at block {h}, but TapTap holds {srv.height}: it went "
                              "back (restored from an older copy, or rewritten). What TapTap holds stays.", about=box)
    return took


def _witnesses(box, srv, items):
    """Signatures this box gives other boxes' blocks."""
    n = 0
    for w in (items if isinstance(items, list) else [])[:500]:
        try:
            aid, height, h, sig = str(w['aid']), int(w['height']), str(w['hash']), str(w['sig'])
        except (KeyError, TypeError, ValueError):
            continue
        if aid == box.appliance_id or not (HEX64.match(h) and HEX128.match(sig)):
            continue
        blk = (EasySignBlock.objects.filter(box__appliance_id=aid, height=height, hash=h)
               .select_related('box').order_by('-epoch').first())
        if blk is None or not ed_ok(box.pub, witness_statement(aid, height, h), sig):
            continue
        try:
            with transaction.atomic():
                EasySignWitness.objects.create(block=blk, witness=box, aid=box.appliance_id, name=label(box)[:120],
                                               pub=box.pub, sig=sig)
            n += 1
        except IntegrityError:
            pass
    return n


def _alarms(box, items):
    for a in (items if isinstance(items, list) else [])[:50]:
        if not isinstance(a, dict):
            continue
        kind = a.get('kind') if a.get('kind') in dict(EasySignAlarm.KINDS) else 'chain'
        about_aid = str(a.get('aid') or '')[:32]
        about = None
        if about_aid:
            from .models_fleet import EhsBox
            about = EhsBox.objects.filter(appliance_id=about_aid).first()
        elif kind == 'chain':
            about, about_aid = box, box.appliance_id
        alarm(kind, f"{label(box)} reports: {str(a.get('detail') or '')[:1500]}", reporter=box, about=about,
              about_aid=about_aid)


def _docs(box, srv, items):
    """Completed documents' fingerprints, each proven to sit in one of the box's blocks. → refs TapTap holds."""
    out = []
    for d in (items if isinstance(items, list) else [])[:50]:
        if not isinstance(d, dict):
            continue
        ref = str(d.get('ref') or '')
        if not REF_RE.match(ref):
            continue
        if EasySignDoc.objects.filter(box=box, ref=ref).exists():
            out.append(ref)
            continue
        try:
            seq, height = int(d['seq']), int(d['height'])
            final, original, entry = str(d['final']), str(d['original']), str(d['entry'])
            data, prev, kind, ent_at = d['data'], str(d['prev']), str(d['kind']), str(d['ent_at'])
        except (KeyError, TypeError, ValueError):
            continue
        if not (HEX64.match(final) and HEX64.match(original) and HEX64.match(entry) and isinstance(data, dict)):
            continue
        blk = EasySignBlock.objects.filter(box=box, epoch=srv.epoch, height=height).first()
        if (blk is None or kind != 'completed' or data.get('final') != final or data.get('original') != original
                or entry_hash(seq, ent_at, kind, ref, data, prev) != entry or not proof_ok(entry, d.get('path') or [], blk.root)
                or not blk.first_seq <= seq <= blk.last_seq):
            continue
        try:
            with transaction.atomic():
                EasySignDoc.objects.create(box=box, block=blk, ref=ref, final_sha=final, original_sha=original,
                                           entry=entry, path=d.get('path') or [],
                                           signers=max(0, min(int(d.get('signers') or 0), 999)),
                                           pages=max(0, min(int(d.get('pages') or 0), 99999)),
                                           completed_at=when(d.get('at')) or timezone.now())
            out.append(ref)
        except (IntegrityError, TypeError, ValueError):
            pass
    return out


def to_witness(box, st, now):
    """Blocks of other active boxes that still need witnesses, newest first, that this box has not signed."""
    need = max(1, st.witnesses)
    active = EasySignServer.objects.filter(last_sync__gte=now - ACTIVE).values_list('box_id', flat=True)
    qs = (EasySignBlock.objects.filter(box_id__in=list(active), epoch=F('box__easysign__epoch'))
          .exclude(box=box).exclude(witnesses__aid=box.appliance_id)
          .annotate(n=Count('witnesses', filter=~Q(witnesses__aid=TAPTAP)))
          .filter(n__lt=need).select_related('box').order_by('-received')[:TASKS_MAX])
    return [{'aid': b.box.appliance_id, 'name': label(b.box)[:120], 'height': b.height, 'hash': b.hash,
             'prev': b.prev, 'root': b.root, 'at': b.at_text, 'first': b.first_seq, 'last': b.last_seq,
             'pub': b.pub, 'sig': b.sig} for b in qs]


# ─────────────────────────── checking a copy here ───────────────────────────
def check_copy(data):
    """→ {"verdict": authentic | original | added | altered | unknown, "doc": EasySignDoc|None, "sha"}."""
    h = sha(data)
    doc = EasySignDoc.objects.filter(final_sha=h).select_related('box', 'block').first()
    if doc:
        return {'verdict': 'authentic', 'doc': doc, 'sha': h}
    doc = EasySignDoc.objects.filter(original_sha=h).select_related('box', 'block').first()
    if doc:
        return {'verdict': 'original', 'doc': doc, 'sha': h}
    for m in re.finditer(rb'/ByteRange\s*\[\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*\]', data):
        end = int(m.group(3)) + int(m.group(4))
        if end < len(data):
            doc = EasySignDoc.objects.filter(final_sha=sha(data[:end])).select_related('box', 'block').first()
            if doc:
                return {'verdict': 'added', 'doc': doc, 'sha': h}
    m = re.search(rb'ES(?:-|\\055)([A-Z0-9]{4})(?:-|\\055)([A-Z0-9]{4})', data)
    if m:
        doc = EasySignDoc.objects.filter(ref=f'ES-{m.group(1).decode()}-{m.group(2).decode()}').select_related(
            'box', 'block').first()
        if doc:
            return {'verdict': 'altered', 'doc': doc, 'sha': h}
    return {'verdict': 'unknown', 'doc': None, 'sha': h}


def doc_proof(doc):
    """Who vouches for a document: its block and every later block of the same ledger hold its hash."""
    later = EasySignWitness.objects.filter(block__box=doc.box, block__epoch=doc.block.epoch,
                                           block__height__gte=doc.block.height)
    names = {}
    for w in later.order_by('id'):
        names.setdefault(w.aid, w.name or w.aid)
    taptap = names.pop(TAPTAP, None)
    alarms = EasySignAlarm.objects.filter(about=doc.box, kind__in=('rewrite', 'fork', 'chain', 'rollback'))
    return {'witnesses': names, 'taptap': bool(taptap), 'proof': proof_ok(doc.entry, doc.path, doc.block.root),
            'alarms': alarms[:5], 'later': EasySignBlock.objects.filter(box=doc.box, epoch=doc.block.epoch,
                                                                        height__gt=doc.block.height).count()}


def overview(now=None):
    now = now or timezone.now()
    return {'servers': EasySignServer.objects.count(),
            'active': EasySignServer.objects.filter(last_sync__gte=now - ACTIVE).count(),
            'blocks': EasySignBlock.objects.count(), 'docs': EasySignDoc.objects.count(),
            'witnesses': EasySignWitness.objects.exclude(aid=TAPTAP).count(),
            'alarms': EasySignAlarm.objects.exclude(kind='reset').count(),
            'unwitnessed': EasySignBlock.objects.annotate(n=Count('witnesses', filter=~Q(witnesses__aid=TAPTAP)))
            .filter(n=0).count()}
