"""Line fit — finds and fixes, from TapTap, the line problems that only show as "customers cannot log in or browse".

Why this exists (hAP ax³ "TapTap K", 10 Dec 2026)
================================================
* **Packet size.** A second line answered pings (so its health check and every TapTap test said "working"), but its
  modem only carried packets up to ~1,400 bytes. The router copes by itself; the customers behind it do not: their
  connections through that line opened and then hung at the first full-size packet — no login page, QR page that
  "does not go", voucher checks that time out. Only when the line was unplugged did everything work. The fix is the
  classic one: shrink the TCP segments that go through that line (MSS clamping) to fit.
* **Port power.** The line's port had PoE-out on "auto-on" with nothing to power — a risk with nothing to gain.
* **Restarts.** The router restarted several times a day (power cuts). Every restart signs every customer out, and
  phones on other access points stay "connected" without a login page. Nobody was told.

What it does (NetTest kind ``linefit``; TapTap Link or Direct API / Tunnel)
===========================================================================
For every internet line (at most 4):
1. A temporary /32 route sends one test address out of THAT line only (its modem, ``gateway%port``) — customers keep
   their own line. Small pings first (is the line passing traffic at all?), then "do not fragment" pings from 1,500
   bytes down: the largest that answers is the line's packet size. The route is removed at once; its comment starts
   with "TapTap Doctor", which every TapTap route reader already skips.
2. Packet size under 1,500: two mangle rules for that port (``TapTap MTU <port>``) shrink new TCP connections in both
   directions to fit (MSS = size − 40). Kept when already right, replaced when the size changed, removed when the line
   carries full-size packets again. A hand-made "TapTap: line … small packets" rule for that port is replaced.
3. PoE-out on that port set to "auto-on" with nothing drawing power ("waiting-for-load"): switched off. A port that is
   powering something is never touched.
The router's uptime comes back with the answer.

When it runs: the button on Internet lines, by itself after an Internet lines change is confirmed, when the router's
lines change (a sync sees a new set of ports), and once a day. A restart is noticed at every TapTap Link check-in
(uptime went down) and the owner is told at once (notification "A router restarted").
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta
from functools import wraps

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import Http404, JsonResponse
from django.utils import timezone

from . import wan

logger = logging.getLogger('taptap.line_fit')

KIND = 'linefit'
SIZES = (1500, 1492, 1480, 1472, 1452, 1440, 1420, 1400, 1380, 1360, 1300, 1280)
PROBES = ('9.9.9.11', '149.112.112.11')     # Quad9 anycast: answers ping, not used by any other TapTap route
ROUTE_TAG = 'TapTap Doctor fit'                         # + port; "TapTap Doctor…" is skipped by every route reader
RULE_TAG = 'TapTap MTU'                                 # + port: the MSS rules this module owns
HAND_RULE_RE = '^TapTap: line .*small packets'          # the rule an owner added by hand from the support chat
FULL = 1500
MAX_LINES = 4
AUTO_EVERY = timedelta(hours=24)
RUN_LOCK = 'tt:lf:run:{}'
RUN_LOCK_SECONDS = 300
IFACE_RE = wan.IFACE_RE


class FitError(Exception):
    pass


def _s(v):
    return str(v if v is not None else '').strip()


def mss_for(size):
    return int(size) - 40


# ─────────────────────────────── which lines ───────────────────────────────

def _ipv4(v):
    import ipaddress
    try:
        ip = ipaddress.ip_address(_s(v).split('%')[0])
        return str(ip) if ip.version == 4 else ''
    except ValueError:
        return ''


def lines_of(router):
    """The router's internet lines worth testing: [{interface, type, gateway, label}]."""
    from . import line_hub as lh
    rows = lh.quick_rows(router)
    try:
        found = lh.lines(router, rows, lh._setup(router))
    finally:
        try:
            rows.close()
        except Exception:
            pass
    out = []
    for l in found:
        if l.get('missing') or l.get('client_off') or l.get('port_off'):
            continue
        kind = l.get('type') if l.get('type') in ('dhcp', 'static', 'pppoe') else 'static'
        gw = l['interface'] if kind == 'pppoe' else _ipv4(l.get('gateway'))
        out.append({'interface': l['interface'], 'type': kind, 'gateway': gw, 'label': _s(l.get('label'))[:60] or l['interface']})
    return out[:MAX_LINES]


def validate(p):
    """Built by TapTap itself; checked again before it is queued (core/agent.py). One line per command."""
    l = p.get('line')
    if not isinstance(l, dict) or not IFACE_RE.fullmatch(_s(l.get('interface'))):
        raise ValueError('Invalid line.')
    if l.get('type') not in ('dhcp', 'static', 'pppoe'):
        raise ValueError('Invalid line.')
    gw = _s(l.get('gateway'))
    if l['type'] == 'static' and not _ipv4(gw):
        raise ValueError('Invalid gateway.')
    if l['type'] == 'dhcp' and gw and not _ipv4(gw):
        raise ValueError('Invalid gateway.')
    if not isinstance(p.get('fix', True), bool) or not re.fullmatch(r'[a-f0-9]{1,16}', _s(p.get('run')) or '0'):
        raise ValueError('Invalid line check.')


# ─────────────────────────────── TapTap Link (RouterOS script) ───────────────────────────────

def _gw_lines(l, rs):
    """$gw: the line's modem tied to its port (gateway%port), or the PPPoE interface. Uses $q (the port)."""
    if l['type'] == 'pppoe':
        return ':local gw $q; '
    if l['type'] == 'dhcp':
        return (':local gw ""; :do { :set gw [:tostr [/ip dhcp-client get [find where interface=$q] gateway]] } on-error={}; '
                f':if ([:len $gw]=0) do={{ :set gw {rs(l.get("gateway") or "")} }}; :if ([:len $gw]>0) do={{ :set gw ($gw."%".$q) }}; ')
    return f':local gw {rs(l["gateway"] + "%" + l["interface"])}; '


def _line_body(l, rs, fix):
    """One line. Short keys keep the command inside one TapTap Link check-in on every RouterOS (agent.MAX_SCRIPT)."""
    q = rs(l['interface'])
    sizes = ';'.join(str(s) for s in SIZES)
    probes = ';'.join(rs(a) for a in PROBES)
    add = lambda side: (f'/ip firewall mangle add chain=forward protocol=tcp tcp-flags=syn tcp-mss=(($m+1)."-65535") '
                        f'{side}-interface=$q action=change-mss new-mss=$m comment=$f; ')
    fixes = (
        ':if ($sm>0 && $mt>0) do={ :local rr [/ip firewall mangle find where comment=$f]; '
        f':if ($mt>={FULL}) do={{ :if ([:len $rr]>0) do={{ /ip firewall mangle remove $rr; :set out ($out."fx=removed\n") }} }} else={{ '
        ':local m ($mt-40); :local ok 0; :if ([:len $rr]=2) do={ :set ok 1; :foreach r in=$rr do={ '
        ':if ([:tonum [/ip firewall mangle get $r new-mss]]!=$m) do={ :set ok 0 } } }; '
        ':if ($ok=1) do={ :set out ($out."fx=kept\n") } else={ :if ([:len $rr]>0) do={ /ip firewall mangle remove $rr }; '
        f':do {{ /ip firewall mangle remove [find where comment~{rs(HAND_RULE_RE)} and (out-interface=$q or in-interface=$q)] }} on-error={{}}; '
        + add('out') + add('in') + ':set out ($out."fx=set\n") } } }; '
    ) if fix else ''
    poe = (
        ':do { :local po [:tostr [/interface ethernet poe get [find where name=$q] poe-out]]; :local st ""; '
        ':do { :set st [:tostr ([/interface ethernet poe monitor [find where name=$q] once as-value]->"poe-out-status")] } on-error={}; '
        ':set out ($out."po=".$po."|".$st."\n"); '
        + (':if ($po="auto-on" && $st="waiting-for-load") do={ /interface ethernet poe set [find where name=$q] poe-out=off; '
           ':set out ($out."pf=1\n") }; ' if fix else '')
        + '} on-error={}; '
    )
    return (
        f':local q {q}; :local t {rs(ROUTE_TAG + " " + l["interface"])}; :local f {rs(RULE_TAG + " " + l["interface"])}; '
        f':do {{ /ip route remove [find where comment~{rs("^" + ROUTE_TAG + " ")}] }} on-error={{}}; '
        + _gw_lines(l, rs)
        + ':set out ($out."gw=".$gw."\n"); '
        + ':if ([:len $gw]=0) do={ :set out ($out."er=gw\n") } else={ :local ip ""; '
        + f':foreach a in={{{probes}}} do={{ :if ([:len $ip]=0 && [:len [/ip route find where dst-address=($a."/32")]]=0) do={{ :set ip $a }} }}; '
        + ':if ([:len $ip]=0) do={ :set out ($out."er=rt\n") } else={ '
        + ':do { /ip route add dst-address=($ip."/32") gateway=$gw comment=$t } on-error={}; :delay 1s; '
        + ':local sm 0; :do { :set sm [/ping $ip count=3 interval=300ms] } on-error={}; :local mt 0; '
        + f':if ($sm>0) do={{ :foreach s in={{{sizes}}} do={{ :if ($mt=0) do={{ :local r 0; '
          ':do { :set r [/ping $ip count=2 size=$s do-not-fragment interval=200ms] } on-error={}; :if ($r>0) do={ :set mt $s } } } }; '
        + ':do { /ip route remove [find where comment=$t] } on-error={}; '
        + ':set out ($out."sm=".$sm."\nmt=".$mt."\n"); '
        + fixes
        + '} }; '
        + poe
    )


def link_body(p, rs):
    """The RouterOS lines for one line of a Line fit run; they fill $out (core/nettools.py uploads it)."""
    validate(p)
    return _line_body(p['line'], rs, bool(p.get('fix', True)))      # uptime comes with every check-in already


def _int(v):
    try:
        return int(_s(v))
    except ValueError:
        return 0


def parse_link(p, lines):
    """One line's upload → {'ok', 'line': {...}, 'uptime'} (combined per run by ``combine``)."""
    get = lambda k: next((v for kk, v in lines if kk == k), '')
    l = p['line']
    poe, _, st = get('po').partition('|')
    return {'ok': True, 'uptime': get('up'), 'line': {
        'interface': l['interface'], 'label': l.get('label') or l['interface'], 'gateway': get('gw'),
        'error': {'gw': 'gateway', 'rt': 'route'}.get(get('er'), get('er')),
        'small': _int(get('sm')), 'mtu': _int(get('mt')), 'fix': get('fx') or ('none' if p.get('fix', True) else ''),
        'poe': poe, 'poe_status': st, 'poe_fixed': get('pf') == '1'}}


# ─────────────────────────────── Direct API / Tunnel ───────────────────────────────

def _route_gateway(svc, l):
    if l['type'] == 'pppoe':
        return l['interface']
    gw = ''
    if l['type'] == 'dhcp':
        try:
            c = [r for r in svc.resource('/ip/dhcp-client').get() if _s(r.get('interface')) == l['interface']]
            gw = _ipv4((c[0] if c else {}).get('gateway'))
        except Exception:
            gw = ''
    gw = gw or _ipv4(l.get('gateway'))
    return f'{gw}%{l["interface"]}' if gw else ''


def _received(svc, ip, count, size=None, df=False):
    args = {'address': ip, 'count': str(count), 'interval': '200ms'}
    if size:
        args['size'] = str(size)
    if df:
        args['do-not-fragment'] = ''
    try:
        rows = svc.resource('/').call('ping', args) or []
    except Exception:
        return 0
    n = 0
    for r in rows:
        st = _s(r.get('status')).lower()
        if r.get('time') and (not st or st == 'ok'):
            n += 1
    return n


def _api_line(svc, l, fix):
    out = {'interface': l['interface'], 'label': l.get('label') or l['interface'], 'gateway': '', 'error': '', 'small': 0,
           'mtu': 0, 'fix': '', 'poe': '', 'poe_status': '', 'poe_fixed': False}
    gw = _route_gateway(svc, l)
    out['gateway'] = gw
    routes = svc.resource('/ip/route')
    tag = f'{ROUTE_TAG} {l["interface"]}'
    if not gw:
        out['error'] = 'gateway'
    else:
        taken = {_s(r.get('dst-address')) for r in routes.get() if _s(r.get('comment')) != tag}
        ip = next((a for a in PROBES if f'{a}/32' not in taken), '')
        if not ip:
            out['error'] = 'route'
        else:
            try:
                routes.add(dst_address=f'{ip}/32', gateway=gw, comment=tag)
                time.sleep(1)
                out['small'] = _received(svc, ip, 3)
                if out['small']:
                    for s in SIZES:
                        if _received(svc, ip, 2, s, df=True):
                            out['mtu'] = s
                            break
            finally:
                for r in routes.get():
                    if _s(r.get('comment')) == tag:
                        try:
                            routes.remove(id=r.get('id') or r.get('.id'))
                        except Exception:
                            pass
    if fix and out['small'] and out['mtu']:
        out['fix'] = _api_fix(svc, l['interface'], out['mtu'])
    try:
        poe = svc.resource('/interface/ethernet/poe')
        row = next((r for r in poe.get() if _s(r.get('name')) == l['interface']), None)
        if row:
            out['poe'] = _s(row.get('poe-out'))
            try:
                mon = poe.call('monitor', {'numbers': l['interface'], 'once': ''}) or []
                out['poe_status'] = _s((mon[0] if mon else {}).get('poe-out-status'))
            except Exception:
                pass
            if fix and out['poe'] == 'auto-on' and out['poe_status'] == 'waiting-for-load':
                poe.set(id=row.get('id') or row.get('.id'), poe_out='off')
                out['poe_fixed'] = True
    except Exception:
        pass
    return out


def _api_fix(svc, iface, mtu):
    mangle = svc.resource('/ip/firewall/mangle')
    tag = f'{RULE_TAG} {iface}'
    rows = mangle.get()
    mine = [r for r in rows if _s(r.get('comment')) == tag]
    if mtu >= FULL:
        for r in mine:
            mangle.remove(id=r.get('id') or r.get('.id'))
        return 'removed' if mine else ''
    mss = mss_for(mtu)
    if len(mine) == 2 and all(_s(r.get('new-mss')) == str(mss) for r in mine):
        return 'kept'
    hand = re.compile(HAND_RULE_RE)
    for r in rows:
        if r in mine or (hand.search(_s(r.get('comment'))) and iface in (_s(r.get('out-interface')), _s(r.get('in-interface')))):
            mangle.remove(id=r.get('id') or r.get('.id'))
    for side in ('out_interface', 'in_interface'):
        mangle.add(chain='forward', protocol='tcp', tcp_flags='syn', tcp_mss=f'{mss + 1}-65535', action='change-mss',
                   new_mss=str(mss), passthrough='yes', comment=tag, **{side: iface})
    return 'set'


def run_api(svc, p):
    validate(p)
    try:
        routes = svc.resource('/ip/route')
        for r in routes.get():
            if _s(r.get('comment')).startswith(ROUTE_TAG + ' '):
                routes.remove(id=r.get('id') or r.get('.id'))
    except Exception:
        pass
    line = _api_line(svc, p['line'], bool(p.get('fix', True)))
    if p.get('fix', True) and line['small'] and line['mtu'] and not line['fix']:
        line['fix'] = 'none'
    up = ''
    try:
        up = _s((svc.resource('/system/resource').get() or [{}])[0].get('uptime'))
    except Exception:
        pass
    return {'ok': True, 'uptime': up, 'line': line}


# ─────────────────────────────── the answer, in plain words ───────────────────────────────

def _line_text(x, fix):
    name = x['label']
    if x['error'] == 'gateway':
        return 'down', f'{name} has no gateway right now (its modem gave no address, or the cable is out) — not tested.'
    if x['error'] == 'failed':
        return 'unknown', f'{name}: the check did not come back' + (f' ({x.get("why")})' if x.get('why') else '') + '.'
    if x['error'] == 'route':
        return 'unknown', f'{name}: the test addresses are already routed elsewhere on this router — not tested.'
    if not x['small']:
        return 'down', f'{name} does not pass traffic at all right now (no answer through its modem).'
    if not x['mtu']:
        return 'bad', (f'{name} passes small packets only (even 1,280 bytes are refused). Customers on it will see pages that '
                       'never load. Take it out of use and ask its provider to check the line.')
    if x['mtu'] >= FULL:
        tail = ' The old packet-size rules were removed.' if x['fix'] == 'removed' else ''
        return 'ok', f'{name} carries full-size packets (1,500 bytes).{tail}'
    what = {'set': 'TapTap set its connections to fit now', 'kept': 'its packet-size rules were already right',
            '': 'run the check with "fix" to make its connections fit'}.get(x['fix'], 'its connections were made to fit')
    return 'fixed' if x['fix'] in ('set', 'kept') else 'small', (
        f'{name} only carries packets up to {x["mtu"]} bytes (full size is 1,500): {what} '
        f'(MSS {mss_for(x["mtu"])}). Without this, customers on {name} get pages and logins that hang.')


def combine(tests):
    """The tests of one run (one per line) → the run's answer for the page, the history and notifications."""
    found, up, waiting, failed = [], '', 0, []
    for t in tests:
        r = t.result or {}
        if t.status in ('running', 'waiting'):
            waiting += 1
        elif t.status == 'failed' or not r.get('line'):
            failed.append({**(t.params or {}).get('line', {}), 'error': 'failed', 'small': 0, 'mtu': 0, 'fix': '',
                           'poe': '', 'poe_status': '', 'poe_fixed': False, 'why': r.get('error', '')})
        else:
            found.append(r['line'])
            up = up or r.get('uptime', '')
    out = result(found + failed, up, True)
    out['waiting'] = waiting
    return out


def result(found, uptime, fix):
    out_lines = []
    worst = 'ok'
    rank = {'ok': 0, 'fixed': 1, 'unknown': 2, 'small': 3, 'down': 3, 'bad': 4}
    for x in found:
        x = {'interface': '', 'label': '', 'gateway': '', 'error': '', 'small': 0, 'mtu': 0, 'fix': '', 'poe': '',
             'poe_status': '', 'poe_fixed': False, **x}
        x['label'] = x['label'] or x['interface']
        state, text = _line_text(x, fix)
        if x.get('poe_fixed'):
            text += f' Power-over-cable on {x["interface"]} was on with nothing to power — switched off.'
        out_lines.append({**x, 'state': state, 'text': text, 'mss': mss_for(x['mtu']) if x['mtu'] and x['mtu'] < FULL else None})
        if rank[state] > rank[worst]:
            worst = state
    titles = {'ok': 'Every line carries full-size packets', 'fixed': 'Fixed: every line fits now',
              'unknown': 'Some lines could not be tested', 'small': 'A line needs its packet size fixed',
              'down': 'A line is down', 'bad': 'A line is badly broken'}
    if not out_lines:
        worst = 'unknown'
    return {'ok': True, 'title': titles[worst], 'state': worst, 'lines': out_lines, 'uptime': uptime,
            'uptime_s': uptime_seconds(uptime), 'fixed': fix}


def summary(test):
    r = test.result or {}
    line = r.get('line') or {}
    if line:
        state, text = _line_text({'interface': '', 'label': '', 'gateway': '', 'error': '', 'small': 0, 'mtu': 0, 'fix': '',
                                  'poe': '', 'poe_status': '', 'poe_fixed': False, **line}, True)
        return text
    return r.get('error') or 'Line fit'


# ─────────────────────────────── starting a run ───────────────────────────────

def run_tests(router, run):
    from .models_nettools import NetTest
    return list(NetTest.objects.filter(router=router, kind=KIND, params__run=run).order_by('pk'))


def start(router, user=None, fix=True, auto=False):
    """One Line fit run: one test per line (each a small TapTap Link command, or all on one API connection)."""
    import secrets
    from .models_nettools import NetTest
    from .voucher_history import channel
    from . import line_hub as lh
    found = lines_of(router)
    if not found:
        raise FitError('TapTap does not see an internet line on this router yet.')
    run = secrets.token_hex(4)
    if not cache.add(RUN_LOCK.format(router.pk), run, RUN_LOCK_SECONDS):
        raise FitError(f'A line check is already running on {router.name} — it takes about a minute.')
    link = lh.on_link(router)
    who = user if getattr(user, 'is_authenticated', False) else None
    tests = []
    try:
        for l in found:
            params = {'kind': KIND, 'line': l, 'fix': bool(fix), 'auto': bool(auto), 'run': run}
            tests.append(NetTest.objects.create(business=router.business, router=router, kind=KIND, target=l['label'][:320],
                                                params=params, via=channel(router), created_by=who,
                                                status='waiting' if link else 'running'))
        if link:
            from .linkops import send
            for t in tests:
                cmd = send(router, 'nettest', {'test_id': t.pk, **t.params}, label=f'Line fit: {t.target}', user=who, minutes=10)
                t.command_id = cmd.pk
                t.save(update_fields=['command_id'])
        else:
            _background(run_now, [t.pk for t in tests])
    except Exception as exc:
        cache.delete(RUN_LOCK.format(router.pk))
        for t in tests:
            if t.status in ('running', 'waiting') and not t.command_id:
                t.status, t.result, t.finished_at = 'failed', {'error': str(exc)[:300]}, timezone.now()
                t.save(update_fields=['status', 'result', 'finished_at'])
        raise FitError(f'{router.name} cannot take the check right now: {exc}')
    return run


def _background(fn, *args):
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        return fn(*args)
    import threading
    threading.Thread(target=fn, args=args, daemon=True, name='tt-linefit').start()


def run_now(test_ids):
    """Direct API / Tunnel: every line of the run on one connection."""
    from django.db import connection
    from .mikrotik import MikroTikService
    from .models_nettools import NetTest
    tests = list(NetTest.objects.select_related('router__business').filter(pk__in=test_ids).order_by('pk'))
    if not tests:
        return
    try:
        svc = MikroTikService(tests[0].router, timeout=45).connect()
    except Exception as exc:  # noqa: BLE001
        svc = None
        err = f'Could not reach {tests[0].router.name}: {str(exc)[:200]}'
    try:
        for t in tests:
            try:
                if svc is None:
                    raise RuntimeError(err)
                t.status, t.result = 'done', run_api(svc, t.params or {})
            except Exception as exc:  # noqa: BLE001 — routeros_api raises many types
                t.status, t.result = 'failed', {'error': f'The check stopped: {str(exc)[:200]}'}
            t.finished_at = timezone.now()
            t.save(update_fields=['status', 'result', 'finished_at'])
    finally:
        if svc is not None:
            try:
                svc.close()
            except Exception:
                pass
    after(tests[-1])
    if not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        connection.close()


def after(test):
    """A line answered (Link upload or API). When the whole run is in: free the router, remember its ports, and tell
    the owner what was fixed or is broken."""
    run = (test.params or {}).get('run')
    tests = run_tests(test.router, run) if run else [test]
    if any(t.status in ('running', 'waiting') for t in tests):
        return None
    cache.delete(RUN_LOCK.format(test.router_id))
    r = combine(tests)
    sig = ','.join(sorted(_s((t.params or {}).get('line', {}).get('interface')) for t in tests))
    cache.set(f'tt:lf:ports:{test.router_id}', sig, 40 * 86400)
    changed = [l for l in r['lines'] if l.get('fix') in ('set', 'removed') or l.get('poe_fixed')]
    bad = [l for l in r['lines'] if l.get('state') == 'bad']
    if changed or bad:
        try:
            from .notify import notify
            notify(test.router.business, 'line_danger', f'{test.router.name}: {r["title"]}',
                   '\n'.join(l['text'] for l in changed + bad), severity='critical' if bad else 'warning',
                   link=f'/routers/{test.router_id}/internet/',
                   key=f'linefit:{test.router_id}:{sig}:{",".join(str(l.get("mtu")) for l in r["lines"])}')
        except Exception:
            logger.debug('line fit notify', exc_info=True)
    return r


def latest_run(router):
    from .models_nettools import NetTest
    t = NetTest.objects.filter(router=router, kind=KIND).order_by('-created_at', '-pk').first()
    if not t:
        return None, []
    run = (t.params or {}).get('run')
    return t, (run_tests(router, run) if run else [t])


def auto(router):
    """After a sync / a confirmed lines change: run when it never ran, the ports changed, or once a day. Never raises."""
    try:
        if not cache.add(f'tt:lf:auto:{router.pk}', 1, 15 * 60):
            return None
        t, tests = latest_run(router)
        if any(x.status in ('running', 'waiting') for x in tests):
            return None
        found = lines_of(router)
        if not found:
            return None
        sig = ','.join(sorted(l['interface'] for l in found))
        due = t is None or cache.get(f'tt:lf:ports:{router.pk}') != sig or t.created_at < timezone.now() - AUTO_EVERY
        return start(router, None, fix=True, auto=True) if due else None
    except FitError:
        return None
    except Exception:
        logger.exception('line fit auto on %s', getattr(router, 'pk', '?'))
        return None


# ─────────────────────────────── restarts ───────────────────────────────

_UP_RE = re.compile(r'(\d+)([wdhms])')


def uptime_seconds(text):
    """RouterOS uptime ("1w2d03:04:05", "12m42s", "3d4h") → seconds (None when unreadable)."""
    t = _s(text)
    if not t:
        return None
    secs = 0
    clock = re.search(r'(\d+):(\d+):(\d+)$', t)
    if clock:
        secs += int(clock.group(1)) * 3600 + int(clock.group(2)) * 60 + int(clock.group(3))
        t = t[:clock.start()]
    mult = {'w': 604800, 'd': 86400, 'h': 3600, 'm': 60, 's': 1}
    for n, u in _UP_RE.findall(t):
        secs += int(n) * mult[u]
    return secs if (secs or clock or _UP_RE.search(_s(text))) else None


def note_uptime(router, before, after_text, now=None):
    """Called at every TapTap Link check-in. Uptime went DOWN: the router restarted — tell the owner (once per restart)."""
    now = now or timezone.now()
    old, new = uptime_seconds(before), uptime_seconds(after_text)
    if old is None or new is None or new >= old or new > 6 * 3600:
        return False
    key = f'tt:lf:restarts:{router.pk}'
    seen = [x for x in (cache.get(key) or []) if x > (now - timedelta(days=1)).timestamp()]
    started = (now - timedelta(seconds=new)).timestamp()
    if any(abs(x - started) < 120 for x in seen):
        return False
    seen.append(started)
    cache.set(key, seen[-50:], 2 * 86400)
    try:
        from .notify import notify
        n = len(seen)
        when = timezone.localtime(datetime.fromtimestamp(started, tz=timezone.get_current_timezone()))
        notify(router.business, 'router_restarted', f'{router.name} restarted' + (f' ({n}× in 24 h)' if n > 1 else ''),
               f'{router.name} started again at {when:%H:%M} (it had been up {_human(old)}). '
               + ('Several restarts in a day usually mean the power goes off: a small UPS for the router and the modems '
                  'keeps customers online. ' if n > 1 else 'A restart with no one pressing it is usually a power cut. ')
               + 'Every restart signs every customer out — phones on other access points may show "connected" without '
                 'a login page until they rejoin the Wi-Fi.',
               link=f'/routers/{router.pk}/internet/', key=f'restart:{router.pk}:{int(started) // 120}')
    except Exception:
        logger.debug('restart notify', exc_info=True)
    return True


def restarts(router, now=None):
    now = now or timezone.now()
    return sorted(x for x in (cache.get(f'tt:lf:restarts:{router.pk}') or []) if x > (now - timedelta(days=1)).timestamp())


def _human(secs):
    secs = int(secs or 0)
    d, h, m = secs // 86400, secs % 86400 // 3600, secs % 3600 // 60
    return f'{d} d {h} h' if d else (f'{h} h {m} min' if h else f'{m} min')


# ─────────────────────────────── web ───────────────────────────────

def state(router):
    from .nettools import expire_waiting
    t, tests = latest_run(router)
    for x in tests:
        try:
            expire_waiting(x)
        except Exception:
            pass
    r = combine(tests) if tests else {}
    status = ('waiting' if any(x.status == 'waiting' for x in tests) else 'running' if any(x.status == 'running' for x in tests)
              else 'failed' if tests and all(x.status == 'failed' for x in tests) else 'done') if tests else None
    if tests and status in ('done', 'failed'):
        held = cache.get(RUN_LOCK.format(router.pk))
        if held == (t.params or {}).get('run'):
            cache.delete(RUN_LOCK.format(router.pk))
    agent_up = ''
    try:
        agent_up = router.agent.uptime
    except Exception:
        pass
    rs_ = restarts(router)
    return {'ok': True, 'test': ({'id': t.pk, 'status': status, 'at': t.created_at.isoformat(),
                                 'auto': bool((t.params or {}).get('auto')), 'result': r} if t else None),
            'uptime': agent_up or r.get('uptime', ''), 'restarts_24h': len(rs_),
            'restart_times': [timezone.localtime(datetime.fromtimestamp(x, tz=timezone.get_current_timezone())).strftime('%H:%M')
                              for x in rs_]}


def _json_safe(fn):
    @wraps(fn)
    def inner(request, *a, **kw):
        try:
            return fn(request, *a, **kw)
        except Http404:
            raise
        except FitError as exc:
            return JsonResponse({'ok': False, 'message': str(exc)}, status=400)
        except Exception as exc:  # noqa: BLE001
            logger.exception('line fit view failed')
            return JsonResponse({'ok': False, 'message': f'TapTap hit an error here ({type(exc).__name__}).'}, status=500)
    return inner


@login_required
@_json_safe
def fit_view(request, pk):
    router = request.user.business.routers.filter(pk=pk).first() if str(pk).isdigit() else None
    if router is None:
        raise Http404
    if request.method == 'POST':
        import json
        try:
            data = json.loads(request.body or b'{}')
        except ValueError:
            data = {}
        start(router, request.user, fix=data.get('fix', True) is not False)
        from . import line_hub as lh
        return JsonResponse({**state(router), 'message': 'Checking every line' + (' after the router’s next check-ins'
                                                                               if lh.on_link(router) else '') + ' — about a minute.'})
    return JsonResponse(state(router))


URLS = [('routers/<int:pk>/internet/fit/', fit_view, 'line_fit', 'network.manage')]
_INSTALLED = False


def install():
    global _INSTALLED
    if _INSTALLED:
        return
    from django.urls import path
    from . import notify, permissions, urls
    notify.EVENTS.setdefault('router_restarted', (
        'A router restarted', 'TapTap noticed a router started again (uptime went down) — usually a power cut. Every restart '
        'signs customers out.', 'instant', 'warning', 'Routers'))
    notify.COOLDOWN_MIN.setdefault('router_restarted', 2)
    names = {getattr(x, 'name', None) for x in urls.urlpatterns}
    for route, view_fn, name, perm in URLS:
        permissions.URL_PERMS[name] = perm
        if name not in names:
            urls.urlpatterns.append(path(route, view_fn, name=name))
    _INSTALLED = True
