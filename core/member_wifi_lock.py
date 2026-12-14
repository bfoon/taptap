"""Wi-Fi router lock — a member's login only works through their own Wi-Fi router.

Why: members share their username and password, and every friend who uses it is a voucher not sold. A member
whose home or shop router is plugged into the hotspot network shows up on the hotspot with *that router's* MAC and
IP address (the router does NAT). Locking the member to that MAC and/or IP makes the login useless anywhere else.

How it is enforced (no change to the router's configuration, works on MikroTik and EasyHotSpot boxes alike):

* **Portal:** a login from another place is refused with a clear page ("this membership works on its own Wi-Fi").
* **Live sync:** every session of a locked member is checked against its routers. A session from anywhere else
  is disconnected (with its login cookie) after it is seen twice in a row — so a member who leaves their router
  and logs in elsewhere is cut off within seconds, even through the router's own login page.
* Members are otherwise never disconnected by TapTap (core/device_lock.protected_member); the lock is the
  owner's explicit choice, per member or per Member Plan.

A place matches when every filled field matches: MAC (exact), IP (exact, a network such as 10.5.60.0/24, or a
range 10.5.50.10-10.5.50.20). **Learning** locks a member to the router(s) of their next logins: turn it on (or set
the plan rule) and the first place the router sees them at becomes theirs. Learning uses what the router reports,
never what a phone claims.

Sightings (where each member's sessions came from) feed the "lock to where they are" buttons and the sharing
radar: members seen at more places than their plan allows.
"""
from __future__ import annotations

import ipaddress
import logging
from datetime import timedelta

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

from .device_lock import norm_mac

logger = logging.getLogger('taptap.wifilock')

MAX_PLACES = 5
STRIKES_TO_KICK = 2       # readings in a row from a wrong place before the session is removed
KICK_EVERY = 20           # seconds: one MAC is removed again at most this often
SIGHT_EVERY = 600         # seconds: a sighting is written at most this often per member and MAC
HISTORY_EVERY = 900       # seconds: one refused place is written to the member's history at most this often
RADAR_DAYS = 7


class LockError(ValueError):
    """A problem the person can fix; the message is shown as is."""


# ─────────────────────────── matching ───────────────────────────
def norm_ip_rule(text):
    """'10.5.50.7' · '10.5.60.0/24' · '10.5.50.10-10.5.50.20' → canonical text; '' stays ''. Raises LockError."""
    t = str(text or '').strip().replace(' ', '')
    if not t:
        return ''
    try:
        if '-' in t:
            a, b = (ipaddress.IPv4Address(x) for x in t.split('-', 1))
            if int(b) < int(a):
                a, b = b, a
            return f'{a}-{b}' if a != b else str(a)
        if '/' in t:
            net = ipaddress.IPv4Network(t, strict=False)
            return str(net.network_address) if net.prefixlen == 32 else str(net)
        return str(ipaddress.IPv4Address(t))
    except ValueError:
        raise LockError(f'“{text}” is not an IP address, network (10.5.60.0/24) or range (10.5.50.10-10.5.50.20).')


def ip_in(rule, ip):
    if not rule or not ip:
        return False
    try:
        addr = ipaddress.IPv4Address(str(ip).strip())
        if '-' in rule:
            a, b = (ipaddress.IPv4Address(x) for x in rule.split('-', 1))
            return a <= addr <= b
        if '/' in rule:
            return addr in ipaddress.IPv4Network(rule, strict=False)
        return addr == ipaddress.IPv4Address(rule)
    except ValueError:
        return False


def place_matches(place, mac, ip):
    pm, pi = getattr(place, 'mac', '') or '', getattr(place, 'ip', '') or ''
    if not pm and not pi:
        return False
    if pm and norm_mac(mac) != pm:
        return False
    if pi and not ip_in(pi, ip):
        return False
    return True


def _places(lock):
    cached = getattr(lock, '_prefetched_objects_cache', {}).get('places')
    return list(cached) if cached is not None else list(lock.places.all())


def check(lock, mac, ip):
    """'ok' (with the place), 'learn' (a new place may be learned) or 'refused'."""
    places = _places(lock)
    for p in places:
        if place_matches(p, mac, ip):
            return 'ok', p
    if lock.learn and len(places) < max(1, lock.max_places) and (norm_mac(mac) or (lock.match == 'ip' and ip)):
        return 'learn', None
    if not places:
        return 'ok', None          # nothing to hold the member to yet (learning off, no routers): not enforced
    return 'refused', None


def lock_for(voucher):
    if getattr(voucher, 'login_type', '') != 'member':
        return None
    from .models import MemberWifiLock
    return MemberWifiLock.objects.filter(member=voucher, enabled=True).prefetch_related('places').first()


def describe(lock):
    names = [p.label or p.mac or p.ip for p in _places(lock)]
    if not names:
        return 'its own Wi-Fi router'
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' or ' + names[-1]


# ─────────────────────────── portal ───────────────────────────
def portal_block(voucher, mac='', ip=''):
    """The portal's answer for a member logging in from somewhere else, or None when the login may go on."""
    try:                                 # Home + Roam plans: roaming data decides away from home (core/family_roam.py)
        from .family_roam import governs, portal_block as roam_block
        if governs(voucher) is not None:
            return roam_block(voucher, mac, ip)
    except Exception:
        logger.exception('home + roam portal check for %s', getattr(voucher, 'code', ''))
    try:
        lock = lock_for(voucher)
        if not lock:
            return None
        state, _ = check(lock, mac, ip)
        if state != 'refused':
            return None
    except Exception:
        logger.exception('wifi lock portal check for %s', getattr(voucher, 'code', ''))
        return None              # the lock must never stop a login because of a fault of its own
    _note_refused(voucher, lock, mac, ip, where='portal')
    biz = voucher.business
    return {'success': False, 'blocked': True, 'kind': 'locked', 'code': voucher.code, 'can_accept': False,
            'title': 'This membership works on its own Wi-Fi',
            'message': f'{voucher.code} can only be used through {describe(lock)}. Connect there, or buy a voucher to browse here.',
            'contact': biz.phone or '', 'keep': ''}


# ─────────────────────────── live sync ───────────────────────────
def _note_sighting(router, v, mac, ip, host=''):
    if not mac:
        return
    key = f'wl:seen:{v.pk}:{mac}:{ip}'
    if cache.get(key):
        return
    cache.set(key, 1, SIGHT_EVERY)
    from django.db.models import F
    from .models import MemberWifiSighting
    now = timezone.now()
    n = MemberWifiSighting.objects.filter(member=v, mac=mac).update(ip=ip[:45], router=router, last_seen=now, seen=F('seen') + 1,
                                                                    **({'host': host[:80]} if host else {}))
    if not n:
        try:
            with transaction.atomic():
                MemberWifiSighting.objects.create(business_id=v.business_id, member=v, router=router, mac=mac, ip=ip[:45],
                                                  host=host[:80], last_seen=now)
        except IntegrityError:
            pass


def _note_refused(v, lock, mac, ip, where='router'):
    from django.db.models import F
    from .models import MemberWifiLock
    MemberWifiLock.objects.filter(pk=lock.pk).update(refused=F('refused') + 1, last_refused_at=timezone.now(),
                                                     last_refused_mac=norm_mac(mac), last_refused_ip=str(ip or '')[:45])
    key = f'wl:hist:{v.pk}:{norm_mac(mac)}:{ip}'
    if cache.get(key):
        return
    cache.set(key, 1, HISTORY_EVERY)
    from .voucher_history import record
    where_txt = 'refused on the portal' if where == 'portal' else 'disconnected'
    record(v, 'enforced', source='auto', reason='Not on its Wi-Fi router',
           text=f'Login from {norm_mac(mac) or "?"} / {ip or "?"} {where_txt} — {v.code} is locked to {describe(lock)}')


def _learn(router, v, lock, mac, ip):
    from .models import MemberWifiPlace
    mac = norm_mac(mac)
    place = MemberWifiPlace(lock=lock, learned=True, last_ok_at=timezone.now(),
                            label=f'Learned on {timezone.localtime():%d %b}',
                            mac='' if lock.match == 'ip' else mac, ip=str(ip or '') if lock.match in ('ip', 'mac_ip') else '')
    if not place.mac and not place.ip:
        return None
    place.save()
    lock._prefetched_objects_cache = {}               # the next check sees the new place
    from .voucher_history import record
    record(v, 'device', source='auto', text=f'Locked to the Wi-Fi router it logged in from ({place.mac or place.ip}'
                                                f'{" / " + place.ip if place.mac and place.ip else ""}) on {router.name}')
    return place


def _plan_locks(members):
    """Members without a lock whose Member Plan says "lock to their first router": give them a learning lock."""
    from .models import MemberWifiLock, PlanWifiLock
    from .models_member_plans import MemberPlanAssignment
    ids = [v.pk for v in members if not cache.get(f'wl:plan:{v.pk}')]     # each member looked at once a minute
    if not ids:
        return
    cache.set_many({f'wl:plan:{i}': 1 for i in ids}, 60)
    have = set(MemberWifiLock.objects.filter(member_id__in=ids).values_list('member_id', flat=True))
    todo = [i for i in ids if i not in have]
    if not todo:
        return
    plan_of = dict(MemberPlanAssignment.objects.filter(member_id__in=todo).values_list('member_id', 'plan_id'))
    rules = {r.plan_id: r for r in PlanWifiLock.objects.filter(plan_id__in=set(plan_of.values()), learn_first=True)}
    from .models import PlanRoamRule        # Home + Roam plans learn the home router too (core/family_roam.py)
    roam = set(PlanRoamRule.objects.filter(plan_id__in=set(plan_of.values()), enabled=True).values_list('plan_id', flat=True))
    by_id = {v.pk: v for v in members}
    for mid, pid in plan_of.items():
        r = rules.get(pid)
        if r or pid in roam:
            try:
                with transaction.atomic():
                    MemberWifiLock.objects.create(member_id=mid, business_id=by_id[mid].business_id, enabled=True, learn=True,
                                                  match=r.match if r else 'mac', max_places=max(1, r.places) if r else 1,
                                                  from_plan=True)
            except IntegrityError:
                pass


def enforce(router, voucher_rows, svc=None):
    """Live sync: check every member session against its Wi-Fi lock. voucher_rows = [(voucher, session_row)].
    Returns how many sessions were disconnected. Never raises."""
    from .models import MemberWifiLock
    rows = [(v, s) for v, s in voucher_rows if getattr(v, 'login_type', '') == 'member']
    if not rows:
        return 0
    kicked = 0
    try:
        members = list({v.pk: v for v, _ in rows}.values())
        for v, s in rows:
            try:
                _note_sighting(router, v, norm_mac(s.get('mac-address')), str(s.get('address') or ''), str(s.get('host-name') or ''))
            except Exception:
                logger.debug('sighting', exc_info=True)
        _plan_locks(members)
        locks = {lk.member_id: lk for lk in MemberWifiLock.objects.filter(member__in=members, enabled=True).prefetch_related('places')}
    except Exception:
        logger.exception('wifi lock on %s', router)
        return 0
    try:                       # Home + Roam members: their lock only says where home is (core/family_roam.py)
        from .family_roam import router_like, rules_for
        roam = set(rules_for(members))
    except Exception:
        logger.exception('home + roam rules on %s', router)
        roam, router_like = set(), None
    for v, s in rows:
        lock = locks.get(v.pk)
        if not lock or v.status != 'active' or v.frozen_at:
            continue
        mac, ip = norm_mac(s.get('mac-address')), str(s.get('address') or '').strip()
        try:
            state, place = check(lock, mac, ip)
            if v.pk in roam:
                # Away from home is roaming, not refused: family_roam.enforce decides. Home is learned only from a
                # router (never from a phone's random MAC, which would make that phone "home" wherever it goes).
                if state == 'learn' and router_like and router_like(mac):
                    _learn(router, v, lock, mac, ip)
                elif state == 'ok' and place is not None and not cache.get(f'wl:ok:{place.pk}'):
                    cache.set(f'wl:ok:{place.pk}', 1, SIGHT_EVERY)
                    type(place).objects.filter(pk=place.pk).update(last_ok_at=timezone.now())
                continue
            if state == 'ok':
                cache.delete(f'wl:strike:{v.pk}:{mac}')
                if place is not None and not cache.get(f'wl:ok:{place.pk}'):
                    cache.set(f'wl:ok:{place.pk}', 1, SIGHT_EVERY)
                    type(place).objects.filter(pk=place.pk).update(last_ok_at=timezone.now())
                continue
            if state == 'learn':
                _learn(router, v, lock, mac, ip)
                continue
            if not mac:
                continue
            key = f'wl:strike:{v.pk}:{mac}'
            strikes = (cache.get(key) or 0) + 1
            cache.set(key, strikes, 300)
            if strikes < STRIKES_TO_KICK or cache.get(f'wl:kick:{v.pk}:{mac}'):
                continue
            from .device_lock import remove_session
            remove_session(router, v, mac, svc=svc, label=f'Remove {mac} from {v.code} (not on its Wi-Fi router)')
            cache.set(f'wl:kick:{v.pk}:{mac}', 1, KICK_EVERY)
            cache.delete(key)
            _note_refused(v, lock, mac, ip)
            kicked += 1
        except Exception:
            logger.exception('wifi lock %s on %s', v.code, router)
    return kicked


# ─────────────────────────── changes from the member page ───────────────────────────
def _lock_row(v, user=None):
    from .models import MemberWifiLock
    lock, _ = MemberWifiLock.objects.get_or_create(member=v, defaults={'business_id': v.business_id, 'enabled': False})
    return lock


def save(v, data, user=None):
    """The member page's form: on/off, match, learning, routers (label/mac/ip rows). Returns the lock."""
    from .models import MemberWifiPlace
    if v.login_type != 'member':
        raise LockError('Only members can be locked to a Wi-Fi router.')
    match = data.get('match') if data.get('match') in ('mac', 'mac_ip', 'ip') else 'mac'
    labels, macs, ips = data.getlist('place_label'), data.getlist('place_mac'), data.getlist('place_ip')
    places = []
    for i in range(max(len(labels), len(macs), len(ips))):
        label = (labels[i] if i < len(labels) else '').strip()[:60]
        raw_mac = (macs[i] if i < len(macs) else '').strip()
        mac = norm_mac(raw_mac)
        if raw_mac and not mac:
            raise LockError(f'“{raw_mac}” is not a MAC address (like 1C:3B:F3:12:AB:7E).')
        ip = norm_ip_rule(ips[i] if i < len(ips) else '')
        if not mac and not ip:
            continue
        if match == 'mac' and not mac:
            raise LockError('Give each router a MAC address, or choose to recognise routers by IP.')
        if match == 'ip' and not ip:
            raise LockError('Give each router an IP address, or choose to recognise routers by MAC.')
        if match == 'mac_ip' and not (mac and ip):
            raise LockError('Give each router both its MAC and IP address, or choose MAC only.')
        places.append((label, mac if match != 'ip' else '', ip if match != 'mac' else ''))
    if len(places) > MAX_PLACES:
        raise LockError(f'At most {MAX_PLACES} routers per member.')
    enabled = bool(data.get('enabled'))
    learn = bool(data.get('learn'))
    try:
        max_places = max(1, min(MAX_PLACES, int(data.get('max_places') or 1)))
    except (TypeError, ValueError):
        max_places = 1
    if enabled and not places and not learn:
        raise LockError('Add the member’s router, or turn on “learn the router of their next login”.')
    with transaction.atomic():
        lock = _lock_row(v, user)
        lock.enabled, lock.match, lock.learn, lock.max_places = enabled, match, learn, max(max_places, len(places))
        lock.updated_by = user if getattr(user, 'is_authenticated', False) else None
        lock.from_plan = False
        lock.save()
        old = {(p.mac, p.ip): p for p in lock.places.all()}
        keep = set()
        for label, mac, ip in places:
            p = old.get((mac, ip))
            if p:
                if p.label != label:
                    p.label = label
                    p.save(update_fields=['label'])
            else:
                p = MemberWifiPlace.objects.create(lock=lock, label=label, mac=mac, ip=ip)
            keep.add(p.pk)
        lock.places.exclude(pk__in=keep).delete()
    from .voucher_history import record
    lock = type(lock).objects.prefetch_related('places').get(pk=lock.pk)
    record(v, 'device', user=user, text=('Wi-Fi router lock on: ' + describe(lock) + (' · learning the next router' if learn else ''))
           if enabled else 'Wi-Fi router lock off')
    return lock


def lock_here(v, sighting_id, user=None, match='mac'):
    """'Lock to this one' on a place the member was seen at."""
    from .models import MemberWifiPlace, MemberWifiSighting
    s = MemberWifiSighting.objects.filter(member=v, pk=sighting_id).first()
    if not s:
        raise LockError('That place is no longer listed.')
    with transaction.atomic():
        lock = _lock_row(v, user)
        match = match if match in ('mac', 'mac_ip', 'ip') else (lock.match or 'mac')
        if lock.places.count() >= MAX_PLACES:
            raise LockError(f'At most {MAX_PLACES} routers per member.')
        mac, ip = (s.mac if match != 'ip' else ''), (s.ip if match != 'mac' else '')
        if match != 'mac' and not ip:
            raise LockError('The router did not report an IP address for that place; lock it by MAC.')
        if not lock.places.filter(mac=mac, ip=ip).exists():
            MemberWifiPlace.objects.create(lock=lock, mac=mac, ip=ip, label=f'Seen {timezone.localtime(s.last_seen):%d %b}')
        lock.enabled, lock.match = True, match
        lock.updated_by = user if getattr(user, 'is_authenticated', False) else None
        lock.save()
    from .voucher_history import record
    record(v, 'device', user=user, text=f'Wi-Fi router lock on: {mac or ip}{" / " + ip if mac and ip else ""}')
    return lock


def turn_off(v, user=None):
    from .models import MemberWifiLock
    n = MemberWifiLock.objects.filter(member=v, enabled=True).update(enabled=False, updated_by=user if getattr(user, 'is_authenticated', False) else None)
    if n:
        from .voucher_history import record
        record(v, 'device', user=user, text='Wi-Fi router lock off')
    return bool(n)


def page_data(v):
    """Everything the member page's Wi-Fi lock card shows."""
    from .models import MemberWifiLock, MemberWifiSighting
    lock = MemberWifiLock.objects.filter(member=v).prefetch_related('places').first()
    since = timezone.now() - timedelta(days=30)
    seen = list(MemberWifiSighting.objects.filter(member=v, last_seen__gte=since).select_related('router')[:12])
    places = _places(lock) if lock else []
    for s in seen:
        s.allowed = any(place_matches(p, s.mac, s.ip) for p in places)
    return {'lock': lock, 'places': places, 'seen': seen, 'max_places': MAX_PLACES,
            'blank_rows': range(max(1, (2 if not places else 1)))}


# ─────────────────────────── plan rules & sharing radar ───────────────────────────
def set_plan_rule(plan, learn_first, match='mac', places=1, user=None, apply_now=False):
    """Lock every member of a plan to the first router(s) they log in from. apply_now: also members who are
    already on the plan and not locked yet (they get learning locks, learned at their next session)."""
    from .models import MemberWifiLock, PlanWifiLock
    from .models_member_plans import MemberPlanAssignment
    match = match if match in ('mac', 'mac_ip', 'ip') else 'mac'
    places = max(1, min(MAX_PLACES, int(places or 1)))
    rule, _ = PlanWifiLock.objects.update_or_create(plan=plan, defaults={
        'learn_first': bool(learn_first), 'match': match, 'places': places,
        'updated_by': user if getattr(user, 'is_authenticated', False) else None})
    added = 0
    if learn_first and apply_now:
        have = set(MemberWifiLock.objects.filter(member__member_plan_assignment__plan=plan).values_list('member_id', flat=True))
        for a in MemberPlanAssignment.objects.filter(plan=plan).exclude(member_id__in=have).select_related('member'):
            if a.member.login_type != 'member' or a.member.deleted_at:
                continue
            try:
                with transaction.atomic():
                    MemberWifiLock.objects.create(member=a.member, business_id=a.member.business_id, enabled=True, learn=True,
                                                  match=match, max_places=places, from_plan=True)
                added += 1
            except IntegrityError:
                pass
    return rule, added


def radar(business, days=RADAR_DAYS):
    """Members seen at more places than their plan has devices (likely shared), not locked yet. Most places first."""
    from django.db.models import Count, Max
    from .models import MemberWifiLock, MemberWifiSighting, Voucher
    since = timezone.now() - timedelta(days=days)
    rows = (MemberWifiSighting.objects.filter(business=business, last_seen__gte=since)
            .values('member_id').annotate(places=Count('id'), last=Max('last_seen')))
    counts = {r['member_id']: r for r in rows}
    if not counts:
        return []
    locked = set(MemberWifiLock.objects.filter(member_id__in=counts, enabled=True).values_list('member_id', flat=True))
    out = []
    for v in Voucher.objects.filter(pk__in=[k for k in counts if k not in locked], login_type='member', deleted_at__isnull=True):
        c = counts[v.pk]
        allowed = max(1, int(v.max_devices or 1))
        if c['places'] > allowed:
            out.append({'v': v, 'places': c['places'], 'allowed': allowed, 'last': c['last'], 'extra': c['places'] - allowed})
    out.sort(key=lambda x: (-x['extra'], -x['places']))
    return out
