"""A member's login was refused by the router: find the real cause, fix it, and tell the member the truth.

core/voucher_ready.heal() hands members to ``heal()`` here. It used to answer every refused member login with
"Fixed. Type your password and tap the button again." — whatever the router had said and whether or not anything
had changed. The member typed the password again, the router refused again, the page came back with the same
words, and after four tries it went blank. That loop is gone:

* **Wrong password.** The login page sends a proof of what the member typed: md5(salt + password) with a fresh
  salt. TapTap never receives the password itself. When the proof does not match the member's password, the page
  says so, and nothing is sent to the router.
* **Right password, but the router refused it.** The router had an old copy: an old password, switched off, or a
  used-up time counter. TapTap sends the member again, including the plan's number of devices on its profile. The
  page waits until the router has it and then logs in by itself.
* **"No more sessions are allowed".** If the router's profile allows fewer devices than the plan, TapTap corrects it.
  If THIS phone still has an old, silent connection under a MAC address it no longer uses (phones change their
  Wi-Fi address), that connection is removed: it is this phone, not another device. If the account really is in
  use on all its devices, the page says on how many (and which ones). It offers "Sign out my other device and
  connect here", and only a member who typed the right password can use it.
* **The same refusal again after a fix.** There is no third "fixed". The page shows what the router said, in plain
  words, and the member's history records it so the shop can see it.
"""
import hashlib
import hmac
import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

REPEAT_SECONDS = 600         # the same refusal this often after a fix: the fix does not help, stop saying "fixed"
MAX_FIXES = 2                # fixes per member and kind of refusal inside REPEAT_SECONDS
NOTE_SECONDS = 600


def _label(n):
    return f'{n} device' + ('' if n == 1 else 's')


# ─────────────────────────────── what the router said, in plain words ───────────────────────────────

def explain(error):
    """A router (or box) refusal in words a customer understands."""
    raw = str(error or '').strip()
    t = raw.lower()
    if not t:
        return 'The Wi-Fi did not accept the login.'
    if 'failed to add queue' in t or 'already have such name' in t:
        from .voucher_ready import QUEUE_HELP
        return QUEUE_HELP
    if raw[:1].isupper() and raw.endswith(('.', '!')):
        return raw                    # already a sentence for people (an EasyHotSpot box writes its refusals so)
    if 'radius' in t:
        return "The Wi-Fi's login server did not answer. Try again in a minute."
    if 'no more sessions' in t or 'session limit' in t or 'already online' in t:
        return 'This account is already online on the most devices its plan allows.'
    if 'uptime' in t and 'limit' in t:
        return 'The Wi-Fi says the time on this account is used up.'
    if ('traffic' in t or 'bytes' in t) and 'limit' in t:
        return 'The Wi-Fi says the data on this account is used up.'
    if 'disabled' in t:
        return 'This account is switched off on the Wi-Fi.'
    if 'mac' in t:
        return 'The Wi-Fi has this account locked to another device.'
    if 'invalid username or password' in t or 'invalid password' in t or 'invalid user' in t:
        return 'The Wi-Fi did not accept this username and password.'
    return f'The Wi-Fi said: "{raw[:120]}".'


# ─────────────────────────────── the password proof ───────────────────────────────

def password_matches(v, proof):
    """True / False: did the member type their TapTap password? None when the page sent no proof
    (an older page) or the password cannot be compared (letters outside plain ASCII)."""
    if not isinstance(proof, dict):
        return None
    salt, got = str(proof.get('s') or '')[:64], str(proof.get('r') or '').strip().lower()[:32]
    want = str(getattr(v, 'login_password', '') or '')
    if len(salt) < 8 or len(got) != 32 or not want or not want.isascii() or not salt.isascii():
        return None
    return hmac.compare_digest(hashlib.md5((salt + want).encode('ascii')).hexdigest(), got)


# ─────────────────────────────── what TapTap can see of the router ───────────────────────────────

def sessions(v):
    """This member's sessions on its router at TapTap's last live reading (at most ten minutes old)."""
    snap = cache.get(f'tt:tr:users:{v.router_id}') or {}
    return list((snap.get('users') or {}).get(str(v.code).upper(), []))


def router_devices(v, profile):
    """shared-users of the member's profile as the router last reported it (None: not known)."""
    from .models import RouterHotspotProfile
    row = (RouterHotspotProfile.objects.filter(router_id=v.router_id, name=profile, is_present=True)
           .only('shared_users').first())
    return int(row.shared_users or 1) if row else None


def old_connections(v, mac, fp, online):
    """MACs in ``online`` that are THIS phone's old Wi-Fi addresses and move no data any more.

    The phone is found by its device ID from the login page (fp) or its current MAC. Its old MAC is a ghost when
    the router's session under that MAC is silent: the phone now talks under ``mac``."""
    from .device_lock import norm_mac
    rows = list(v.device_bindings.all())
    hit = next((b for b in rows if fp and b.device_token_hash == fp), None) or \
        next((b for b in rows if mac and norm_mac(b.current_mac) == mac), None)
    if hit is None:
        return []
    olds = {norm_mac(hit.previous_mac), norm_mac(hit.current_mac)} - {mac, ''}
    return [s['mac'] for s in online if s['mac'] in olds and s.get('quiet')]


def device_names(v, macs):
    from .device_lock import norm_mac
    names = []
    for b in v.device_bindings.all():
        if norm_mac(b.current_mac) in macs and b.label and b.label not in names:
            names.append(b.label)
    return names


# ─────────────────────────────── changes on the router ───────────────────────────────

def _remove(v, mac_list, keep_mac, everyone=False):
    """Remove sessions (and login cookies) of this member on its router.

    TapTap never signs a member with time out by itself (core/device_lock.protected_member, core/member_shield.py).
    These are different: the member is standing at the login page, offline, and the sessions are either this phone's
    own old connection (a MAC address it no longer uses, moving no data) or ones the member asked to sign out after
    proving the password."""
    from .device_lock import remove_session
    from .voucher_history import channel
    from .ehs_designs import is_box
    router = v.router
    link = channel(router) == 'TapTap Link'
    if everyone and link and not is_box(router):
        from .linkops import send
        try:
            send(router, 'hotspot_member_free', {'user': v.code, **({'mac': keep_mac} if keep_mac else {})},
                 label=f'{v.code}: other devices signed out (asked on the login page)', minutes=30)
        except ValueError as exc:
            logger.info('member heal: sign out others of %s: %s', v.code, exc)
            return False
        return True
    if everyone and not link:
        try:
            return _api_free(v, keep_mac)
        except Exception as exc:
            logger.info('member heal: sign out others of %s: %s', v.code, exc)
            return False
    done = False
    for m in mac_list:
        try:
            if link:
                # force: the member shield (core/member_shield.py) holds back AUTOMATIC kicks of members with time.
                # This one is the member at the login page: their own phone's old connection, or their own request.
                from .linkops import send
                send(router, 'hotspot_kick', {'user': v.code, 'mac': m, 'force': True},
                     label=f'{v.code}: old connection {m} removed (asked on the login page)', minutes=30)
            else:
                remove_session(router, v, m, label=f'{v.code}: old connection {m} removed (login page)')
            done = True
        except Exception as exc:
            logger.info('member heal: remove %s from %s: %s', m, v.code, exc)
    return done


def _api_free(v, keep_mac):
    """Direct API / Tunnel: remove every session and login cookie of the member except this phone's."""
    from django.conf import settings
    from .device_lock import norm_mac
    from .mikrotik import MikroTikService
    svc = MikroTikService(v.router, timeout=getattr(settings, 'MIKROTIK_LIVE_TIMEOUT', 5)).connect()
    try:
        for path in ('/ip/hotspot/active', '/ip/hotspot/cookie'):
            res = svc.resource(path)
            for row in res.get(user=v.code):
                if not keep_mac or norm_mac(row.get('mac-address')) != keep_mac:
                    res.remove(id=row['id'])
    finally:
        svc.close()
    return True


def _wait(v):
    from .voucher_history import channel
    if channel(v.router) != 'TapTap Link':
        return 1
    from . import agent as link
    from .voucher_ready import MAX_WAIT, _poll_seconds
    link.mark_urgent(v.router)
    return min(MAX_WAIT, _poll_seconds(v.router) + 8)


def _note(v, kind, text):
    if not cache.add(f'tt:mheal:note:{v.pk}:{kind}', 1, NOTE_SECONDS):
        return
    try:
        from .voucher_history import channel, record
        record(v, 'note', source='auto', via=channel(v.router), reason='Member login', text=text[:250])
    except Exception:
        logger.debug('member heal note for %s', v.code, exc_info=True)


def _tries(v, kind):
    """How many fixes this member had for this kind of refusal in the last REPEAT_SECONDS (counts this one)."""
    key = f'tt:mheal:n:{v.pk}:{kind}'
    n = int(cache.get(key) or 0) + 1
    cache.set(key, n, REPEAT_SECONDS)
    return n


def _stop(v, kind, error, extra=''):
    text = explain(error)
    _note(v, f'stop-{kind}', f'Router still refused the member login after TapTap fixed it ("{str(error)[:80]}") — '
                             'the member was told what the router said')
    return {'retry': False, 'message': text + (' ' + extra if extra else ' Ask the shop to check your account.')}


# ─────────────────────────────── the member heal ───────────────────────────────

def heal(v, error, mac='', fp='', proof=None, free=False):
    """The router refused this member's login. Returns what the login page needs:
    {'retry': bool, 'wait': s, 'ready': bool, 'message': text, 'auto': True (the page logs in by itself),
     'full': True + 'can_free' (all devices in use), 'wrong': True (wrong password)}."""
    from .device_lock import norm_mac
    from .voucher_fastlane import can_be_online
    from .voucher_history import channel
    from . import voucher_ready as vr
    mac, fp = norm_mac(mac), str(fp or '').strip()[:128]
    if not can_be_online(v):
        from .voucher_history import time_is_up
        if v.frozen_at or v.status not in ('active', 'expired') or v.deleted_at:
            return {'retry': False, 'message': f'The account {v.code} is switched off. Ask the shop.'}
        if v.status == 'expired' or time_is_up(v):
            return {'retry': False, 'message': f'The time on {v.code} is finished. Ask the shop to renew it.'}
        return {'retry': False, 'message': f'{v.code} cannot go online right now. Ask the shop.'}
    if not v.router_id or v.source != 'taptap':
        return {'retry': False, 'message': explain(error)}
    kind = 'sessions' if free else vr.classify(error)
    if kind == 'queue':                # the router's own fault: nothing about the member is wrong (voucher_ready)
        return vr.queue_heal(v, error)
    via = channel(v.router)
    if kind == 'radius':
        return {'retry': False, 'message': explain(error)}
    if kind == 'busy':
        return {'retry': True, 'wait': 3, 'auto': True, 'message': 'The Wi-Fi was busy — trying again…'}
    pw_ok = password_matches(v, proof)
    if kind == 'user' and pw_ok is False:
        _note(v, 'wrong', 'Member login refused by the router: the password typed is not the member\'s password')
        return {'retry': False, 'wrong': True,
                'message': f'That password is not right for {v.code}. Type it again carefully '
                           '(capital and small letters count), or ask the shop to reset it.'}
    if via == 'TapTap Link':
        from .linklive import link_state
        online, _reason = link_state(v.router)
        if not online:
            return {'retry': False, 'message': explain(error) + ' TapTap cannot reach this Wi-Fi to fix it right now. '
                                                               'Ask the shop.'}
    if kind == 'sessions':
        return _seats(v, error, mac, fp, pw_ok, free)
    if _tries(v, kind) > MAX_FIXES:
        return _stop(v, kind, error)
    return _resend(v, error, kind, mac, pw_ok)


def _resend(v, error, kind, mac, pw_ok):
    """invalid username or password / switched off / time used up / MAC pin: the router's copy is wrong."""
    from . import voucher_ready as vr
    from .voucher_history import channel
    via = channel(v.router)
    _need, _why, state = vr.needs_send(v)
    if kind == 'mac':
        if vr._permanent(v):
            return {'retry': False, 'message': f'{v.code} is locked to another phone. Ask the shop for help.'}
        if via == 'TapTap Link':
            try:
                from .linkops import send
                send(v.router, 'hotspot_user_mac', {'name': v.code, 'mac': vr.ANY_MAC},
                     label=f'Member login fix {v.code}: any device', minutes=30)
            except ValueError:
                pass
    cache.delete(f'tt:ready:busy:{v.pk}')
    vr.unconfirm([v.pk])
    r = vr.make_ready(v, force=True, unpin=(kind == 'mac'))
    if via != 'TapTap Link' and r['ready'] and 'not reachable' in r.get('why', ''):
        return {'retry': False, 'message': explain(error) + ' We could not reach the Wi-Fi router to fix it. '
                                                           'Try again in a minute.'}
    fixed = False
    try:     # its time counter on the router is used up: the router part of "Fix it" (core/voucher_unstick.py)
        from .voucher_unstick import auto_from_portal
        fixed = bool(auto_from_portal(v, error, mac, kind))
    except Exception:
        logger.exception('member auto unstick for %s', v.code)
    if kind == 'mac':
        what = 'The Wi-Fi had your account locked to another device. That lock has been removed'
    elif fixed or state == 'limit' or ('limit' in str(error).lower()):
        what = 'The Wi-Fi had counted your time as used up. It has been corrected'
    elif state == 'missing':
        what = 'Your account was not on the Wi-Fi yet. It has been sent'
    elif state == 'disabled':
        what = 'Your account was switched off on the Wi-Fi. It has been switched back on'
    elif pw_ok:
        what = 'The Wi-Fi had an old password for you. Your password has been sent to it'
    else:
        what = 'Your account has been sent to the Wi-Fi again'
    _note(v, kind, f'Router refused the member login ("{str(error)[:80]}") — {what.lower()} (password typed: '
                   f'{"right" if pw_ok else "not checked" if pw_ok is None else "wrong"}); the page tries again')
    return {'retry': True, 'auto': True, 'ready': bool(r.get('ready')),
            'wait': max(1, int(r.get('wait') or 0)), 'message': what + ' — connecting…'}


def _seats(v, error, mac, fp, pw_ok, free):
    """"No more sessions are allowed": too few devices on the router's profile, this phone's own old connection,
    or the account really is online everywhere it may be."""
    from .device_lock import norm_mac
    from .member_router_alignment import desired
    want = desired(v)
    allowed = max(1, int(want.get('shared') or 1))
    online = [dict(s, mac=norm_mac(s.get('mac'))) for s in sessions(v)]
    online = [s for s in online if s['mac'] and s['mac'] != mac]
    others = [s['mac'] for s in online]
    if free:
        if pw_ok is not True:
            return {'retry': False, 'message': 'Type your password again first — only the account owner can sign out '
                                               'the other devices.'}
        from .ehs_designs import is_box
        from .voucher_history import channel
        if not others and channel(v.router) == 'TapTap Link' and is_box(v.router):
            return {'retry': False, 'message': 'TapTap cannot see the other device right now. Log out on it, '
                                               'or ask the shop.'}
        if not _remove(v, others, mac, everyone=True):
            return {'retry': False, 'message': 'TapTap could not reach the Wi-Fi to sign out the other device. '
                                               'Try again in a minute.'}
        _note(v, 'free', f'Member signed out {len(others) or "their other"} device(s) from the login page '
                         f'to use {mac or "this phone"}')
        return {'retry': True, 'auto': True, 'wait': _wait(v), 'message': 'Your other device has been signed out — '
                                                                          'connecting this one…'}
    ghosts = old_connections(v, mac, fp, online)
    if ghosts and _tries(v, 'ghost') <= MAX_FIXES and _remove(v, ghosts, mac):
        _note(v, 'ghost', f'Router refused the member: this phone\'s old connection {", ".join(ghosts)} still held a '
                          f'device place — removed so it can log in as {mac or "its new address"}')
        return {'retry': True, 'auto': True, 'wait': _wait(v),
                'message': 'This phone\'s old connection was still holding your place. It has been cleared — connecting…'}
    on_router = router_devices(v, want['profile'])
    seen = cache.get(f'tt:tr:users:{v.router_id}') is not None          # TapTap has a live reading of this router
    room = seen and len(online) < allowed                                 # TapTap sees free device places
    if (on_router is not None and on_router < allowed) or room or (on_router is None and not seen):
        # The router let in fewer devices than the plan: its profile allows fewer, or the router used another limit
        # (a login the EasyHotSpot box answered sat on the router's default profile: one device). Send the member
        # again — the push also raises the plan's devices on the existing profile (core/agent.py).
        if _tries(v, 'devices') <= MAX_FIXES:
            from . import voucher_ready as vr
            vr.unconfirm([v.pk])
            r = vr.make_ready(v, force=True)
            if on_router is not None and on_router < allowed:
                what = f'The Wi-Fi allowed {_label(on_router)} for your account instead of your plan\'s {allowed}. ' \
                       'It has been corrected'
            elif room:
                what = (f'You are online on {len(online)} of your plan\'s {_label(allowed)}, but the Wi-Fi let fewer in. '
                        'Your plan has been sent to it again')
            else:
                what = f'Your plan\'s {_label(allowed)} have been sent to the Wi-Fi again'
            _note(v, 'devices', f'Router refused the member: "{str(error)[:60]}" — online on {len(online) if seen else "?"} '
                                f'of {allowed} device(s), profile {want["profile"]} allows '
                                f'{on_router if on_router is not None else "?"} on the router; the member was sent again')
            return {'retry': True, 'auto': True, 'ready': bool(r.get('ready')), 'wait': max(1, int(r.get('wait') or 0)),
                    'message': what + ' — connecting…'}
        if room:
            return _stop(v, 'devices', error, extra=f'You are online on {len(online)} of your {_label(allowed)}, so '
                                                    'this device should get in. Ask the shop to check the Wi-Fi.')
    used = max(len(online), allowed) if online else allowed
    names = device_names(v, set(others))
    where = f' ({", ".join(names[:3])})' if names else ''
    _note(v, 'full', f'Router refused the member: "{str(error)[:60]}" — already online on {len(online) or "?"} of '
                     f'{allowed} device(s); the member was offered to sign the other device out')
    msg = (f'{v.code} is already online on {_label(used)}{where} — the most your plan allows. ')
    return {'retry': False, 'full': True, 'can_free': pw_ok is True, 'devices': allowed,
            'message': msg + ('Sign out the other device to use this phone, or ask the shop for more devices.'
                              if pw_ok is True else 'Log out there first, or ask the shop for more devices.')}
