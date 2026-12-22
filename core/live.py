"""Live sync — a light, frequent pass over each router.

A full sync reads ~30 RouterOS tables and takes seconds to minutes. This pass
reads only three (hotspot users, active sessions, IP bindings), so it can run
every few seconds and keep TapTap in step with the router:

* new vouchers made on the router appear in TapTap, with their price
* first use of a voucher is detected within seconds, so sales are dated correctly
* disabled/enabled users and IP bindings follow the router
* sessions whose voucher expired or was disabled become Security incidents and
  are fixed automatically after a grace period (or immediately with "Fix now")
* timed IP-binding access is switched off when it runs out

It runs from Celery beat (``core.tasks.live_watch_all``), from the
``live_watch`` management command, or — when neither is running — from the
browser heartbeat of any open TapTap page.
"""
import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections, connection
from django.utils import timezone

from .finance import mark_activated
from .features import uses
from .mikrotik import MikroTikService, ros_bool
from .models import (Business, IPBindingAccessExpiry, Router, RouterHotspotUser, SessionIncident, SyncedIPBinding,
                     Voucher)
from .durations import parse_routeros as _routeros_minutes
from .sync import _has_uptime, _routeros_seconds, first_use_estimate, price_from_text
from .utils import log

logger = logging.getLogger('taptap.live')
SKIP_USERS = {'default-trial'}
EVENTS_MAX = 40
# A business's logo is stored in its row as a data: URL (up to 400 KB). The live loop loads routers with their
# business several times a minute and never shows the logo, so it leaves that column in the database
# (Django reads it on first use if something ever needs it).
LIGHT_ROUTER = ('business__logo_data',)


def interval():
    return max(5, int(getattr(settings, 'LIVE_WATCH_SECONDS', 15)))


# ─────────────────────────── change feed (shown in the top bar) ───────────────────────────
def push_event(business_id, text, kind='info'):
    key = f'tt:live:events:{business_id}'
    try:
        events = cache.get(key) or []
        events.insert(0, {'t': timezone.now().isoformat(), 'text': text[:160], 'kind': kind})
        cache.set(key, events[:EVENTS_MAX], 86400)
    except Exception:
        pass


def recent_events(business_id):
    try:
        return cache.get(f'tt:live:events:{business_id}') or []
    except Exception:
        return []


# ─────────────────────────── enforcement ───────────────────────────
def voucher_problem(voucher, now):
    """Why this voucher must not be online, or None."""
    if getattr(voucher, 'frozen_at', None):
        return 'disabled', ('Warning not accepted yet' if voucher.freeze_kind == 'warning' else 'Frozen in TapTap') + ' but still connected on the router'
    if voucher.status == 'disabled':
        return 'disabled', 'Disabled in TapTap but still connected on the router'
    expires = voucher.expires_at
    if not expires and voucher.used_at and voucher.duration_minutes:
        expires = voucher.used_at + timedelta(minutes=voucher.duration_minutes)
    if voucher.status == 'expired' or (expires and expires <= now):
        late = now - expires if expires else None
        mins = int(late.total_seconds() // 60) if late else 0
        human = f'{mins // 1440}d {mins % 1440 // 60}h' if mins >= 1440 else (f'{mins // 60}h {mins % 60}m' if mins >= 60 else f'{mins} min')
        return 'expired', f'Voucher ran out {human} ago' if late else 'Voucher is marked expired'
    return None


def fix_incident(incident, svc=None, user=None, by='user'):
    """Disconnect the session and disable the voucher on the router. Returns (ok, message)."""
    from .linkops import uses_link
    if svc is None and uses_link(incident.router):
        from .agent import fix_incident_via_link
        try:
            return fix_incident_via_link(incident, user=user, by=by)
        except ValueError as exc:
            return False, str(exc)
    own = svc is None
    try:
        if own:
            svc = MikroTikService(incident.router, timeout=getattr(settings, 'MIKROTIK_LIVE_TIMEOUT', 5)).connect()
        svc.reset_active_by_name(incident.username)
        try:
            svc.disable_voucher(incident.username)
        except Exception as exc:  # user may not exist on the router (e.g. RADIUS)
            logger.info('disable %s: %s', incident.username, exc)
        RouterHotspotUser.objects.filter(router=incident.router, username=incident.username).update(disabled=True)
        if incident.voucher_id:
            new_status = 'expired' if incident.reason == 'expired' else 'disabled'
            v = Voucher.objects.filter(pk=incident.voucher_id).first()
            if v:
                before = v.status
                Voucher.objects.filter(pk=v.pk).exclude(status=new_status).update(status=new_status)
                from .voucher_history import channel, record
                record(v, 'enforced', user=user, source='auto' if by == 'auto' else 'user', via=channel(incident.router),
                       reason=incident.get_reason_display(), router_result='Session removed and voucher disabled on the router',
                       status_before=before, status_after=new_status,
                       text=f'{incident.mac_address or incident.ip_address} on {incident.router.name}')
        incident.status, incident.fixed_at, incident.fixed_by, incident.fixed_user, incident.error = 'fixed', timezone.now(), by, user, ''
        incident.save(update_fields=['status', 'fixed_at', 'fixed_by', 'fixed_user', 'error'])
        msg = f'{"Auto-fixed" if by == "auto" else "Fixed"}: disconnected {incident.username} on {incident.router.name} ({incident.get_reason_display().lower()})'
        log(incident.business, 'Session Enforced', msg)
        push_event(incident.business_id, msg, 'fix')
        if by == 'auto':
            from .notify import notify
            notify(incident.business, 'session_enforced', f'Expired voucher disconnected on {incident.router.name}', msg, link='/security/#incidents')
        return True, msg
    except Exception as exc:
        incident.error = str(exc)[:255]
        incident.save(update_fields=['error'])
        return False, str(exc)
    finally:
        if own and svc:
            svc.close()


# Offline needs several failed checks in a row over some time (one slow answer is not an outage).
FAIL_CHECKS = int(getattr(settings, 'ROUTER_OFFLINE_CHECKS', 3))
FAIL_SPAN = timedelta(seconds=int(getattr(settings, 'ROUTER_OFFLINE_SECONDS', 40)))


def note_failure(router, exc, now=None):
    """TapTap could not reach this (Direct API / Tunnel) router once. Offline only after FAIL_CHECKS failures in a
    row spanning FAIL_SPAN; the owner is emailed only after a few minutes (core/uptime_guard). Also used by one-off
    actions (topology refresh, security scan, full sync), which used to mark a router offline on a single failure."""
    from . import uptime_guard
    now = now or timezone.now()
    fk = f'tt:watch:fails:{router.pk}'
    fails = cache.get(fk) or {'n': 0, 'since': now.isoformat()}
    fails['n'] += 1
    cache.set(fk, fails, 3600)
    first_fail = uptime_guard._dt(fails['since']) or now
    Router.objects.filter(pk=router.pk).update(last_error=str(exc)[:2000], last_tested_at=now)
    if router.status != 'Offline' and fails['n'] >= FAIL_CHECKS and now - first_fail >= FAIL_SPAN:
        Router.objects.filter(pk=router.pk).update(status='Offline')
        push_event(router.business_id, f'{router.name} went offline', 'bad')
        router.status = 'Offline'
    if router.status == 'Offline':
        uptime_guard.still_down(router, since=first_fail, why=str(exc)[:240])


# ─────────────────────────── one router ───────────────────────────
def watch_router(router, force=False):
    lock = f'tt:watch:router:{router.pk}'
    if not cache.add(lock, 1, timeout=max(30, interval() * 3)):
        return {'skipped': 'already running'}
    summary = {'router': router.name, 'router_id': router.pk, 'new_vouchers': 0, 'activated': 0, 'users_changed': 0, 'bindings_changed': 0,
               'incidents': 0, 'fixed': 0, 'expiries': 0, 'time_up': 0}
    now = timezone.now()
    business = router.business
    try:
        svc = MikroTikService(router, timeout=getattr(settings, 'MIKROTIK_LIVE_TIMEOUT', 5)).connect()
    except Exception as exc:
        if getattr(router, 'connection_mode', 'api') == 'agent':
            # Tunnel hiccup on a Link router: the Link heartbeat owns online/offline,
            # so never raise a false "went offline" alert here. The tunnel is already
            # marked degraded and the router falls back to TapTap Link.
            cache.delete(lock)
            return {**summary, 'error': str(exc)[:300], 'fallback': 'link'}
        # One slow answer is not an outage: offline only after FAIL_CHECKS failures in a row spanning FAIL_SPAN.
        # (Before, one failed pass marked the router offline and the next one back online — a flap every few
        # seconds and an email pair every 15 minutes.) Emails: core/uptime_guard (only after a few minutes).
        note_failure(router, exc, now)
        cache.delete(lock)
        return {**summary, 'error': str(exc)[:300]}
    try:      # TapTap's own protection on the router must never block TapTap (core/self_trust.py)
        from .self_trust import ensure as _self_trust
        _self_trust(svc, router)
    except Exception:
        logger.debug('self-trust %s', router, exc_info=True)
    try:
        active = svc.active_users()
        cache.set(f'tt:watch:active:{router.pk}', len(active), 300)     # "people online" per router (mobile app)
        try:   # live session time is not in the user's uptime counter until logout (core/router_time.note_sessions)
            from .router_time import note_sessions
            note_sessions(router.pk, active)
        except Exception:
            logger.debug('router time sessions for %s', router, exc_info=True)
        # The whole user table only when it is useful (core/router_load.py): every voucher on a big router, four
        # times a minute, kept it busy. Light passes work from the sessions — where everything urgent shows.
        from . import router_load
        on_now = sorted({str(x.get('user', '')).strip() for x in active
                         if str(x.get('user', '')).strip() and not str(x.get('user', '')).strip().upper().startswith('T-')
                         and str(x.get('user', '')).strip() not in SKIP_USERS})
        unknown = False
        if on_now and not router_load.full_due(router, force=force):
            known = {c.upper() for c in Voucher.objects.filter(
                business=business, code__in=on_now + [n.upper() for n in on_now] + [n.lower() for n in on_now]).values_list('code', flat=True)}
            # a code TapTap does not know is online (made on the router): read the table to import it — once per code
            unknown = any(n.upper() not in known and cache.add(f'tt:load:unk:{router.pk}:{n.upper()}', 1, 600) for n in on_now)
        full = router_load.full_due(router, force=force, unknown_codes=unknown)
        if full:
            started = time.monotonic()
            users = svc.hotspot_users()
            router_load.note_full_read(router, time.monotonic() - started, len(users))
        else:
            users = []
            router_load.note_light_pass(router)
        summary['full_read'] = full
        bindings = svc.bindings()
        baseline = router.sales_baseline_at

        # ---------------- hotspot users → vouchers ----------------
        # TapTap's copy of the user table is only compared on a full read (a light pass has no table rows), and never
        # with raw_data: every router row as JSON, for every user, four times a minute, was most of what the live
        # worker pulled from Postgres. Nothing below reads raw_data from the copy, and saves name their fields.
        mirror = ({u.username: u for u in RouterHotspotUser.objects.filter(router=router).defer('raw_data')}
                  if full else {})
        names = [str(r.get('name', '')).strip() for r in users if r.get('name')] if full else list(on_now)
        vouchers = {v.code.upper(): v for v in Voucher.objects.filter(business=business, code__in=names)}
        missing = [n for n in names if n.upper() not in vouchers]
        if missing:  # codes stored in a different letter case
            variants = {x for n in missing for x in (n.upper(), n.lower())}
            for v in Voucher.objects.filter(business=business, code__in=variants):
                vouchers.setdefault(v.code.upper(), v)
        # Two sites, one code: a voucher that belongs to ANOTHER router of this business is mirrored here
        # (RouterHotspotUser) but never imported, activated or changed by this router's state — otherwise a
        # customer on site B used up site A's voucher and site B showed no activity of its own.
        foreign = {k for k, v in vouchers.items() if v.router_id and v.router_id != router.pk}
        for k in foreign:
            vouchers.pop(k, None)
        if foreign:
            summary['foreign_codes'] = len(foreign)
            if cache.add(f'tt:watch:foreign:{router.pk}', 1, 3600):
                logger.warning('%s has %s hotspot user(s) whose code belongs to another router of %s (e.g. %s)',
                               router.name, len(foreign), business, sorted(foreign)[0])
        plans = {}
        for p in business.plans.all():
            plans[(p.mikrotik_profile_name or p.name).lower()] = p
            plans.setdefault(p.name.lower(), p)
        seen = set()
        ehs_memo = {}   # EasyHotSpot box batches, looked up once per pass (core/ehs_sync.py)
        from .voucher_bin import deleted_codes, heal
        from .voucher_codes import aliases as code_aliases, heal as heal_codes
        binned, binned_seen = deleted_codes(business), []
        renamed, renamed_seen = code_aliases(business), []
        users = list(users)
        present = {str(r.get('name', '')).upper() for r in users}
        from .online_pool import router_codes
        pooled = router_codes(router.pk) if users else set()   # Online sales' hidden ready vouchers: not shown, not imported
        for row in users:
            name = str(row.get('name', '')).strip()
            if not name or name in SKIP_USERS:
                continue
            if name.upper() in pooled:
                continue
            if name.upper() in binned:
                binned_seen.append(name)   # deleted in TapTap: remove again, never re-import
                continue
            if name.upper() in renamed:
                renamed_seen.append((name, renamed[name.upper()].code))   # old code: rename, never import twice
                continue
            seen.add(name)
            disabled = ros_bool(row.get('disabled', False))
            profile = str(row.get('profile', 'default') or 'default')
            if profile.startswith('*'):      # an internal ID: use the profile's name when the router still has it
                from .orphan_profiles import resolve as _resolve_profile
                profile = _resolve_profile(router, profile)
            uptime = str(row.get('uptime', ''))
            m = mirror.get(name)
            if m is None:
                m = RouterHotspotUser.objects.create(business=business, router=router, username=name, mikrotik_id=str(row.get('id', '')),
                                                     profile=profile, comment=str(row.get('comment', ''))[:255], disabled=disabled,
                                                     limit_uptime=str(row.get('limit-uptime', '')), uptime=uptime, is_present=True,
                                                     source='taptap' if name.upper() in vouchers and vouchers[name.upper()].source == 'taptap' else 'mikrotik',
                                                     raw_data=dict(row), last_seen_at=now)
                summary['users_changed'] += 1
            else:
                changed = []
                for field, value in (('disabled', disabled), ('profile', profile), ('is_present', True),
                                     ('comment', str(row.get('comment', ''))[:255]), ('limit_uptime', str(row.get('limit-uptime', '')))):
                    if getattr(m, field) != value:
                        setattr(m, field, value); changed.append(field)
                if uptime != m.uptime and (not _has_uptime(m.uptime) or changed or (now - m.last_seen_at).total_seconds() > 300):
                    m.uptime = uptime; changed.append('uptime')
                if changed:
                    m.last_seen_at = now; changed.append('last_seen_at')
                    m.save(update_fields=changed)
                    if set(changed) - {'uptime', 'last_seen_at'}:
                        summary['users_changed'] += 1

            if name.upper() in foreign:
                continue                      # another site's voucher: mirrored above, nothing else
            v = vouchers.get(name.upper())
            if v is None:
                plan = plans.get(profile.lower())
                from .ehs_sync import row_price as ehs_price
                price = (ehs_price(row) or price_from_text(row.get('comment', ''), business.currency)
                         or (plan.price if plan and plan.price else 0))
                try:
                    v = Voucher.objects.create(business=business, router=router, code=name, plan_name=profile, price=price or 0,
                                               duration_minutes=_routeros_minutes(row.get('limit-uptime', ''), plan.duration_minutes if plan else 1440),
                                               max_devices=plan.max_devices if plan else 1, status='disabled' if disabled else 'active',
                                               source='mikrotik', mikrotik_id=str(row.get('id', '')), mikrotik_sync_status='Synced')
                except Exception:
                    continue  # code already used by another business
                vouchers[name.upper()] = v
                summary['new_vouchers'] += 1
                try:   # made on an EasyHotSpot box: into its TapTap batch (core/ehs_sync.py)
                    from .ehs_sync import attach as ehs_attach
                    ehs_attach(v, row, router, ehs_memo)
                except Exception:
                    logger.debug('easyhotspot batch for %s', name, exc_info=True)
                push_event(business.pk, f'New voucher {name} ({profile}) appeared on {router.name}', 'new')
            elif v.source == 'mikrotik' and not v.frozen_at:   # a frozen voucher stays frozen, whatever the router says
                want = 'expired' if v.status == 'expired' else ('disabled' if disabled else 'active')   # time ran out stays ran out
                if v.status != want:
                    before = v.status
                    Voucher.objects.filter(pk=v.pk).update(status=want); v.status = want
                    from .voucher_history import record
                    record(v, 'router_disabled' if disabled else 'router_enabled', source='router', via='Live sync',
                           status_before=before, status_after=want, text=f'Changed on {router.name}')
                    push_event(business.pk, f'Voucher {name} {"disabled" if disabled else "enabled"} on {router.name}')
            if v.router_id is None:
                Voucher.objects.filter(pk=v.pk).update(router=router); v.router_id = router.pk

            if _has_uptime(uptime) and not v.used_at:
                when = first_use_estimate(uptime, now, v.created_at if v.source == 'taptap' else None)
                if baseline or v.source == 'taptap':
                    if mark_activated(v, when):
                        summary['activated'] += 1
                        push_event(business.pk, f'Voucher {name} started on {router.name}', 'sale')
                else:
                    Voucher.objects.filter(pk=v.pk, used_at__isnull=True).update(used_at=when); v.used_at = when

        if renamed_seen:
            try:
                heal_codes(router, renamed_seen, present)
            except Exception:
                logger.exception('Could not rename changed voucher codes on %s', router.name)
        if binned_seen:
            try:
                heal(router, binned_seen)
            except Exception:
                logger.exception('Could not remove deleted vouchers from %s', router.name)

        if full and pooled:          # ready vouchers the router lost (reset, restore): sent again by the next refill
            from .online_pool import reconcile
            reconcile(router.pk, present)
        gone = [u for n, u in mirror.items() if n not in seen and u.is_present] if full else []   # light pass: table not read
        if gone:
            RouterHotspotUser.objects.filter(pk__in=[u.pk for u in gone]).update(is_present=False)
            summary['users_changed'] += len(gone)
            if len(gone) <= 3:
                for u in gone: push_event(business.pk, f'Voucher {u.username} was removed from {router.name}')
            else:
                push_event(business.pk, f'{len(gone)} vouchers were removed from {router.name}')

        # ---------------- router users without a time limit: give them their plan time (automatic mode) ----------------
        if full and getattr(business, 'auto_plan_limits', False):
            try:
                from .plan_limits import auto as plan_auto
                res = plan_auto(router)
                if res and res.get('set'):
                    summary['plan_limits'] = res['set']
            except Exception:
                logger.exception('plan limits on %s', router.name)

        # ---------------- time ran out: switch off at once (calendar end or router uptime used up) ----------------
        try:
            from .expiry import enforce_on_router
            switched, summary['time_up'] = enforce_on_router(router, svc, users if full else router_load.light_rows(router),
                                                             active, now, fresh=full)
            if switched:   # sessions just dropped: not online any more, no incident needed
                active = [s for s in active if str(s.get('user', '')).strip().upper() not in switched]
        except Exception:
            logger.exception('expiry on %s', router.name)

        # ---------------- active sessions → activation + enforcement ----------------
        open_now = {}
        lock_rows = []
        for s in active:
            user = str(s.get('user', '')).strip()
            if not user or user.upper().startswith('T-'):
                continue  # HotSpot trial users
            v = vouchers.get(user.upper())
            if v is None:
                continue
            if not v.used_at:
                when = now - timedelta(seconds=_routeros_seconds(s.get('uptime')))
                if mark_activated(v, when):
                    summary['activated'] += 1
                    push_event(business.pk, f'Voucher {user} started on {router.name}', 'sale')
                v.refresh_from_db(fields=['used_at', 'expires_at', 'status'])
            if v.used_at and not v.expires_at and v.duration_minutes:
                v.expires_at = v.used_at + timedelta(minutes=v.duration_minutes)
                Voucher.objects.filter(pk=v.pk, expires_at__isnull=True).update(expires_at=v.expires_at)
            problem = voucher_problem(v, now)
            if not problem:
                lock_rows.append((v, s))
                continue
            mac = str(s.get('mac-address', '')).upper()
            key = (user.upper(), mac)
            open_now[key] = (s, v, problem)
        # Sticky vouchers: lock the devices using each voucher, disconnect any other device at once.
        if lock_rows:
            try:
                from .device_lock import enforce_sessions
                summary['locked_out'] = enforce_sessions(router, lock_rows, svc=svc)
            except Exception:
                logger.exception('device lock on %s', router.name)
            try:      # members locked to their own Wi-Fi router (core/member_wifi_lock.py)
                from .member_wifi_lock import enforce as wifi_lock
                summary['wifi_locked_out'] = wifi_lock(router, lock_rows, svc=svc)
            except Exception:
                logger.exception('wifi lock on %s', router.name)
            try:      # Home + Roam family plans: roaming data away from home (core/family_roam.py)
                from .family_roam import enforce as roam
                summary['roam_out'] = roam(router, lock_rows, svc=svc)
            except Exception:
                logger.exception('home + roam on %s', router.name)

        incidents = {(i.username.upper(), i.mac_address.upper()): i for i in
                     SessionIncident.objects.filter(router=router, status__in=['open', 'ignored'])}
        grace = timedelta(minutes=business.enforce_grace_minutes or 0)
        for key, (s, v, (reason, detail)) in open_now.items():
            inc = incidents.get(key)
            if inc is None:
                inc = SessionIncident.objects.create(business=business, router=router, voucher=v, username=v.code, mac_address=key[1],
                                                     ip_address=str(s.get('address', '')), session_id=str(s.get('id', '')),
                                                     reason=reason, detail=detail, first_seen=now, last_seen=now, fix_due_at=now + grace)
                summary['incidents'] += 1
                push_event(business.pk, f'{v.code} is online on {router.name} but its voucher {"expired" if reason == "expired" else "is disabled"}', 'bad')
            else:
                inc.last_seen, inc.detail, inc.session_id = now, detail, str(s.get('id', ''))
                inc.save(update_fields=['last_seen', 'detail', 'session_id'])
            # Time ran out: disconnect at once, always. Other problems follow the grace period / auto-enforce setting.
            if (reason == 'expired' and inc.status in ('open', 'ignored')) or \
                    (inc.status == 'open' and business.auto_enforce and inc.fix_due_at and inc.fix_due_at <= now):
                ok, _ = fix_incident(inc, svc=svc, by='auto')
                if ok:
                    summary['fixed'] += 1
        ended = [i.pk for k, i in incidents.items() if k not in open_now and i.status == 'open']
        if ended:
            SessionIncident.objects.filter(pk__in=ended).update(status='ended', fixed_at=now, fixed_by='router')

        # ---------------- traffic & consumption ----------------
        # IP-binding bypass devices: their data comes from the hotspot host list (they have no session)
        try:
            from .fair_usage import bypass_rows
            # every connected device, read only when there are bypassed IP bindings to measure (core/router_load.py)
            bypassed = bypass_rows(svc.hotspot_hosts()) if router_load.needs_hosts(bindings) else []
        except Exception as exc:
            logger.info('bypass hosts %s: %s', router, exc)
            bypassed = []
        try:
            from .traffic import collect
            summary['traffic'] = collect(router, svc, active + bypassed, now)
        except Exception as exc:  # reporting must never break voucher sync
            logger.info('traffic collection %s: %s', router, exc)
        try:   # fair usage: slow down / restore customers by data used
            from .fair_usage import enforce
            summary['fair_usage'] = enforce(router, active + bypassed, now, svc=svc)
        except Exception as exc:
            logger.info('fair usage %s: %s', router, exc)

        # ---------------- port guards, timed actions, nightly backup ----------------
        try:
            from .portctl import tick as port_tick
            summary['ports'] = port_tick(router, svc, now)
        except Exception as exc:
            logger.info('port control %s: %s', router, exc)

        # ---------------- IP bindings ----------------
        bmirror = {b.mikrotik_id: b for b in SyncedIPBinding.objects.filter(router=router).defer('raw_data') if b.mikrotik_id}
        bseen = set()
        for row in bindings:
            mid = str(row.get('id', ''))
            if not mid:
                continue
            bseen.add(mid)
            vals = {'mac_address': str(row.get('mac-address', '')).upper(), 'address': str(row.get('address', '')),
                    'server': str(row.get('server', '')), 'binding_type': str(row.get('type', 'regular') or 'regular'),
                    'comment': str(row.get('comment', ''))[:255], 'disabled': ros_bool(row.get('disabled', False)), 'is_present': True}
            b = bmirror.get(mid)
            if b is None:
                b = SyncedIPBinding.objects.filter(router=router, mikrotik_id='', mac_address=vals['mac_address']).first() if vals['mac_address'] else None
            if b is None:
                SyncedIPBinding.objects.create(business=business, router=router, mikrotik_id=mid, source='mikrotik', sync_status='Synced',
                                               raw_data=dict(row), last_seen_at=now, **vals)
                summary['bindings_changed'] += 1
                continue
            changed = [k for k, val in vals.items() if getattr(b, k) != val]
            if b.mikrotik_id != mid:
                b.mikrotik_id = mid; changed.append('mikrotik_id')
            if changed:
                if 'disabled' in changed:
                    push_event(business.pk, f'Binding {vals["comment"] or vals["mac_address"]} {"disabled" if vals["disabled"] else "enabled"} on {router.name}')
                for k in changed:
                    if k in vals: setattr(b, k, vals[k])
                b.last_seen_at = now; b.sync_status = 'Synced'; b.raw_data = dict(row)
                b.save(update_fields=list(set(changed) | {'last_seen_at', 'sync_status', 'raw_data', 'updated_at'}))
                summary['bindings_changed'] += 1
        stale = [b.pk for mid, b in bmirror.items() if mid not in bseen and b.is_present]
        if stale:
            SyncedIPBinding.objects.filter(pk__in=stale).update(is_present=False)
            summary['bindings_changed'] += len(stale)

        # Timed access that ran out
        for exp in IPBindingAccessExpiry.objects.filter(router=router, expires_at__lte=now):
            try:
                svc.toggle_binding(exp.binding_id, True)
                SyncedIPBinding.objects.filter(router=router, mikrotik_id=exp.binding_id).update(disabled=True)
                push_event(business.pk, f'Timed access ended for {exp.mac_address or exp.binding_id} on {router.name}')
                summary['expiries'] += 1
            except Exception as exc:
                logger.info('expire binding %s: %s', exp.binding_id, exc)
            exp.delete()

        updates = {'last_watch_at': now, 'last_tested_at': now}
        cache.delete(f'tt:watch:fails:{router.pk}')
        if router.status != 'Online':
            updates.update(status='Online', last_error='')
            push_event(business.pk, f'{router.name} is back online', 'good')
            from . import uptime_guard
            uptime_guard.came_back(router, via='TapTap Tunnel' if getattr(router, 'connection_mode', 'api') == 'agent' else 'the API')
        if not baseline:
            updates['sales_baseline_at'] = now
        Router.objects.filter(pk=router.pk).update(**updates)

        # ---------------- device presence (once a minute) ----------------
        try:
            from .presence import presence_interval, scan
            if cache.add(f'tt:pres:gate:{router.pk}', 1, presence_interval()):
                router.status = 'Online'
                summary['presence'] = scan(router)
        except Exception as exc:
            logger.info('presence scan %s: %s', router, exc)
        return summary
    except Exception as exc:
        logger.exception('live watch %s failed', router)
        return {**summary, 'error': str(exc)[:300]}
    finally:
        svc.close()
        cache.delete(lock)


# ─────────────────────────── many routers ───────────────────────────
def _watch_in_thread(router_id, force):
    close_old_connections()
    try:
        router = Router.objects.select_related('business').defer(*LIGHT_ROUTER).get(pk=router_id)
        return watch_router(router, force)
    finally:
        connection.close()


def settle_stuck_syncs(minutes=30):
    """A Direct API / Tunnel sync that made no progress for half an hour stopped (TapTap restarted during it, the
    worker died): mark it failed, so the header no longer says "1 sync running" for ever. Link syncs are settled
    by agent_inventory.settle_stalled_jobs."""
    from .models import RouterSyncJob
    cutoff = timezone.now() - timedelta(minutes=minutes)
    return RouterSyncJob.objects.filter(status__in=['queued', 'running'], updated_at__lt=cutoff).exclude(router__connection_mode='agent').update(
        status='failed', phase='Stopped — TapTap restarted or the sync stopped answering. Press Sync to run it again.',
        error='No progress for 30 minutes', finished_at=timezone.now())


def _watch_ids(business, force=False):
    from .tunnel import tunnel_ready
    ids = []
    for r in business.routers.all():
        # Link routers report in by themselves; with a healthy TapTap Tunnel they
        # also get the full 15 s live watch over the RouterOS API.
        if r.connection_mode == 'agent' and not tunnel_ready(r):
            continue
        # Offline routers get a full check once a minute (the 10 s pulse — core/router_pulse — re-checks one at
        # once when it answers again).
        if r.status == 'Offline' and not force and not cache.add(f'tt:watch:retry:{r.pk}', 1, 60):
            continue
        ids.append(r.pk)
    return ids


def _watch_parallel(ids, deadline):
    """Full checks of these routers side by side. The pass waits at most ``deadline`` seconds: a router that answers
    slowly keeps being checked in the background (its own lock stops a second copy) instead of holding up the
    next check of every other router — which aged their "last checked" past a minute ("Live · 1m ago")."""
    if len(ids) <= 1 or connection.vendor == 'sqlite':
        return [watch_router(Router.objects.select_related('business').defer(*LIGHT_ROUTER).get(pk=i)) for i in ids]
    pool = ThreadPoolExecutor(max_workers=min(int(getattr(settings, 'LIVE_PARALLEL', 8)), len(ids)), thread_name_prefix='tt-live')
    futs = [pool.submit(_watch_in_thread, i, False) for i in ids]
    done, late = wait(futs, timeout=deadline)
    pool.shutdown(wait=False)
    if late:
        logger.info('live pass: %s router(s) still being checked after %s s — not waiting for them', len(late), deadline)
    out = []
    for f in done:
        try:
            out.append(f.result())
        except Exception:
            logger.exception('live check')
    return out


def watch_business(business, force=False):
    if not business.live_sync and not force:
        return []
    ids = _watch_ids(business, force)
    if not ids:
        return []
    if len(ids) == 1 or connection.vendor == 'sqlite':
        return [watch_router(Router.objects.select_related('business').defer(*LIGHT_ROUTER).get(pk=i), force) for i in ids]
    with ThreadPoolExecutor(max_workers=min(6, len(ids))) as pool:
        return list(pool.map(lambda i: _watch_in_thread(i, force), ids))


def watch_all():
    """One pass over every business with live sync on (called by Celery beat)."""
    try:
        cache.set('tt:beat', timezone.now().isoformat(), interval() * 4)
    except Exception:
        pass
    if not cache.add('tt:watch:all', 1, timeout=interval() * 4):
        return 'previous pass still running'
    try:
        if cache.add('tt:traffic:prune', 1, 3600):
            try:
                from .traffic import prune
                prune()
            except Exception as exc:
                logger.info('traffic prune: %s', exc)
        try:
            from .agent import check_offline_agents
            check_offline_agents()
        except Exception as exc:
            logger.info('link heartbeat check: %s', exc)
        try:   # standbys for EasyHotSpot boxes: take over / hand back (core/twin_watch.py)
            from .twin_watch import tick as twin_tick
            twin_tick()
        except Exception as exc:
            logger.info('twin watch: %s', exc)
        if cache.add('tt:link:settle-stalled', 1, 60):
            try:
                from .agent_inventory import settle_stalled_jobs
                settle_stalled_jobs()
            except Exception as exc:
                logger.info('settle stalled Link syncs: %s', exc)
            try:
                settle_stuck_syncs()
            except Exception as exc:
                logger.info('settle stuck syncs: %s', exc)
        ids = []
        for business in Business.objects.filter(live_sync=True, routers__isnull=False).defer('logo_data').distinct():
            if business.has_access:
                ids += _watch_ids(business)
        results = _watch_parallel(ids, deadline=max(5, interval() - 3))
        # Freezes planned on the voucher time bar (core/voucher_schedule.py): fire the ones whose moment has come.
        try:
            from .voucher_schedule import run_due
            run_due()
        except Exception:
            logger.exception('planned voucher freezes')
        # Strict expiry for EVERY business (live sync on or off, with or without routers): mark vouchers whose
        # time is up and make sure their router switched them off. Routers just watched were handled above.
        try:
            from .expiry import sweep
            watched = [r['router_id'] for r in results if isinstance(r, dict) and r.get('router_id') and not r.get('error')]
            sweep(watched=watched)
        except Exception:
            logger.exception('expiry sweep')
        return results
    finally:
        cache.delete('tt:watch:all')


def housekeeping():
    """Everything the live pass used to do after checking routers — remote admin sessions, blacklist, sharing
    protection, rule upgrades, app control, business alerts, monitors, Link plan time. Its own task every
    LIVE_HOUSEKEEPING_SECONDS (30): several of these talk to routers one after another, and an unreachable router
    made the pass so slow that the next router checks were skipped."""
    if not cache.add('tt:live:house', 1, timeout=180):
        return 'previous housekeeping still running'
    try:
        # Phones' connection tests always need a login (core/probe_guard.py): each router once.
        try:
            from .probe_guard import ensure_all as _probe_guard
            _probe_guard()
        except Exception:
            logger.exception('probe guard')
        # Sync control (core/sync_control.py): quiet hours set waiting vouchers free; direct API routers whose owner
        # chose automatic full syncs get them (TapTap Link routers are handled at their check-ins).
        try:
            from .sync_control import tick as _sync_tick
            _sync_tick()
        except Exception:
            logger.exception('sync control')
        # Internet lines never stuck on "renewing..." (core/dhcp_guard.py): each router whose lines TapTap runs.
        try:
            from .dhcp_guard import ensure_all as _dhcp_guard
            _dhcp_guard()
        except Exception:
            logger.exception('dhcp guard')
        # Remote-admin paths left open when "Other routers & APs" was removed: take them off (core/remote_farewell.py).
        try:
            from .remote_farewell import process as _farewell
            _farewell()
        except Exception:
            logger.exception('remote admin farewell')
        # Locked voucher plans whose reopening date has come: clear the lock, log it, refresh the portal price lists.
        try:
            from .voucher_plan_lock import reopen_due as _plans_reopen
            _plans_reopen()
        except Exception:
            logger.exception('plan reopen')
        # Blacklisted devices: drop them wherever they show up (a router that never had the block, a new MAC).
        try:
            from .blacklist import enforce as _blk_enforce
            from .models import Router as _BR
            for r in _BR.objects.filter(business__device_signatures__blacklisted_at__isnull=False).distinct().select_related('business').defer(*LIGHT_ROUTER):
                _blk_enforce(r)
        except Exception:
            logger.exception('blacklist enforce')
        # Internet sharing protection (NAT / tethering): score customers and enforce blocks.
        try:
            from .sharing import run as _share_run
            from .models import Router as _SR
            for r in _SR.objects.filter(business__sharing_policy__enabled=True).select_related('business').defer(*LIGHT_ROUTER):
                if uses(r.business, 'security'):
                    _share_run(r)
        except Exception:
            logger.exception('sharing protection')
        # Protection rules from before v2 blocked hotspot customers on the login page: update them once.
        try:
            from .protection import upgrade as _protect_upgrade
            from .models import Router as _R
            for r in _R.objects.filter(business__live_sync=True):
                _protect_upgrade(r)
        except Exception:
            logger.exception('protection upgrade')
        # Remove the old per-MAC router lock from TapTap vouchers, once per router.
        try:
            from .device_lock import unlock_router
            from .models import Router
            for r in Router.objects.filter(business__live_sync=True):
                unlock_router(r)
        except Exception:
            logger.exception('router MAC unlock')
        # App & site control: resend a router's rules when they changed (temporary rules starting / ending).
        try:
            from .app_control import push_all
            for business in Business.objects.filter(app_rules__isnull=False).defer('logo_data').distinct():
                if uses(business, 'app_control'):
                    push_all(business)
        except Exception:
            logger.exception('app control')
        # Business alerts (stock low, restocked, no sales, routers offline…) for every business that has rules.
        try:
            from .business_alerts import evaluate
            for business in Business.objects.filter(event_rules__enabled=True).defer('logo_data').distinct():
                if uses(business, 'alerts'):
                    evaluate(business)
        except Exception:
            logger.exception('business alerts')
        # Fit monitors (standing watches set up with Fit or on the Monitors page)
        try:
            from .fit_monitors import evaluate_all as monitors_all
            monitors_all()
        except Exception:
            logger.exception('fit monitors')
        # Automatic plan time on TapTap Link routers (direct routers get it inside the live pass)
        try:
            from .linkops import uses_link
            from .plan_limits import auto as plan_auto
            for r in Router.objects.filter(business__auto_plan_limits=True, connection_mode='agent').select_related('business').defer(*LIGHT_ROUTER):
                if uses_link(r):
                    plan_auto(r)
        except Exception:
            logger.exception('plan limits (link)')
    finally:
        cache.delete('tt:live:house')


def beat_alive():
    try:
        return bool(cache.get('tt:beat'))
    except Exception:
        return False
