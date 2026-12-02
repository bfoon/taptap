"""Edit a voucher plan — one set of rules for every place a plan is edited (the plan page, the Plans list).

What a save does, and only when that field really changed:

* **Price / Free** — the plan's price is now "set in TapTap" (a router sync never overwrites it). Unsold vouchers
  still at 0 take it; other unsold vouchers only when asked ("re-price unsold"). Sold vouchers and past sales never
  change.
* **Duration** — new vouchers get it; unused vouchers only when asked ("give unused vouchers the new length"), and
  those are re-sent to their routers. Vouchers already running keep their end time. A plan imported from a router
  takes its length from the router profile, so it is not changed here.
* **Devices / speed** — every active voucher of the plan allows the new number of devices. On the routers, the
  plan's own profile gets the new ``shared-users`` / ``rate-limit`` (one call per router, in the background — the
  page does not wait; clearing the speed really clears it). An unlimited plan uses TapTap's shared
  ``taptap-unlimited-…`` profiles, whose name follows devices and speed: its vouchers are moved to the new one.
  For a plan imported from a router, writing the profile is what makes the change stick at the next sync.
* **Data limit** — shown on cards and login pages.
* **On sale** — off: no new vouchers (Generate, agents, the login page's price list); vouchers already made keep
  working.

Every save is kept as a PlanChange (who, when, before → after, what it did, how each router took it), so the
plan page can show its history and put earlier values back. A sealed plan cannot be edited, and a save made on
values someone else changed meanwhile is refused instead of silently overwriting theirs.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import threading
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger('taptap.plan_edit')

UNITS = ('minutes', 'hours', 'days', 'months', 'unlimited')
SPEED_RE = re.compile(r'^\d+[kKmMgG]?(/\d+[kKmMgG]?)?$')
MAX_PRICE = Decimal('99999999.99')
MAX_DEVICES = 500
MAX_DATA_MB = 100_000_000
LABELS = {'name': 'Name', 'price': 'Price', 'is_free': 'Free', 'duration_minutes': 'Duration',
          'max_devices': 'Devices per voucher', 'speed_limit': 'Speed limit', 'data_limit_mb': 'Data limit',
          'active': 'On sale'}
ORDER = ('name', 'is_free', 'price', 'duration_minutes', 'max_devices', 'speed_limit', 'data_limit_mb', 'active')


class PlanEditError(ValueError):
    """Why the change cannot be saved; shown to the person as is."""

    def __init__(self, message, stale=False, field=None):
        super().__init__(message)
        self.stale = stale
        self.field = field          # the form field to point at


# ─────────────────────────────── the plan as values ───────────────────────────────

def _money(value):
    return str(Decimal(value or 0).quantize(Decimal('0.01')))


def snapshot(plan):
    return {'name': plan.name, 'price': _money(plan.price), 'is_free': bool(plan.is_free),
            'duration_minutes': int(plan.duration_minutes or 0), 'duration_unit': plan.duration_unit or 'hours',
            'max_devices': int(plan.max_devices or 1), 'speed_limit': plan.speed_limit or '',
            'data_limit_mb': plan.data_limit_mb, 'active': bool(plan.active)}


def version(plan):
    """A short fingerprint of the plan's values: a save made on older values is refused (see apply)."""
    return hashlib.sha1(json.dumps(snapshot(plan), sort_keys=True).encode()).hexdigest()[:12]


def _flag(value):
    return str(value).strip().lower() in ('1', 'on', 'true', 'yes')


def can_rename(plan):
    """'' when the plan may get another name, else why not. Vouchers, sales and router profiles find their plan by
    its name, so only a plan nothing was ever made with is renamed."""
    from .models import Voucher
    if plan.source == 'mikrotik':
        return 'Its name is the router profile’s name — rename the profile on the router, then sync.'
    if Voucher.all_objects.filter(business_id=plan.business_id, plan_name__iexact=plan.name).exists():
        return 'Vouchers use this name. Make a new plan instead, so their sales and history stay right.'
    if plan.business.sales.filter(plan_name__iexact=plan.name).exists():
        return 'Sales were recorded under this name. Make a new plan instead.'
    return ''


def duration_lock(plan):
    """'' when the length can be changed here, else why not."""
    if plan.source == 'mikrotik':
        return ('This plan comes from a router profile: its length is the profile’s session timeout / Mikhmon validity. '
                'Change it on the router — TapTap reads it at the next sync.')
    return ''


def read(plan, data, *, from_list=False):
    """The plan's new values from a form. Only the fields present change, and each is checked only when it
    changes — an imported plan's unusual speed (``2M/4M 4M/8M 1500k/3000k 16/16``) is kept as it is.
    ``from_list``: the Plans list's quick editor (a blank length keeps the current one, as it always did)."""
    cur = snapshot(plan)
    new = dict(cur)

    if 'name' in data:
        name = ' '.join(str(data.get('name') or '').split())
        if name != ' '.join(plan.name.split()):          # spacing alone is not a new name
            if not name or len(name) > 80:
                raise PlanEditError('Give the plan a name (up to 80 characters).', field='name')
            why = can_rename(plan)
            if why:
                raise PlanEditError(f'The name cannot change: {why}', field='name')
            if plan.business.plans.filter(name__iexact=name).exclude(pk=plan.pk).exists():
                raise PlanEditError(f'A plan named “{name}” already exists.', field='name')
            from .member_plan_prices import MEMBERS_ONLY, is_member_profile
            if is_member_profile(name):
                raise PlanEditError(MEMBERS_ONLY, field='name')
            new['name'] = name

    if 'price' in data or 'is_free' in data:
        free = _flag(data.get('is_free'))
        if free:
            price = Decimal('0')
        else:
            raw = str(data.get('price') or '').replace(',', '').strip()
            if not raw:
                raise PlanEditError('Type a price, or switch on Free.', field='price')
            try:
                price = Decimal(raw)
            except (InvalidOperation, ValueError):
                raise PlanEditError('Enter a valid price.', field='price')
            if not price.is_finite() or price < 0 or price > MAX_PRICE:
                raise PlanEditError('The price must be between 0 and 99,999,999.99.', field='price')
        new['is_free'], new['price'] = free, _money(price)

    if 'duration_unit' in data:
        unit = str(data.get('duration_unit') or '')
        if unit not in UNITS:
            raise PlanEditError('Choose minutes, hours, days, months or unlimited.', field='duration_unit')
        raw = str(data.get('duration_value') or '').strip()
        if unit == 'unlimited' or raw:
            from .durations import to_minutes
            try:
                minutes = to_minutes(raw, unit)
            except ValueError as exc:
                raise PlanEditError(str(exc), field='duration_unit')
            if minutes != cur['duration_minutes'] or unit != cur['duration_unit']:
                why = '' if from_list else duration_lock(plan)
                if why and minutes != cur['duration_minutes']:
                    raise PlanEditError(why, field='duration_unit')
                new['duration_minutes'], new['duration_unit'] = minutes, unit
        elif not from_list:
            raise PlanEditError('Type how long the plan lasts, or choose Unlimited.', field='duration_unit')

    if 'max_devices' in data and str(data.get('max_devices') or '').strip():
        try:
            n = int(str(data.get('max_devices')).strip())
        except (TypeError, ValueError):
            raise PlanEditError('Devices must be a whole number.', field='max_devices')
        if n != cur['max_devices']:
            if not 1 <= n <= MAX_DEVICES:
                raise PlanEditError(f'Devices per voucher must be from 1 to {MAX_DEVICES}.', field='max_devices')
            new['max_devices'] = n

    if 'speed_limit' in data:
        rate = str(data.get('speed_limit') or '').strip()
        if rate.lower() in ('none', 'no limit', 'unlimited', '0', '0/0'):
            rate = ''
        if rate != cur['speed_limit']:
            rate = rate.replace(' ', '')
            if rate and (len(rate) > 50 or not SPEED_RE.fullmatch(rate)):
                raise PlanEditError('Speed looks like 5M/5M (download/upload), 2M or 512k/1M — or leave it empty for no limit.', field='speed_limit')
            rate = re.sub(r'[mg]', lambda m: m.group(0).upper(), rate).replace('K', 'k')   # RouterOS: k, M, G
            new['speed_limit'] = rate

    if 'data_limit_mb' in data:
        raw = str(data.get('data_limit_mb') or '').replace(',', '').strip()
        if raw.lower() in ('', '0', 'none'):
            mb = None
        else:
            try:
                mb = int(raw)
            except ValueError:
                raise PlanEditError('Data limit must be a whole number of MB, or empty for none.', field='data_limit_mb')
            if not 1 <= mb <= MAX_DATA_MB:
                raise PlanEditError('Data limit must be from 1 MB to 100,000,000 MB.', field='data_limit_mb')
        new['data_limit_mb'] = mb

    if 'active' in data:
        new['active'] = _flag(data.get('active'))
    return new


def diff(plan, new):
    """{field: [before, after]} for the fields that change (the duration's display unit alone is not a change)."""
    cur = snapshot(plan)
    return {k: [cur[k], new[k]] for k in ORDER if k in new and new[k] != cur[k]}


def _show(plan, field, value):
    from .durations import text
    cur = plan.business.currency if plan.business_id else ''
    if field == 'price':
        return f'{cur}{Decimal(value):,.2f}'.replace('.00', '')
    if field == 'duration_minutes':
        return text(value)
    if field == 'speed_limit':
        return value or 'None'
    if field == 'data_limit_mb':
        return f'{value:,} MB' if value else 'None'
    if field in ('is_free', 'active'):
        return 'Yes' if value else 'No'
    return str(value)


def describe(plan, changed):
    """[{field, label, before, after}] in a readable form."""
    return [{'field': k, 'label': LABELS[k], 'before': _show(plan, k, b), 'after': _show(plan, k, a)} for k, (b, a) in changed.items()]


# ─────────────────────────────── what a change does ───────────────────────────────

def _with(plan, new):
    p = copy.copy(plan)
    for k, v in new.items():
        setattr(p, k, Decimal(v) if k == 'price' else v)
    return p


def _profile(plan):
    from .plan_limits import plan_profile
    name, shared, rate = plan_profile(plan)
    return name, int(shared or 1), rate or ''


def _vouchers(plan, name=None):
    return (plan.business.vouchers.filter(plan_name=name or plan.name, deleted_at__isnull=True)
            .exclude(login_type='member'))


def _shares_profile(plan, profile):
    """Another live plan of this business that uses the same router profile (it would change too)."""
    from django.db.models import Q
    return plan.business.plans.exclude(pk=plan.pk).filter(
        Q(mikrotik_profile_name=profile) | Q(mikrotik_profile_name='', name=profile)).first()


def routers_for(plan, profile):
    """The routers that have this profile, and the routers this plan's vouchers live on."""
    from .models import Router, RouterHotspotProfile
    ids = set(RouterHotspotProfile.objects.filter(business_id=plan.business_id, name=profile, is_present=True)
              .values_list('router_id', flat=True))
    ids |= set(_vouchers(plan).filter(router__isnull=False, status='active').values_list('router_id', flat=True).distinct())
    return list(Router.objects.filter(pk__in=ids, business_id=plan.business_id).order_by('name'))


def effects(plan, new, options=None):
    """What saving ``new`` would do, for the preview on the plan page (and the summary kept with the change)."""
    options = options or {}
    changed = diff(plan, new)
    after = _with(plan, new)
    qs = _vouchers(plan)
    lines = []

    def line(text, tone='info', icon='bi-info-circle', option=None, count=None):
        lines.append({'text': text, 'tone': tone, 'icon': icon, 'option': option, 'count': count})

    price = Decimal(new['price'])
    zero = qs.filter(price=0, sold_at__isnull=True).count() if price > 0 and changed else 0
    if zero:      # always filled in when the plan is saved with a price (as the Plans list always did)
        line(f'{zero} unsold voucher{"s" if zero != 1 else ""} with no price {"get" if zero != 1 else "gets"} '
             f'{_show(plan, "price", new["price"])}.', 'good', 'bi-tag')
    if 'price' in changed or 'is_free' in changed:
        unsold = qs.filter(sold_at__isnull=True, used_at__isnull=True).exclude(price=price)
        if price > 0:
            unsold = unsold.exclude(price=0)
        n = unsold.count()
        if n:
            line(f'Also re-price {n} unsold voucher{"s" if n != 1 else ""} still at the old price (on the shelf and with agents).',
                 'info', 'bi-tags', option='reprice_unsold', count=n)
        line('Sold vouchers and past sales keep the price they were sold at.', 'mute', 'bi-lock')
    if 'duration_minutes' in changed:
        n = qs.filter(used_at__isnull=True, expires_at__isnull=True, frozen_at__isnull=True).exclude(
            duration_minutes=new['duration_minutes']).count()
        if n:
            line(f'Also give {n} unused voucher{"s" if n != 1 else ""} the new length (they are re-sent to their routers).',
                 'info', 'bi-hourglass-split', option='retime_unused', count=n)
        running = qs.filter(used_at__isnull=False, status='active').count()
        if running:
            line(f'{running} voucher{"s" if running != 1 else ""} already running keep their end time.', 'mute', 'bi-lock')
    if 'max_devices' in changed:
        n = qs.filter(status='active', router_profile='').exclude(max_devices=new['max_devices']).count()
        k = new['max_devices']
        line(f'{n} active voucher{"s" if n != 1 else ""} allow {k} device{"s" if k != 1 else ""} each, from their next sign-in. '
             'Devices already connected stay connected.' if n else f'New vouchers allow {k} device{"s" if k != 1 else ""}.',
             'good', 'bi-phone')
    if 'speed_limit' in changed:
        line(f'Each device gets {new["speed_limit"] or "full speed (no limit)"}. '
             'People online now get it when they next sign in.', 'good', 'bi-speedometer2')

    old_prof, new_prof = _profile(plan), _profile(after)
    routers = []
    if new_prof[0] != old_prof[0] and ({'duration_minutes', 'max_devices', 'speed_limit'} & set(changed)):
        n = qs.filter(status='active', router__isnull=False, source='taptap', router_profile='').count()
        if n:
            line(f'{n} voucher{"s" if n != 1 else ""} move to router profile {new_prof[0]} (sent now).', 'info', 'bi-arrow-left-right')
        else:
            line(f'Its vouchers use router profile {new_prof[0]} from now on.', 'info', 'bi-arrow-left-right')
    elif (new_prof[1], new_prof[2]) != (old_prof[1], old_prof[2]):
        other = _shares_profile(plan, new_prof[0])
        if other is not None:
            line(f'Router profile {new_prof[0]} is also used by plan “{other.name}”, so TapTap leaves it alone on the routers — '
                 'change both plans, or give this one its own profile.', 'warn', 'bi-exclamation-triangle')
        else:
            routers = [r.name for r in routers_for(plan, new_prof[0])]
            what = f'{new_prof[1]} device{"s" if new_prof[1] != 1 else ""} · {new_prof[2] or "no speed limit"}'
            if routers:
                line(f'Router profile {new_prof[0]} on {", ".join(routers)} gets {what} (in the background — no waiting).',
                     'good', 'bi-router')
            else:
                line(f'No router has profile {new_prof[0]} yet — it is made with {what} with the next voucher.', 'mute', 'bi-router')
            if plan.source == 'mikrotik':
                line('This plan comes from a router: writing the profile is what keeps the change at the next sync.',
                     'mute', 'bi-arrow-repeat')
    if 'data_limit_mb' in changed:
        line('The data limit is shown on voucher cards and your login pages (the router does not count data).', 'mute', 'bi-database')
    if 'active' in changed:
        if new['active']:
            line('Back on sale: Generate, agents and your login pages offer it again.', 'good', 'bi-bag-check')
        else:
            line('Off sale: no new vouchers from Generate, agents or your login pages. Vouchers already made keep working.',
                 'warn', 'bi-bag-x')
    if 'name' in changed:
        line(f'Renamed to “{new["name"]}” (nothing was made with the old name).', 'info', 'bi-pencil')
    if {'price', 'is_free', 'duration_minutes', 'data_limit_mb', 'active', 'name', 'max_devices', 'speed_limit'} & set(changed):
        line('Your login pages’ price list updates by itself.', 'mute', 'bi-globe')
    return {'changes': describe(plan, changed), 'effects': lines, 'nothing': not changed, 'routers': routers,
            'profile': {'before': old_prof[0], 'after': new_prof[0]}}


# ─────────────────────────────── saving ───────────────────────────────

@transaction.atomic
def apply(plan, new, *, user=None, options=None, expect=None):
    """Save the new values and carry them out. Returns (PlanChange or None when nothing changed, message)."""
    from django.core.exceptions import ValidationError
    from django.db import IntegrityError
    from .models import PlanChange, Voucher, VoucherPlan
    from .utils import log
    from .voucher_plan_lock import PlanClosedError, check_edit

    options = {k: bool((options or {}).get(k)) for k in ('reprice_unsold', 'retime_unused')}
    p = VoucherPlan.objects.select_for_update(of=('self',)).select_related('business').get(pk=plan.pk)
    try:
        check_edit(p)
    except PlanClosedError as exc:
        raise PlanEditError(str(exc))
    if expect and expect != version(p):
        raise PlanEditError('Someone saved this plan a moment ago. The page now shows their values — check them and '
                            'save your change again.', stale=True)
    changed = diff(p, new)
    if not changed:
        if new.get('duration_unit') != p.duration_unit and new.get('duration_minutes') == p.duration_minutes:
            VoucherPlan.objects.filter(pk=p.pk).update(duration_unit=new['duration_unit'])   # shown in other units only
        return None, f'{p.name}: nothing changed.'
    old_name, old_prof = p.name, _profile(p)
    for k in ('name', 'is_free', 'duration_minutes', 'duration_unit', 'max_devices', 'speed_limit', 'data_limit_mb', 'active'):
        setattr(p, k, new[k])
    p.price = Decimal(new['price'])
    if 'price' in changed or 'is_free' in changed:
        p.price_source = 'manual'                  # typed in TapTap: a router sync never overwrites it
    try:
        with transaction.atomic():
            p.save()
    except (ValidationError, IntegrityError) as exc:
        msg = '; '.join(getattr(exc, 'messages', None) or [str(exc)])
        raise PlanEditError(f'Not saved: {msg}')
    new_prof = _profile(p)

    qs = _vouchers(p, old_name)
    done = []
    if p.price > 0:
        n = qs.filter(price=0, sold_at__isnull=True).update(price=p.price)
        if n:
            done.append(f'{n} voucher price{"s" if n != 1 else ""} filled in')
    if options['reprice_unsold'] and ('price' in changed or 'is_free' in changed):
        n = qs.filter(sold_at__isnull=True, used_at__isnull=True).exclude(price=p.price).update(price=p.price)
        if n:
            done.append(f'{n} unsold voucher{"s" if n != 1 else ""} re-priced')
    push_ids = set()
    if options['retime_unused'] and 'duration_minutes' in changed:
        rq = qs.filter(used_at__isnull=True, expires_at__isnull=True, frozen_at__isnull=True).exclude(duration_minutes=p.duration_minutes)
        ids = list(rq.values_list('pk', flat=True))
        n = Voucher.objects.filter(pk__in=ids).update(duration_minutes=p.duration_minutes, mikrotik_sync_status='Pending',
                                                       mikrotik_sync_error='')
        push_ids |= set(ids)
        if n:
            done.append(f'{n} unused voucher{"s" if n != 1 else ""} now {p.duration_text.lower() if p.duration_minutes else "unlimited"}')
    if 'max_devices' in changed:
        n = qs.filter(status='active', router_profile='').exclude(max_devices=p.max_devices).update(max_devices=p.max_devices)
        if n:
            done.append(f'{n} voucher{"s" if n != 1 else ""} allow {p.max_devices} device{"s" if p.max_devices != 1 else ""}')

    rollout = {}
    if new_prof[0] != old_prof[0]:
        # an unlimited plan's TapTap profile follows devices and speed; timed ↔ unlimited changes it too
        push_ids |= set(qs.filter(status='active', router__isnull=False, source='taptap', router_profile='')
                        .values_list('pk', flat=True))
    elif (new_prof[1], new_prof[2]) != (old_prof[1], old_prof[2]) and _shares_profile(p, new_prof[0]) is None:
        rollout = {'profile': new_prof[0], 'shared': new_prof[1], 'rate': new_prof[2],
                   'routers': [{'id': r.pk, 'name': r.name, 'state': 'queued', 'text': ''} for r in routers_for(p, new_prof[0])]}

    who = user if getattr(user, 'is_authenticated', False) else None
    try:
        from .team import current_actor
        label = current_actor() or ''
    except Exception:
        label = ''
    if not label and who is not None:
        label = who.get_full_name() or who.email or who.username
    if push_ids:
        done.append(f'{len(push_ids)} voucher{"s" if len(push_ids) != 1 else ""} sent to the routers'
                    + (f' on profile {new_prof[0]}' if new_prof[0] != old_prof[0] else ''))
    if rollout.get('routers'):
        done.append(f'router profile {rollout["profile"]} sent to {len(rollout["routers"])} router{"s" if len(rollout["routers"]) != 1 else ""}')
    if 'active' in changed:
        done.append('back on sale' if p.active else 'taken off sale')
    change = PlanChange.objects.create(
        business=p.business, plan=p, fields=changed, options=options,
        summary=[d[:1].upper() + d[1:] for d in done], rollout=rollout, changed_by=who, changed_by_label=label[:150])
    log(p.business, 'Plan Edited', (f'{p.name}: ' + '; '.join(f'{c["label"]} {c["before"]} → {c["after"]}'
                                                                for c in describe(p, changed)))[:255])

    push_list = sorted(push_ids)

    def after_commit():
        if push_list:
            try:
                from .voucher_push import push_vouchers
                push_vouchers(list(Voucher.objects.filter(pk__in=push_list).select_related('router')), who)
            except Exception:
                logger.exception('plan %s: sending %s vouchers', p.pk, len(push_list))
        if rollout.get('routers'):
            start_rollout(change.pk)
        try:
            from .portal_deploy import schedule_redeploy
            schedule_redeploy(p.business)
        except Exception:
            logger.debug('portal redeploy after plan edit', exc_info=True)
    transaction.on_commit(after_commit)

    head = '; '.join(f'{c["label"].lower()} {c["after"]}' for c in describe(p, changed)) or 'saved'
    msg = f'{p.name} saved — {head}.'
    if done:
        msg += ' ' + '; '.join(done)[:1].upper() + '; '.join(done)[1:] + '.'
    return change, msg


# ─────────────────────────────── the router profile, in the background ───────────────────────────────

def set_profile(router, profile, shared, rate, user=None):
    """Give one router's hotspot user profile these devices and this speed ('' clears the speed). (ok, text)"""
    from .linkops import uses_link
    from .models import RouterHotspotProfile
    shared = max(1, int(shared or 1))
    rate = rate or ''
    if uses_link(router):
        from .linkops import send
        try:
            send(router, 'hotspot_profile_set', {'profile': profile, 'shared': shared, 'rate': rate},
                 label=f'Plan profile {profile}: {shared} device(s), {rate or "no speed limit"}', user=user, minutes=60 * 24)
        except ValueError as exc:
            return False, f'Not sent yet: {exc}'[:240]
        ok, text = True, 'Queued — the router applies it at its next check-in'
    else:
        from .mikrotik import MikroTikService
        try:
            svc = MikroTikService(router).connect()
            try:
                profs = svc.resource('/ip/hotspot/user/profile')
                row = profs.get(name=profile)
                if not row:
                    return True, 'Not on this router yet — made with these values with its next voucher'
                profs.set(id=row[0]['id'], shared_users=str(shared), rate_limit=rate)
            finally:
                svc.close()
        except Exception as exc:  # noqa: BLE001 — offline, refused…
            return False, f'Not reachable: {exc}'[:240]
        ok, text = True, f'Updated: {shared} device{"s" if shared != 1 else ""} · {rate or "no speed limit"}'
    RouterHotspotProfile.objects.filter(router=router, name=profile).update(shared_users=shared, rate_limit=rate)
    return ok, text


def run_rollout(change_id, only_failed=False):
    """Carry a PlanChange's profile update to each of its routers; each router's answer is saved as it comes."""
    from .models import PlanChange, Router
    ch = PlanChange.objects.select_related('business').filter(pk=change_id).first()
    if ch is None or not (ch.rollout or {}).get('routers'):
        return 0
    ro = dict(ch.rollout)
    user = ch.changed_by
    done = 0
    for r in ro['routers']:
        if only_failed and r.get('state') == 'done':
            continue
        router = Router.objects.filter(pk=r.get('id'), business_id=ch.business_id).first()
        if router is None:
            r.update(state='failed', text='The router was removed')
        else:
            try:
                ok, text = set_profile(router, ro['profile'], ro['shared'], ro['rate'], user=user)
            except Exception as exc:  # noqa: BLE001
                logger.exception('plan change %s on router %s', change_id, r.get('id'))
                ok, text = False, f'Router update failed: {exc}'[:240]
            r.update(state='done' if ok else 'failed', text=text)
            done += 1
        r['at'] = timezone.now().isoformat()
        PlanChange.objects.filter(pk=ch.pk).update(rollout=ro)
    return done


def start_rollout(change_id, only_failed=False):
    """On the vouchers worker; inline in tests and no-Redis setups; a thread when the broker is unreachable."""
    from django.conf import settings
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        run_rollout(change_id, only_failed)
        return
    try:
        from .tasks import plan_rollout_task
        plan_rollout_task.delay(change_id, only_failed)
    except Exception:
        logger.warning('plan_edit: no worker queue — profile update %s in a thread', change_id)
        threading.Thread(target=run_rollout, args=(change_id, only_failed), daemon=True, name=f'plan-{change_id}').start()


def retry(change):
    """Send the profile again to the routers that did not take it."""
    from .models import PlanChange
    ro = dict(change.rollout or {})
    todo = [r for r in ro.get('routers') or [] if r.get('state') == 'failed']
    if not todo:
        return 0
    for r in todo:
        r.update(state='queued', text='')
    PlanChange.objects.filter(pk=change.pk).update(rollout=ro)
    transaction.on_commit(lambda: start_rollout(change.pk, only_failed=True))
    return len(todo)


def rollout_state(change):
    """For the plan page: how far the profile update is ({} when the change needed none)."""
    ro = (change.rollout or {}) if change else {}
    routers = ro.get('routers') or []
    if not routers:
        return {}
    states = [r.get('state') for r in routers]
    return {'change': change.pk, 'profile': ro.get('profile'), 'shared': ro.get('shared'), 'rate': ro.get('rate'),
            'routers': routers, 'busy': any(s in ('queued', 'running') for s in states),
            'failed': sum(1 for s in states if s == 'failed'), 'at': change.created_at.isoformat()}
