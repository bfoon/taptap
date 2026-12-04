"""Internet lines: how fast each line is, how TapTap reaches the router, and which line is the main one.

Live speed
    What each line carries right now — Line Hub's reading (``/interface monitor-traffic`` over the API, the TapTap
    Link heartbeat counters otherwise). Two gateways show two speeds.

Speed test of ONE line (NetTest kind ``wanspeed``)
    The router downloads from speed.cloudflare.com while a temporary /32 route sends that one address out of the
    line being tested (the Internet Doctor's probe trick, so customers keep their own line). The line's own byte
    counter must grow by at least the download: when it does not, the download left by another line and the test
    says so — it never shows another line's speed as this one's. Reply time and loss are pinged through the same
    route. The route is removed at once, and any route a cut-off test left behind is removed before the next one.
    The routes carry a comment starting with "TapTap Doctor", which every TapTap route reader already skips.

TapTap ↔ router (NetTest kind ``reach``)
    How long the router takes to answer TapTap and how fast it downloads from TapTap — the road the website and
    the phone app take to the router.

Main line
    "Backup line" (Internet lines' failover) with the chosen line first, applied like every Internet lines change:
    a safety timer on the router, confirmed by itself once TapTap reaches the router again. *Manual*: the owner
    picks. *Automatic*: TapTap keeps the fastest working (tested) line as main and re-checks after every test;
    the router itself moves customers to the next line within seconds when the main one stops answering.
    A line that is down, not tested, too slow or losing pings cannot be main: the advice says why and what to do.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import secrets
import socket
import statistics
import threading
import time
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.cache import cache
from django.http import Http404, JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

from . import line_hub as lh
from . import wan

logger = logging.getLogger('taptap.line_speed')

LINE_KINDS = ('wanspeed', 'reach')
TEST_HOST = 'speed.cloudflare.com'
DOWN_URL = 'https://speed.cloudflare.com/__down?bytes={n}'
PROBE_BYTES = 1_000_000
API_SIZES = ((40, 20_000_000), (10, 8_000_000))     # Mbit/s from the first download ≥ → bytes of the second one
LINK_BIG = ((1, 15_000_000), (3, 5_000_000))         # first download took ≤ N whole seconds → bytes of the second one
FETCH_SECONDS = 20
PINGS = 5
ROUTE_TAG = 'TapTap Doctor speed'                    # + interface; starts with the Doctor's tag (skipped everywhere)
MAX_IPS = 4
MAX_LINES = 4
THROUGH_SHARE = 0.85          # the line's counter grew by at least this share of the download: it went that way
MIN_MAIN_MBPS = 2.0           # slower than this: never the main line
SLOW_SHARE = 0.33             # below a third of the fastest working line: not the main line
WARN_SHARE = 0.66             # below two thirds: allowed, with a warning
BAD_LOSS = 50                 # % of pings lost through the line
FRESH = timedelta(days=3)     # a speed older than this is shown as old
RUN_LOCK = 'tt:ls:run:{}'
RUN_LOCK_SECONDS = 420
RUNS_PER_HOUR = 12            # per router: test runs use real data
AUTO_GAP = timedelta(minutes=30)
AUTO_MARGIN = 1.5             # automatic switches only to a line this much faster than the main one
REACH_PROBE, REACH_BIG = 1_000_000, 5_000_000
BLOB_MAX = 6_000_000
BLOB_SALT = 'tt-line-blob'
BUSY_SHARE = 0.85             # a line carrying this share of its tested speed is nearly full
RETEST_CHOICES = (0, 6, 12, 24)
TOKEN_RE = re.compile(r'^[A-Za-z0-9_:.\-]{10,400}$')
RUN_RE = re.compile(r'^[A-Za-z0-9]{1,16}$')


class SpeedError(ValueError):
    pass


def _s(v):
    return str(v if v is not None else '').strip()


def _ipv4(v):
    try:
        ip = ipaddress.ip_address(_s(v))
    except ValueError:
        return None
    return ip if ip.version == 4 else None


def _mb(n):
    return round((n or 0) / 1e6, 1)


def _ago(when, now=None):
    if not when:
        return ''
    s = int(((now or timezone.now()) - when).total_seconds())
    if s < 60:
        return 'just now'
    if s < 3600:
        return f'{s // 60} min ago'
    if s < 86400:
        return f'{s // 3600} h ago'
    return f'{s // 86400} d ago'


def _fmt(mbps):
    if mbps is None:
        return '?'
    return f'{mbps:.1f}' if mbps < 10 else f'{mbps:.0f}'


def _bps_mbps(bps):
    return round((bps or 0) / 1e6, 2)


# ═══════════════════════════ addresses the test may pin ═══════════════════════════

def _reserved():
    """Addresses a test route must never take: health checks, the Doctor's probes, DNS and TapTap itself."""
    out = {h for h, _ in wan.CHECK_HOSTS} | set(wan.DNS_SERVERS)
    try:
        from .wan_doctor import PROBE_POOL
        out |= set(PROBE_POOL)
    except Exception:
        pass
    try:
        out |= set(lh.taptap_addresses())
    except Exception:
        pass
    return out


def _usable(ip):
    a = _ipv4(ip)
    return bool(a and a.is_global and str(a) not in _reserved())


def speed_ips():
    """The test server's IPv4 addresses (looked up here; the router adds its own answer too)."""
    hit = cache.get('tt:ls:ips')
    if hit is not None:
        return list(hit)
    found = []
    try:
        for ai in socket.getaddrinfo(TEST_HOST, 443, socket.AF_INET, socket.SOCK_STREAM):
            ip = ai[4][0]
            if ip not in found and _usable(ip):
                found.append(ip)
    except OSError:
        found = []
    found = found[:MAX_IPS]
    cache.set('tt:ls:ips', found, 3600 if found else 120)
    return found


# ═══════════════════════════ results ═══════════════════════════

def _rating(mbps):
    return 'excellent' if mbps >= 50 else 'good' if mbps >= 15 else 'fair' if mbps >= 5 else 'poor'


def line_result(label, runs, times, approx=False):
    """runs: [(fetch dict {ok, bytes, seconds, error}, counter growth or None)]; times: ping replies (ms / None)."""
    from .nettools import ping_stats
    used = sum(int(f.get('bytes') or 0) for f, _ in runs)
    ping = ping_stats(times) if times else None
    base = {'mb_used': _mb(used), 'bytes_used': used, 'ms': ping['avg'] if ping else None, 'loss': ping['loss'] if ping else None,
            'ping_quality': ping['quality'] if ping else ''}
    good = [(f, c) for f, c in runs if f.get('ok') and f.get('bytes') and f.get('seconds') is not None]
    if not good:
        err = next((f.get('error') for f, _ in runs if f.get('error')), '') or 'the download did not finish'
        lost = ping and ping['received'] == 0
        note = (f'Nothing came through {label}: {err}.' + (' Its pings were not answered either — the line is down or the modem '
                                                           'holds the router back (Internet Doctor can check it).' if lost else ''))
        return {**base, 'ok': False, 'mbps': None, 'error': err[:200], 'note': note, 'through': None}
    f, c = max(good, key=lambda x: x[0]['bytes'])          # the big download is the honest number
    through = None if c is None else c >= THROUGH_SHARE * f['bytes']
    if through is False:
        return {**base, 'ok': False, 'mbps': None, 'through': False, 'leaked': True,
                'error': 'The download did not go through this line.',
                'note': (f'The test download did not go through {label} (its counter grew by {_mb(c)} MB for a {_mb(f["bytes"])} MB '
                         'download): the router sent it another way, so TapTap does not show it as this line’s speed. '
                         'A hand-made route or rule on the router may send that address elsewhere.')}
    mbps = round(f['bytes'] * 8 / max(f['seconds'], 0.05) / 1e6, 1)
    res = {**base, 'ok': True, 'mbps': mbps, 'seconds': round(f['seconds'], 1), 'through': through, 'approx': bool(approx),
           'rating': _rating(mbps), 'error': ''}
    people = int(mbps // 1)
    res['note'] = (f'{label}: {_fmt(mbps)} Mbit/s download' + (' (about — this router reports whole seconds)' if approx else '') +
                   (f', {res["ms"]} ms reply time' if res['ms'] is not None else '') +
                   (f', {res["loss"]}% of pings lost' if res['loss'] else '') + '. ' +
                   (f'Roughly {people} customer{"s" if people != 1 else ""} can browse comfortably on it at once.' if people
                    else 'Under 1 Mbit/s: even one customer will find it slow.'))
    if through is None:
        res['note'] += ' (TapTap could not read the port’s counter, so it could not double-check the path.)'
    return res


def reach_result(router_name, api_ms, times, runs, checkin=None):
    from .nettools import ping_stats
    used = sum(int(f.get('bytes') or 0) for f in runs)
    ping = ping_stats(times) if times else None
    good = [f for f in runs if f.get('ok') and f.get('bytes') and f.get('seconds') is not None]
    res = {'ok': bool(good) or api_ms is not None, 'api_ms': api_ms, 'ms': ping['avg'] if ping else None,
           'loss': ping['loss'] if ping else None, 'mb_used': _mb(used), 'bytes_used': used, 'mbps': None, 'checkin': checkin or {}}
    if good:
        f = max(good, key=lambda x: x['bytes'])
        res['mbps'] = round(f['bytes'] * 8 / max(f['seconds'], 0.05) / 1e6, 1)
        res['seconds'] = round(f['seconds'], 1)
        res['rating'] = _rating(res['mbps'])
    bits = []
    if api_ms is not None:
        bits.append(f'{router_name} answers TapTap in {api_ms} ms')
    if res['ms'] is not None:
        bits.append(f'its pings to TapTap take {res["ms"]} ms')
    if res['mbps'] is not None:
        bits.append(f'it downloads from TapTap at {_fmt(res["mbps"])} Mbit/s')
    elif runs:
        bits.append('the download from TapTap did not finish (' + (next((f.get('error') for f in runs if f.get('error')), '') or 'no answer') + ')')
    note = ('; '.join(bits) + '.') if bits else 'TapTap could not measure the road to the router.'
    note = note[:1].upper() + note[1:]
    if api_ms is not None and api_ms > 800:
        note += ' That is slow: pages and the app wait for this router — a busy line or a far tunnel.'
    res['note'] = note
    res['error'] = '' if res['ok'] else 'TapTap could not measure the road to the router.'
    return res


# ═══════════════════════════ over the RouterOS API ═══════════════════════════

def _counter(svc, iface):
    try:
        rows = svc.resource('/interface').get(name=iface)
        v = (rows[0] if rows else {}).get('rx-byte')
        return int(str(v)) if v not in (None, '') else None
    except Exception:
        return None


def _route_gateway(svc, line):
    """Where the test route points: <gateway>%<port> (the modem on that port) or the PPPoE interface itself."""
    iface, kind = line['interface'], line.get('type')
    if kind == 'pppoe':
        return iface
    gw = ''
    if kind == 'dhcp':
        try:
            c = [r for r in svc.resource('/ip/dhcp-client').get() if _s(r.get('interface')) == iface]
            gw = _s((c[0] if c else {}).get('gateway'))
        except Exception:
            gw = ''
    gw = gw if _ipv4(gw) else _s(line.get('gateway'))
    return f'{gw}%{iface}' if _ipv4(gw) else ''


def _clear_routes(routes, iface=None):
    want = f'{ROUTE_TAG} {iface}' if iface else ROUTE_TAG
    for row in routes.get():
        c = _s(row.get('comment'))
        if c == want or (not iface and c.startswith(ROUTE_TAG + ' ')):
            try:
                routes.remove(id=row.get('id') or row.get('.id'))
            except Exception:
                pass


def run_line_api(svc, params):
    """One line's speed over the API. Never leaves a route behind (removed in ``finally``)."""
    from . import nettools as nt
    iface, label = params['interface'], params.get('label') or params['interface']
    gw = _route_gateway(svc, params)
    if not gw:
        return {'ok': False, 'mbps': None, 'error': 'no gateway', 'mb_used': 0,
                'note': f'{label} has no gateway address right now (its modem has not given one), so it cannot be tested.'}
    routes = svc.resource('/ip/route')
    _clear_routes(routes)                                  # whatever a cut-off test left
    ips = [ip for ip in (params.get('ips') or []) if _usable(ip)]
    try:
        _, host = nt._api_ping(svc, TEST_HOST, 1, interval='100ms')        # the router's own answer for the name
        if _usable(host) and host not in ips:
            ips.append(host)
    except Exception:
        pass
    taken = {_s(r.get('dst-address')) for r in routes.get() if not _s(r.get('comment')).startswith(ROUTE_TAG)}
    pinned = [ip for ip in ips if f'{ip}/32' not in taken][:MAX_IPS]
    if not pinned:
        return {'ok': False, 'mbps': None, 'error': 'no address', 'mb_used': 0,
                'note': f'TapTap could not find an address of {TEST_HOST} to send through {label} (DNS on the router?).'}
    runs, times = [], []
    try:
        for ip in pinned:
            routes.add(dst_address=f'{ip}/32', gateway=gw, comment=f'{ROUTE_TAG} {iface}')
        time.sleep(0.5)
        c0 = _counter(svc, iface)
        f1 = nt._fetch(svc, DOWN_URL.format(n=PROBE_BYTES), FETCH_SECONDS)
        c1 = _counter(svc, iface)
        runs.append((f1, c1 - c0 if None not in (c0, c1) else None))
        if f1.get('ok') and f1.get('bytes'):
            first = f1['bytes'] * 8 / max(f1['seconds'], 0.05) / 1e6
            size = next((b for floor, b in API_SIZES if first >= floor), 0)
            if size:
                c2 = _counter(svc, iface)
                f2 = nt._fetch(svc, DOWN_URL.format(n=size), FETCH_SECONDS)
                c3 = _counter(svc, iface)
                runs.append((f2, c3 - c2 if None not in (c2, c3) else None))
        try:
            times, _ = nt._api_ping(svc, pinned[0], PINGS, interval='200ms')
        except Exception:
            times = []
    finally:
        _clear_routes(routes, iface)
    return line_result(label, runs, times)


def run_reach_api(svc, router, token):
    from . import nettools as nt
    from .agent import base_url
    samples = []
    for _ in range(3):
        t0 = time.monotonic()
        try:
            svc.resource('/system/identity').get()
            samples.append((time.monotonic() - t0) * 1000)
        except Exception:
            break
    api_ms = round(statistics.median(samples)) if samples else None
    url = base_url()
    times = []
    host = (url.split('://', 1)[-1].split('/')[0].split(':')[0]) if url else ''
    if host:
        try:
            times, _ = nt._api_ping(svc, host, 4, interval='200ms')
        except Exception:
            times = []
    runs = []
    if url:
        blob = f'{url}/api/agent/v1/lineblob?t={token}&n='
        f1 = nt._fetch(svc, blob + str(REACH_PROBE), FETCH_SECONDS)
        runs.append(f1)
        if f1.get('ok') and f1.get('bytes') and f1['bytes'] * 8 / max(f1['seconds'], 0.05) / 1e6 >= 8:
            runs.append(nt._fetch(svc, blob + str(REACH_BIG), FETCH_SECONDS))
    return reach_result(router.name, api_ms, times, runs)


# ═══════════════════════════ through TapTap Link ═══════════════════════════

def validate(kind, p):
    """A Link test is built by TapTap itself; checked again before it is queued (core/agent.py)."""
    if kind == 'reach':
        if not TOKEN_RE.match(_s(p.get('token'))):
            raise ValueError('Invalid test.')
        return
    if kind != 'wanspeed':
        raise ValueError('Invalid test.')
    iface = _s(p.get('interface'))
    if not iface or not wan.IFACE_RE.fullmatch(iface):
        raise ValueError('Invalid line.')
    kind_ = p.get('type')
    if kind_ not in ('dhcp', 'static', 'pppoe'):
        raise ValueError('Invalid line.')
    gw = _s(p.get('gateway'))
    if kind_ == 'static' and not _ipv4(gw):
        raise ValueError('Invalid gateway.')
    if kind_ == 'dhcp' and gw and not _ipv4(gw):
        raise ValueError('Invalid gateway.')
    ips = p.get('ips') or []
    if not isinstance(ips, list) or len(ips) > MAX_IPS or not all(_usable(ip) for ip in ips):
        raise ValueError('Invalid addresses.')
    if p.get('run') and not RUN_RE.match(_s(p.get('run'))):
        raise ValueError('Invalid test.')


def _iface_counter(q, var):
    return f':local {var}f [/interface get [find where name={q}]]; :local {var} ($' + var + 'f->"rx-byte"); '


def link_body(kind, p, rs, url):
    """The RouterOS lines for one Link test; they fill $out (core/nettools.py sends it back)."""
    from .nettools import _ping_snippet
    validate(kind, p)
    if kind == 'reach':
        return _reach_body(p, rs, url)
    iface = p['interface']
    q = rs(iface)
    if p['type'] == 'pppoe':
        gw = f':local gw {q}; '
    elif p['type'] == 'dhcp':
        gw = (f':local gw ""; :do {{ :set gw [:tostr [/ip dhcp-client get [find where interface={q}] gateway]] }} on-error={{}}; '
              f':if ([:len $gw] = 0) do={{ :set gw {rs(p.get("gateway") or "")} }}; '
              f':if ([:len $gw] > 0) do={{ :set gw ($gw . "%" . {q}) }}; ')
    else:
        gw = f':local gw {rs(p["gateway"] + "%" + iface)}; '
    fetch = lambda size_expr, key: (
        f':do {{ :local r [/tool fetch url={size_expr} output=none as-value duration={FETCH_SECONDS}s]; '
        f':set out ($out . "{key}=" . ($r->"status") . "|" . ($r->"downloaded") . "|" . ($r->"duration") . "\\n"); '
        + (':if (($r->"status") = "finished") do={ :set d1 [:totime ($r->"duration")] } ' if key == 's1' else '')
        + f'}} on-error={{ :set out ($out . "{key}=x\\n") }}; ')
    (s1, b1), (s2, b2) = LINK_BIG
    body = (
        gw
        + f':local tag {rs(ROUTE_TAG + " " + iface)}; '
        + f':do {{ /ip route remove [find where comment~{rs("^" + ROUTE_TAG + " ")}] }} on-error={{}}; '   # also what a cut-off test left
        + ':local ips [:toarray ""]; '
        + ''.join(f':set ips ($ips, {rs(ip)}); ' for ip in p.get('ips') or [])
        + f':do {{ :local h [:tostr [:resolve {rs(TEST_HOST)}]]; :if ([:typeof [:find $ips $h]] != "num") do={{ :set ips ($ips, $h) }} }} on-error={{}}; '
        + ':set out ($out . "gw=" . $gw . "\\n"); '
        + ':if ([:len $gw] = 0) do={ :set out ($out . "err=gateway\\n") } else={ '
        + ':local first ""; :local n 0; '
        + f':foreach a in=$ips do={{ :if ($n < {MAX_IPS}) do={{ '
          ':if ([:len [/ip route find where dst-address=($a . "/32") and !(comment=$tag)]] = 0) do={ '
          ':do { /ip route add dst-address=($a . "/32") gateway=$gw comment=$tag; :set n ($n + 1); '
          ':if ([:len $first] = 0) do={ :set first $a }; :set out ($out . "ip=" . $a . "\\n") } on-error={} } } }; '
        + ':if ($n = 0) do={ :set out ($out . "err=route\\n") } else={ '
        + ':delay 1s; :do { '
        + _iface_counter(q, 'c0')
        + ':local d1 0; '
        + fetch(rs(DOWN_URL.format(n=PROBE_BYTES)), 's1')
        + _iface_counter(q, 'c1')
        + ':set out ($out . "c1=" . ($c1 - $c0) . "\\n"); '
        + f':local big 0; :if ([:typeof $d1] = "time") do={{ :if ($d1 <= 00:00:0{s1}) do={{ :set big {b1} }} else={{ '
          f':if ($d1 <= 00:00:0{s2}) do={{ :set big {b2} }} }} }}; '
        + ':if ($big > 0) do={ '
        + _iface_counter(q, 'c2')
        + fetch('("https://' + TEST_HOST + '/__down?bytes=" . $big)', 's2')
        + _iface_counter(q, 'c3')
        + ':set out ($out . "c2=" . ($c3 - $c2) . "\\n") }; '
        + _ping_snippet('$first', PINGS, 0, 'p=')
        + '} on-error={ :set out ($out . "err=run\\n") }; '
        + ':do { /ip route remove [find where comment=$tag] } on-error={} } }; '
    )
    return body


def _reach_body(p, rs, url):
    from .nettools import _ping_snippet
    host = (url.split('://', 1)[-1].split('/')[0].split(':')[0]) if url else ''
    blob = f'{url}/api/agent/v1/lineblob?t={p["token"]}&n='
    fetch = lambda n, key: (
        f':do {{ :local r [/tool fetch url={rs(blob + str(n))} output=none as-value duration={FETCH_SECONDS}s]; '
        f':set out ($out . "{key}=" . ($r->"status") . "|" . ($r->"downloaded") . "|" . ($r->"duration") . "\\n"); '
        + (':if (($r->"status") = "finished") do={ :set d1 [:totime ($r->"duration")] } ' if key == 'b1' else '')
        + f'}} on-error={{ :set out ($out . "{key}=x\\n") }}; ')
    body = ':local d1 0; ' + fetch(REACH_PROBE, 'b1')
    body += (':if ([:typeof $d1] = "time") do={ :if ($d1 <= 00:00:01) do={ ' + fetch(REACH_BIG, 'b2') + '} }; ')
    if host:
        body += (f':local th ""; :do {{ :set th [:resolve {rs(host)}] }} on-error={{}}; '
                 ':if ([:len [:tostr $th]] > 0) do={ ' + _ping_snippet('$th', 4, 0, 'p=') + '}; ')
    return body


def _link_fetch(v):
    from .nettools import parse_kib, parse_seconds
    if not v or v == 'x':
        return {'ok': False, 'error': 'did not answer', 'bytes': 0, 'seconds': None}, False
    st, _, rest = v.partition('|')
    dl, _, du = rest.partition('|')
    secs = parse_seconds(du)
    approx = secs is not None and secs < 3
    return {'ok': st == 'finished', 'bytes': parse_kib(dl), 'seconds': max(secs, 1.0) if secs is not None else None,
            'error': '' if st == 'finished' else (st or 'failed')}, approx


def _link_pings(v, count):
    if not v:
        return []
    rc, _, av = v.partition('|')
    try:
        got = max(0, min(count, int(rc or 0)))
    except ValueError:
        got = 0
    from .nettools import parse_ms
    ms = parse_ms(av)
    return [ms if ms is not None else 'ok'] * got + [None] * (count - got)


def _int_or_none(v):
    try:
        return int(_s(v))
    except ValueError:
        return None


def parse_link(test, lines):
    """The router's upload → the same result the API runner gives."""
    get = lambda k: next((v for kk, v in lines if kk == k), '')
    p = test.params or {}
    if test.kind == 'reach':
        runs = [f for f, _ in (_link_fetch(get(k)) for k in ('b1', 'b2') if get(k))]
        checkin = _checkin(test.router)
        return reach_result(test.router.name, None, _link_pings(get('p'), 4), runs, checkin)
    label = p.get('label') or p.get('interface') or 'This line'
    if get('err') == 'gateway':
        return {'ok': False, 'mbps': None, 'error': 'no gateway', 'mb_used': 0,
                'note': f'{label} has no gateway address right now (its modem has not given one), so it cannot be tested.'}
    if get('err') == 'route':
        return {'ok': False, 'mbps': None, 'error': 'no route', 'mb_used': 0,
                'note': f'The router would not take a test route through {label} (or found no address for {TEST_HOST}).'}
    runs, approx = [], False
    for sk, ck in (('s1', 'c1'), ('s2', 'c2')):
        if get(sk):
            f, ap = _link_fetch(get(sk))
            runs.append((f, _int_or_none(get(ck)) if get(ck) else None))
            approx = approx or (ap and f.get('ok'))
    res = line_result(label, runs, _link_pings(get('p'), PINGS), approx=approx)
    if get('err') == 'run' and not res.get('ok'):
        res['note'] += ' The router stopped part of the test (this RouterOS version refused a step).'
    return res


def _checkin(router):
    try:
        a = router.agent
    except Exception:
        return {}
    seen = getattr(a, 'last_seen_at', None)
    return {'last_seen': seen.isoformat() if seen else None, 'ago': _ago(seen)}


def after_link(test):
    """A Link test answered: when the whole run is in, free the router and let Automatic look again."""
    run = (test.params or {}).get('run')
    from .models_nettools import NetTest
    left = NetTest.objects.filter(router=test.router, kind__in=LINE_KINDS, status__in=('running', 'waiting'))
    if run:
        left = [t for t in left if (t.params or {}).get('run') == run]
    if not left:
        cache.delete(RUN_LOCK.format(test.router_id))
        if test.kind == 'wanspeed':
            background(auto_router, test.router_id, 'test')


# ═══════════════════════════ starting and running tests ═══════════════════════════

def background(fn, *args):
    """On a worker when there is one; inline in tests (CELERY_EAGER); a thread when the broker is unreachable."""
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        try:
            fn(*args)
        except Exception:
            logger.exception('line speed %s', getattr(fn, '__name__', fn))
        return
    try:
        from . import tasks
        task = {'run_batch': tasks.line_speed_task, 'auto_router': tasks.line_auto_router_task}[fn.__name__]
        task.delay(*args)
        return
    except Exception:
        logger.info('line speed: no worker queue — %s in a thread', fn.__name__)
    threading.Thread(target=_safe, args=(fn,) + args, daemon=True, name=f'tt-ls-{fn.__name__}').start()


def _safe(fn, *args):
    try:
        fn(*args)
    except Exception:
        logger.exception('line speed %s', fn.__name__)


def _rate(router):
    key = f'tt:ls:count:{router.pk}'
    n = cache.get(key, 0)
    if n >= RUNS_PER_HOUR:
        raise SpeedError(f'{router.name} was tested {n} times in the last hour — each test uses real data. Try again later.')
    cache.set(key, n + 1, 3600)


def _testable(router, rows=None):
    own = rows is None
    rows = rows or lh.quick_rows(router)
    try:
        return [l for l in lh.lines(router, rows, lh._setup(router)) if not l['missing']]
    finally:
        if own:
            rows.close()


def start(router, user, what='all', iface=''):
    """Start a speed test: every working line ('all'), one line, or TapTap ↔ router ('reach')."""
    from .models_nettools import NetTest
    from .voucher_history import channel
    if what not in ('all', 'line', 'reach'):
        raise SpeedError('Unknown test.')
    params_list, skipped = [], []
    run = secrets.token_hex(4)
    if what in ('all', 'line'):
        line_list = _testable(router)
        if what == 'line':
            pick = [l for l in line_list if l['interface'] == iface]
            if not pick:
                raise SpeedError('That line is not on the router any more.')
            if pick[0]['client_off'] or pick[0]['port_off']:
                raise SpeedError(f'{pick[0]["label"]} is switched off on the router — switch it on first.')
        else:
            pick = []
            for l in line_list:
                if l['client_off'] or l['port_off'] or not l['up']:
                    skipped.append(l['label'])
                else:
                    pick.append(l)
            pick = pick[:MAX_LINES]
        if not pick:
            raise SpeedError('No internet line of this router is connected right now, so there is nothing to test.' if skipped
                             else 'TapTap does not see an internet line on this router yet.')
        ips = speed_ips()
        for l in pick:
            gw = l['gateway'] if l['type'] != 'pppoe' else l['interface']
            params_list.append(('wanspeed', l['label'], {
                'kind': 'wanspeed', 'interface': l['interface'], 'label': l['label'][:60], 'type': l['type'],
                'gateway': gw if (l['type'] == 'pppoe' or _ipv4(gw)) else '', 'ips': ips, 'run': run}))
        if any(x[2]['type'] == 'static' and not x[2]['gateway'] for x in params_list):
            raise SpeedError('A static line without a gateway address cannot be tested — set its gateway on the Internet lines page.')
    else:
        token = signing.dumps({'r': router.pk, 'm': BLOB_MAX}, salt=BLOB_SALT, compress=False)
        params_list.append(('reach', 'TapTap ↔ router', {'kind': 'reach', 'token': token, 'run': run}))
    _rate(router)
    if not cache.add(RUN_LOCK.format(router.pk), run, RUN_LOCK_SECONDS):
        raise SpeedError(f'A speed test is already running on {router.name} — it takes up to a minute per line.')
    via = channel(router)
    link = lh.on_link(router)
    tests = []
    try:
        for kind, target, params in params_list:
            t = NetTest.objects.create(business=router.business, router=router, kind=kind, target=target[:320], params=params,
                                       via=via, created_by=user if getattr(user, 'is_authenticated', False) else None,
                                       status='waiting' if link else 'running')
            tests.append(t)
        if link:
            for t in tests:
                _send_link(router, t, user)
        else:
            background(run_batch, [t.pk for t in tests])
    except Exception:
        cache.delete(RUN_LOCK.format(router.pk))
        raise
    for t in tests:
        t.refresh_from_db()
    if link and all(t.status == 'failed' for t in tests):
        cache.delete(RUN_LOCK.format(router.pk))
    mb = 26 * len([t for t in tests if t.kind == 'wanspeed']) if not link else 16 * len([t for t in tests if t.kind == 'wanspeed'])
    if what == 'reach':
        msg = f'Measuring the road between TapTap and {router.name}…'
    else:
        names = ', '.join(t.target for t in tests)
        msg = (f'Testing {names}' + (' one after the other' if len(tests) > 1 else '') + f' — up to {mb} MB of data, '
               f'about {30 * len(tests)} s' + (' after the router’s next check-in' if link else '') + '.')
        if skipped:
            msg += f' Not tested (not connected): {", ".join(skipped)}.'
    return {'tests': [test_json(t) for t in tests], 'message': msg}


def _send_link(router, t, user):
    from . import agent as link
    from .linkops import send
    label = f'{t.get_kind_display()} {t.target}'.strip()[:120]
    cmd = None
    try:
        cmd = send(router, 'nettest', {'test_id': t.pk, **t.params}, label=label, user=user if getattr(user, 'is_authenticated', False) else None,
                   minutes=6)
    except ValueError as exc:
        try:            # checked in a few minutes ago: send anyway, it runs at the next check-in (Network tools does the same)
            a = router.agent
            quiet = (timezone.now() - a.last_seen_at).total_seconds() if a.last_seen_at and not a.revoked else None
            if quiet is not None and quiet <= 15 * 60:
                cmd = link.queue(router, 'nettest', {'test_id': t.pk, **t.params}, label=label, minutes=6)
        except Exception:
            cmd = None
        if cmd is None:
            t.status, t.result, t.finished_at = 'failed', {'error': f'{router.name} cannot take commands right now: {exc}'}, timezone.now()
            t.save(update_fields=['status', 'result', 'finished_at'])
            return
    t.command_id = cmd.pk
    t.save(update_fields=['command_id'])


def run_batch(test_ids):
    """Direct API / Tunnel: run the tests one after the other on one connection, then let Automatic look again."""
    from .mikrotik import MikroTikService
    from .models_nettools import NetTest
    tests = list(NetTest.objects.select_related('router__business').filter(pk__in=test_ids).order_by('pk'))
    if not tests:
        return
    router = tests[0].router
    try:
        try:
            svc = MikroTikService(router, timeout=45).connect()
        except Exception as exc:
            for t in tests:
                t.status, t.result, t.finished_at = 'failed', {'error': f'Could not reach {router.name}: {str(exc)[:200]}'}, timezone.now()
                t.save(update_fields=['status', 'result', 'finished_at'])
            return
        try:
            for t in tests:
                try:
                    if t.kind == 'reach':
                        res = run_reach_api(svc, router, (t.params or {}).get('token', ''))
                    else:
                        res = run_line_api(svc, t.params or {})
                    t.status = 'done' if res.get('ok') else 'failed'
                    t.result = res
                except Exception as exc:  # noqa: BLE001 — routeros_api raises many types
                    from .nettools import _ros_error
                    logger.info('line speed test %s on %s failed: %s', t.pk, router.pk, exc)
                    t.status, t.result = 'failed', {'error': _ros_error(exc), 'note': f'The test stopped: {_ros_error(exc)}'}
                t.finished_at = timezone.now()
                t.save(update_fields=['status', 'result', 'finished_at'])
        finally:
            svc.close()
    finally:
        cache.delete(RUN_LOCK.format(router.pk))
    if any(t.kind == 'wanspeed' for t in tests):
        auto_router(router.pk, 'test')


def test_json(t, now=None):
    r = t.result or {}
    return {'id': t.pk, 'kind': t.kind, 'status': t.status, 'interface': (t.params or {}).get('interface', ''),
            'label': t.target, 'at': t.created_at.isoformat(), 'ago': _ago(t.finished_at or t.created_at, now),
            'ok': bool(r.get('ok')) and t.status == 'done', 'mbps': r.get('mbps'), 'ms': r.get('ms'), 'loss': r.get('loss'),
            'api_ms': r.get('api_ms'), 'mb_used': r.get('mb_used'), 'approx': bool(r.get('approx')), 'through': r.get('through'),
            'note': r.get('note') or r.get('error') or ('Waiting for the router…' if t.status == 'waiting' else
                                                       'Testing…' if t.status == 'running' else ''),
            'rating': r.get('rating', ''), 'old': bool(t.finished_at and (now or timezone.now()) - t.finished_at > FRESH),
            'running': t.status in ('running', 'waiting')}


def poll(router, ids):
    from .nettools import expire_waiting
    out = []
    for t in router.net_tests.filter(pk__in=[i for i in ids if str(i).isdigit()][:12], kind__in=LINE_KINDS):
        expire_waiting(t)
        out.append(test_json(t))
    if out and not any(x['running'] for x in out):
        holder = cache.get(RUN_LOCK.format(router.pk))
        if holder and holder == next((t.params or {}).get('run') for t in router.net_tests.filter(pk=out[0]['id'])):
            cache.delete(RUN_LOCK.format(router.pk))
    return out


def summary(test):
    r = test.result or {}
    if test.kind == 'reach':
        bits = [f'{r["api_ms"]} ms' if r.get('api_ms') is not None else '', f'{_fmt(r["mbps"])} Mbit/s' if r.get('mbps') is not None else '']
        return ' · '.join(b for b in bits if b) or (r.get('error') or 'Not measured')
    if r.get('ok'):
        return f'{_fmt(r.get("mbps"))} Mbit/s' + (f' · {r["ms"]} ms' if r.get('ms') is not None else '')
    return 'Did not go through this line' if r.get('leaked') else (r.get('error') or 'Did not finish')


# ═══════════════════════════ reading: speeds, which line carries, verdicts ═══════════════════════════

def latest(router, now=None):
    """Per interface: the newest good test, the newest finished one, and whether one is running."""
    now = now or timezone.now()
    out = {}
    for t in router.net_tests.filter(kind='wanspeed').order_by('-created_at')[:80]:
        i = (t.params or {}).get('interface')
        if not i:
            continue
        row = out.setdefault(i, {'good': None, 'last': None, 'running': None})
        if t.status in ('running', 'waiting'):
            if row['running'] is None and now - t.created_at < timedelta(minutes=8):
                row['running'] = test_json(t, now)
            continue
        j = test_json(t, now)
        if row['last'] is None:
            row['last'] = j
        if row['good'] is None and j['ok'] and j['mbps']:
            row['good'] = j
    return out


def latest_reach(router, now=None):
    t = router.net_tests.filter(kind='reach').order_by('-created_at').first()
    return test_json(t, now) if t else None


def _route_iface(r, ifaces):
    gw = _s(r.get('immediate-gw') or r.get('vrf-interface'))
    if '%' in gw:
        gw = gw.split('%')[-1]
    if gw in ifaces:
        return gw
    g = _s(r.get('gateway'))
    if '%' in g and g.split('%')[-1] in ifaces:
        return g.split('%')[-1]
    if g in ifaces:
        return g
    # RouterOS 6: "192.168.1.1 reachable via  ether1", "1.1.1.1 recursive via 192.168.1.1 ether1"
    return next((tok for tok in re.split(r'[\s,]+', _s(r.get('gateway-status'))) if tok in ifaces), '')


def carrier(rows, line_list, cfg):
    """The line customers use right now: the active default route with the lowest distance (main table), else the
    design's first working line. Returns (interface, 'router' | 'design' | '')."""
    ifaces = {l['interface'] for l in line_list}
    best = None
    try:
        for r in rows('/ip/route'):
            if _s(r.get('dst-address')) != '0.0.0.0/0' or _s(r.get('disabled')).lower() in ('true', 'yes'):
                continue
            if _s(r.get('routing-table') or r.get('routing-mark') or 'main') != 'main' or 'active' not in r:
                continue
            if _s(r.get('active')).lower() not in ('true', 'yes'):
                continue
            iface = _route_iface(r, ifaces)
            try:
                dist = int(_s(r.get('distance')) or 1)
            except ValueError:
                dist = 1
            if iface and (best is None or dist < best[0]):
                best = (dist, iface)
    except Exception:
        best = None
    if best:
        return best[1], 'router'
    order = [_s(l.get('interface')) for l in (cfg or {}).get('links') or [] if l.get('enabled', True)]
    up = {l['interface'] for l in line_list if l['up']}
    for i in order:
        if i in up:
            return i, 'design'
    plain = [l for l in line_list if l['up'] and l.get('use') in ('managed', 'plain')]
    return (plain[0]['interface'], 'design') if len(plain) == 1 else ('', '')


def design_main(cfg):
    cfg = cfg or {}
    if cfg.get('strategy') not in ('failover', 'single'):
        return ''
    if cfg.get('strategy') == 'single' and cfg.get('primary'):
        return _s(cfg['primary'])
    return next((_s(l.get('interface')) for l in cfg.get('links') or [] if l.get('enabled', True) and l.get('interface')), '')


def judge(line_list, tests, now=None):
    """May each line be the main one? {iface: {state, can_main, text, mbps, best}}."""
    now = now or timezone.now()
    speeds = {}
    for l in line_list:
        g = (tests.get(l['interface']) or {}).get('good')
        if l['up'] and g and g.get('mbps'):
            speeds[l['interface']] = g
    best_iface = max(speeds, key=lambda i: speeds[i]['mbps']) if speeds else ''
    best = speeds[best_iface]['mbps'] if best_iface else None
    best_label = next((l['label'] for l in line_list if l['interface'] == best_iface), best_iface)
    out = {}
    for l in line_list:
        i, label = l['interface'], l['label']
        g = (tests.get(i) or {}).get('good')
        mbps = g['mbps'] if g else None
        old = bool(g and g.get('old'))
        v = {'mbps': mbps, 'best': i == best_iface and len(speeds) > 1, 'old': old, 'ms': g.get('ms') if g else None,
             'loss': g.get('loss') if g else None, 'tested_ago': g.get('ago') if g else ''}
        if l['missing'] or l['client_off'] or l['port_off'] or not l['up']:
            v.update(state='down', can_main=False, text=f'{label} has no internet right now, so it cannot be the main line.')
        elif not g:
            v.update(state='untested', can_main=False,
                     text=f'{label} has not been tested yet. Test it first, so TapTap knows it can carry your customers.')
        elif (g.get('loss') or 0) >= BAD_LOSS:
            v.update(state='lossy', can_main=False,
                     text=f'{label} lost {g["loss"]}% of its pings in the last test — customers would keep dropping. Keep it as a backup.')
        elif mbps < MIN_MAIN_MBPS:
            v.update(state='slow', can_main=False,
                     text=f'{label} does only {_fmt(mbps)} Mbit/s — too slow to carry your customers (a main line needs '
                          f'{_fmt(MIN_MAIN_MBPS)} Mbit/s or more). Keep it as a backup.')
        elif best and i != best_iface and mbps < SLOW_SHARE * best:
            v.update(state='slow', can_main=False,
                     text=f'{label} does {_fmt(mbps)} Mbit/s; {best_label} does {_fmt(best)} Mbit/s — {round(best / mbps, 1)}× more. '
                          f'Making {label} the main line would slow everyone down. Keep it as a backup.')
        elif best and i != best_iface and mbps < WARN_SHARE * best:
            v.update(state='weaker', can_main=True,
                     text=f'{label} works ({_fmt(mbps)} Mbit/s), but {best_label} is faster ({_fmt(best)} Mbit/s).')
        else:
            v.update(state='good', can_main=True,
                     text=f'{label}: {_fmt(mbps)} Mbit/s' + (' — the fastest line.' if v['best'] else '.'))
        if old and v['state'] not in ('down', 'untested'):
            v['text'] += f' (Tested {g.get("ago")} — test again for today’s speed.)'
        out[i] = v
    return out


def rates_now(router, names):
    """Each line's speed right now (cached 3 s, so the website and the phone share one reading)."""
    key = f'tt:ls:rates:{router.pk}'
    hit = cache.get(key)
    if hit is not None and set(names) <= set(hit):
        return hit
    rates = {}
    if lh.on_link(router):
        rows = lh.quick_rows(router)
        try:
            rates = lh.live_rates(router, rows, names)
        finally:
            rows.close()
    elif names and not cache.get(f'tt:lh:noapi:{router.pk}'):
        from .mikrotik import MikroTikService
        try:
            with MikroTikService(router) as svc:
                rates = svc.live_traffic(list(names)) or {}
        except Exception:
            cache.set(f'tt:lh:noapi:{router.pk}', 1, 60)
    rates = {k: {'rx_bps': int(v.get('rx_bps') or 0), 'tx_bps': int(v.get('tx_bps') or 0)} for k, v in (rates or {}).items()}
    cache.set(key, rates, 3)
    return rates


def _choice(router):
    from .models_line_speed import LineChoice
    return LineChoice.objects.filter(router=router).first()


def _line_json(l, tests, verdict, main_iface, carrying, strategy):
    t = tests.get(l['interface']) or {}
    good, last = t.get('good'), t.get('last')
    cap = good['mbps'] if good else None
    rx = l.get('rx_bps', 0)
    if strategy in ('balance', 'ecmp'):
        role = 'shared' if l.get('selected') and l['up'] else ('off' if not l['up'] else 'spare')
    elif l['interface'] == carrying:
        role = 'main'
    elif l['interface'] == main_iface and carrying and carrying != main_iface:
        role = 'resting'           # the chosen main is down: the router moved customers to a backup
    elif l.get('use') == 'standby' or (l.get('selected') and l['up']):
        role = 'backup'
    elif l['up']:
        role = 'spare'
    else:
        role = 'off'
    return {
        'interface': l['interface'], 'label': l['label'], 'type': l['type'], 'up': l['up'], 'status': l['status'],
        'address': l.get('address', ''), 'gateway': l.get('gateway', ''), 'missing': l['missing'],
        'off': bool(l['client_off'] or l['port_off']), 'role': role, 'chosen': l['interface'] == main_iface,
        'carrying': l['interface'] == carrying, 'rx_bps': rx, 'tx_bps': l.get('tx_bps', 0),
        'rx_mbps': _bps_mbps(rx), 'tx_mbps': _bps_mbps(l.get('tx_bps', 0)),
        'capacity': cap, 'load': round(min(1.5, rx / (cap * 1e6)), 2) if cap else None,
        'test': good, 'last_test': last, 'running': t.get('running'), 'verdict': verdict,
        'users': l.get('users'), 'speed_set': l.get('speed'),
    }


def view(router, live=True):
    """Everything the speed panel / phone screen shows, from one read of the router."""
    now = timezone.now()
    stale = ''
    try:
        rows = lh.open_rows(router, live=live)
    except lh.HubError as exc:
        stale = str(exc)
        rows = lh.quick_rows(router)
    try:
        setup = lh._setup(router)
        line_list = lh.lines_now(router, rows, setup) if rows.svc is not None else lh.lines(router, rows, setup)
        if rows.svc is None:
            rates = rates_now(router, [l['interface'] for l in line_list if not l['missing']])
            for l in line_list:
                r = rates.get(l['interface']) or {}
                l['rx_bps'], l['tx_bps'] = r.get('rx_bps', 0), r.get('tx_bps', 0)
                lh.traffic_proves_up(l)
        if rows.live:
            lh.remember_view(router, rows)
        cfg = setup.config or {}
        carrying, carry_src = carrier(rows, line_list, cfg)
        via = rows.via
    finally:
        rows.close()
    tests = latest(router, now)
    verdicts = judge(line_list, tests, now)
    choice = _choice(router)
    strategy = cfg.get('strategy') or ''
    main_iface = design_main(cfg) or (choice.line if choice else '') or carrying
    lines_out = [_line_json(l, tests, verdicts.get(l['interface']), main_iface, carrying, strategy)
                 for l in line_list if not l['missing']]
    reach = latest_reach(router, now)
    out = {
        'ok': True, 'router': {'id': router.pk, 'name': router.name, 'online': router.status == 'Online'},
        'via': via, 'live': rows.live, 'stale': stale, 'at': now.isoformat(),
        'strategy': {'key': strategy, 'label': wan.STRATEGIES.get(strategy, '') if strategy else 'Router’s own setup',
                     'status': setup.status},
        'main': {'mode': choice.mode if choice else 'manual', 'line': main_iface, 'carrying': carrying, 'source': carry_src,
                 'retest_hours': choice.retest_hours if choice else 0, 'note': choice.last_note if choice else '',
                 'changed_ago': _ago(choice.changed_at, now) if choice and choice.changed_at else '',
                 'history': (choice.history or [])[-5:][::-1] if choice else []},
        'lines': lines_out, 'reach': reach,
        'pending': setup.status == 'pending',
        'running': bool(cache.get(RUN_LOCK.format(router.pk))),
        'limits': {'min_main_mbps': MIN_MAIN_MBPS, 'retest_choices': list(RETEST_CHOICES)},
    }
    out['advice'] = advice(router, lines_out, out)
    return out


def live(router):
    """The light reading the screens repeat every few seconds: each line's speed and the tests running."""
    names = []
    try:
        rows = lh.quick_rows(router)
        try:
            names = [l['interface'] for l in lh.lines(router, rows, lh._setup(router)) if not l['missing']]
        finally:
            rows.close()
    except Exception:
        names = []
    rates = rates_now(router, names) if names else {}
    running = [test_json(t) for t in router.net_tests.filter(kind__in=LINE_KINDS, status__in=('running', 'waiting'),
                                                              created_at__gte=timezone.now() - timedelta(minutes=8))]
    return {'ok': True, 'at': timezone.now().isoformat(),
            'rates': {k: {**v, 'rx_mbps': _bps_mbps(v['rx_bps']), 'tx_mbps': _bps_mbps(v['tx_bps'])} for k, v in rates.items()},
            'running': running, 'busy': bool(cache.get(RUN_LOCK.format(router.pk)))}


# ═══════════════════════════ advice ═══════════════════════════

def advice(router, lines_out, state):
    """What to do, in plain words, most urgent first: [{tone, icon, title, text, action}]."""
    items = []
    usable = [l for l in lines_out if not l['off']]
    up = [l for l in usable if l['up']]
    carrying = next((l for l in lines_out if l['carrying']), None)
    chosen = next((l for l in lines_out if l['chosen']), None)
    strategy = state['strategy']['key']
    tested = [l for l in up if l['test'] and l['verdict'] and l['verdict']['can_main']]
    fastest = max(tested, key=lambda l: l['test']['mbps']) if tested else None

    for l in usable:
        if not l['up']:
            where = f' Customers are on {carrying["label"]} now.' if carrying and carrying['interface'] != l['interface'] else ''
            fix = (' Check the modem’s power and cable; Internet Doctor can renew it.' if l['type'] == 'dhcp' else
                   ' Check the cable and the ISP account (PPPoE).' if l['type'] == 'pppoe' else ' Check the modem and its cable.')
            items.append({'tone': 'bad', 'icon': 'down', 'title': f'{l["label"]} is down', 'text': f'It has no internet right now.{where}{fix}',
                          'action': None})
    if carrying and chosen and chosen['interface'] != carrying['interface'] and not chosen['up']:
        items.append({'tone': 'warn', 'icon': 'swap', 'title': f'Customers moved to {carrying["label"]}',
                      'text': f'{chosen["label"]} (your main line) is down, so the router moved everyone to {carrying["label"]}. '
                              'They go back by themselves when it answers again.', 'action': None})
    if fastest and carrying and carrying['test'] and fastest['interface'] != carrying['interface'] \
            and fastest['test']['mbps'] >= AUTO_MARGIN * carrying['test']['mbps'] and strategy not in ('balance', 'ecmp'):
        ratio = round(fastest['test']['mbps'] / max(carrying['test']['mbps'], 0.1), 1)
        items.append({'tone': 'warn', 'icon': 'speed', 'title': f'{fastest["label"]} is {ratio}× faster than your main line',
                      'text': f'{fastest["label"]} does {_fmt(fastest["test"]["mbps"])} Mbit/s, {carrying["label"]} '
                              f'{_fmt(carrying["test"]["mbps"])} Mbit/s. Make {fastest["label"]} the main line and keep '
                              f'{carrying["label"]} as the backup.',
                      'action': {'kind': 'main', 'interface': fastest['interface'], 'label': f'Make {fastest["label"]} main'}})
    if carrying and carrying['verdict'] and carrying['verdict']['state'] in ('slow', 'lossy') and \
            not (fastest and fastest['interface'] != carrying['interface']):
        items.append({'tone': 'bad', 'icon': 'speed', 'title': 'Your main line is weak',
                      'text': carrying['verdict']['text'].replace(' Keep it as a backup.', '') +
                      ' Call the ISP, or add a second line (another ISP or 4G) and make it main.', 'action': None})
    for l in up:
        if l['load'] is not None and l['load'] >= BUSY_SHARE and l['capacity']:
            spare = [o for o in up if o['interface'] != l['interface'] and o['capacity']]
            tail = (f' Share the load (Internet lines) would add {spare[0]["label"]}’s {_fmt(spare[0]["capacity"])} Mbit/s.'
                    if spare and strategy not in ('balance', 'ecmp') else ' Customers will feel it — a faster plan from the ISP helps.')
            items.append({'tone': 'warn', 'icon': 'full', 'title': f'{l["label"]} is nearly full',
                          'text': f'It carries {_fmt(l["rx_mbps"])} of its {_fmt(l["capacity"])} Mbit/s right now.{tail}', 'action': None})
        if l['test'] and (l['test'].get('loss') or 0) >= 10 and (l['test'].get('loss') or 0) < BAD_LOSS:
            items.append({'tone': 'warn', 'icon': 'loss', 'title': f'{l["label"]} loses pings',
                          'text': f'{l["test"]["loss"]}% of the pings through it were lost in the last test — pages hang and calls drop. '
                                  'Test again; if it stays, call the ISP.', 'action': {'kind': 'test', 'interface': l['interface'],
                                                                                      'label': f'Test {l["label"]}'}})
    untested = [l for l in up if not l['test']]
    if untested:
        names = ', '.join(l['label'] for l in untested)
        items.append({'tone': 'info', 'icon': 'test', 'title': 'Test ' + ('your lines' if len(untested) > 1 else names),
                      'text': f'TapTap does not know how fast {names} {"are" if len(untested) > 1 else "is"} yet — without a '
                              'test it cannot tell which line should be the main one.',
                      'action': {'kind': 'test', 'interface': '' if len(untested) > 1 else untested[0]['interface'],
                                 'label': 'Test all lines' if len(untested) > 1 else f'Test {untested[0]["label"]}'}})
    old = [l for l in up if l['test'] and l['test'].get('old')]
    if old and not untested:
        items.append({'tone': 'info', 'icon': 'clock', 'title': 'Speeds are a few days old',
                      'text': 'Lines change during the day and from day to day. Test again to see today’s speeds.',
                      'action': {'kind': 'test', 'interface': '', 'label': 'Test all lines'}})
    reach = state.get('reach')
    if reach and reach.get('ok') and (reach.get('api_ms') or 0) > 800:
        items.append({'tone': 'warn', 'icon': 'reach', 'title': 'TapTap waits long for this router',
                      'text': f'The router took {reach["api_ms"]} ms to answer TapTap — pages and the app feel slow for it. '
                              'A full main line or a far tunnel does that.', 'action': None})
    if len(usable) == 1:
        items.append({'tone': 'info', 'icon': 'single', 'title': 'Only one internet line',
                      'text': 'A second line (another ISP or a 4G modem) keeps your customers online when this one fails — '
                              'the router switches by itself.', 'action': None})
    if strategy in ('balance', 'ecmp') and len(up) > 1:
        items.append({'tone': 'info', 'icon': 'share', 'title': 'Your lines share the customers',
                      'text': f'“{wan.STRATEGIES[strategy]}” uses every line at once, so there is no single main line. Choosing a '
                              'main line switches to “Backup line”: one line carries everyone, the other waits.', 'action': None})
    note = (state.get('main') or {}).get('note')
    if state['main']['mode'] == 'auto' and note:
        items.append({'tone': 'info', 'icon': 'auto', 'title': 'Automatic', 'text': note, 'action': None})
    if not [i for i in items if i['tone'] in ('bad', 'warn')] and carrying and carrying['test'] and len(up) > 1 and \
            fastest and fastest['interface'] == carrying['interface']:
        items.append({'tone': 'good', 'icon': 'check', 'title': f'{carrying["label"]} is your fastest line and it is the main one',
                      'text': 'The router moves customers to the backup by itself if it stops answering.', 'action': None})
    order = {'bad': 0, 'warn': 1, 'info': 2, 'good': 3}
    items.sort(key=lambda x: order[x['tone']])
    return items[:7]


# ═══════════════════════════ making a line the main one ═══════════════════════════

def main_config(setup, facts, target, line_list, order=None):
    """The owner's design as "Backup line" with ``target`` first (or "One line" when only it works)."""
    raw = dict(setup.config or {})
    saved = {_s(l.get('interface')): dict(l) for l in raw.get('links') or [] if l.get('interface')}
    known = {l['interface']: l for l in line_list}
    links, seen = [], set()
    for f in facts.get('links') or []:
        iface = _s(f.get('interface'))
        if not iface or f.get('missing') or iface in seen:
            continue
        seen.add(iface)
        s_row, live_row = saved.get(iface, {}), known.get(iface, {})
        gw = (_s(s_row.get('gateway')) if f.get('type') == 'static' else _s(f.get('gateway'))) or _s(f.get('gateway'))
        wanted = iface == target or (s_row.get('enabled', True) if s_row else f.get('type') in ('dhcp', 'pppoe'))
        working = (f.get('type') == 'pppoe' or bool(_ipv4(gw))) and \
            (not live_row or (live_row.get('up') and not live_row.get('client_off') and not live_row.get('port_off')))
        if iface == target and not working:
            raise SpeedError(f'{live_row.get("label") or iface} has no address from its modem right now — it cannot be the main line.')
        links.append({'interface': iface, 'type': f.get('type') or 'static', 'gateway': gw,
                      'label': _s(s_row.get('label')) or live_row.get('label') or _s(f.get('label')) or iface,
                      'speed': s_row.get('speed') or live_row.get('speed') or (20 if f.get('lte') else 50),
                      'check': _s(s_row.get('check')), 'enabled': bool(wanted and working)})
    for iface, row in saved.items():          # static lines of the design that detection does not list
        if iface not in seen and row.get('type') == 'static' and _ipv4(row.get('gateway')):
            links.append({**row, 'enabled': row.get('enabled', True) and iface in known and known[iface].get('up', True)})
    if not any(l['interface'] == target and l['enabled'] for l in links):
        raise SpeedError('That line is not one of this router’s internet lines.')
    used, todo = set(), []
    for l in links:                            # each working line keeps its own health-check address…
        if not l['enabled']:
            continue
        c = _s(l.get('check'))
        if _ipv4(c) and c not in used:
            used.add(c)
            l['check'] = c
        else:
            todo.append(l)
    for l in todo:                             # …and a line without one gets the next free address
        c = next((h for h, _ in wan.CHECK_HOSTS if h not in used), '')
        if not c:
            raise SpeedError('Every health-check address is already in use — too many lines for “Backup line”.')
        used.add(c)
        l['check'] = c
    rank = {i: n for n, i in enumerate(order or [])}
    old = {_s(l.get('interface')): n for n, l in enumerate(raw.get('links') or [])}
    links.sort(key=lambda l: (l['interface'] != target, not l['enabled'], rank.get(l['interface'], 50), old.get(l['interface'], 99)))
    on = [l for l in links if l['enabled']]
    cfg = {**raw, 'links': links, 'primary': target, 'health': True if len(on) > 1 else raw.get('health', True)}
    cfg['strategy'] = 'failover' if len(on) > 1 else 'single'
    return cfg


def _effects(router, line_list, cfg_now, target, verdict):
    label = next((l['label'] for l in line_list if l['interface'] == target), target)
    others = [l['label'] for l in line_list if l['interface'] != target and l['up'] and not l['missing']]
    strategy = (cfg_now or {}).get('strategy') or ''
    out = [f'All customers use {label}' + (f' ({_fmt(verdict["mbps"])} Mbit/s).' if verdict and verdict.get('mbps') else '.')]
    if others:
        out.append(f'If {label} stops answering, the router moves them to {" then ".join(others)} within seconds — and back '
                   f'when {label} answers again.')
    else:
        out.append('No other line is connected right now, so there is no backup yet.')
    if strategy in ('balance', 'ecmp'):
        out.append(f'Today your lines share the customers (“{wan.STRATEGIES[strategy]}”). After this, one line carries '
                   'everyone and the other waits as the backup.')
    elif strategy == 'split':
        out.append('The networks you sent to a specific line (“Split by network”) go back to the main line.')
    elif not strategy:
        out.append(f'First time: TapTap sets up “Backup line” on {router.name} (routes and health checks). The Internet lines '
                   'page shows every step and can undo it.')
    if lh.on_link(router):
        out.append('It travels through TapTap Link with a safety timer: the router takes it at its next check-ins and TapTap '
                   'confirms it once the router stays online.')
    else:
        out.append(f'Safety: if TapTap cannot reach {router.name} afterwards, the router undoes the change by itself within '
                   '5 minutes.')
    out.append('Customers on the old line may have to reload a page — their connections move.')
    return out


def preview(router, iface):
    rows = lh.quick_rows(router)
    try:
        setup = lh._setup(router)
        line_list = lh.lines(router, rows, setup)
        carrying, _ = carrier(rows, line_list, setup.config or {})
    finally:
        rows.close()
    v = judge(line_list, latest(router)).get(iface)
    if v is None:
        raise SpeedError('That line is not on the router any more.')
    label = next(l['label'] for l in line_list if l['interface'] == iface)
    already = design_main(setup.config) == iface and setup.status == 'active' and carrying in ('', iface)
    return {'ok': True, 'interface': iface, 'label': label, 'verdict': v, 'can': v['can_main'] and not already,
            'already': already, 'pending': setup.status == 'pending',
            'effects': _effects(router, line_list, setup.config, iface, v) if v['can_main'] else []}


def _remember(router, iface, label, mode, user, why):
    from .models_line_speed import LineChoice
    ch, _ = LineChoice.objects.get_or_create(router=router)
    now = timezone.now()
    who = (getattr(user, 'get_full_name', lambda: '')() or getattr(user, 'email', '') or getattr(user, 'username', '')) if user else 'TapTap (Automatic)'
    hist = list(ch.history or [])
    hist.append({'at': now.isoformat(), 'line': iface, 'label': label, 'mode': mode, 'by': who[:80], 'why': why[:200]})
    ch.history = hist[-20:]
    ch.line, ch.changed_at = iface, now
    if user is not None:
        ch.changed_by = user
    ch.save()
    return ch


def make_main(router, iface, user, mode='manual', why=''):
    """Apply "Backup line" with ``iface`` first. → (message, via_link)."""
    from . import views_wan
    from .wan_link import pending
    from .linkops import SnapshotService
    setup = lh._setup(router)
    if setup.status == 'pending' or pending(router):
        raise SpeedError('An Internet lines change is still on its way to the router — wait for it to finish (a minute or two).')
    try:
        rows = lh.open_rows(router, live=True)
    except lh.HubError as exc:
        raise SpeedError(str(exc))
    try:
        line_list = lh.lines_now(router, rows, setup) if rows.svc is not None else lh.lines(router, rows, setup)
        if rows.live:
            lh.remember_view(router, rows)
        facts = wan.detect(rows.svc if rows.live else SnapshotService(router))
    finally:
        rows.close()
    facts.pop('analysis', None)
    tests = latest(router)
    verdicts = judge(line_list, tests)
    v = verdicts.get(iface)
    if v is None:
        raise SpeedError('That line is not on the router any more.')
    if not v['can_main']:
        raise SpeedError(v['text'])
    label = next(l['label'] for l in line_list if l['interface'] == iface)
    order = sorted((i for i, x in verdicts.items() if x['mbps']), key=lambda i: -verdicts[i]['mbps'])
    cfg = main_config(setup, facts, iface, line_list, order if mode == 'auto' else None)
    out, _status = views_wan.apply_lines(router, setup, cfg, user, minutes=8 if lh.on_link(router) else 5, auto_confirm=True)
    if not out.get('success'):
        raise SpeedError(out.get('message') or 'The Internet lines change did not go through.')
    _remember(router, iface, label, mode, user, why or ('Chosen by hand' if mode == 'manual' else 'Fastest working line'))
    backups = [l['label'] for l in cfg['links'] if l['enabled'] and l['interface'] != iface]
    tail = f' {", ".join(backups)} take{"s" if len(backups) == 1 else ""} over if it fails.' if backups else ''
    if out.get('via_link'):
        msg = (f'{label} becomes the main line.{tail} Sent through TapTap Link with a safety timer — the router takes it at its '
               'next check-ins and TapTap confirms it once the router stays online.')
    elif out.get('auto_confirmed'):
        msg = f'{label} is now the main line.{tail} TapTap reached the router again and the lines answer, so it is confirmed.'
    else:
        msg = (f'{label} is set as the main line, but TapTap could not confirm it yet — the router undoes it by itself in 5 '
               'minutes unless you press “Keep” on the Internet lines page.')
    try:
        from .utils import log
        log(router.business, 'Internet Line Change', f'{router.name}: {label} is the main line ({"automatic" if mode == "auto" else "by hand"})',
            router=router)
    except Exception:
        pass
    return msg, bool(out.get('via_link'))


def set_mode(router, user, mode, iface='', retest=None):
    """manual + iface: make that line main now. auto: let TapTap keep the fastest working line main."""
    from .models_line_speed import LineChoice
    if mode not in ('manual', 'auto'):
        raise SpeedError('Choose “I choose” or “Automatic”.')
    ch, _ = LineChoice.objects.get_or_create(router=router)
    if retest is not None:
        try:
            r = int(retest)
        except (TypeError, ValueError):
            r = 0
        ch.retest_hours = r if r in RETEST_CHOICES else 0
    if mode == 'manual':
        ch.mode = 'manual'
        ch.save(update_fields=['mode', 'retest_hours'])
        if not iface:
            return 'TapTap no longer changes the main line by itself.', False
        return make_main(router, iface, user, 'manual')
    ch.mode, ch.last_note = 'auto', ''
    ch.save(update_fields=['mode', 'retest_hours', 'last_note'])
    msg, via = auto_router(router.pk, 'switched on', force=True, user=user)
    return 'Automatic is on: TapTap keeps the fastest working line as the main one. ' + (msg or ''), via


def auto_router(router_id, why='test', force=False, user=None):
    """Automatic: make the fastest working (tested) line main when it is clearly faster than the main one."""
    from .models import Router
    from .models_line_speed import LineChoice
    ch = LineChoice.objects.filter(router_id=router_id, mode='auto').select_related('router__business').first()
    if ch is None:
        return '', False
    now = timezone.now()
    if not force and ch.auto_checked_at and now - ch.auto_checked_at < AUTO_GAP and why != 'test':
        return '', False
    if not cache.add(f'tt:ls:auto:{router_id}', 1, 180):
        return '', False
    try:
        LineChoice.objects.filter(pk=ch.pk).update(auto_checked_at=now)
        router = Router.objects.select_related('business').get(pk=router_id)
        rows = lh.quick_rows(router)
        try:
            setup = lh._setup(router)
            line_list = lh.lines(router, rows, setup)
            carrying, _ = carrier(rows, line_list, setup.config or {})
        finally:
            rows.close()
        verdicts = judge(line_list, latest(router, now), now)
        ok = {i: v for i, v in verdicts.items() if v['can_main'] and v['mbps']}
        if not ok:
            note = ('No line is tested yet — test your lines and TapTap picks the fastest.' if not any(v['mbps'] for v in verdicts.values())
                    else 'No line is fast enough to be the main line — TapTap leaves the lines as they are.')
            LineChoice.objects.filter(pk=ch.pk).update(last_note=note[:300])
            return note, False
        best = max(ok, key=lambda i: ok[i]['mbps'])
        current = design_main(setup.config) or carrying
        cur = verdicts.get(current) or {}
        keep = current in ok and (cur.get('mbps') or 0) * AUTO_MARGIN >= ok[best]['mbps']
        labels = {l['interface']: l['label'] for l in line_list}
        if current == best or keep:
            note = f'{labels.get(current, current)} stays the main line ({_fmt(cur.get("mbps"))} Mbit/s) — checked {timezone.localtime(now):%H:%M}.'
            LineChoice.objects.filter(pk=ch.pk).update(last_note=note[:300])
            return note, False
        why_text = (f'{labels.get(best, best)} ({_fmt(ok[best]["mbps"])} Mbit/s) is faster than {labels.get(current, current or "the old main line")}'
                    + (f' ({_fmt(cur["mbps"])} Mbit/s)' if cur.get('mbps') else ''))
        try:
            msg, via = make_main(router, best, user, 'auto', why=why_text)
        except (SpeedError, lh.HubError) as exc:
            LineChoice.objects.filter(pk=ch.pk).update(last_note=f'Wanted {labels.get(best, best)} as main, but: {exc}'[:300])
            return str(exc), False
        LineChoice.objects.filter(pk=ch.pk).update(last_note=f'{timezone.localtime(now):%d %b %H:%M}: {why_text}, so it became the main line.'[:300])
        if why != 'switched on':
            _tell(router, f'{labels.get(best, best)} is now the main line', f'{router.name}: {why_text}. Automatic made it the main line.')
        return msg, via
    finally:
        cache.delete(f'tt:ls:auto:{router_id}')


def _tell(router, title, body):
    """A bell alert (it reaches the phones too) when Automatic changed the main line."""
    try:
        from .models_events import EventAlert
        EventAlert.objects.create(business=router.business, kind='line_main', level='info', title=title[:160], body=body[:400],
                                  link=f'/routers/{router.pk}/internet/', sound=False, desktop=True)
    except Exception:
        logger.exception('line speed alert')


def periodic():
    """Every few minutes (beat): Automatic routers whose lines are due for a fresh test get one; the others are
    looked at again (at most every 30 minutes)."""
    from .models_line_speed import LineChoice
    now = timezone.now()
    for ch in LineChoice.objects.filter(mode='auto').select_related('router__business')[:500]:
        router = ch.router
        try:
            due = False
            if ch.retest_hours:
                last = router.net_tests.filter(kind='wanspeed').order_by('-created_at').values_list('created_at', flat=True).first()
                due = not last or now - last >= timedelta(hours=ch.retest_hours)
            if due and router.status == 'Online':
                start(router, None, 'all')
            elif not ch.auto_checked_at or now - ch.auto_checked_at >= AUTO_GAP:
                background(auto_router, router.pk, 'periodic')
        except SpeedError as exc:
            logger.info('line auto %s: %s', router.pk, exc)
        except Exception:
            logger.exception('line auto %s', router.pk)


# ═══════════════════════════ web views ═══════════════════════════

def _json_safe(view_fn):
    @wraps(view_fn)
    def inner(request, *args, **kwargs):
        try:
            return view_fn(request, *args, **kwargs)
        except Http404:
            raise
        except (SpeedError, lh.HubError) as exc:
            return JsonResponse({'ok': False, 'message': str(exc)}, status=400)
        except Exception as exc:  # noqa: BLE001 — shown to the person, logged in full
            logger.exception('line speed view %s failed', view_fn.__name__)
            return JsonResponse({'ok': False, 'message': f'TapTap hit an error here ({type(exc).__name__}). The details are in the server log.'},
                                status=500)
    return inner


def _router(request, pk):
    r = request.user.business.routers.filter(pk=pk).first() if str(pk).isdigit() else None
    if r is None:
        raise Http404
    return r


def _body(request):
    import json
    try:
        return json.loads(request.body or b'{}')
    except ValueError:
        return {}


def act(router, user, data):
    """POST from the website or the phone: {action: test|main|auto|manual, ...}. → JSON dict."""
    action = _s(data.get('action'))
    if action == 'test':
        what = _s(data.get('what')) or ('line' if data.get('interface') else 'all')
        return {'ok': True, **start(router, user, what, _s(data.get('interface')))}
    if action == 'main':
        iface = _s(data.get('interface'))
        if not iface:
            raise SpeedError('Choose the line to make main.')
        msg, via = set_mode(router, user, 'manual', iface)
        return {'ok': True, 'message': msg, 'via_link': via}
    if action == 'auto':
        msg, via = set_mode(router, user, 'auto', retest=data.get('retest_hours'))
        return {'ok': True, 'message': msg, 'via_link': via}
    if action == 'manual':
        msg, via = set_mode(router, user, 'manual', retest=data.get('retest_hours'))
        return {'ok': True, 'message': msg, 'via_link': via}
    raise SpeedError('Unknown action.')


@login_required
@_json_safe
def speed_state(request, pk):
    router = _router(request, pk)
    if request.method == 'POST':
        return JsonResponse(act(router, request.user, _body(request)))
    if request.GET.get('ping'):                     # the page times this: your device → TapTap
        return JsonResponse({'ok': True, 'at': timezone.now().isoformat()})
    return JsonResponse(view(router, live=True))


@login_required
@require_GET
@_json_safe
def speed_live(request, pk):
    return JsonResponse(live(_router(request, pk)))


@login_required
@require_GET
@_json_safe
def speed_tests(request, pk):
    router = _router(request, pk)
    return JsonResponse({'ok': True, 'tests': poll(router, request.GET.get('ids', '').split(','))})


@login_required
@require_GET
@_json_safe
def speed_preview(request, pk):
    return JsonResponse(preview(_router(request, pk), _s(request.GET.get('interface'))))


BLOB = None


def line_blob(request):
    """Bytes the router downloads from TapTap for the TapTap ↔ router test (signed, short-lived link)."""
    global BLOB
    import os
    try:
        data = signing.loads(request.GET.get('t', ''), salt=BLOB_SALT, max_age=900)
        n = int(request.GET.get('n', '0'))
    except (signing.BadSignature, ValueError, TypeError):
        raise Http404
    if not 0 < n <= min(int(data.get('m') or 0), BLOB_MAX):
        raise Http404
    key = f'tt:ls:blob:{data.get("r")}'
    count = cache.get(key, 0)
    if count >= 12:
        raise Http404
    cache.set(key, count + 1, 600)
    if BLOB is None:
        BLOB = os.urandom(256 * 1024)

    def gen():
        left = n
        while left > 0:
            chunk = BLOB[:min(len(BLOB), left)]
            left -= len(chunk)
            yield chunk
    resp = StreamingHttpResponse(gen(), content_type='application/octet-stream')
    resp['Cache-Control'] = 'no-store'
    resp['Content-Length'] = str(n)
    return resp


URLS = [
    ('routers/<int:pk>/internet/speed/', speed_state, 'line_speed', 'network.manage'),
    ('routers/<int:pk>/internet/speed/live/', speed_live, 'line_speed_live', 'network.manage'),
    ('routers/<int:pk>/internet/speed/tests/', speed_tests, 'line_speed_tests', 'network.manage'),
    ('routers/<int:pk>/internet/speed/main/', speed_preview, 'line_speed_preview', 'network.manage'),
    ('api/agent/v1/lineblob', line_blob, 'line_speed_blob', None),
]
_INSTALLED = False


def install():
    """Called from CoreConfig.ready(): URLs and permissions."""
    global _INSTALLED
    if _INSTALLED:
        return
    from django.urls import path
    from . import permissions, urls
    from django.views.decorators.csrf import csrf_exempt
    names = {getattr(x, 'name', None) for x in urls.urlpatterns}
    for route, view_fn, name, perm in URLS:
        if perm:
            permissions.URL_PERMS[name] = perm
        if name not in names:
            urls.urlpatterns.append(path(route, csrf_exempt(view_fn) if perm is None else view_fn, name=name))
    _INSTALLED = True
