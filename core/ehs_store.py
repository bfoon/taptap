"""
EasyHotSpot modules, subscriptions and approved updates — what TapTap decides for every box.

Modules
-------
Boxes tell TapTap which modules they have at every check-in (core/ehs_fleet.py: ``mods``); new ones join the catalogue
as *included*, so nothing changes for anyone until the platform decides (Platform › EasyHotSpot boxes › Modules):

* **included** — free on every box; **paid** — needs a subscription (a month or a year, a free trial once per box);
  **off** — not offered: boxes cannot use it.
* **default on** — switched on by itself on boxes whose owner never chose (empty: the box decides).
* an unpaid paid module is either **locked** or works **on the box only**: everything that goes through TapTap — the
  relay for the phone app and for Boxes together — waits for the subscription (and the relay itself refuses it here,
  whatever the box says: ``relay_allowed``).
* **grace days** after a subscription ends; **free until** keeps a module free for boxes that used it before it
  became paid. Per box, TapTap can give a module (``free``) or block it (``off``), or give days of it.
* Two terminal levels are sold the same way (``kind = shell``): *Linux tools* and the *Root shell*.

The box gets its **license** in the answer to every check-in: for each module whether it may run, until when, and
whether it may use the relay — and the terminal level. A box that cannot reach TapTap keeps what it last got: it
knows the dates, so a paid month still ends when it ends.

Orders
------
The owner orders on the box (System › Modules). The order travels with the next check-in (the box checks in at once,
then every minute while an order waits). **Wave**: TapTap opens a checkout on its own Wave account and sends the box
the payment link (a QR code on the box); Wave's signed webhook (core/online_buy.py → ``settle_wave``) confirms the
exact amount and the module is on within a minute. **QMoney, Afrimoney, cash, bank**: the owner gives the transaction
id; TapTap staff confirm it (Platform › … › Subscriptions) — every support agent with an email is told.

Approved updates
----------------
Every commit of EasyHotSpot becomes a release here (from GitHub, and from what boxes report). Boxes install only
releases TapTap approved, in rings: **test** boxes first, then **early** ones (test boxes, boxes marked early, and a
steady few percent of the others), then **every** box. Each release is a hotfix, security fix, update, patch or other
(suggested from its commit message and files). Boxes report how each install went; when installs fail on several
boxes the rollout **pauses by itself** and the platform is told. **Recall** stops a release reaching more boxes and
shows a warning on the boxes that have it.
"""
import hashlib
import logging
import os
import re
import secrets
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q, Sum
from django.urls import reverse
from django.utils import timezone

from .models_fleet import EhsBox, EhsModule, EhsModuleOrder, EhsRelease, EhsReleaseReport

logger = logging.getLogger('taptap.ehs_store')

KEY_RE = re.compile(r'^[a-z][a-z0-9_]{0,31}$')
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
USABLE = {'on', 'paid', 'trial', 'grace'}
PERIOD_DAYS = {'month': 30, 'year': 365}
BOX_METHODS = {'wave', 'qmoney', 'afrimoney', 'cash', 'bank', 'other'}
ORDER_PREFIX = 'EHSM-'
ORDERS_SHOWN = timedelta(days=60)
PAUSE_AT, PAUSE_PCT = 2, 20                 # failed installs before a rollout pauses itself, and their share
RELAY_KEYS = {'link', 'team'}
SHELL_MODULES = [
    ('shell_tools', 'Linux tools in the terminal', 'bi-terminal',
     'ping, traceroute, ip, ss, tcpdump, journalctl, top, disks and more — run as root by the box, in the browser '
     'terminal and on the box\'s own screen. No shell: each tool on its own, with sensible limits.'),
    ('shell_root', 'Root shell', 'bi-terminal-fill',
     'A full root shell in the browser terminal and on the box\'s own screen, after the admin types their password '
     'again. Every session is recorded on the box. Includes the Linux tools.'),
]
KIND_FOR_TAG = [('[hotfix]', 'hotfix'), ('[urgent]', 'hotfix'), ('[security]', 'security'), ('[patch]', 'patch'),
                ('[skip update]', 'other'), ('[no update]', 'other')]
LIGHT = re.compile(r'(^docs/|\.md$|\.txt$|^templates/|^static/|/templates/|/static/|/locale/|\.po$|^README)', re.I)
URGENT_KINDS = {'hotfix', 'security'}


# ─────────────────────────── small helpers ───────────────────────────
def _dec(v):
    if v in (None, ''):
        return None
    try:
        d = Decimal(str(v)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return None
    return d if d >= 0 else None


def _money(d):
    if d is None:
        return None
    s = format(d, 'f')
    return s.rstrip('0').rstrip('.') if '.' in s else s


def _iso(dt):
    return dt.isoformat() if dt else None


def _clean(v, n):
    return str(v if v is not None else '')[:n].strip()


def _site():
    return (getattr(settings, 'SITE_URL', '') or os.getenv('SITE_URL') or 'https://taptap.gm').rstrip('/')


def _alert(subject, body):
    """Tell the support team (every agent with an email) — never fails the caller."""
    try:
        from .chat import agents
        to = sorted({u.email for u in agents() if u.email})
    except Exception:
        logger.exception('ehs store: who to tell')
        return
    if not to:
        return
    try:
        send_mail(subject[:160], body, getattr(settings, 'DEFAULT_FROM_EMAIL', None), to, fail_silently=True)
    except Exception:
        logger.exception('ehs store: could not send "%s"', subject)


# ─────────────────────────── the catalogue ───────────────────────────
def ensure_shell_modules():
    for pos, (key, label, icon, desc) in enumerate(SHELL_MODULES):
        EhsModule.objects.get_or_create(key=key, defaults={
            'label': label, 'icon': icon, 'description': desc, 'kind': 'shell', 'access': 'paid',
            'paid_since': timezone.now(), 'position': 200 + pos})


def absorb_box(box, data, now):
    """The modules a box reports: new keys join the catalogue (included); what is on is noted (with when TapTap first
    saw it on — a module made paid later stays free until its ``free_until`` for those boxes)."""
    mods = data.get('mods')
    if not isinstance(mods, list):
        return
    rows = [m for m in mods[:80] if isinstance(m, dict) and KEY_RE.match(str(m.get('key') or ''))]
    if not rows:
        return
    known = {m.key: m for m in EhsModule.objects.all()}
    if 'shell_tools' not in known:
        ensure_shell_modules()
    for i, m in enumerate(rows):
        key = m['key']
        row = known.get(key)
        if row is None:
            try:
                row = EhsModule.objects.create(
                    key=key, label=_clean(m.get('label'), 120), icon=_clean(m.get('icon'), 40),
                    description=_clean(m.get('desc'), 2000), uses_relay=key in RELAY_KEYS, position=10 + i)
            except IntegrityError:
                continue
            known[key] = row
        elif not row.label and m.get('label'):
            EhsModule.objects.filter(pk=row.pk).update(label=_clean(m.get('label'), 120), icon=_clean(m.get('icon'), 40),
                                                      description=_clean(m.get('desc'), 2000))
    on = sorted({m['key'] for m in rows if m.get('on')})
    box.modules_on = on
    first = dict(box.first_used or {})
    for k in on:
        first.setdefault(k, now.isoformat())
    box.first_used = first


def price(module, box):
    """{'month', 'year', 'currency'} for this box (its country's prices when the platform set them), or None."""
    cc = ''
    if box.business_id and getattr(box.business, 'country', ''):
        cc = box.business.country
    cc = (cc or box.geo_cc or '').upper()
    cp = (module.country_prices or {}).get(cc) if cc else None
    if isinstance(cp, dict) and (_dec(cp.get('monthly')) is not None or _dec(cp.get('yearly')) is not None):
        return {'month': _dec(cp.get('monthly')), 'year': _dec(cp.get('yearly')),
                'currency': (str(cp.get('currency') or module.currency))[:3].upper()}
    if module.monthly is None and module.yearly is None:
        return None
    return {'month': module.monthly, 'year': module.yearly, 'currency': module.currency}


def _paid(box):
    """{module key: (until, last period)} from the box's paid orders, and the modules whose trial it used."""
    until = {}
    for key, period, ends in (EhsModuleOrder.objects.filter(box=box, status='paid')
                              .values_list('module__key', 'period', 'ends_at')):
        if ends and (key not in until or ends > until[key][0]):
            until[key] = (ends, period)
    trials = set(EhsModuleOrder.objects.filter(box=box, period='trial').exclude(status__in=('cancelled', 'rejected'))
                 .values_list('module__key', flat=True))
    return until, trials


def entry(box, m, now, paid=None, trials=None):
    """What one module may do on one box."""
    if paid is None:
        paid, trials = _paid(box)
    ov = (box.module_overrides or {}).get(m.key)
    e = {'label': m.label or m.key, 'icon': m.icon, 'kind': m.kind, 'access': m.access, 'unpaid': m.unpaid,
         'default_on': m.default_on, 'pitch': m.pitch, 'until': None, 'grace_until': None, 'why': '', 'trial': 0,
         'price': None, 'grace_days': m.grace_days, 'uses_relay': m.uses_relay}
    until, period = (paid or {}).get(m.key, (None, ''))
    if ov == 'off':
        e.update(state='off', why='TapTap switched it off for this box.')
    elif m.access == 'off':
        e.update(state='off', why='Not offered by TapTap.')
    elif ov == 'free':
        e.update(state='on', why='Given by TapTap.')
    elif m.access == 'included':
        e.update(state='on')
    else:
        first = (box.first_used or {}).get(m.key)
        grand = bool(m.free_until and m.free_until > now and m.paid_since and first and first <= m.paid_since.isoformat())
        if until and until > now:
            e.update(state='trial' if period == 'trial' else 'paid', until=_iso(until))
        elif grand:
            e.update(state='on', until=_iso(m.free_until),
                     why='Free until then: it was in use on this box before it became paid.')
        elif until and until + timedelta(days=m.grace_days) > now:
            e.update(state='grace', until=_iso(until), grace_until=_iso(until + timedelta(days=m.grace_days)),
                     why='The subscription ended; it keeps working a few more days.')
        else:
            e.update(state='unpaid', until=_iso(until),
                     why=('Works on this box; the TapTap relay waits for the subscription.' if m.unpaid == 'local'
                          and m.kind == 'module' else 'Needs a subscription.'))
        if m.trial_days and m.key not in (trials or set()) and until is None:
            e['trial'] = m.trial_days                     # once per box, and only to a box that never had it
    if m.access == 'paid':
        p = price(m, box)
        if p:
            e['price'] = {'month': _money(p['month']), 'year': _money(p['year']), 'currency': p['currency']}
    e['use'] = e['state'] in USABLE or (e['state'] == 'unpaid' and m.unpaid == 'local' and m.kind == 'module')
    e['relay'] = e['state'] in USABLE
    return e


def license_for(box, now=None):
    """What the box may use — sent with every check-in answer."""
    now = now or timezone.now()
    paid, trials = _paid(box)
    mods = {m.key: entry(box, m, now, paid, trials) for m in EhsModule.objects.all()}
    shell = 'basic'
    if mods.get('shell_root', {}).get('state') in USABLE:
        shell = 'root'
    elif mods.get('shell_tools', {}).get('state') in USABLE:
        shell = 'tools'
    return {'v': 1, 'issued': _iso(now), 'modules': mods, 'shell': shell,
            'wave': _wave_ready(), 'manual': sorted(BOX_METHODS - {'wave'})}


def relay_allowed(router, device):
    """(True, '') when this router's box may use the TapTap relay for this device; (False, why) when its module is
    unpaid. Boxes TapTap does not know from the fleet (older ones) keep the relay as before."""
    box = EhsBox.objects.filter(router=router).order_by('-last_seen').first() if router is not None else None
    if box is None:
        return True, ''
    key = 'team' if str(device).startswith('team') else 'link'
    m = EhsModule.objects.filter(key=key).first()
    if m is None:
        return True, ''
    e = entry(box, m, timezone.now())
    if e['relay']:
        return True, ''
    if e['state'] == 'off':
        return False, f'{e["label"]}: {e["why"]}'
    return False, (f'The TapTap relay for {e["label"]} needs a subscription. Subscribe on the box: System › Modules.')


# ─────────────────────────── orders ───────────────────────────
def _new_ref():
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    for _ in range(20):
        ref = ORDER_PREFIX + ''.join(secrets.choice(alphabet) for _ in range(6))
        if not EhsModuleOrder.objects.filter(ref=ref).exists():
            return ref
    raise RuntimeError('no free order reference')


def take_orders(box, orders, now):
    """Orders the box sends ({id, module, period, method, reference, phone, by, cancel}). The amount always comes
    from TapTap's price list, never from the box. → the orders created now."""
    created = []
    if not isinstance(orders, list) or not box.pk:
        return created
    paid, trials = _paid(box)
    for o in orders[:20]:
        if not isinstance(o, dict):
            continue
        box_ref = _clean(o.get('id'), 36)
        if not box_ref:
            continue
        old = EhsModuleOrder.objects.filter(box=box, box_ref=box_ref).first()
        if old is not None:
            if old.status == 'pending':
                if o.get('cancel'):
                    old.status, old.note = 'cancelled', 'Cancelled on the box.'
                    old.save(update_fields=['status', 'note', 'updated_at'])
                elif o.get('reference') and not old.reference and old.method != 'wave':
                    old.reference, old.payer_phone = _clean(o.get('reference'), 120), _clean(o.get('phone'), 40)
                    old.save(update_fields=['reference', 'payer_phone', 'updated_at'])
                    created.append(old)                     # the team is told again: now it can be checked
            continue
        key = _clean(o.get('module'), 32)
        m = EhsModule.objects.filter(key=key).first()
        period = o.get('period') if o.get('period') in ('month', 'year', 'trial') else 'month'
        method = o.get('method') if o.get('method') in BOX_METHODS else 'other'
        base = dict(box=box, box_ref=box_ref, by=_clean(o.get('by'), 150), payer_phone=_clean(o.get('phone'), 40),
                    reference=_clean(o.get('reference'), 120))
        why = ''
        if m is None or m.access != 'paid':
            why = 'This module is not sold — nothing to pay.'
        elif (box.module_overrides or {}).get(key) == 'off':
            why = 'TapTap switched this module off for this box.'
        if why:
            if m is not None:
                created.append(EhsModuleOrder.objects.create(ref=_new_ref(), module=m, period=period, status='rejected',
                                                             note=why, method=method, **base))
            continue
        if period == 'trial':
            if not m.trial_days or key in trials:
                created.append(EhsModuleOrder.objects.create(
                    ref=_new_ref(), module=m, period='trial', status='rejected', method='taptap',
                    note='The free trial of this module was used already on this box.', **base))
                continue
            o2 = EhsModuleOrder(ref=_new_ref(), module=m, period='trial', days=m.trial_days, amount=0,
                                currency=m.currency, method='taptap', **base)
            o2.save()
            activate(o2, None, now=now)
            trials.add(key)
            created.append(o2)
            continue
        p = price(m, box)
        amount = p and p['month' if period == 'month' else 'year']
        if amount is None:
            created.append(EhsModuleOrder.objects.create(
                ref=_new_ref(), module=m, period=period, status='rejected', method=method,
                note=f'TapTap has no {"monthly" if period == "month" else "yearly"} price for it yet — ask TapTap.', **base))
            continue
        created.append(EhsModuleOrder.objects.create(
            ref=_new_ref(), module=m, period=period, days=PERIOD_DAYS[period], amount=amount, currency=p['currency'],
            method=method, **base))
    return created


def after_orders(orders):
    """Outside the check-in's transaction: Wave checkouts for Wave orders, a word to the team for the others."""
    for o in orders:
        if o.status != 'pending':
            continue
        if o.method == 'wave' and not o.pay_url:
            try:
                wave_checkout(o)
            except ValueError as e:
                o.note = f'Wave is not available right now ({e}). Pay another way, or try again later.'[:300]
                o.save(update_fields=['note', 'updated_at'])
        elif o.method != 'wave':
            box = o.box
            _alert(f'Box subscription to confirm: {o.module.label or o.module.key} · {o.ref}',
                   f'{box.name or box.appliance_id} ({box.appliance_id}) ordered {o.module.label or o.module.key} for '
                   f'{o.get_period_display()} — {o.amount} {o.currency} by {o.get_method_display()}.\n'
                   f'Transaction id: {o.reference or "(not given yet)"} · phone {o.payer_phone or "-"} · by {o.by or "-"}\n\n'
                   f'Confirm or reject: {_site()}{reverse("platform_ehs_orders")}?q={o.ref}\n')


def _wave_ready():
    try:
        from .online_buy import WaveProvider
        w = WaveProvider()
        return bool(w.api_key and w.iso_currency)
    except Exception:
        return False


def wave_checkout(order):
    """Open a Wave checkout on TapTap's account for one order; the box shows its link (and a QR code)."""
    import json
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen

    from .online_buy import WaveProvider
    w = WaveProvider()
    if not w.api_key:
        raise ValueError('TapTap has no Wave account set up')
    if (w.iso_currency or '').upper() != order.currency.upper():
        raise ValueError(f'Wave takes {w.iso_currency or "another currency"}, this price is in {order.currency}')
    page = _site() + reverse('ehs_order_page', args=[order.ref])
    body = json.dumps({'amount': _money(order.amount), 'currency': order.currency.upper(), 'client_reference': order.ref,
                       'success_url': page, 'error_url': page + '?payment=error'}, separators=(',', ':')).encode()
    headers = {'Authorization': f'Bearer {w.api_key}', 'Content-Type': 'application/json', 'Accept': 'application/json'}
    if w.request_signing_secret:
        headers['Wave-Signature'] = w._wave_signature(body, w.request_signing_secret)
    try:
        with urlopen(Request('https://api.wave.com/v1/checkout/sessions', data=body, headers=headers, method='POST'),
                     timeout=12) as r:
            payload = json.loads(r.read().decode())
    except HTTPError as e:
        raise ValueError(f'Wave refused: {e.read().decode(errors="replace")[:200] or e.code}')
    except (URLError, TimeoutError, OSError) as e:
        raise ValueError(f'Wave unreachable: {e}')
    except ValueError as e:
        raise ValueError(f'Wave answered oddly: {e}')
    launch, sid = str(payload.get('wave_launch_url') or ''), str(payload.get('id') or '')
    if not launch.startswith('https://') or not sid:
        raise ValueError('Wave gave no checkout link')
    order.pay_url, order.wave_session = launch[:500], sid[:120]
    order.save(update_fields=['pay_url', 'wave_session', 'updated_at'])
    return launch


def is_order_ref(ref):
    return str(ref or '').startswith(ORDER_PREFIX)


def settle_wave(event):
    """Wave's signed webhook for an order (core/online_buy.py hands over references starting with EHSM-)."""
    ref = str(event.get('reference') or '')
    with transaction.atomic():
        o = EhsModuleOrder.objects.select_for_update().select_related('module', 'box').filter(ref=ref).first()
        if o is None:
            raise ValueError('Unknown module order.')
        if o.status == 'paid' or not event.get('paid'):
            return o
        got, cur = _dec(event.get('amount')), str(event.get('currency') or '').upper()
        if got is None or got < o.amount or (cur and cur != o.currency.upper()):
            o.note = f'Wave said {event.get("amount")} {cur}, the order is {o.amount} {o.currency} — check by hand.'[:300]
            o.save(update_fields=['note', 'updated_at'])
            _alert(f'Wave payment does not match order {o.ref}', o.note)
            return o
        o.method, o.wave_txn = 'wave', _clean(event.get('transaction_id'), 120)
        o.reference = o.reference or o.wave_txn
        activate(o, None)
    return o


def activate(order, user, now=None, note=''):
    """A paid order: the box's subscription to the module runs on from its end (or from now)."""
    now = now or timezone.now()
    cur = (EhsModuleOrder.objects.filter(box=order.box, module=order.module, status='paid').exclude(pk=order.pk)
           .aggregate(m=Max('ends_at'))['m'])
    start = cur if cur and cur > now else now
    order.starts_at, order.ends_at = start, start + timedelta(days=order.days or 30)
    order.status, order.confirmed_by, order.confirmed_at = 'paid', user, now
    if note:
        order.note = note[:300]
    order.save()
    return order


def reject(order, user, why):
    order.status, order.confirmed_by, order.confirmed_at = 'rejected', user, timezone.now()
    order.note = (why or 'The payment was not found.')[:300]
    order.save()


def gift(box, module, days, user, why=''):
    o = EhsModuleOrder(ref=_new_ref(), box=box, module=module, period='gift', days=max(1, min(int(days), 3650)),
                       amount=0, currency=module.currency, method='taptap', by=user.get_username() if user else '')
    o.save()
    return activate(o, user, note=why or 'Given by TapTap.')


def orders_out(box, now):
    since = now - ORDERS_SHOWN
    rows = (EhsModuleOrder.objects.filter(box=box).filter(Q(status='pending') | Q(updated_at__gte=since))
            .select_related('module').order_by('-created_at')[:30])
    return [{'id': o.box_ref, 'ref': o.ref, 'module': o.module.key, 'label': o.module.label or o.module.key,
             'period': o.period, 'days': o.days, 'amount': _money(o.amount), 'currency': o.currency, 'method': o.method,
             'status': o.status, 'pay_url': o.pay_url, 'note': o.note, 'reference': o.reference,
             'starts': _iso(o.starts_at), 'ends': _iso(o.ends_at), 'at': _iso(o.created_at)} for o in rows]


def has_pending(box):
    return EhsModuleOrder.objects.filter(box=box, status='pending').exists()


# ─────────────────────────── releases ───────────────────────────
def suggest(message, files=None):
    low = (message or '').lower()
    for tag, kind in KIND_FOR_TAG:
        if tag in low:
            return kind
    if files is None:
        return 'update'
    names = [f for f in files if isinstance(f, str)]
    if names and all(LIGHT.search(n) for n in names):
        return 'patch'
    return 'update'


def summarize(files):
    names = [f.get('filename', '') for f in files if isinstance(f, dict)]
    areas = {}
    for n in names:
        parts = n.split('/')
        a = '/'.join(parts[:2]) if parts[0] == 'apps' and len(parts) > 2 else parts[0]
        areas[a] = areas.get(a, 0) + 1
    return {'count': len(names), 'migrations': sum(1 for n in names if '/migrations/' in n and n.endswith('.py')),
            'system': any(n.startswith(('agent/', 'engine/', 'packaging/')) for n in names),
            'packages': any(n in ('requirements.txt', 'packaging/apt-packages.txt') for n in names),
            'areas': sorted(areas.items(), key=lambda kv: -kv[1])[:8], 'names': names[:60]}


def record_commits(commits):
    """New commits (GitHub's list, newest first) become releases waiting for review. The very first time — when TapTap
    starts approving — the newest one is approved for every box, so nobody is stuck on the day it starts."""
    first_time = not EhsRelease.objects.exists()
    new = []
    for c in commits if isinstance(commits, list) else []:
        sha = str(c.get('sha') or '').lower()
        if not SHA_RE.match(sha):
            continue
        msg = ((c.get('commit') or {}).get('message') or '').strip()
        when = ((c.get('commit') or {}).get('committer') or {}).get('date') or None
        author = ((c.get('commit') or {}).get('author') or {}).get('name') or ''
        try:
            r, made = EhsRelease.objects.get_or_create(sha=sha, defaults={
                'title': msg.splitlines()[0][:200] if msg else '', 'message': msg[:4000], 'author': author[:120],
                'committed_at': when, 'kind_suggested': suggest(msg), 'kind': suggest(msg)})
        except IntegrityError:
            continue
        if made:
            new.append(r)
    if first_time and new:
        base = max(new, key=lambda r: (r.committed_at or timezone.now()))
        if base.kind != 'other':
            base.status, base.ring, base.approved_at, base.decided_at = 'approved', 'all', timezone.now(), timezone.now()
            base.notes = base.notes or 'The version boxes had when TapTap started approving updates.'
            base.save()
    if new:
        _changed()
    return new


def note_reported(box, upd):
    """A box saw a newer commit than TapTap knows (TapTap could not ask GitHub): it waits for review too."""
    sha = str((upd or {}).get('newest') or '').lower()
    if SHA_RE.match(sha) and not EhsRelease.objects.filter(sha=sha).exists():
        title = _clean((upd or {}).get('newest_title'), 200)
        try:
            EhsRelease.objects.create(sha=sha, title=title, message=title, committed_at=timezone.now(),
                                      kind=suggest(title), kind_suggested=suggest(title))
        except IntegrityError:
            pass


def describe(limit=5):
    """What the newest undescribed releases change (GitHub's file list) — a better suggested kind, and the page shows
    migrations, system code and packages. A few per run, to stay inside GitHub's hourly limit."""
    import json
    import urllib.error
    import urllib.request

    from .ehs_fleet import REPO
    done = 0
    for r in EhsRelease.objects.filter(files={}).order_by('-committed_at')[:limit]:
        headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'TapTap-fleet/1'}
        if os.getenv('GITHUB_TOKEN'):
            headers['Authorization'] = f"Bearer {os.getenv('GITHUB_TOKEN')}"
        try:
            with urllib.request.urlopen(urllib.request.Request(
                    f'https://api.github.com/repos/{REPO}/commits/{r.sha}', headers=headers), timeout=10) as resp:
                data = json.loads(resp.read(4 << 20) or b'{}')
        except (urllib.error.URLError, OSError, ValueError) as e:
            logger.info('ehs store: could not describe %s: %s', r.sha[:8], e)
            break
        summary = summarize(data.get('files') or [])
        kind = suggest(r.message, summary['names'])
        fields = {'files': summary or {'count': 0}, 'kind_suggested': kind}
        if r.status == 'new' and r.decided_at is None:
            fields['kind'] = kind
        EhsRelease.objects.filter(pk=r.pk).update(**fields)
        done += 1
    return done


def bucket(box):
    return int(hashlib.sha256(box.appliance_id.encode()).hexdigest()[:8], 16) % 100


def covers(release, box):
    if release.ring == 'all' or box.ring == 'test':
        return True
    if release.ring == 'early':
        return box.ring == 'early' or bucket(box) < release.early_percent
    return False


APPROVED_KEY = 'tt:ehs:approved'


def _approved():
    hit = cache.get(APPROVED_KEY)
    if hit is None:
        hit = list(EhsRelease.objects.filter(status='approved').order_by('-committed_at', '-id')[:50])
        cache.set(APPROVED_KEY, hit, 60)
    return hit


def _changed():
    cache.delete(APPROVED_KEY)
    cache.delete(APPROVING_KEY)


APPROVING_KEY = 'tt:ehs:approving'


def approving():
    """True once TapTap has releases: from then on boxes are judged against what they may install."""
    hit = cache.get(APPROVING_KEY)
    if hit is None:
        hit = EhsRelease.objects.exists()
        cache.set(APPROVING_KEY, hit, 300)
    return hit


def target_for(box, approved=None):
    """The newest approved release this box's ring may have — never older than what it runs."""
    for r in approved if approved is not None else _approved():
        if covers(r, box):
            if box.commit and r.sha != box.commit:
                mine = EhsRelease.objects.filter(sha=box.commit).values_list('committed_at', flat=True).first() \
                    if len(box.commit) == 40 else None
                if mine and r.committed_at and mine > r.committed_at:
                    return None                       # the box is ahead (a developer box): leave it
            return r
    return None


def head_for(box, approved=None):
    """The target as the fleet's verdict wants it ({'sha', 'date'}), or None while TapTap approves nothing yet."""
    r = target_for(box, approved)
    return {'sha': r.sha, 'title': r.title, 'date': _iso(r.approved_at or r.committed_at) or ''} if r else None


def updates_for(box):
    r = target_for(box)
    out = {'approval': True, 'target': None, 'recalled': list(EhsRelease.objects.filter(status='recalled')
                                                                .values_list('sha', flat=True)[:30]),
           'reviewing': None}
    if r is not None:
        out['target'] = {'sha': r.sha, 'title': r.title, 'kind': r.kind, 'kind_label': r.get_kind_display(),
                         'notes': r.notes, 'urgent': r.kind in URGENT_KINDS, 'approved_at': _iso(r.approved_at),
                         'committed_at': _iso(r.committed_at), 'ring': r.ring}
    waiting = EhsRelease.objects.filter(status='new').exclude(kind='other').order_by('-committed_at').first()
    if waiting is not None and (r is None or (waiting.committed_at and r.committed_at
                                              and waiting.committed_at > r.committed_at)):
        out['reviewing'] = {'sha': waiting.sha, 'title': waiting.title, 'kind': waiting.kind}
    return out


REPORT_STATE = {'done': 'installed', 'failed': 'failed', 'rolled_back': 'rolled_back', 'running': 'installing'}


def take_report(box, upd, now):
    """How the box's last install went (upd.last = {action, sha, state, error, at}); failures may pause a rollout."""
    last = (upd or {}).get('last') if isinstance(upd, dict) else None
    if not isinstance(last, dict) or last.get('action') != 'install' or not box.pk:
        return None
    sha, state = str(last.get('sha') or '').lower(), REPORT_STATE.get(str(last.get('state') or ''))
    if not SHA_RE.match(sha) or not state:
        return None
    r = EhsRelease.objects.filter(sha=sha).first()
    if r is None:
        return None
    rep, made = EhsReleaseReport.objects.get_or_create(release=r, box=box, defaults={
        'state': state, 'error': _clean(last.get('error'), 300), 'at': now})
    if not made and rep.state == state:
        return rep
    if not made:
        rep.state, rep.error, rep.at = state, _clean(last.get('error'), 300), now
        rep.save()
    if state in ('failed', 'rolled_back'):
        transaction.on_commit(lambda: check_health(r.pk))
    return rep


def health(r):
    reps = dict(r.reports.values_list('state').annotate(n=Count('id')))
    on = EhsBox.objects.filter(commit=r.sha).count()
    bad = reps.get('failed', 0) + reps.get('rolled_back', 0)
    return {'running': on, 'installed': max(on, reps.get('installed', 0)), 'failed': reps.get('failed', 0),
            'rolled_back': reps.get('rolled_back', 0), 'bad': bad, 'installing': reps.get('installing', 0)}


def check_health(pk):
    r = EhsRelease.objects.filter(pk=pk).first()
    if r is None or r.status != 'approved':
        return False
    h = health(r)
    if h['bad'] >= PAUSE_AT and h['bad'] * 100 >= PAUSE_PCT * (h['bad'] + h['installed']):
        r.status = 'paused'
        r.paused_reason = (f'Paused by itself: {h["bad"]} boxes could not install it '
                           f'({h["failed"]} failed, {h["rolled_back"]} rolled back), {h["installed"]} run it.')[:300]
        r.save(update_fields=['status', 'paused_reason', 'updated_at'])
        _changed()
        _alert(f'EasyHotSpot rollout paused: {r.sha[:8]} {r.title[:60]}',
               f'{r.paused_reason}\n\nLook at the failures and resume or recall: '
               f'{_site()}{reverse("platform_ehs_release", args=[r.sha])}\n')
        return True
    return False


def decide(r, user, action, kind=None, ring=None, early_percent=None, notes=None, why=''):
    now = timezone.now()
    if kind in dict(EhsRelease.KINDS):
        r.kind = kind
    if notes is not None:
        r.notes = notes[:4000]
    if action == 'approve':
        if ring in dict(EhsRelease.RINGS):
            r.ring = ring
        if early_percent is not None:
            r.early_percent = max(1, min(int(early_percent), 100))
        r.status, r.paused_reason = 'approved', ''
        r.approved_at = r.approved_at or now
    elif action == 'hold':
        r.status = 'held'
    elif action == 'pause':
        r.status, r.paused_reason = 'paused', (why or 'Paused by TapTap.')[:300]
    elif action == 'recall':
        r.status = 'recalled'
    elif action == 'review':
        r.status = 'new'
    elif action != 'save':
        raise ValueError('unknown action')
    r.decided_by, r.decided_at = user, now
    r.save()
    _changed()
    return r


def between(r):
    """Unapproved commits a release brings along (newer than the last approved one before it)."""
    prev = (EhsRelease.objects.filter(status='approved', committed_at__lt=r.committed_at).exclude(pk=r.pk)
            .order_by('-committed_at').first()) if r.committed_at else None
    qs = EhsRelease.objects.filter(committed_at__lt=r.committed_at) if r.committed_at else EhsRelease.objects.none()
    if prev is not None:
        qs = qs.filter(committed_at__gt=prev.committed_at)
    return list(qs.exclude(pk=r.pk).order_by('-committed_at')[:30]), prev


# ─────────────────────────── for the pages ───────────────────────────
def module_stats():
    now = timezone.now()
    on = {}
    for row in EhsBox.objects.exclude(modules_on=[]).values_list('modules_on', flat=True):
        for k in row or []:
            on[k] = on.get(k, 0) + 1
    subs = dict(EhsModuleOrder.objects.filter(status='paid', ends_at__gt=now).exclude(period='trial')
                .values_list('module__key').annotate(n=Count('box', distinct=True)))
    trials = dict(EhsModuleOrder.objects.filter(status='paid', ends_at__gt=now, period='trial')
                  .values_list('module__key').annotate(n=Count('box', distinct=True)))
    revenue = {}
    for key, cur, total in (EhsModuleOrder.objects.filter(status='paid').exclude(period__in=('trial', 'gift'))
                            .values_list('module__key', 'currency').annotate(t=Sum('amount'))):
        revenue.setdefault(key, []).append(f'{_money(total)} {cur}')
    return {'on': on, 'subs': subs, 'trials': trials, 'revenue': revenue}


def box_modules(box):
    now = timezone.now()
    paid, trials = _paid(box)
    on = set(box.modules_on or [])
    return [dict(entry(box, m, now, paid, trials), key=m.key, is_on=m.key in on,
                 override=(box.module_overrides or {}).get(m.key, '')) for m in EhsModule.objects.all()]


def pending_count():
    return EhsModuleOrder.objects.filter(status='pending').exclude(method='wave').count()


def review_count():
    return EhsRelease.objects.filter(status='new').exclude(kind='other').count()
