"""Online sales stock — a voucher is ready the moment a payment goes through.

Two ways to stock the Online sales shop (Online sales › Where online vouchers come from):

**Open** (the default). TapTap keeps ``pool_size`` (200) vouchers ready ON each hotspot that sells online, split across
the plans by what sells there (last 30 days). They are hidden — not on the Vouchers list, not in reports, not in
Finance; they are ``PoolTicket`` rows, not vouchers. When Wave confirms a payment the oldest ready one becomes the
customer's voucher on the spot: the router already has it, so the code works at once — no "waiting for the router".
Another one is made in the background to keep the shelf full.

**Limited.** The owner picks batches (or makes one here). Online sales take the oldest unsold voucher of those
batches on that hotspot; a plan shows "Sold out" when they are used up.

Light by design:
* one indexed read takes a ticket (``pool_take``: router, plan, state, created_at) with ``SKIP LOCKED`` — two
  payments at the same second never wait for each other or get the same code;
* refills go out in small chunks (the router's own safe batch size) and only when the router has no customer
  voucher waiting to be sent — customers always come first;
* a refill is one aggregate query per hotspot, made at most once a minute per hotspot (cache lock).

If the shelf is ever empty (new hotspot, router offline for days) the sale simply makes a fresh voucher, as before.
"""
from __future__ import annotations

import logging
import secrets
import sys
import threading
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

logger = logging.getLogger('taptap.pool')

MIN_EACH = 5                 # every plan sold online keeps at least this many ready
SENDING_TIMEOUT = timedelta(minutes=30)
REFILL_EVERY = 60            # seconds between refills of one hotspot (cache lock)
MAKE_CHUNK = 50              # new tickets made per refill and hotspot
API_CHUNK = 25               # tickets sent per refill over the API
SALES_WINDOW = 30            # days of online sales that decide the split between plans
ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
_TESTING = sys.argv[1:2] == ['test']       # tests call refill() themselves


# ═══════════════════════════ what is on the shelf ═══════════════════════════

def router_codes(router_id):
    """Upper-case codes of the hidden tickets of one router (router reads skip them: never imported, never listed)."""
    from .models_wave_pay import PoolTicket
    try:
        return {c.upper() for c in PoolTicket.objects.filter(router_id=router_id).values_list('code', flat=True)}
    except Exception:
        return set()


def reconcile(router_id, present):
    """After a FULL read of the router's user table: ready tickets it no longer has go back to 'new' (re-sent)."""
    from .models_wave_pay import PoolTicket
    cutoff = timezone.now() - timedelta(minutes=10)          # just sent: the read may predate them
    gone = [pk for pk, code in PoolTicket.objects.filter(router_id=router_id, state='ready', ready_at__lt=cutoff).values_list('pk', 'code')
            if code.upper() not in present]
    if gone:
        PoolTicket.objects.filter(pk__in=gone, state='ready').update(state='new')
    return len(gone)


def store_routers(store):
    """The hotspots this shop sells on: its own router, plus any router a customer bought on (``?r=``) lately."""
    from .models_collaboration_buy import OnlineVoucherPurchase
    ids = set()
    if store.router_id:
        ids.add(store.router_id)
    since = timezone.now() - timedelta(days=SALES_WINDOW)
    ids |= set(OnlineVoucherPurchase.objects.filter(business_id=store.business_id, created_at__gte=since, router__isnull=False)
               .values_list('router_id', flat=True).distinct())
    return list(store.business.routers.filter(pk__in=ids))


def _template(business, router, plan):
    """The router row a voucher of this plan gets (same as every other push) and its profile."""
    from .models import Voucher
    from .voucher_fastlane import user_row
    v = Voucher(business=business, router=router, code='POOL', plan_name=plan.name, price=plan.price or 0,
                duration_minutes=plan.duration_minutes, max_devices=plan.max_devices, source='taptap', status='active')
    v._tt_no_fastlane = True
    row, prof = user_row(v, plan)
    return row, prof


def quotas(store, router, plans):
    """{plan_id: tickets to keep ready} — ``pool_size`` split by the last 30 days of online sales on this hotspot."""
    from .models_collaboration_buy import OnlineVoucherPurchase
    if not plans:
        return {}
    since = timezone.now() - timedelta(days=SALES_WINDOW)
    sold = Counter(dict(OnlineVoucherPurchase.objects.filter(business_id=store.business_id, router=router, status='issued',
                                                             created_at__gte=since).values_list('plan').annotate(n=Count('id'))))
    size = max(len(plans) * MIN_EACH, int(store.pool_size or 0))
    weights = {p.pk: sold.get(p.pk, 0) + 1 for p in plans}
    total = sum(weights.values())
    out = {pk: max(MIN_EACH, size * w // total) for pk, w in weights.items()}
    while sum(out.values()) > size:            # the minimum of the small plans comes out of the biggest one
        big = max(out, key=out.get)
        if out[big] <= MIN_EACH:
            break
        out[big] -= 1
    return out


def status(store, routers=None):
    """[{router, plans: [{plan, want, ready, sending, new}], ready, want}] for the Online sales page (one query)."""
    from .models_wave_pay import PoolTicket
    from .online_buy import _store_plans
    plans = list(_store_plans(store))
    routers = routers if routers is not None else store_routers(store)
    counts = {}
    for r, p, s, n in (PoolTicket.objects.filter(router__in=routers).values_list('router', 'plan', 'state').annotate(n=Count('id'))):
        counts[(r, p, s)] = n
    out = []
    for router in routers:
        q = quotas(store, router, plans)
        rows = [{'plan': p, 'want': q.get(p.pk, 0), 'ready': counts.get((router.pk, p.pk, 'ready'), 0),
                 'sending': counts.get((router.pk, p.pk, 'sending'), 0), 'new': counts.get((router.pk, p.pk, 'new'), 0)} for p in plans]
        for x in rows:
            x['pct'] = min(100, round(x['ready'] * 100 / x['want'])) if x['want'] else 0
            x['low'] = x['ready'] * 4 < x['want']
        out.append({'router': router, 'plans': rows, 'ready': sum(x['ready'] for x in rows), 'want': sum(x['want'] for x in rows)})
    return out


# ═══════════════════════════ making and sending ═══════════════════════════

def _codes(business, n):
    """``n`` new codes nobody has (vouchers, the bin, renamed codes, other tickets), the length the login page expects."""
    from .utils import _taken_upper, portal_code_length
    try:
        length = max(4, min(12, int(portal_code_length(business))))
    except Exception:
        length = 8
    out, seen = [], set()
    for _ in range(6):
        cands = list({''.join(secrets.choice(ALPHABET) for _ in range(length)) for _ in range((n - len(out)) * 2 + 4)} - seen)
        taken = _taken_upper(cands)
        for c in cands:
            if c not in taken and len(out) < n:
                out.append(c)
            seen.add(c)
        if len(out) >= n:
            break
    return out


def _lane_busy(router):
    """Customers first: a voucher waiting for this router (or a queued batch) holds the refill back."""
    from .models import AgentCommand, Voucher
    if AgentCommand.objects.filter(router=router, kind='hotspot_users', status='queued').exists():
        return True
    return Voucher.objects.filter(router=router, source='taptap', mikrotik_sync_status='Pending').exclude(status__in=('expired', 'archived')).exists()


def _retire(router, tickets):
    """Tickets whose plan is gone or switched off: off the router, then gone."""
    from .models_wave_pay import PoolTicket
    tickets = list(tickets)
    if not tickets:
        return 0
    on_router = [t.code for t in tickets if t.state != 'new']
    if on_router:
        try:
            _remove(router, on_router)
        except Exception as exc:          # tried again at the next refill
            logger.info('pool: could not retire %s ticket(s) on %s: %s', len(on_router), router, exc)
            return 0
    PoolTicket.objects.filter(pk__in=[t.pk for t in tickets]).delete()
    return len(tickets)


def _remove(router, codes):
    from .voucher_history import channel
    if channel(router) == 'TapTap Link':
        from .linkops import send
        send(router, 'hotspot_users_remove', {'names': codes, 'ids': []}, label=f'Online sales: {len(codes)} unused ready voucher(s) removed',
             minutes=60 * 24)
        return
    from .mikrotik import MikroTikService
    from .voucher_bin import remove_with_service
    svc = MikroTikService(router, timeout=15).connect()
    try:
        remove_with_service(svc, codes)
    finally:
        svc.close()


def refill(store, router, force=False):
    """Keep this hotspot's shelf full. Returns {'made', 'sent', 'retired'} (or {'skipped': why})."""
    from .models_wave_pay import PoolTicket
    from .online_buy import _store_plans
    if store.stock_mode != 'open' or not store.enabled:
        return {'skipped': 'not open'}
    if router.business_id != store.business_id:
        return {'skipped': 'not this business'}
    if not force and not cache.add(f'tt:pool:refill:{router.pk}', 1, REFILL_EVERY):
        return {'skipped': 'recently'}
    now = timezone.now()
    out = {'made': 0, 'sent': 0, 'retired': 0}
    PoolTicket.objects.filter(router=router, state='sending', sent_at__lt=now - SENDING_TIMEOUT).update(state='new')
    plans = list(_store_plans(store))
    out['retired'] = _retire(router, PoolTicket.objects.filter(router=router).filter(Q(plan__isnull=True) | Q(plan__active=False))[:200])
    have = Counter(dict(PoolTicket.objects.filter(router=router, plan__in=plans).values_list('plan').annotate(n=Count('id'))))
    want = quotas(store, router, plans)
    room = MAKE_CHUNK
    for p in sorted(plans, key=lambda p: have.get(p.pk, 0) - want.get(p.pk, 0)):   # emptiest shelf first
        need = min(room, want.get(p.pk, 0) - have.get(p.pk, 0))
        if need <= 0:
            continue
        codes = _codes(store.business, need)
        PoolTicket.objects.bulk_create([PoolTicket(business_id=store.business_id, router=router, plan=p, code=c) for c in codes],
                                       ignore_conflicts=True)
        out['made'] += len(codes)
        room -= len(codes)
        if room <= 0:
            break
    # plans whose router row changed (time, devices, speed): their ready tickets are sent again with the new values
    by_plan = {p.pk: p for p in plans}
    for p in plans:
        row, _ = _template(store.business, router, p)
        PoolTicket.objects.filter(router=router, plan=p, state='ready').exclude(profile=row['prof'], limit=row.get('lim') or '') \
            .update(state='new')
    if not PoolTicket.objects.filter(router=router, state='new').exists():
        return out
    if _lane_busy(router):
        out['waiting'] = 'customer vouchers first'
        return out
    out['sent'] = send(router, by_plan, store.business)
    return out


def send(router, plans_by_id, business):
    """Send waiting tickets to the router: Link → one hotspot_users command; API → straight away."""
    from .models_wave_pay import PoolTicket
    from .voucher_history import channel
    link = channel(router) == 'TapTap Link'
    if link:
        from .agent import voucher_chunk
        size = voucher_chunk(router)
    else:
        size = API_CHUNK
    todo = list(PoolTicket.objects.filter(router=router, state='new', plan_id__in=list(plans_by_id)).order_by('created_at', 'pk')[:size])
    if not todo:
        return 0
    rows, profiles, fp = [], {}, {}
    for t in todo:
        plan = plans_by_id[t.plan_id]
        if plan.pk not in fp:
            fp[plan.pk] = _template(business, router, plan)
        tmpl, prof = fp[plan.pk]
        profiles[prof['name']] = prof
        rows.append({'n': t.code, 'prof': tmpl['prof'], 'lim': tmpl.get('lim') or '', 'dis': False, 'pw': t.code,
                     'c': f'TapTap voucher {t.code}'})
    now = timezone.now()
    if link:
        from .linkops import send as link_send
        from .sticky import profile_values
        try:
            link_send(router, 'hotspot_users', {'users': rows, 'profiles': list(profiles.values()), 'ids': [],
                                                'pool': [t.pk for t in todo], 'sticky': profile_values(business)},
                      label=f'Online sales: {len(rows)} ready voucher(s)', minutes=60 * 24)
        except ValueError as exc:          # Link offline: next time
            logger.info('pool: %s not reachable: %s', router, exc)
            return 0
        for pk, (tmpl, _) in fp.items():
            PoolTicket.objects.filter(pk__in=[t.pk for t in todo if t.plan_id == pk]).update(
                state='sending', sent_at=now, profile=tmpl['prof'], limit=tmpl.get('lim') or '')
        return len(rows)
    from .mikrotik import MikroTikService
    try:
        svc = MikroTikService(router, timeout=15).connect()
    except Exception as exc:
        logger.info('pool: %s not reachable: %s', router, exc)
        return 0
    sent = 0
    try:
        ensured = set()
        for t, row in zip(todo, rows):
            p = profiles_for(row, profiles)
            if p['name'] not in ensured:
                svc.ensure_hotspot_profile(p['name'], p.get('shared') or 1, p.get('rate') or '')
                ensured.add(p['name'])
            try:
                _, item_id = svc.upsert_voucher(t.code, row['prof'], limit_uptime=row['lim'] or None, password=t.code, comment=row['c'])
            except Exception as exc:
                logger.info('pool: %s refused %s: %s', router, t.code, exc)
                continue
            PoolTicket.objects.filter(pk=t.pk).update(state='ready', sent_at=now, ready_at=timezone.now(), mikrotik_id=str(item_id or '')[:40],
                                                      profile=row['prof'], limit=row['lim'])
            sent += 1
    finally:
        svc.close()
    return sent


def profiles_for(row, profiles):
    return profiles.get(row['prof']) or {'name': row['prof'], 'shared': 1, 'rate': ''}


def link_ack(cmd, ok, refused=()):
    """TapTap Link answered a refill: the tickets it carried are on the router (or go back to wait)."""
    from .models_wave_pay import PoolTicket
    ids = [i for i in (cmd.params or {}).get('pool') or [] if str(i).isdigit()]
    if not ids:
        return
    bad = {str(n).strip().upper() for n in refused or () if str(n).strip()}
    qs = PoolTicket.objects.filter(pk__in=ids, router_id=cmd.router_id, state='sending')
    if not ok:
        qs.update(state='new')
        return
    if bad:
        qs.filter(code__in=[c for c in qs.values_list('code', flat=True) if c.upper() in bad]).update(state='new')
    qs.filter(state='sending').update(state='ready', ready_at=timezone.now())


# ═══════════════════════════ a payment went through ═══════════════════════════

def take(purchase, now):
    """Inside the paying transaction: the customer's voucher from the shelf (open) or the chosen batches (limited).
    Returns a saved Voucher or None (then the sale makes a fresh one, as before)."""
    store = purchase.storefront
    if store is None or not purchase.router_id or not purchase.plan_id:
        return None
    if store.stock_mode == 'batch':
        return _take_batch(purchase, store, now)
    if store.stock_mode != 'open':
        return None
    from .models import Voucher
    from .models_wave_pay import PoolTicket
    from .voucher_fastlane import quiet
    plan = purchase.plan
    tmpl, _ = _template(purchase.business, purchase.router, plan)
    base = PoolTicket.objects.filter(router_id=purchase.router_id, plan_id=plan.pk, state='ready').order_by('created_at', 'pk')
    t = (base.filter(profile=tmpl['prof'], limit=tmpl.get('lim') or '').select_for_update(skip_locked=True).first()
         or base.select_for_update(skip_locked=True).first())
    if t is None:
        return None
    exact = t.profile == tmpl['prof'] and (t.limit or '') == (tmpl.get('lim') or '')
    v = Voucher(business=purchase.business, router=purchase.router, code=t.code, plan_name=plan.name, price=purchase.amount,
                duration_minutes=plan.duration_minutes, max_devices=plan.max_devices, source='taptap', status='active', sold_at=now,
                customer_name=purchase.customer_name[:120], customer_phone=purchase.customer_phone[:60],
                mikrotik_id=t.mikrotik_id, mikrotik_sync_status='Synced' if exact else 'Pending', mikrotik_sync_error='')
    if exact:
        v._tt_no_fastlane = True       # the router has exactly this user already: nothing to send, the code works now
        with quiet():
            v.save()
    else:
        v.save()                       # the plan changed since: the normal fast lane corrects the router user at once
    t.delete()
    purchase.from_pool = True
    if exact:
        transaction.on_commit(lambda pk=v.pk: _trusted(pk))
    transaction.on_commit(lambda: later(purchase.router_id))
    return v


def _trusted(pk):
    try:
        from .voucher_ready import confirm
        confirm([pk])
    except Exception:
        logger.debug('pool confirm', exc_info=True)


def batch_stock(store, router):
    """{plan name (lower): vouchers left} in the chosen batches on this hotspot (limited mode)."""
    ids = [int(x) for x in (store.batch_ids or []) if str(x).isdigit()]
    if not ids or router is None:
        return {}
    rows = (_batch_qs(store.business_id, ids, router.pk).values_list('plan_name').annotate(n=Count('id')))
    out = Counter()
    for name, n in rows:
        out[(name or '').lower()] += n
    return dict(out)


def _batch_qs(business_id, batch_ids, router_id):
    from .models import Voucher
    return Voucher.objects.filter(business_id=business_id, batch_id__in=batch_ids, router_id=router_id, source='taptap', status='active',
                                  sold_at__isnull=True, used_at__isnull=True, frozen_at__isnull=True, agent__isnull=True, sale__isnull=True)


def _take_batch(purchase, store, now):
    ids = [int(x) for x in (store.batch_ids or []) if str(x).isdigit()]
    if not ids:
        return None
    plan = purchase.plan
    v = (_batch_qs(purchase.business_id, ids, purchase.router_id).filter(plan_name__iexact=plan.name)
         .order_by('created_at', 'pk').select_for_update(skip_locked=True, of=('self',)).first())
    if v is None:
        logger.info('online sale %s: the chosen batches are sold out — a new voucher is made', purchase.reference)
        return None
    v.price, v.sold_at = purchase.amount, now
    v.customer_name, v.customer_phone = purchase.customer_name[:120], purchase.customer_phone[:60]
    v.save(update_fields=['price', 'sold_at', 'customer_name', 'customer_phone'])
    return v


# ═══════════════════════════ running it ═══════════════════════════

def later(router_id):
    """Refill one hotspot in the background (after a sale, after the owner saves)."""
    if _TESTING:
        return
    if not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):      # eager: never router I/O inside the payment request
        try:
            from .tasks import online_pool_refill
            online_pool_refill.delay(router_id)
            return
        except Exception:
            logger.info('pool: no worker queue — refilling in a thread')
    threading.Thread(target=refill_router, args=(router_id,), daemon=True, name=f'tt-pool-{router_id}').start()


def refill_router(router_id, force=False):
    from .models import Router
    from .models_collaboration_buy import OnlineStorefront
    r = Router.objects.select_related('business').filter(pk=router_id).first()
    store = OnlineStorefront.objects.select_related('business').filter(business_id=getattr(r, 'business_id', None)).first()
    if not r or not store:
        return {'skipped': 'no shop'}
    try:
        return refill(store, r, force=force)
    except Exception:
        logger.exception('pool refill for %s', r)
        return {'skipped': 'error'}


def tick():
    """Every few minutes (celery beat): top up every open shop's hotspots. Cheap when shelves are full."""
    from .models_collaboration_buy import OnlineStorefront
    done = 0
    for store in OnlineStorefront.objects.filter(enabled=True, stock_mode='open').select_related('business')[:500]:
        for router in store_routers(store):
            try:
                res = refill(store, router)
                done += res.get('made', 0) + res.get('sent', 0)
            except Exception:
                logger.exception('pool tick for %s', router)
    return done
