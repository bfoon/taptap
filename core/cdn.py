"""
TapTap CDN — EasyHotSpot boxes as the last mile of a content network TapTap runs.

A box owner lends disk space (System › TapTap CDN on the box). TapTap then decides everything else:

* **What exists** — the catalogue (CdnObject): TapTap's own files (apps, portal media), every approved EasyHotSpot
  release, partner content (the partner API), and public update files (Windows, Android, Apple, games) that boxes'
  update caches hold. Each one is *fingerprinted by TapTap at its origin* — the company's own server (TapTap, GitHub,
  the vendor, the partner) — before any box keeps or serves it: the size and sha256 of every 1 MiB piece, plain and
  encrypted, and of the whole file. A box checks every piece it receives against them.
* **Encrypted on the drives** — every file has its own AES-256 key. Boxes keep only encrypted pieces; keys come from
  TapTap at each sync and live in the box's memory, never on its disk. Boxes pass pieces to each other still encrypted.
* **Who fills whom** (plan): when a box says its network is quiet, TapTap gives it the files its region needs next
  (every box keeps the newest release and apps; then what customers nearby ask for most), each with its sources
  ranked by how fast they will be — boxes nearby that have it (measured box-to-box speeds, else the same city / ISP /
  country), mirrors (other CDNs TapTap works with), the origin — and a signed ticket for each. The box fetches pieces
  from several sources at once.
* **Who serves a customer** (core/cdn_api.py, /cdn/get/…): a request from behind a box goes to that box when it has
  the file (or can pull it through), with a ticket; elsewhere to the best mirror or origin.
* **What is paid** (core/cdn_pay.py): only deliveries TapTap routed — customer downloads against TapTap's tickets,
  box-to-box fills against the receiving box's signed receipt — counted per day, paid per month by tier.
"""
import hashlib
import ipaddress
import json
import logging
import os
import secrets
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from decimal import Decimal

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.cache import cache
from django.core.files import File
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.urls import reverse
from django.utils import timezone

from . import cdn_crypto as C
from .models_cdn import (CdnCandidate, CdnDay, CdnNode, CdnObject, CdnPath, CdnProvider, CdnReplica, CdnSettings,
                         CdnTicket, site_url)

log = logging.getLogger('taptap.cdn')

GB = 10 ** 9
SYNC_EVERY = 300                        # boxes sync every 5 minutes
SYNCS_PER_DAY = 86400 // SYNC_EVERY
ONLINE = timedelta(minutes=20)
TICKET_TTL = 6 * 3600
MAX_FILLS = 3                           # files a box fills at once
SEEDS = 1                               # boxes of one town that fetch a new file from its origin at the same time
SEED_WAIT = timedelta(hours=1)          # a seed slower than this no longer holds the others back
TOP_PEERS = 4
FETCH_TIMEOUT = 30
MAX_SIZE = 8 * GB
MIN_PUBLIC = 1 << 20
# What a source is expected to give when nothing was measured yet (Mbit/s)
PRIOR = {'city': 25.0, 'isp': 12.0, 'country': 6.0, 'far': 1.5}
ORIGIN = {'mirror': 8.0, 'taptap': 5.0, 'vendor': 10.0, 'partner': 8.0, 'local': 400.0}
# a box costs nothing, an origin costs TapTap (or a partner) bandwidth: an origin must be this much faster to win
WEIGHT = {'box': 1.0, 'local': 1.0, 'vendor': 0.8, 'partner': 0.8, 'mirror': 0.6, 'taptap': 0.5}
EWMA = 0.3
BUSY = 80                               # % of its line in use: a box this busy fills no other box
UA = 'TapTap-CDN/1'


# ─────────────────────────── keys ───────────────────────────
def signer():
    """TapTap's CDN key (Ed25519): signs manifests and tickets. Made once, kept encrypted."""
    from .tunnel import decrypt_secret, encrypt_secret
    s = CdnSettings.get()
    if s.sign_key:
        try:
            return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(decrypt_secret(s.sign_key)))
        except ValueError:
            log.error('cdn: the signing key could not be read — making a new one (boxes pin it again)')
    k = Ed25519PrivateKey.generate()
    raw = k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    s.sign_key = encrypt_secret(raw.hex())
    s.pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    s.save(update_fields=['sign_key', 'pub', 'updated_at'])
    return k


def public_key():
    s = CdnSettings.get()
    if not s.pub:
        signer()
        s = CdnSettings.get()
    return s.pub


def file_key(obj):
    """(key, salt) of one file — made with it, kept encrypted."""
    from .tunnel import decrypt_secret, encrypt_secret
    if obj.key and obj.salt:
        return C.unb64(decrypt_secret(obj.key)), obj.salt
    k, salt = C.new_key()
    obj.key, obj.salt = encrypt_secret(C.b64(k)), salt
    if obj.pk:
        CdnObject.objects.filter(pk=obj.pk).update(key=obj.key, salt=obj.salt)
    return k, salt


def manifest(obj):
    """What a box needs to fetch, check and serve a file — signed, so it is trusted wherever it travels."""
    ck = f'tt:cdn:manifest:{obj.pk}:{obj.oid}:{obj.status}'
    m = cache.get(ck)
    if m is None:
        _k, salt = file_key(obj)
        m = C.sign_manifest(signer(), {
            'v': 1, 'oid': obj.oid, 'name': obj.name, 'kind': obj.kind, 'family': obj.family, 'version': obj.version,
            'size': obj.size, 'chunk': obj.chunk, 'salt': salt, 'plain': obj.plain, 'cipher': obj.cipher,
            'type': obj.content_type, 'meta': obj.meta or {}, 'priority': obj.priority})
        cache.set(ck, m, 3600)
    return m


def ticket(kind, obj, src=None, dst=None, ip='', ttl=TICKET_TTL, row=True):
    """A signed permission: kind fill (src box → dst box), serve (src box → a customer), origin (TapTap → dst)."""
    tid = secrets.token_urlsafe(12)[:16]
    claims = {'k': kind, 'o': obj.oid, 'f': src.box.appliance_id if src else 'origin',
              't': dst.box.appliance_id if dst else '', 'x': int(time.time()) + ttl, 'i': tid}
    if row:
        CdnTicket.objects.create(tid=tid, kind=kind, obj=obj, node=src, to_node=dst, ip=(ip or '')[:64])
    return C.sign(signer(), claims), tid


def check_ticket(token, kind, oid=None):
    claims = C.verify(public_key(), token)
    if not claims or claims.get('k') != kind or (oid and claims.get('o') != oid):
        return None
    if int(claims.get('x') or 0) < time.time():
        return None
    return claims


# ─────────────────────────── fingerprints, from the origin itself ───────────────────────────
class Refused(Exception):
    pass


# Only for a test bench where every box runs on one machine: lets boxes and vendors sit on private addresses.
ALLOW_PRIVATE = os.getenv('CDN_ALLOW_PRIVATE') == '1'


def on_internet(ip):
    """`ip` as text when it is an address on the internet (never loopback, private, link-local or reserved), else ''."""
    try:
        a = ipaddress.ip_address(str(ip or '').split('%')[0])
    except ValueError:
        return ''
    return str(a) if (a.is_global or ALLOW_PRIVATE) else ''


def public_host(host):
    """True when every address `host` resolves to is on the internet. What a box reports (its own address, the
    vendor of an update file) must never make TapTap — or another box — connect inside a private network."""
    if not host:
        return False
    try:
        addrs = {i[4][0] for i in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)}
    except (OSError, UnicodeError):
        return False
    return bool(addrs) and all(on_internet(a) for a in addrs)


def _check_url(url, outside):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https'):
        raise Refused('Only http and https origins.')
    if outside and not public_host(parts.hostname or ''):
        raise Refused('That address is not on the internet.')


class _Hops(urllib.request.HTTPRedirectHandler):
    """Every redirect is checked like the first address."""
    outside = False

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl, self.outside)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, timeout=FETCH_TIMEOUT, outside=False):
    """`outside`: the address came from a box — only the internet is allowed, redirects included."""
    _check_url(url, outside)
    hops = _Hops()
    hops.outside = outside
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Encoding': 'identity'})
    return urllib.request.build_opener(hops).open(req, timeout=timeout)


def peer_url(node):
    ip = node.public_ip
    return f'http://[{ip}]:{node.port}' if ':' in ip else f'http://{ip}:{node.port}'


def _read(r, n):
    out = bytearray()
    while len(out) < n:
        b = r.read(n - len(out))
        if not b:
            break
        out += b
    return bytes(out)


def take(obj, src, keep=None, expect=None):
    """Read the whole file from `src` (a file object or an HTTP response) piece by piece: fingerprint it, encrypt
    each piece with the file's key to take the encrypted fingerprint too. `keep`: a file to copy it into (TapTap then
    serves it as the origin). `expect`: (sha256, plain) a box reported — refused when the origin differs."""
    k, salt = file_key(obj)
    whole, plain, cipher, size, i = hashlib.sha256(), [], [], 0, 0
    while True:
        data = _read(src, obj.chunk)
        if not data:
            break
        whole.update(data)
        plain.append(C.sha(data))
        cipher.append(C.sha(C.seal(k, salt, i, data)))
        if keep is not None:
            keep.write(data)
        size += len(data)
        i += 1
        if size > MAX_SIZE:
            raise Refused(f'Bigger than {MAX_SIZE // GB} GB.')
        if len(data) < obj.chunk:
            break
    if not size:
        raise Refused('The origin sent nothing.')
    oid = whole.hexdigest()
    if expect is not None:
        exp_sha, exp_plain = expect
        if oid != exp_sha or (exp_plain and exp_plain != ''.join(plain)):
            raise Refused(f'Not the same as the origin (origin {oid[:12]}…, the box {exp_sha[:12]}…).')
    obj.oid, obj.size, obj.plain, obj.cipher = oid, size, ''.join(plain), ''.join(cipher)
    return obj


def fingerprint(obj, now=None):
    """Take a file's fingerprint from its origin and make it ready (or failed, with why). TapTap's own files are kept
    by TapTap (origin with ranges); releases are downloaded from GitHub once and kept the same way."""
    now = now or timezone.now()
    keep_file = obj.kind in ('release',) and not obj.file
    try:
        if obj.file:
            with obj.file.open('rb') as f:
                take(obj, f)
        else:
            # a partner's or a vendor's address: only the internet (staff may point TapTap at their own mirrors)
            with _open(obj.origin, outside=obj.kind in ('partner', 'public')) as r:
                if not obj.content_type:
                    obj.content_type = (r.headers.get('Content-Type') or '')[:120]
                if keep_file:
                    with tempfile.TemporaryFile() as tmp:
                        take(obj, r, keep=tmp)
                        tmp.seek(0)
                        obj.file.save(f'{obj.oid[:16]}-{obj.name}', File(tmp), save=False)
                else:
                    take(obj, r)
    except (OSError, urllib.error.URLError, Refused, ValueError) as e:
        obj.status, obj.error = 'failed', str(getattr(e, 'reason', None) or e)[:300]
        obj.save()
        log.warning('cdn: %s could not be fingerprinted: %s', obj.name, obj.error)
        return obj
    twin = CdnObject.objects.filter(oid=obj.oid, status='ready').exclude(pk=obj.pk).first()
    if twin:
        obj.status, obj.error = 'failed', f'The same file is already in the CDN: {twin.name}.'
        obj.save()
        return obj
    obj.status, obj.error, obj.ready_at = 'ready', '', now
    obj.save()
    if obj.family:                                   # a newer version replaces the older ones
        CdnObject.objects.filter(family=obj.family, status='ready', created_at__lt=obj.created_at).update(status='retired')
    return obj


def origin_url(obj):
    """Where a box fetches a file when no other box has it: TapTap itself for TapTap's files, else the origin."""
    if obj.file:
        return site_url() + reverse('cdn_origin', args=[obj.pk, obj.name])
    return obj.origin


def verify_candidate(c, now=None):
    """A public update file a box's cache holds: download it from the vendor; the same bytes → a CDN file."""
    now = now or timezone.now()
    c.checked_at = now
    url = f'http://{c.host}{c.path}'
    obj = CdnObject(kind='public', name=os.path.basename(c.path.split('?')[0])[:200] or 'update',
                    family=f'public:{c.key}'[:200], version=(c.etag or str(c.size))[:80], origin=url, priority=40,
                    content_type=c.content_type,
                    meta={'key': c.key, 'host': c.host, 'path': c.path, 'etag': c.etag, 'lm': c.last_modified,
                          'type': c.content_type})
    try:
        with _open(url, outside=True) as r:
            take(obj, r, expect=(c.sha256, c.plain))
    except Refused as e:
        c.status, c.error = 'mismatch' if 'Not the same' in str(e) else 'failed', str(e)[:300]
        c.save()
        return c
    except (OSError, urllib.error.URLError, ValueError) as e:
        c.status, c.error = 'failed', str(getattr(e, 'reason', None) or e)[:300]
        c.save()
        return c
    twin = CdnObject.objects.filter(oid=obj.oid).exclude(status='failed').first()
    if twin is None:
        obj.status, obj.ready_at = 'ready', now
        obj.save()
        twin = obj
    c.status, c.obj, c.error = 'verified', twin, ''
    c.save()
    return c


# ─────────────────────────── where boxes are, how fast between them ───────────────────────────
def online(now=None):
    now = now or timezone.now()
    return CdnNode.objects.filter(on=True, last_sync__gte=now - ONLINE).select_related('box')


def near(a, b):
    ba, bb = a.box, b.box
    if not ba.geo_cc or ba.geo_cc != bb.geo_cc:
        return 'far'
    if ba.geo_city and ba.geo_city == bb.geo_city:
        return 'city'
    if ba.geo_isp and ba.geo_isp == bb.geo_isp:
        return 'isp'
    return 'country'


def estimate(src, dst, paths=None):
    """Mbit/s src should give dst now: what was measured between them, else a guess from where they are; less when
    src is busy with its own customers or already filling others."""
    p = (paths or {}).get((src.pk, dst.pk)) if paths is not None else \
        CdnPath.objects.filter(src=src, dst=dst).first()
    if p and p.samples:
        mbps = p.mbps * (0.5 ** min(p.fails, 4))
    else:
        mbps = PRIOR[near(src, dst)]
    if src.serve_mbps:
        mbps = min(mbps, float(src.serve_mbps))
    if not src.quiet:
        mbps *= max(0.15, 1 - (src.busy or 0) / 100)
    return round(mbps / (1 + (src.serving or 0) / 2), 2)


def sources(obj, dst, ip='', dry=False):
    """Where `dst` should fetch `obj` from, best first, each with its ticket: boxes nearby that have it (the fastest
    first, never one that is busy), then mirrors and the origin — an origin goes first only when it is much faster."""
    now = timezone.now()
    reps = (CdnReplica.objects.filter(obj=obj, state='ready', node__on=True, node__reachable=True, node__peers=True,
                                      node__last_sync__gte=now - ONLINE)
            .exclude(node=dst).exclude(node__probe_ok=False).select_related('node__box'))
    # a box whose own customers are using most of its line is never asked to fill others
    peers = [r.node for r in reps if r.node.public_ip and (r.node.quiet or (r.node.busy or 0) < BUSY)]
    paths = {(p.src_id, p.dst_id): p for p in CdnPath.objects.filter(dst=dst, src__in=peers)} if dst else {}
    out = []
    for n in peers:
        mbps = estimate(n, dst, paths) if dst else PRIOR['country']
        out.append({'kind': 'box', 'aid': n.box.appliance_id, 'url': peer_url(n), 'mbps': mbps,
                    'near': near(n, dst) if dst else ''})
    out.sort(key=lambda s: -s['mbps'])
    out = out[:TOP_PEERS]
    for s in out:
        node = next(n for n in peers if n.box.appliance_id == s['aid'])
        if not dry:
            s['ticket'], _tid = ticket('fill', obj, node, dst)
    out += origins(obj, dst, dry=dry)
    out.sort(key=lambda s: -s['mbps'] * WEIGHT[s['kind']])
    return out


def origins(obj, dst=None, dry=False):
    out = []
    if obj.kind in ('taptap', 'release', 'app'):
        for p in CdnProvider.objects.filter(role='mirror', active=True).exclude(url_template=''):
            url = p.url_template.replace('{oid}', obj.oid).replace('{name}', urllib.parse.quote(obj.name))
            out.append({'kind': 'mirror', 'url': url, 'mbps': ORIGIN['mirror'], 'name': p.name})
    url = origin_url(obj)
    if url:
        kind = {'public': 'vendor', 'partner': 'partner'}.get(obj.kind, 'taptap')
        s = {'kind': kind, 'url': url, 'mbps': ORIGIN[kind]}
        if obj.file and not dry:
            s['ticket'], _tid = ticket('origin', obj, None, dst, row=False)
        out.append(s)
    return out


# ─────────────────────────── what each box should keep ───────────────────────────
def _wanted(node, now):
    """Ready files this box's region may keep, the most wanted first."""
    cc = node.box.geo_cc
    week = now - timedelta(days=7)
    objs = (CdnObject.objects.filter(status='ready').exclude(oid='')
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
            .annotate(nearby=Count('tickets', filter=Q(tickets__kind='serve', tickets__created_at__gte=week,
                                                       tickets__node__box__geo_cc=cc) if cc else Q(pk=None)))
            .select_related('provider'))
    out = []
    for o in objs:
        if o.regions and cc and cc not in o.regions:
            continue
        if o.kind == 'partner' and (o.provider is None or not o.provider.active):
            continue
        score = o.priority * 1000 + (o.nearby or 0) * 10 + min(o.requests, 1000)
        out.append((score, o))
    out.sort(key=lambda t: (-t[0], t[1].size))
    return out


def seeding(o, node, now=None):
    """True while a box in `node`'s town is already fetching `o` from its origin and none there has it yet: `node`
    waits, then fetches from that box. A new file crosses the internet from its origin once per town, not once per
    box — the origin is TapTap's, a partner's or a vendor's bandwidth, the boxes nearby are free and faster."""
    now = now or timezone.now()
    reps = (CdnReplica.objects.filter(obj=o, state__in=('filling', 'ready'), node__on=True, node__reachable=True,
                                      node__peers=True, node__last_sync__gte=now - ONLINE)
            .exclude(node=node).exclude(node__probe_ok=False).exclude(node__public_ip='').select_related('node__box'))
    close = [r for r in reps if near(r.node, node) in ('city', 'isp')]
    if any(r.state == 'ready' for r in close):
        return False                    # it is there: the sources put that box first
    seeds = [r for r in close if r.state == 'filling' and r.started_at and r.started_at >= now - SEED_WAIT]
    if len(seeds) >= SEEDS:
        return True
    town = _town(node)
    if not town or not _can_seed(node):
        return False                    # fetches for itself, holds no one back
    # two boxes of a town syncing at the same moment: only one becomes the seed (an atomic claim in the cache)
    key = f'cdn:seed:{o.pk}:{town}'
    try:
        return not (cache.add(key, node.pk, SEED_CLAIM) or cache.get(key) == node.pk)
    except Exception:                   # noqa: BLE001 — no cache: as before, both fetch
        return False


SEED_CLAIM = 120                        # seconds: until the seed's own sync says it is filling


def _town(node):
    b = node.box
    if not b.geo_cc:
        return ''
    return f'{b.geo_cc}:{b.geo_city}'.lower() if b.geo_city else f'{b.geo_cc}:isp:{b.geo_isp}'.lower() \
        if b.geo_isp else ''


def _can_seed(node):
    return bool(node.on and node.reachable and node.peers and node.public_ip and node.probe_ok is not False)


def _started(node, o, now):
    r, made = CdnReplica.objects.get_or_create(node=node, obj=o, defaults={'state': 'filling', 'started_at': now})
    if not made and (r.state != 'filling' or not r.started_at):
        r.state, r.started_at = 'filling', r.started_at if r.state == 'filling' and r.started_at else now
        r.save(update_fields=['state', 'started_at', 'updated_at'])


def plan(node, have, filling, now=None):
    """{fetch: [...], drop: [...]} — nothing new while the box's network is busy (it finishes later)."""
    now = now or timezone.now()
    have, filling = set(have), dict(filling)
    known = {o.oid: o for o in CdnObject.objects.filter(oid__in=list(have | set(filling)))}
    drop = [oid for oid in have | set(filling)
            if oid not in known or known[oid].status != 'ready'
            or (known[oid].expires_at and known[oid].expires_at <= now)]
    if not node.on:
        return {'fetch': [], 'drop': sorted(have | set(filling))}
    budget = node.space_gb * GB - sum(known[o].size for o in have if o in known and o not in drop)
    fetch = []
    if node.quiet:
        aid = node.box.appliance_id
        mine = {c.obj.oid for c in CdnCandidate.objects.filter(status='verified', obj__isnull=False,
                                                               checked_at__gte=now - timedelta(days=60))
                .select_related('obj') if aid in (c.reporters or [])}
        cont = [known[o] for o in filling if o in known and o not in drop]
        going = {o.oid for o in cont}
        wanted = [o for _s, o in _wanted(node, now) if o.oid not in have and o.oid not in filling]
        for o in cont + wanted:
            if len(fetch) >= MAX_FILLS:
                break
            if o.oid not in going and o.oid not in mine and seeding(o, node, now):
                continue                # a box nearby is bringing it: fetched from that box once it has it
            need = o.size - filling.get(o.oid, 0) * o.chunk
            if need > budget:
                if o.priority < 100:
                    continue
                for ev in _evictable(node, have - set(drop), known):       # every box keeps the must-haves
                    drop.append(ev.oid)
                    budget += ev.size
                    if need <= budget:
                        break
                if need > budget:
                    continue
            budget -= max(0, need)
            src = ([{'kind': 'local', 'mbps': ORIGIN['local']}] if o.oid in mine else []) + sources(o, node)
            k, _salt = file_key(o)
            fetch.append({'manifest': manifest(o), 'key': C.b64(k), 'sources': src})
            _started(node, o, now)      # the next box of this town waits for this one
    return {'fetch': fetch, 'drop': sorted(set(drop))}


def _evictable(node, have, known):
    objs = [known[o] for o in have if o in known and known[o].priority < 100]
    return sorted(objs, key=lambda o: (o.priority, o.requests, -o.size))


def keys_for(have):
    """The keys of the files a box holds (in its memory only): to serve its customers and check what it keeps."""
    out = {}
    for o in CdnObject.objects.filter(oid__in=list(have)[:5000], status='ready'):
        k, _salt = file_key(o)
        out[o.oid] = C.b64(k)
    return out


# ─────────────────────────── what boxes delivered ───────────────────────────
def _day(node, now):
    d, _ = CdnDay.objects.get_or_create(node=node, day=timezone.localdate(now))
    return d


PAID_COPIES_PER_DAY = 50                # copies of one file a box is paid for in a day: its customers', not a script's


def count_served(node, served, now=None):
    """{ticket id: bytes so far} a box served customers TapTap sent it. A ticket counts at most the file (×cap), and a
    box at most PAID_COPIES_PER_DAY copies of one file a day — more is still delivered, just not paid."""
    now = now or timezone.now()
    cap = CdnSettings.get().customer_cap
    today = timezone.localdate(now)
    total = partner = 0
    for tid, b in list((served or {}).items())[:2000]:
        try:
            b = max(0, int(b))
        except (TypeError, ValueError):
            continue
        with transaction.atomic():
            t = CdnTicket.objects.select_for_update(of=('self',)).select_related('obj').filter(
                tid=str(tid)[:24], kind='serve', node=node).first()
            if t is None:
                continue
            new = min(b, int(t.obj.size * cap))
            delta = new - t.bytes
            if delta <= 0:
                continue
            paid = (CdnTicket.objects.filter(node=node, obj=t.obj, kind='serve', counted_at__date=today)
                    .exclude(pk=t.pk).aggregate(s=Sum('bytes'))['s'] or 0) + t.bytes
            delta = min(delta, max(0, PAID_COPIES_PER_DAY * t.obj.size - paid))
            if delta <= 0:
                continue
            t.bytes, t.counted_at = t.bytes + delta, now
            t.save(update_fields=['bytes', 'counted_at'])
        total += delta
        partner += delta if t.obj.kind == 'partner' else 0
    if total:
        CdnDay.objects.filter(pk=_day(node, now).pk).update(customer_bytes=F('customer_bytes') + total,
                                                             partner_bytes=F('partner_bytes') + partner)
    return total


def count_receipts(reporter, receipts, now=None):
    """Box-to-box fills, proven by the receiving box's signature (Ed25519, its fleet key). Sent by either box; a
    ticket counts once, at most the file."""
    from .models_fleet import EhsBox
    now = now or timezone.now()
    total = 0
    for token in list(receipts or [])[:500]:
        try:
            claims = json.loads(C.unb64(str(token).split('.', 1)[0]))
            dst_aid = str(claims.get('t') or '')
        except (ValueError, TypeError, IndexError):
            continue
        dst_box = EhsBox.objects.filter(appliance_id=dst_aid).first()
        if dst_box is None or not dst_box.pub or C.verify(dst_box.pub, token) is None or claims.get('k') != 'rcpt':
            continue
        with transaction.atomic():
            t = CdnTicket.objects.select_for_update(of=('self',)).select_related('obj', 'node__box', 'to_node__box').filter(
                tid=str(claims.get('i') or '')[:24], kind='fill').first()
            if (t is None or t.to_node is None or t.node is None or t.to_node.box.appliance_id != dst_aid
                    or t.node.box.appliance_id != claims.get('f') or t.obj.oid != claims.get('o')):
                continue
            if reporter.pk not in (t.node_id, t.to_node_id):
                continue
            new = min(max(0, int(claims.get('b') or 0)), t.obj.size)
            delta = new - t.bytes
            if delta <= 0:
                continue
            t.bytes, t.counted_at = new, now
            t.save(update_fields=['bytes', 'counted_at'])
        CdnDay.objects.filter(pk=_day(t.node, now).pk).update(
            peer_bytes=F('peer_bytes') + delta, partner_bytes=F('partner_bytes') + (delta if t.obj.kind == 'partner' else 0))
        CdnDay.objects.filter(pk=_day(t.to_node, now).pk).update(fill_bytes=F('fill_bytes') + delta)
        total += delta
    return total


def learn(dst, transfers):
    """What a box measured while filling: Mbit/s per source box — the next plans pick by it."""
    from .models_fleet import EhsBox
    for t in list(transfers or [])[:200]:
        if not isinstance(t, dict) or t.get('kind') != 'box':
            continue
        src_box = EhsBox.objects.filter(appliance_id=str(t.get('aid') or '')).first()
        src = getattr(src_box, 'cdn', None) if src_box else None
        if src is None:
            continue
        try:
            b, secs = int(t.get('bytes') or 0), float(t.get('secs') or 0)
        except (TypeError, ValueError):
            continue
        p, _ = CdnPath.objects.get_or_create(src=src, dst=dst)
        if not t.get('ok') or b <= 0 or secs <= 0:
            p.fails += 1
        else:
            mbps = b * 8 / secs / 1e6
            p.mbps = mbps if not p.samples else p.mbps * (1 - EWMA) + mbps * EWMA
            p.samples += 1
            p.fails = max(0, p.fails - 1)
        p.save()


def take_candidates(node, candidates):
    """Public update files a box's cache holds whole — TapTap will check them against the vendor."""
    aid = node.box.appliance_id
    n = 0
    for c in list(candidates or [])[:50]:
        if not isinstance(c, dict):
            continue
        sha256, size = str(c.get('sha256') or ''), c.get('size')
        host, path, key = str(c.get('host') or '')[:200], str(c.get('path') or '')[:1000], str(c.get('key') or '')[:500]
        if not C.is_hex64(sha256) or not isinstance(size, int) or not (MIN_PUBLIC <= size <= MAX_SIZE):
            continue
        if not host or not path.startswith('/') or not key or any(ch in host for ch in '/@: \\?#'):
            continue
        if not ALLOW_PRIVATE and (host.lower() in ('localhost',) or '.' not in host or on_internet(host) == ''
                                  and _is_ip(host)):
            continue                            # a vendor is a name on the internet, never an inside address
        plain = str(c.get('plain') or '')
        if plain and len(plain) != 64 * C.pieces(size):
            continue
        row, made = CdnCandidate.objects.get_or_create(
            sha256=sha256, key=key, defaults=dict(host=host, path=path, size=size, plain=plain,
                                                  etag=str(c.get('etag') or '')[:200],
                                                  last_modified=str(c.get('lm') or '')[:80],
                                                  content_type=str(c.get('type') or '')[:120], reporters=[aid]))
        if not made and aid not in row.reporters:
            row.reporters = (row.reporters + [aid])[-200:]
            row.save(update_fields=['reporters'])
        n += 1
    return n


def _is_ip(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


# ─────────────────────────── how the month goes for a box ───────────────────────────
def tier_for(gb, tiers):
    reached = [t for t in sorted(tiers, key=lambda t: t['gb']) if gb >= t['gb']]
    nxt = [t for t in sorted(tiers, key=lambda t: t['gb']) if gb < t['gb']]
    return (reached[-1] if reached else None), (nxt[0] if nxt else None)


def month_info(node, now=None):
    now = now or timezone.now()
    s = CdnSettings.get()
    today = timezone.localdate(now)
    start = today.replace(day=1)
    agg = node.days.filter(day__gte=start).aggregate(c=Sum('customer_bytes'), p=Sum('peer_bytes'), s=Sum('syncs'))
    delivered = (agg['c'] or 0) + (agg['p'] or 0)
    gb = round(delivered / GB, 2)
    tier, nxt = tier_for(gb, s.tiers or [])
    since = max(start, timezone.localdate(node.joined_at)) if node.joined_at else start
    elapsed = (today - since).days + (timezone.localtime(now).hour * 3600 + timezone.localtime(now).minute * 60) / 86400
    expected = max(1.0, elapsed * SYNCS_PER_DAY)
    avail = min(100, round(100 * (agg['s'] or 0) / expected))
    from .cdn_pay import paying, with_bonus
    paid, why = paying(node, start, s)
    fee = (tier or {}).get('fee', 0) if avail >= s.availability and node.space_gb >= s.min_space_gb else 0
    return {'month': start.isoformat(), 'gb': gb, 'customers_gb': round((agg['c'] or 0) / GB, 2),
            'boxes_gb': round((agg['p'] or 0) / GB, 2), 'tier': tier, 'next': nxt, 'availability': avail,
            'needs': s.availability, 'min_space_gb': s.min_space_gb, 'currency': s.currency,
            'fee': str(with_bonus(fee, node)) if fee else 0, 'credit': str(node.credit),
            'paid': paid, 'why': why, 'bonus_pct': node.bonus_pct,
            'pay_from': s.pay_from.isoformat() if paid is False and s.pay_from and s.pay_on else ''}


# ─────────────────────────── TapTap CDN credit pays the box's modules ───────────────────────────
def pay_orders_with_credit(box, orders, now=None):
    """A box whose owner chose to be paid in TapTap credit: its new module orders are paid from it at once."""
    from .ehs_store import activate
    node = getattr(box, 'cdn', None) if box.pk else None
    if node is None or node.payout != 'credit':
        return orders
    for o in orders:
        if o.status != 'pending' or o.amount <= 0:
            continue
        n = CdnNode.objects.filter(pk=node.pk, credit__gte=o.amount).update(credit=F('credit') - o.amount)
        if not n:
            continue
        o.method, o.reference, o.note = 'cdn', 'TapTap CDN credit', 'Paid with what the box earned in the TapTap CDN.'
        o.save(update_fields=['method', 'reference', 'note', 'updated_at'])
        activate(o, None, now=now)
    return orders


# ─────────────────────────── releases, housekeeping ───────────────────────────
def ensure_releases(now=None):
    """Every approved EasyHotSpot release becomes a CDN file (the GitHub archive, fingerprinted by TapTap) that every
    participating box keeps: updates then come from the box next door, checked against TapTap's fingerprint."""
    from .ehs_fleet import REPO
    from .models_fleet import EhsRelease
    keep = list(EhsRelease.objects.filter(status='approved').order_by('-approved_at', '-committed_at')[:2])
    made = 0
    for rel in keep:
        if not CdnObject.objects.filter(kind='release', version=rel.sha).exclude(status='retired').exists():
            CdnObject.objects.create(kind='release', name=f'easyhotspot-{rel.sha[:10]}.tar.gz',
                                     family='easyhotspot-release', version=rel.sha, priority=100,
                                     origin=f'https://codeload.github.com/{REPO}/tar.gz/{rel.sha}',
                                     content_type='application/gzip')
            made += 1
    if keep:
        CdnObject.objects.filter(kind='release').exclude(version__in=[r.sha for r in keep]) \
            .exclude(status='retired').update(status='retired')
    return made


def housekeeping(now=None, budget=2):
    """Every few minutes: fingerprints, vendor checks, releases, old tickets."""
    now = now or timezone.now()
    ensure_releases(now)
    done = 0
    for obj in CdnObject.objects.filter(status='new').order_by('-priority', 'created_at')[:budget]:
        fingerprint(obj, now)
        done += 1
    for c in CdnCandidate.objects.filter(status='new').order_by('-created_at')[:budget]:
        verify_candidate(c, now)
        done += 1
    probe_due(now)
    CdnObject.objects.filter(status='ready', expires_at__lte=now).update(status='retired')
    CdnTicket.objects.filter(created_at__lt=now - timedelta(days=45)).delete()
    from . import cdn_pay
    cdn_pay.close_due(now)
    return done


PROBE_EVERY = timedelta(minutes=30)


def probe(node, timeout=4):
    """Can TapTap reach the box's CDN port itself? A box that says it is reachable but isn't would only waste other
    boxes' time: it is left out of their sources until a probe gets through."""
    url = peer_url(node) + '/cdn/ping'
    try:
        if not on_internet(node.public_ip):
            raise Refused('Not an address on the internet.')
        with _open(url, timeout=timeout, outside=True) as r:
            data = json.loads(r.read(4096) or b'{}')
        ok = data.get('aid') == node.box.appliance_id
    except (OSError, ValueError, urllib.error.URLError, Refused):
        ok = False
    CdnNode.objects.filter(pk=node.pk).update(probe_ok=ok, probed_at=timezone.now())
    return ok


def probe_due(now=None, budget=10):
    now = now or timezone.now()
    due = online(now).filter(reachable=True).exclude(public_ip='').filter(
        Q(probed_at__isnull=True) | Q(probed_at__lt=now - PROBE_EVERY)).order_by('probed_at')[:budget]
    return sum(1 for n in due if probe(n))


def overview(now=None):
    now = now or timezone.now()
    start = timezone.localdate(now).replace(day=1)
    nodes = CdnNode.objects.filter(on=True)
    agg = CdnDay.objects.filter(day__gte=start).aggregate(c=Sum('customer_bytes'), p=Sum('peer_bytes'),
                                                          pt=Sum('partner_bytes'))
    return {'nodes': nodes.count(), 'online': online(now).count(),
            'reachable': online(now).filter(reachable=True).count(),
            'space_gb': nodes.aggregate(s=Sum('space_gb'))['s'] or 0,
            'used_gb': round((nodes.aggregate(s=Sum('used_bytes'))['s'] or 0) / GB, 1),
            'objects': CdnObject.objects.filter(status='ready').count(),
            'customers_gb': round((agg['c'] or 0) / GB, 2), 'boxes_gb': round((agg['p'] or 0) / GB, 2),
            'partner_gb': round((agg['pt'] or 0) / GB, 2),
            'waiting': CdnObject.objects.filter(status='new').count() + CdnCandidate.objects.filter(status='new').count()}


def money(v):
    return Decimal(str(v or 0)).quantize(Decimal('0.01'))
