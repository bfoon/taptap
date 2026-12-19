"""
EasyHotSpot fleet: every working box on one map, whether it is up to date, and help requests from boxes.

Every EasyHotSpot box checks in every 10 minutes — connected to a TapTap account or not (apps/taptap/fleet.py on the
box):

    POST /api/fleet/v1/checkin          X-EHS-Signature: <Ed25519 signature of sha256(body)>
                                        Authorization: Bearer ttl_…   (only a box connected to an account)
    {v: 1, aid: "EHS-XXXX-…", pub, ts,
     box: {name, hostname, business, version, uptime, load, mem, disk, sessions, wans: [{name, up}], linked, tz, …},
     upd: {state, commit, newest, newest_title, urgency, checked, mode, error, scheduled_for, …},
     private: true            (the owner switched the check-in off: only help travels, the box stays off the map)
     help: [{id, category, urgent, message, contact: {name, phone, email}, page, health, by, at, status}],
     msgs: [{id, req, body, by, at}],   got: [support message ids the box has]}
     pkg: {packages: {name: {state, tier, reason, detail, …}}, failed, core_failed, building, repos, hotfixes: {…}}
    → {ok, now, next, box: {name, place, status}, check_updates,
       acked: {help: [ids], msgs: [ids], hotfix: ["<ref>:<state>"]}, help: [{id, ref, status, messages: [{id, body, by, at}]}],
       hotfixes: [signed package hotfixes — core/ehs_hotfix.py], hotfix_pub: TapTap's hotfix key}

Trust: the first check-in of an appliance id pins its key; later ones must be signed with it. A box that comes back
with a new key (reinstalled) is accepted when it shows the Link token of the router it belongs to, or once the old
key has been silent for KEY_SILENCE; otherwise it is refused (409) and the page says so.

Where: the address the check-in comes from, looked up once per address (core/ip_geo.py) — city level at best. Staff
can drag a box's pin to its real place; a router placed with Topology › Map a router wins too.

Up to date: the box says what it runs and what its updater is doing; TapTap also asks GitHub for the newest commit
of the EasyHotSpot branch every 10 minutes (EHS_FLEET_REPO / EHS_FLEET_BRANCH, GITHUB_TOKEN optional) and judges
each box against it — "Up to date", "Update downloaded", "Updating now", "Behind", "Update failed", "Updates off".

Help: a request reaches the support team at once — Platform › EasyHotSpot boxes › Help, an email to every support
agent with an address, and (a box connected to an account) a note in that business's TapTap support chat. Support
answers on the request's page; the answer reaches the box within a minute (boxes with an open request check in every
minute) and is sent again until the box confirms it.
"""
import datetime
import hashlib
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

from .appliance import APPLIANCE_RE, Refused, _api
from .auth_security import client_ip
from .models_fleet import EhsBox, EhsBoxHelp, EhsBoxHelpMessage
from . import ehs_store as S

logger = logging.getLogger('taptap.fleet')
MAX_BODY = 512 * 1024
CLOCK_SKEW = 15 * 60
OFFLINE_AFTER = timedelta(minutes=25)          # boxes check in every 10 minutes
KEY_SILENCE = timedelta(days=3)
GEO_MAX_AGE = timedelta(days=30)
EVERY, EVERY_HELP = 600, 60
EVERY_BRAIN = 120                   # a box that is the brain of TapTap routers: TapTap's changes reach it within 2 min
PER_MINUTE = 8                                 # check-ins per box per minute
NEW_PER_IP_DAY = 50                            # new appliance ids from one address per day
SOLVED_SHOWN = timedelta(days=7)
HEX64, HEX128 = re.compile(r'^[0-9a-f]{64}$'), re.compile(r'^[0-9a-f]{128}$')
UPDATE_STATES = {'current', 'available', 'downloading', 'ready', 'installing', 'failed', 'off', 'error', 'unknown'}
VERDICT_LABEL = dict(EhsBox.VERDICTS)
REPO = os.getenv('EHS_FLEET_REPO', 'bfoon/EasyHotSpot_Network')
BRANCH = os.getenv('EHS_FLEET_BRANCH', 'master')
HEAD_KEY = 'tt:fleet:newest'


# ─────────────────────────── the newest EasyHotSpot ───────────────────────────
def newest(force=False, cached_only=False):
    """{'sha', 'title', 'date'} of the newest commit boxes are offered (not "[skip update]"), or None. Cached; the
    5-minute housekeeping keeps it fresh, so a box's check-in never waits for GitHub (cached_only)."""
    if not force:
        hit = cache.get(HEAD_KEY)
        if hit is not None:
            return hit or None
        if cached_only:
            return cache.get(HEAD_KEY + ':last') or None
    head = {}
    url = f'https://api.github.com/repos/{REPO}/commits?' + urllib.parse.urlencode({'sha': BRANCH, 'per_page': 10})
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'TapTap-fleet/1'}
    if os.getenv('GITHUB_TOKEN'):
        headers['Authorization'] = f"Bearer {os.getenv('GITHUB_TOKEN')}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as r:
            commits = json.loads(r.read(1 << 20) or b'[]')
        try:
            S.record_commits(commits)                # every commit waits for TapTap's approval (core/ehs_store.py)
        except Exception:
            logger.exception('fleet: could not record releases')
        for c in commits if isinstance(commits, list) else []:
            msg = ((c.get('commit') or {}).get('message') or '')
            if '[skip update]' in msg.lower() or '[no update]' in msg.lower():
                continue
            head = {'sha': c.get('sha', ''), 'title': msg.strip().splitlines()[0][:160] if msg.strip() else '',
                    'date': ((c.get('commit') or {}).get('committer') or {}).get('date', '')}
            break
    except (urllib.error.URLError, OSError, ValueError) as e:
        logger.info('fleet: newest EasyHotSpot unknown: %s', e)
        cache.set(HEAD_KEY, cache.get(HEAD_KEY + ':last') or {}, 120)    # try again soon; keep the last one meanwhile
        return cache.get(HEAD_KEY + ':last') or None
    cache.set(HEAD_KEY, head, 600)
    if head:
        cache.set(HEAD_KEY + ':last', head, 7 * 86400)
    return head or None


def verdict(upd, head=None):
    """How the box stands with updates, against the newest commit TapTap knows."""
    upd = upd if isinstance(upd, dict) else {}
    state, commit = upd.get('state'), str(upd.get('commit') or '')
    if state in ('failed', 'installing', 'ready', 'off'):
        return 'failed' if state == 'failed' else state
    if state in ('available', 'downloading'):
        return 'behind'
    sha = (head or {}).get('sha', '')
    if state == 'current':
        if sha and commit and commit != sha and str(upd.get('checked') or '') < str(head.get('date') or ''):
            return 'behind'                       # newer than the box's last look: it gets it at its next check
        return 'current'
    if sha and commit:
        return 'current' if commit == sha else 'behind'
    return 'unknown'


def online(box, now=None):
    """Working now: it checked in lately (by its own check-in or its TapTap Link heartbeat). A private box is online
    too — it is only kept off the map and its details are not shown."""
    return box.last_seen >= (now or timezone.now()) - OFFLINE_AFTER


def seen_by_link(router, now=None):
    """The box's TapTap Link heartbeat (every ~20 s) keeps it listed as working even when its fleet check-in cannot
    get through — as long as the box is online, it is on the platform."""
    now = now or timezone.now()
    try:
        EhsBox.objects.filter(router=router, last_seen__lt=now - timedelta(minutes=2)) \
            .update(last_seen=now, went_offline_at=None)
    except Exception:                                   # noqa: BLE001 — never stops a Link heartbeat
        logger.debug('fleet: link seen %s', router, exc_info=True)


def place(box):
    """Where to draw the box: (lat, lng, how) — staff's pin, the router's mapped place, or its internet address."""
    if box.pin_lat is not None and box.pin_lng is not None:
        return box.pin_lat, box.pin_lng, 'pinned'
    r = box.router if box.router_id else None
    if r is not None and r.geo_lat is not None and r.geo_lng is not None:
        return r.geo_lat, r.geo_lng, 'mapped'
    if box.geo_lat is not None and box.geo_lng is not None:
        return box.geo_lat, box.geo_lng, 'country' if box.geo_source == 'country' else 'address'
    return None, None, ''


def place_text(box):
    bits = [b for b in (box.geo_city, box.geo_country) if b]
    return ', '.join(bits)


# ─────────────────────────── signatures ───────────────────────────
def _verify(pub_hex, raw, sig_hex):
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(bytes.fromhex(sig_hex), hashlib.sha256(raw).digest())
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _router_for_token(request):
    auth = request.META.get('HTTP_AUTHORIZATION', '')
    token = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
    if not token:
        return None
    from . import agent as link
    a = link.agent_for_token(token)
    return a.router if a else None


def _claimed_router(aid):
    from .models_appliance import ApplianceClaim
    c = ApplianceClaim.objects.select_related('router__business').filter(appliance_id=aid, status='active').first()
    return c.router if c else None


def _count(key, seconds):
    k = f'tt:fleet:rl:{key}'
    if cache.add(k, 1, seconds):
        return 1
    try:
        return cache.incr(k)
    except ValueError:
        cache.set(k, 1, seconds)
        return 1


# ─────────────────────────── the check-in ───────────────────────────
@_api
def api_checkin(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    return checkin(request)


def checkin(request):
    raw = request.body or b''
    if len(raw) > MAX_BODY:
        raise Refused(413, 'Check-in too large.', 'too_large')
    try:
        data = json.loads(raw)
    except ValueError:
        raise Refused(400, 'Not JSON.', 'bad_json')
    if not isinstance(data, dict) or data.get('v') != 1:
        raise Refused(400, 'Unknown check-in version.', 'bad_version')
    aid = str(data.get('aid') or '').strip().upper()
    pub = str(data.get('pub') or '').lower()
    sig = str(request.META.get('HTTP_X_EHS_SIGNATURE') or '').lower()
    if not APPLIANCE_RE.match(aid):
        raise Refused(400, 'This does not look like an EasyHotSpot appliance id.', 'bad_appliance')
    if not HEX64.match(pub) or not HEX128.match(sig) or not _verify(pub, raw, sig):
        raise Refused(403, 'The check-in is not signed by the key it names.', 'bad_sig')
    try:
        ts = int(data.get('ts'))
    except (TypeError, ValueError):
        ts = 0
    if abs(time.time() - ts) > CLOCK_SKEW:
        raise Refused(400, "The box's clock is wrong.", 'clock', now=int(time.time()))
    if _count(f'aid:{aid}', 60) > PER_MINUTE:
        raise Refused(429, 'Too many check-ins — slow down.', 'rate_limited')
    ip = client_ip(request)
    now = timezone.now()
    token_router = _router_for_token(request)
    head = None if data.get('private') else newest(cached_only=True)    # never waits for GitHub

    try:
        return _checkin_locked(data, aid, pub, ip, now, token_router, head)
    except _KeyConflict as kc:
        box = EhsBox.objects.filter(pk=kc.pk).first()
        if box is not None:
            stats = dict(box.stats or {})
            stats['key_conflict'] = kc.info
            EhsBox.objects.filter(pk=box.pk).update(last_seen=now, went_offline_at=None, stats=stats)
        raise Refused(409, 'TapTap knows this box with another key. If it was reinstalled, connect it to its TapTap '
                           'account once (or wait 3 days) and it is accepted again — TapTap support can also accept '
                           "the new key on the box's page.", 'key_mismatch')


class _KeyConflict(Exception):
    def __init__(self, pk, info):
        super().__init__("key conflict")
        self.pk, self.info = pk, info


def _checkin_locked(data, aid, pub, ip, now, token_router, head):
    with transaction.atomic():
        box = EhsBox.objects.select_for_update().filter(appliance_id=aid).first()
        if box is None:
            if _count(f'new:{ip}', 86400) > NEW_PER_IP_DAY:
                raise Refused(429, 'Too many new boxes from this address today.', 'rate_limited')
            box = EhsBox(appliance_id=aid, pub=pub, last_seen=now)
        elif box.pub != pub:
            claimed = _claimed_router(aid)
            vouched = token_router is not None and (token_router == claimed or token_router.pk == box.router_id)
            if not vouched and box.last_seen > now - KEY_SILENCE:
                # still listed as working, marked "came back with a new key": staff accept it on its page
                # (Platform › EasyHotSpot boxes › the box) — nothing it says is taken until then. Recorded after
                # this transaction (a refusal rolls it back).
                raise _KeyConflict(box.pk, {'at': now.isoformat(), 'ip': ip, 'pub': pub,
                                            'version': str((data.get('box') or {}).get('version') or '')[:40]})
            box.pub, box.key_changed_at = pub, now
            (box.stats or {}).pop('key_conflict', None)
        if not data.get('private'):
            head = S.head_for(box) or (None if S.approving() else head)   # judged against what it may install
        _note_box(box, data, ip, now, token_router, head)
        from . import ehs_brain as BR                  # the MikroTiks it is the brain of: TapTap's changes go through it
        if not box.private:
            box.stats['brain_map'] = {str(k): v for k, v in
                                      BR.note_brains(box, (box.stats or {}).get('brains') or [], now).items()}
        S.absorb_box(box, data, now)
        box.save()
        from . import ehs_hotfix as HF               # packages that would not install, and TapTap's fixes for them
        hf_acked, hotfixes = HF.take_box(box, data, now)
        EhsBox.objects.filter(pk=box.pk).update(packages=box.packages, packages_at=box.packages_at)
        acked, hl = _take_help(box, data, now)
        acked['handoff'] = BR.take_results(box, data.get('handoffs'), now)
        if data.get('deletes'):                        # deleted on the box: deleted here too, TapTap's way
            from . import ehs_deletes as ED
            acked['deletes'] = ED.apply(box, data.get('deletes'))
        handoffs = BR.out_for(box, now) if not box.private else []
        new_orders = S.take_orders(box, data.get('orders'), now)
        if new_orders:                      # an owner paid in TapTap CDN credit: it pays the modules first
            from .cdn import pay_orders_with_credit
            pay_orders_with_credit(box, new_orders, now)
        S.take_report(box, data.get('upd'), now)
        S.note_reported(box, data.get('upd'))
        _take_incidents(box, data.get('incidents'), now)
        got = [g for g in (data.get('got') or []) if isinstance(g, int)][:500]
        if got:
            EhsBoxHelpMessage.objects.filter(help__box=box, from_support=True, pk__in=got, delivered_at__isnull=True) \
                .update(delivered_at=now)
        ask_check = box.wants_update_check
        if ask_check:
            EhsBox.objects.filter(pk=box.pk).update(wants_update_check=False)
    for h in hl:
        _announce(h)
    S.after_orders(new_orders)
    if not box.private and (box.geo_ip != box.ip or box.geo_at is None or box.geo_at < now - GEO_MAX_AGE):
        _geolocate_soon(box)
    open_help = box.help_requests.exclude(status='solved').exists() or S.has_pending(box) or bool(hotfixes) or \
        box.hotfixes.filter(state='applying').exists()          # a hotfix under way: hear how it went within a minute
    acked['hotfix'] = hf_acked
    if handoffs or BR.waiting(box):
        open_help = True                    # TapTap changes wait for the box: hear back within a minute
    every = EVERY_HELP if open_help else (EVERY_BRAIN if (box.stats or {}).get('brain_map') else EVERY)
    plans = plans_for(box)
    return {'ok': True, 'plans_complete': bool(plans) and plans_complete(plans),
            'plans_business': str(box.business_id or '') if plans else '', 'now': int(time.time()), 'next': every, 'handoffs': handoffs,
            'box': {'name': box.name, 'place': place_text(box), 'status': '' if box.private else VERDICT_LABEL.get(box.verdict, '')},
            'check_updates': bool(ask_check), 'acked': acked, 'help': _help_out(box, now),
            'license': S.license_for(box, now), 'updates': S.updates_for(box), 'orders': S.orders_out(box, now),
            'hotfixes': hotfixes, 'hotfix_pub': HF.public_key(), 'plans': plans}


INCIDENT_REF = re.compile(r'^[\w.-]{1,40}$')


def _epoch(v, now):
    """A box's epoch seconds → a time, or None when it is not a plausible one (60 days back … an hour ahead)."""
    try:
        t = datetime.datetime.fromtimestamp(int(v), tz=datetime.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    if t > now + datetime.timedelta(hours=1) or t < now - datetime.timedelta(days=60):
        return None
    return t


def _take_incidents(box, items, now):
    """What the box's web guardian and health watch went through (agent/webguard.py, apps/taptap/fleet.py): kept one
    per (box, ref), updated as the box tells more."""
    from .models_fleet import EhsBoxIncident
    if not isinstance(items, list):
        return 0
    n = 0
    for it in items[:30]:
        if not isinstance(it, dict) or not INCIDENT_REF.match(str(it.get('ref') or it.get('id') or '')):
            continue
        started = _epoch(it.get('started'), now)
        if started is None:
            continue
        steps = []
        for x in (it.get('steps') or [])[:12]:
            if isinstance(x, dict):
                at = _epoch(x.get('at'), now)
                steps.append({'at': at.isoformat() if at else '', 'what': _clean(x.get('what'), 200),
                              'ok': bool(x.get('ok'))})
        state = 'open' if it.get('state') == 'open' else 'fixed'
        EhsBoxIncident.objects.update_or_create(
            box=box, ref=str(it.get('ref') or it.get('id')),
            defaults={'kind': 'hardware' if it.get('kind') == 'hardware' else 'web', 'state': state,
                      'stuck': bool(it.get('stuck')) and state == 'open', 'title': _clean(it.get('title'), 200) or 'Trouble',
                      'cause': _clean(it.get('cause'), 300), 'hw': _clean(it.get('hw'), 12), 'steps': steps,
                      'log': _clean(it.get('log'), 2000), 'started_at': started,
                      'ended_at': _epoch(it.get('ended'), now) if state == 'fixed' else None})
        n += 1
    return n


def _clean(v, n):
    return str(v if v is not None else '')[:n]


def _note_box(box, data, ip, now, token_router, head=None):
    went_back = box.pk and box.went_offline_at is not None
    box.private = bool(data.get('private'))
    box.ip, box.last_seen, box.went_offline_at = ip[:64], now, None
    box.checkins = (box.checkins or 0) + 1
    router = token_router or _claimed_router(box.appliance_id)
    if router is not None:
        box.router, box.business = router, router.business
    if box.private:                                  # the owner switched it off: nothing about the box is kept
        box.stats, box.update, box.verdict = {}, {}, 'unknown'
        return
    b = data.get('box') if isinstance(data.get('box'), dict) else {}
    u = data.get('upd') if isinstance(data.get('upd'), dict) else {}
    box.name = _clean(router.name if router is not None else (b.get('name') or box.name), 120)
    box.hostname, box.owner_name = _clean(b.get('hostname'), 63), _clean(b.get('business'), 120)
    box.version = _clean(b.get('version') or u.get('version'), 40)
    commit = _clean(u.get('commit'), 40).lower()
    box.commit = commit if re.match(r'^[0-9a-f]{7,40}$', commit) else ''
    upd = {k: _clean(u.get(k), 200) for k in ('state', 'newest', 'newest_title', 'urgency', 'newest_status', 'checked',
                                               'mode', 'error', 'scheduled_for', 'hold_until', 'installed_at')
           if u.get(k) not in (None, '')}
    if upd.get('state') not in UPDATE_STATES:
        upd['state'] = 'unknown'
    box.update = upd
    box.verdict = verdict(dict(upd, commit=box.commit), head)
    wans = [{'name': _clean(w.get('name'), 20), 'up': bool(w.get('up'))} for w in (b.get('wans') or [])[:12]
            if isinstance(w, dict)]
    stats = {'wans': wans}
    for k in ('uptime', 'load', 'mem', 'disk', 'sessions'):
        try:
            stats[k] = int(b.get(k)) if b.get(k) is not None else None
        except (TypeError, ValueError):
            stats[k] = None
    stats.update({'linked': bool(b.get('linked')), 'link_ok': bool(b.get('link_ok')), 'tz': _clean(b.get('tz'), 40),
                  'os': _clean(b.get('os'), 60), 'back_at': now.isoformat() if went_back else ''})
    if isinstance(data.get('data'), dict):          # the hotspot in numbers (apps/taptap/boxdata.py on the box)
        stats['hotspot'] = hotspot_numbers(data['data'])
    if isinstance(data.get('brains'), list):        # the MikroTiks the box is the brain for
        stats['brains'] = brain_routers(data['brains'])
    box.stats = stats


def _int(v, hi=10 ** 9):
    try:
        return max(0, min(int(v), hi))
    except (TypeError, ValueError):
        return 0


def _amount(v):
    try:
        d = Decimal(str(v))
        return str(d.quantize(Decimal('0.01'))) if Decimal(0) <= d < Decimal(10 ** 12) else '0.00'
    except (InvalidOperation, ValueError, TypeError):
        return '0.00'


VOUCHER_STATES = ('unused', 'active', 'exhausted', 'expired', 'disabled')


def hotspot_numbers(d):
    """What the box says about its business — totals only, cleaned and bounded."""
    v = d.get('vouchers') if isinstance(d.get('vouchers'), dict) else {}
    sales = d.get('sales') if isinstance(d.get('sales'), dict) else {}
    out = {'at': _int(d.get('at'), 2 ** 33), 'sessions': _int(d.get('sessions')),
           'vouchers': {k: _int(v.get(k)) for k in VOUCHER_STATES if k in v},
           'plans': _int(d.get('plans')), 'plans_no_price': _int(d.get('plans_no_price')),
           'plans_in_bin': _int(d.get('plans_in_bin')), 'members': _int(d.get('members')),
           'currency': _clean(d.get('currency'), 8),
           'sales': {k: {'amount': _amount((sales.get(k) or {}).get('amount')), 'count': _int((sales.get(k) or {}).get('count'))}
                     for k in ('today', 'd7', 'd30') if isinstance(sales.get(k), dict)}}
    r = d.get('routers') if isinstance(d.get('routers'), dict) else {}
    if r:
        out['routers'] = {k: _int(r.get(k), 10000) for k in ('total', 'online', 'brain')}
    return out


def brain_routers(items):
    out = []
    for r in items[:50]:
        if not isinstance(r, dict):
            continue
        macs = [m.upper() for m in (r.get('macs') or [])[:12] if isinstance(m, str) and re.match(r'^[0-9A-Fa-f:]{17}$', m)]
        out.append({'id': _clean(r.get('id'), 32), 'name': _clean(r.get('name'), 60), 'identity': _clean(r.get('identity'), 80),
                    'serial': _clean(r.get('serial'), 40), 'macs': macs, 'host': _clean(r.get('host'), 45),
                    'version': _clean(r.get('version'), 40), 'board': _clean(r.get('board'), 60),
                    'online': bool(r.get('online'))})
    return out


def plans_for(box):
    """This business's plans with their price, for the box to fill in or compare its own (apps/taptap/boxdata.py)."""
    if box.private or box.business_id is None:
        return []
    from .models import VoucherPlan
    out = []
    # alive and in the bin: the box follows them like a MikroTik does — off here is off there, deleted here is
    # deleted (or binned with its vouchers) there, restored here comes back there (apps/taptap/boxdata.py on the box)
    for p in VoucherPlan.all_objects.filter(business_id=box.business_id).order_by('name')[:PLANS_MAX]:
        out.append({'id': str(p.pk), 'name': p.name, 'profile': p.mikrotik_profile_name or p.name,
                    'price': str(p.price), 'minutes': int(p.duration_minutes or 0), 'free': bool(p.is_free),
                    'active': bool(p.active), 'deleted': p.deleted_at is not None})
    return out


PLANS_MAX = 1000


def plans_complete(plans):
    """True when the list holds every plan of the business: a plan the box follows that is missing from it was
    deleted here for good (purged from the bin)."""
    return len(plans) < PLANS_MAX


# ─────────────────────────── help requests ───────────────────────────
def _new_ref():
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    for _ in range(20):
        ref = 'H-' + ''.join(secrets.choice(alphabet) for _ in range(5))
        if not EhsBoxHelp.objects.filter(ref=ref).exists():
            return ref
    return 'H-' + secrets.token_hex(4).upper()


def _when(value, default):
    from django.utils.dateparse import parse_datetime
    try:
        d = parse_datetime(str(value or ''))
    except ValueError:
        d = None
    return d if d is not None and abs((d - default).total_seconds()) < 400 * 86400 else default


def _take_help(box, data, now):
    """The box's help requests and messages. Returns (acked ids, requests that are new).

    In order: new requests, then messages, then status changes — so "my answer, and it's solved" in one check-in ends
    solved, not reopened by its own last message."""
    acked, new, changes = {'help': [], 'msgs': []}, [], []
    cats = dict(EhsBoxHelp.CATEGORIES)
    for h in (data.get('help') or [])[:20]:
        if not isinstance(h, dict) or not str(h.get('id') or '').strip():
            continue
        ref = _clean(h.get('id'), 36)
        msg = _clean(h.get('message'), 4000).strip()
        hr = EhsBoxHelp.objects.filter(box=box, box_ref=ref).first()
        if hr is None:
            if not msg:
                continue
            c = h.get('contact') if isinstance(h.get('contact'), dict) else {}
            health = h.get('health') if isinstance(h.get('health'), dict) else {}
            if len(json.dumps(health)) > 64 * 1024:
                health = {'note': 'health report too large — left out'}
            try:
                with transaction.atomic():
                    hr = EhsBoxHelp.objects.create(
                        box=box, box_ref=ref, ref=_new_ref(), business=box.business,
                        category=h.get('category') if h.get('category') in cats else 'other', urgent=bool(h.get('urgent')),
                        message=msg, contact_name=_clean(c.get('name'), 120), contact_phone=_clean(c.get('phone'), 40),
                        contact_email=_clean(c.get('email'), 254), sent_by=_clean(h.get('by'), 150),
                        page=_clean(h.get('page'), 300), health=health, asked_at=_when(h.get('at'), now),
                        status='solved' if h.get('status') == 'solved' else 'new',
                        solved_at=now if h.get('status') == 'solved' else None)
                    EhsBoxHelpMessage.objects.create(help=hr, from_support=False, author_name=hr.contact_name or hr.sent_by,
                                                     body=msg)
            except IntegrityError:
                hr = EhsBoxHelp.objects.filter(box=box, box_ref=ref).first()
                if hr is None:
                    continue
                changes.append((hr, h))
            else:
                new.append(hr)
        else:
            changes.append((hr, h))
        acked['help'].append(ref)
    for m in (data.get('msgs') or [])[:50]:
        if not isinstance(m, dict):
            continue
        hr = EhsBoxHelp.objects.filter(box=box, box_ref=_clean(m.get('req'), 36)).first()
        mid, body = _clean(m.get('id'), 36), _clean(m.get('body'), 4000).strip()
        if hr is None or not mid:
            continue                                  # its request comes first: the box sends this again
        if body and not hr.messages.filter(box_ref=mid).exists():
            try:
                with transaction.atomic():
                    EhsBoxHelpMessage.objects.create(help=hr, from_support=False, box_ref=mid, body=body,
                                                     author_name=_clean(m.get('by'), 150))
            except IntegrityError:
                pass
            else:
                hr.status, hr.solved_at = 'waiting', None
                hr.save(update_fields=['status', 'solved_at', 'updated_at'])
                _chat_note(hr, f'💬 The box added to {hr.ref}: {body[:300]}')
        acked['msgs'].append(mid)
    for hr, h in changes:
        hr.refresh_from_db(fields=['status', 'solved_at'])
        if h.get('status') == 'solved' and hr.status != 'solved':
            hr.status, hr.solved_at = 'solved', now                  # solved on the box
            hr.save(update_fields=['status', 'solved_at', 'updated_at'])
            _chat_note(hr, f'✅ {hr.ref} was marked solved on the box.')
        elif h.get('status') == 'open' and hr.status == 'solved':
            hr.status, hr.solved_at = 'waiting', None                # opened again on the box
            hr.save(update_fields=['status', 'solved_at', 'updated_at'])
    return acked, new


def _help_out(box, now):
    out = []
    for hr in box.help_requests.filter(updated_at__gte=now - timedelta(days=60)).order_by('-updated_at')[:30]:
        if hr.status == 'solved' and (hr.solved_at or now) < now - SOLVED_SHOWN:
            continue
        msgs = [{'id': m.pk, 'body': m.body, 'by': m.author_name or 'TapTap support', 'at': m.created_at.isoformat()}
                for m in hr.messages.filter(from_support=True, delivered_at__isnull=True)[:20]]
        out.append({'id': hr.box_ref, 'ref': hr.ref, 'status': 'solved' if hr.status == 'solved' else 'open',
                    'messages': msgs})
    return out


def answer(hr, user, body):
    """A support agent answers: it goes to the box at its next check-in (within a minute)."""
    from .chat import display_name
    body = (body or '').strip()
    if not body:
        raise ValueError('Type an answer first.')
    first = (display_name(user) or 'TapTap').split(' ')[0]
    m = EhsBoxHelpMessage.objects.create(help=hr, from_support=True, author=user, body=body[:4000],
                                         author_name=f'{first} · TapTap support')
    fields = ['status', 'updated_at']
    hr.status = 'open'
    if not hr.assigned_to_id:
        hr.assigned_to = user
        fields.append('assigned_to')
    hr.solved_at = None
    hr.save(update_fields=fields + ['solved_at'])
    _chat_note(hr, f'🛟 TapTap support answered {hr.ref}: {body[:300]}')
    return m


def set_solved(hr, user, solved=True):
    hr.status, hr.solved_at = ('solved', timezone.now()) if solved else ('open', None)
    hr.save(update_fields=['status', 'solved_at', 'updated_at'])
    if solved:
        _chat_note(hr, f'✅ TapTap support closed {hr.ref}.')


def open_count():
    return EhsBoxHelp.objects.filter(status__in=('new', 'waiting')).count()


# ─────────────────────────── telling people ───────────────────────────
def _site():
    return (getattr(settings, 'SITE_URL', '') or '').rstrip('/')


def help_url(hr):
    from django.urls import reverse
    return _site() + reverse('platform_box_help', args=[hr.ref])


def _chat_note(hr, text):
    """A box connected to an account: its business's TapTap support conversation shows the request and the answers."""
    if hr.business_id is None:
        return
    try:
        from . import chat
        from .models_chat import ChatMessage
        thread = hr.chat_thread or chat.support_thread(hr.business)
        m = ChatMessage.objects.create(thread=thread, sender=None, body=text[:4000], system=True,
                                       page_url=help_url(hr)[:300], page_title=f'Box help {hr.ref}'[:120],
                                       meta={'ehs_help': hr.ref})
        thread.last_at = m.created_at
        fields = ['last_at']
        if thread.support_status != 'open' and hr.status != 'solved':
            thread.support_status = 'open'
            fields.append('support_status')
        thread.save(update_fields=fields)
        if hr.chat_thread_id != thread.pk:
            EhsBoxHelp.objects.filter(pk=hr.pk).update(chat_thread=thread)
            hr.chat_thread = thread
    except Exception:
        logger.exception('fleet chat note %s', hr.ref)


def _announce(hr):
    """A new request: the support team hears about it at once."""
    box = hr.box
    who = box.name or box.hostname or box.appliance_id
    _chat_note(hr, f'🛟 Help request {hr.ref} from the EasyHotSpot box “{who}”'
                   f'{" — URGENT, customers are offline" if hr.urgent else ""}: {hr.message[:500]}')
    try:
        from django.core.mail import send_mail
        from .chat import agents
        to = sorted({u.email for u in agents() if u.email})
        if not to:
            return
        lines = [hr.message, '', f'Box: {who} ({box.appliance_id}) · {place_text(box) or box.ip}',
                 f'Version: {box.version} · {VERDICT_LABEL.get(box.verdict, "")}',
                 f'Contact: {hr.contact_name or hr.sent_by} {hr.contact_phone} {hr.contact_email}'.strip(),
                 f'Business: {box.business.business_name}' if box.business_id else 'Not connected to a TapTap account',
                 '', f'Answer it: {help_url(hr)}']
        send_mail(f'{"[URGENT] " if hr.urgent else ""}Box help {hr.ref}: {hr.message[:70]}', '\n'.join(lines),
                  getattr(settings, 'DEFAULT_FROM_EMAIL', None), to, fail_silently=True)
    except Exception:
        logger.exception('fleet help email %s', hr.ref)


# ─────────────────────────── where boxes are ───────────────────────────
def _geolocate_soon(box):
    try:
        from .tasks import fleet_geolocate
        fleet_geolocate.delay(box.pk)
    except Exception:                 # no broker: the 5-minute housekeeping places it
        logger.debug('fleet geolocate queue', exc_info=True)


def geolocate(box):
    from . import ip_geo
    ip = box.ip
    hit = cache.get(f'tt:fleet:geo:{ip}')
    p = hit if hit is not None else ip_geo.locate(ip)
    if hit is None:
        cache.set(f'tt:fleet:geo:{ip}', p or {}, 86400 if p else 3600)
    fields = {'geo_ip': ip, 'geo_at': timezone.now()}
    if p:
        fields.update(geo_lat=p['lat'], geo_lng=p['lng'], geo_city=p['city'], geo_region=p['region'],
                      geo_country=p['country'], geo_cc=p['cc'], geo_isp=p['isp'], geo_source=p['source'])
    EhsBox.objects.filter(pk=box.pk, ip=ip).update(**fields)
    return p


def housekeeping(now=None):
    """Every 5 minutes: place boxes that have no place yet, judge every box against the newest version, note which
    went quiet."""
    now = now or timezone.now()
    head = newest(force=True)
    try:
        S.describe()
    except Exception:
        logger.exception('fleet: could not describe releases')
    approved, approving = list(S._approved()), S.approving()
    placed = 0
    for box in EhsBox.objects.filter(private=False).exclude(ip='').order_by('-last_seen')[:2000]:
        if box.geo_ip != box.ip or box.geo_at is None or box.geo_at < now - GEO_MAX_AGE:
            if placed < 60:              # spread the lookups out
                geolocate(box)
                placed += 1
        v = verdict(dict(box.update or {}, commit=box.commit),
                    S.head_for(box, approved) or (None if approving else head))
        if v != box.verdict:
            EhsBox.objects.filter(pk=box.pk).update(verdict=v)
    gone = EhsBox.objects.filter(last_seen__lt=now - OFFLINE_AFTER, went_offline_at__isnull=True)
    n = gone.update(went_offline_at=now)
    try:
        from .ehs_brain import housekeeping as brain_housekeeping
        handed = brain_housekeeping(now)
    except Exception:
        logger.exception('fleet: handed commands')
        handed = {}
    return {'placed': placed, 'offline': n, 'handed': handed}


# ─────────────────────────── for the pages ───────────────────────────
def box_json(box, now=None):
    now = now or timezone.now()
    lat, lng, how = place(box)
    st = box.stats or {}
    wans = st.get('wans') or []
    return {'id': box.pk, 'aid': box.appliance_id, 'name': box.name or box.hostname or box.appliance_id,
            'business': box.business.business_name if box.business_id else '', 'owner': box.owner_name,
            'online': online(box, now), 'private': box.private, 'verdict': box.verdict,
            'verdict_label': VERDICT_LABEL.get(box.verdict, ''), 'version': box.version, 'commit': box.commit[:8],
            'lat': lat, 'lng': lng, 'how': how, 'place': place_text(box), 'cc': box.geo_cc, 'isp': box.geo_isp,
            'seen': box.last_seen.isoformat(), 'seen_ago': int((now - box.last_seen).total_seconds()),
            'sessions': st.get('sessions'), 'uptime': st.get('uptime'), 'load': st.get('load'),
            'wans_up': sum(1 for w in wans if w.get('up')), 'wans': len(wans),
            'help': getattr(box, 'open_help', None), 'pages_down': getattr(box, 'pages_down', None),
            'url': f'/platform/boxes/{box.pk}/'}


def summary(boxes, now=None):
    now = now or timezone.now()
    on = [b for b in boxes if online(b, now)]
    by = {}
    for b in on:
        by[b.verdict] = by.get(b.verdict, 0) + 1
    versions = {}
    for b in on:
        k = b.commit[:8] or (b.version and f'v{b.version}') or '?'
        versions[k] = versions.get(k, 0) + 1
    return {'total': len(boxes), 'online': len(on), 'offline': sum(1 for b in boxes if not b.private) - len(on),
            'private': sum(1 for b in boxes if b.private), 'current': by.get('current', 0),
            'behind': by.get('behind', 0) + by.get('ready', 0) + by.get('installing', 0),
            'failed': by.get('failed', 0), 'off': by.get('off', 0), 'unknown': by.get('unknown', 0),
            'pct': round(100 * by.get('current', 0) / len(on)) if on else 0,
            'versions': sorted(versions.items(), key=lambda kv: -kv[1])[:6]}
