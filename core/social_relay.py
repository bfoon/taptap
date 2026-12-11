"""EHS Social relay on TapTap: EasyHotSpot boxes reach each other through TapTap.

Boxes on an EHS Social network keep one shared ledger (signed, hash-chained blocks). Most boxes sit behind carrier
NAT and cannot call each other, but all of them can call TapTap. So each box checks in here with its TapTap token:

* it says where its chain stands (height, weight, last block) and proves it holds its ledger key;
* it hands in the blocks TapTap does not have yet (found with a "locator", as in Bitcoin) and new transactions;
* it gets back the other boxes of its network, and the transactions they handed in since its last visit;
* it downloads the blocks of a heavier chain from here.

TapTap checks every block's and transaction's hash and signature, so nothing can be altered on the way; whether a
block is *valid* (validator turn, balances, nonces) is decided by every box, exactly as when boxes talk directly.

    POST /api/appliance/v1/social-relay/hello      Authorization: Bearer ttl_…
         {node, name, chain, network, height, td, head, ts, sig, locator: [[height, hash], …],
          blocks: [block, …] (≤ 50), txs: [tx, …] (≤ 50), after}
         → {send_from, nodes: [...], txs: [...], last, stored, refused}
    POST /api/appliance/v1/social-relay/blocks     {chain, head?, from, limit}  → {blocks: [...], height}
    POST /api/appliance/v1/social-relay/networks   → {networks: [{chain, network, nodes, height, ...}]}

`hello` is the box's whole round trip: one call every few seconds.
"""
import hashlib
import json
import os
import random
import re
import time
from datetime import timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.db import IntegrityError, transaction
from django.db.models import Count, Max
from django.utils import timezone

from . import agent as link
from .appliance import Refused, _api, _body
from .models import SocialRelayBlock, SocialRelayNode, SocialRelayTx

HEX64 = re.compile(r'^[0-9a-f]{64}$')
HEX128 = re.compile(r'^[0-9a-f]{128}$')
BLOCK_FIELDS = ('height', 'prev', 'ts', 'proposer', 'difficulty', 'txroot')
TX_FIELDS = ('type', 'from', 'nonce', 'ts', 'body')
MAX_BLOCK_BYTES = 256 * 1024
MAX_TX_BYTES = 8 * 1024
MAX_PUSH = 50            # blocks or transactions per hello
PAGE = 100               # blocks per download
FRESH = timedelta(minutes=10)
TX_KEEP = timedelta(days=1)
CLOCK_SKEW = 300         # seconds a hello's timestamp may be off
NODES_PER_ROUTER = 4


def enabled():
    return os.getenv('TAPTAP_SOCIAL_RELAY', '1') == '1'


# ─────────────────────────── the same canonical JSON / hashing as the boxes (apps/social/crypto.py) ───────────────────────────
def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else canonical(data)).hexdigest()


def verify(pub_hex, msg, sig_hex):
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(bytes.fromhex(sig_hex), msg)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def check_tx(tx):
    if not isinstance(tx, dict) or not all(k in tx for k in TX_FIELDS + ('hash', 'sig')):
        return 'not a transaction'
    if not HEX64.match(str(tx['from'])) or not HEX64.match(str(tx['hash'])) or not HEX128.match(str(tx['sig'])):
        return 'damaged transaction'
    if len(canonical(tx)) > MAX_TX_BYTES:
        return 'transaction too large'
    if sha({k: tx[k] for k in TX_FIELDS}) != tx['hash'] or not verify(tx['from'], bytes.fromhex(tx['hash']), tx['sig']):
        return 'hash or signature does not match'
    return ''


def check_block(b, chain):
    if not isinstance(b, dict) or not all(k in b for k in BLOCK_FIELDS + ('hash', 'sig', 'txs')):
        return 'not a block'
    if not isinstance(b['height'], int) or b['height'] < 0 or not isinstance(b['txs'], list):
        return 'not a block'
    for k in ('hash', 'prev', 'proposer', 'txroot'):
        if not HEX64.match(str(b[k])):
            return 'damaged block'
    if not HEX128.match(str(b['sig'])):
        return 'damaged block'
    if len(canonical(b)) > MAX_BLOCK_BYTES:
        return 'block too large'
    if sha({k: b[k] for k in BLOCK_FIELDS}) != b['hash']:
        return 'hash does not match the block'
    if not verify(b['proposer'], bytes.fromhex(b['hash']), b['sig']):
        return 'signature is not valid'
    if any(not isinstance(t, dict) or 'hash' not in t for t in b['txs']) or \
            sha(''.join(str(t['hash']) for t in b['txs']).encode()) != b['txroot']:
        return 'transactions do not match the block'
    if (b['height'] == 0) != (b['hash'] == chain):
        return 'block 0 of another network'
    return ''


# ─────────────────────────── helpers ───────────────────────────
def _agent(request):
    auth = request.META.get('HTTP_AUTHORIZATION', '')
    token = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
    agent = link.agent_for_token(token)
    if not agent:
        raise Refused(401, 'This appliance is not connected to TapTap (token unknown or revoked).', 'bad_token')
    if not enabled():
        raise Refused(503, 'The EHS Social relay is switched off on this TapTap server.', 'relay_off')
    return agent


def _hex(value, what):
    v = str(value or '').lower()
    if not HEX64.match(v):
        raise Refused(400, f'{what} missing', f'bad_{what}')
    return v


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _node_view(n):
    return {'pub': n.node, 'name': n.name, 'network': n.network, 'height': n.height, 'td': n.td, 'head': n.head,
            'seen': n.last_seen.isoformat()}


def _prune():
    SocialRelayTx.objects.filter(created_at__lt=timezone.now() - TX_KEEP).delete()


def store_block(b, chain, router=None):
    """True if stored now, False if TapTap already had it. Raises Refused if the block is damaged."""
    why = check_block(b, chain)
    if why:
        raise Refused(400, why, 'bad_block')
    try:
        with transaction.atomic():
            SocialRelayBlock.objects.create(chain=chain, hash=b['hash'], height=b['height'], prev=b['prev'],
                                            body=json.dumps(b, separators=(',', ':')), router=router)
        return True
    except IntegrityError:
        return False


def send_from(chain, locator):
    """The first height TapTap is missing on the box's chain: the height after the newest locator block it has."""
    pairs = []
    for item in (locator if isinstance(locator, list) else [])[:64]:
        if isinstance(item, (list, tuple)) and len(item) == 2 and _int(item[0], -1) >= 0 and HEX64.match(str(item[1]).lower()):
            pairs.append((_int(item[0]), str(item[1]).lower()))
    have = set(SocialRelayBlock.objects.filter(chain=chain, hash__in=[x for _, x in pairs]).values_list('hash', flat=True))
    best = max((h for h, x in pairs if x in have), default=-1)
    return best + 1


def chain_blocks(chain, head, start, limit=PAGE):
    """Blocks `start`… on the chain that ends at `head` (a box's last block), oldest first."""
    tip = SocialRelayBlock.objects.filter(chain=chain, hash=head).values_list('hash', 'height', 'prev').first()
    if not tip:
        return None
    start = max(0, start)
    if start > tip[1]:
        return []
    links = {h: (ht, p) for h, ht, p in SocialRelayBlock.objects.filter(
        chain=chain, height__gte=start, height__lte=tip[1]).values_list('hash', 'height', 'prev')}
    path, cur = [], tip[0]
    while cur in links:                       # walk back from the head; side branches drop out on their own
        ht, prev = links[cur]
        path.append(cur)
        if ht == start:
            break
        cur = prev
    path.reverse()
    if not path or links[path[0]][0] != start:  # a gap: TapTap does not have the whole branch
        return []
    want = path[:min(max(1, limit), PAGE)]
    bodies = dict(SocialRelayBlock.objects.filter(chain=chain, hash__in=want).values_list('hash', 'body'))
    return [json.loads(bodies[h]) for h in want]


# ─────────────────────────── API ───────────────────────────
@_api
def api_hello(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    agent = _agent(request)
    router = agent.router
    data = _body(request)
    node, chain = _hex(data.get('node'), 'node'), _hex(data.get('chain'), 'chain')
    ts, sig = _int(data.get('ts')), str(data.get('sig') or '')
    if abs(time.time() - ts) > CLOCK_SKEW:
        raise Refused(400, "The box's clock is wrong (more than 5 minutes off).", 'clock')
    if not verify(node, bytes.fromhex(sha({'node': node, 'chain': chain, 'ts': ts})), sig):
        raise Refused(403, 'The box did not prove it holds this ledger key.', 'bad_sig')

    n = SocialRelayNode.objects.filter(node=node).first()
    if n and n.router_id != router.pk:
        raise Refused(409, 'This ledger key is used by another TapTap appliance.', 'node_taken')
    if not n and SocialRelayNode.objects.filter(router=router).count() >= NODES_PER_ROUTER:
        SocialRelayNode.objects.filter(router=router).order_by('last_seen').first().delete()   # oldest goes

    stored, refused = 0, []
    for b in (data.get('blocks') or [])[:MAX_PUSH]:
        try:
            stored += store_block(b, chain, router)
        except Refused as e:
            refused.append({'hash': str(b.get('hash', ''))[:64] if isinstance(b, dict) else '', 'error': e.message})
    for tx in (data.get('txs') or [])[:MAX_PUSH]:
        why = check_tx(tx)
        if why:
            refused.append({'hash': str(tx.get('hash', ''))[:64] if isinstance(tx, dict) else '', 'error': why})
            continue
        try:
            with transaction.atomic():
                SocialRelayTx.objects.create(chain=chain, hash=tx['hash'], node=node, body=json.dumps(tx))
        except IntegrityError:
            pass

    head = str(data.get('head') or '').lower()
    SocialRelayNode.objects.update_or_create(node=node, defaults={
        'router': router, 'chain': chain, 'network': str(data.get('network') or '')[:80],
        'name': str(data.get('name') or '')[:80], 'height': max(0, _int(data.get('height'))),
        'td': max(0, _int(data.get('td'))), 'head': head if HEX64.match(head) else '', 'last_seen': timezone.now()})

    after = _int(data.get('after'), -1)
    feed = SocialRelayTx.objects.filter(chain=chain)
    last = feed.aggregate(m=Max('id'))['m'] or 0
    txs = []
    if after >= 0:                       # first visit: start from now, the box has no use for old transactions
        rows = list(feed.filter(id__gt=after).exclude(node=node).order_by('id').values_list('id', 'body')[:200])
        txs = [json.loads(b) for _, b in rows]
        if rows and len(rows) == 200:
            last = rows[-1][0]
    if random.random() < 0.02:
        _prune()
    others = SocialRelayNode.objects.filter(chain=chain, last_seen__gte=timezone.now() - FRESH).exclude(node=node)
    return {'send_from': send_from(chain, data.get('locator')), 'nodes': [_node_view(o) for o in others.order_by('-td')[:50]],
            'txs': txs, 'last': last, 'stored': stored, 'refused': refused[:10]}


@_api
def api_blocks(request):
    _agent(request)
    data = _body(request)
    chain = _hex(data.get('chain'), 'chain')
    head = str(data.get('head') or '').lower()
    if not HEX64.match(head):            # no head given: the heaviest chain a box reported lately
        best = SocialRelayNode.objects.filter(chain=chain, last_seen__gte=timezone.now() - timedelta(days=1)) \
            .exclude(head='').order_by('-td').first()
        head = best.head if best else ''
        if not head and _int(data.get('from')) == 0:
            g = SocialRelayBlock.objects.filter(chain=chain, hash=chain).values_list('body', flat=True).first()
            return {'blocks': [json.loads(g)] if g else [], 'height': 0}
    out = chain_blocks(chain, head, _int(data.get('from')), _int(data.get('limit'), PAGE)) if head else None
    if out is None:
        raise Refused(404, 'TapTap does not have that chain yet.', 'unknown_head')
    tip = SocialRelayBlock.objects.filter(chain=chain, hash=head).values_list('height', flat=True).first()
    return {'blocks': out, 'height': tip if tip is not None else -1}


@_api
def api_networks(request):
    _agent(request)
    since = timezone.now() - timedelta(days=1)
    rows = SocialRelayNode.objects.filter(last_seen__gte=since).values('chain') \
        .annotate(nodes=Count('id'), height=Max('height'), seen=Max('last_seen')).order_by('-nodes')[:100]
    out = []
    for r in rows:
        n = SocialRelayNode.objects.filter(chain=r['chain'], last_seen__gte=since).order_by('-last_seen').first()
        out.append({'chain': r['chain'], 'network': n.network if n else '', 'nodes': r['nodes'], 'height': r['height'],
                    'seen': r['seen'].isoformat(), 'boxes': list(SocialRelayNode.objects.filter(
                        chain=r['chain'], last_seen__gte=since).order_by('-td').values_list('name', flat=True)[:8]),
                    'genesis': SocialRelayBlock.objects.filter(chain=r['chain'], hash=r['chain']).exists()})
    return {'networks': out}
