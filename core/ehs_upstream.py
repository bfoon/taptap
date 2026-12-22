"""EasyHotSpot boxes whose customers reach the internet through a MikroTik: that router's lines, read by the box.

A box can let customers on through a MikroTik it manages (the router connects people, the box answers their logins).
Their traffic then never uses the box's own uplink: it leaves through the MikroTik's lines — say its ether1 and
ether3, shared by load balancing set up on the box. TapTap only knew the box's side, so the box's internet pages
showed one line, "out of use", with every customer "not placed yet".

The box now reads that router once a minute and sends it in its TapTap Link heartbeat (``ups``, JSON; the box's
apps/mikrotik/services/upstream.py):

* ``tables`` — the router's own rows of the menus TapTap's line pages read (ports, DHCP / PPPoE clients, addresses,
  routes, line-sharing mangle rules, source NAT, interface lists, hotspot servers, routing tables), only the fields
  those pages use. Sent when they change, or every five minutes; TapTap keeps the last copy (``v`` tells them apart).
* ``rates`` — each line's speed now; ``people`` — every customer online: ``ip: [line, port, connections, how]``
  (``how``: "router" — read from the router's connections; "box" — a customer of the box's own hotspot, whose
  traffic leaves through the box's address on that router).
* ``balance`` — the load balancing set up on the box (method, weights, the address each line watches).

What TapTap does with it, for that box only (a fresh read, under five minutes old):

* **Gateway control room / Customers on lines** read the router's rows instead of the box's (core/line_hub.py), so
  the lines are the router's, with their real state and speed, the shares designed on the box, and every customer
  on the line and port they use.
* **Load balancing** everywhere it is described (Internet lines page, topology, traffic) is the router's
  (core/wan_analysis.current_load_balancing), and the traffic history counts the router's lines (core/traffic.py).
* **Changes** to those lines are made where they live — on the box (MikroTik › the router › Load balancing). TapTap
  says so instead of sending the box a change it cannot make.
"""
import datetime as _dt
import json
import logging
import time

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

KEY = 'tt:ehs:ups:{}'
LB_KEY = 'tt:ehs:ups:lb:{}:{}'
TTL = 3600
FRESH_S = 300
MAX_RAW = 500_000
PATHS = ('/interface', '/ip/dhcp-client', '/interface/pppoe-client', '/ip/address', '/ip/route', '/ip/firewall/mangle',
         '/ip/firewall/nat', '/interface/list', '/interface/list/member', '/ip/hotspot', '/routing/table', '/routing/rule')
ROWS_MAX = 400
METHOD = {'pcc': ('balance', 'Share the load'), 'failover': ('failover', 'Backup line'), 'ecmp': ('ecmp', 'Combine lines')}
CHANGE_HERE = ('These lines are {name}’s — the MikroTik that gives {box}’s customers the internet. {box} reads them '
               'for TapTap; change them where they live: on {box}, MikroTik › {name} › Load balancing.')


def _s(v):
    return str(v if v is not None else '').strip()


def _tables(raw):
    if not isinstance(raw, dict):
        return None
    out = {}
    for p in PATHS:
        rows = raw.get(p) or []
        if not isinstance(rows, list):
            continue
        out[p] = [{_s(k)[:40]: _s(v)[:200] for k, v in r.items()} for r in rows[:ROWS_MAX] if isinstance(r, dict)]
    return out


def note_heartbeat(router, data, now=None):
    """From core.agent.handle_poll: the box's ``ups``. → True when a read was taken."""
    raw = (data or {}).get('ups')
    if not raw or not isinstance(raw, str) or len(raw) > MAX_RAW:
        return False
    try:
        doc = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(doc, dict) or not doc.get('name'):
        return False
    key = KEY.format(router.pk)
    old = cache.get(key) or {}
    tables = _tables(doc.get('tables'))
    if tables is None:
        if old.get('v') != _s(doc.get('v')) or not old.get('tables'):
            tables = old.get('tables')          # older, but better than nothing: the next five minutes bring the new
            if not tables:
                return False
        else:
            tables = old['tables']
    people = {}
    for ip, p in (doc.get('people') or {}).items():
        if isinstance(p, list) and len(p) >= 4:
            people[_s(ip)[:45]] = [_s(p[0])[:40], _s(p[1])[:40], int(p[2] or 0) if str(p[2]).isdigit() else 0, _s(p[3])[:8]]
    rates = {}
    for name, r in (doc.get('rates') or {}).items():
        if isinstance(r, list) and len(r) == 2:
            rates[_s(name)[:40]] = {'rx_bps': int(r[0] or 0), 'tx_bps': int(r[1] or 0)}
    bal = doc.get('balance') if isinstance(doc.get('balance'), dict) else {}
    lines = [{'iface': _s(w.get('iface'))[:40], 'weight': max(1, min(int(w.get('weight') or 1), 10)),
              'check': _s(w.get('check'))[:45], 'gw': _s(w.get('gw'))[:45]}
             for w in (bal.get('lines') or []) if isinstance(w, dict) and w.get('iface')]
    cache.set(key, {
        'got': (now or timezone.now()).timestamp(), 'at': int(doc.get('at') or time.time()), 'v': _s(doc.get('v'))[:20],
        'name': _s(doc.get('name'))[:60], 'identity': _s(doc.get('identity'))[:80], 'version': _s(doc.get('version'))[:40],
        'board': _s(doc.get('board'))[:60], 'tables': tables, 'rates': rates, 'people': people,
        'lines': [_s(x)[:40] for x in (doc.get('lines') or [])][:20],
        'balance': {'method': _s(bal.get('method'))[:12], 'sticky': _s(bal.get('sticky'))[:20], 'lines': lines},
        'customers': int(doc.get('customers') or 0),
    }, TTL)
    return True


def doc_for(router, now=None):
    """The box's latest read of its customers' MikroTik, while it is fresh. None for any other router."""
    if router is None or not getattr(router, 'pk', None):
        return None
    d = cache.get(KEY.format(router.pk))
    if not d or not d.get('tables'):
        return None
    if (now or timezone.now()).timestamp() - d.get('got', 0) > FRESH_S:
        return None
    return d


class _Rates:
    """What line_hub asks the service for: each line's speed now."""

    def __init__(self, doc):
        self.doc = doc

    def live_traffic(self, names):
        names = set(names or [])
        return {k: v for k, v in (self.doc.get('rates') or {}).items() if not names or k in names}

    def close(self):
        pass


def rows_for(router):
    """line_hub Rows of the router that carries the box's customers, or None."""
    d = doc_for(router)
    if d is None:
        return None
    from .line_hub import DictRows
    rows = DictRows(d['tables'], f"{d['name']} · read by {router.name}")
    rows.svc = _Rates(d)
    rows.upstream = d
    return rows


def info(router, d=None):
    """For the pages: who the lines belong to."""
    d = d or doc_for(router)
    if d is None:
        return None
    m = METHOD.get(d['balance'].get('method') or '')
    return {'name': d['name'], 'box': router.name, 'identity': d.get('identity') or '', 'version': d.get('version') or '',
            'board': d.get('board') or '', 'at': _dt.datetime.fromtimestamp(d['at'], tz=_dt.timezone.utc).isoformat(),
            'strategy': m[0] if m else '', 'strategy_label': m[1] if m else '',
            'customers': d.get('customers', 0), 'message': CHANGE_HERE.format(name=d['name'], box=router.name)}


def shares(d):
    """{line: % of connections the load balancing on the box sends there}."""
    bal = d.get('balance') or {}
    lines = bal.get('lines') or []
    method = bal.get('method')
    if not lines:
        return {}
    if method == 'failover':
        return {w['iface']: (100 if i == 0 else 0) for i, w in enumerate(lines)}
    if method == 'ecmp':
        return {w['iface']: round(100 / len(lines)) for w in lines}
    tot = sum(w['weight'] for w in lines) or 1
    return {w['iface']: round(w['weight'] * 100 / tot) for w in lines}


def place(d, ip):
    """(line, port, how) of a customer online, from the box's read ('' when not seen)."""
    p = (d.get('people') or {}).get(ip)
    if not p:
        return '', '', ''
    return p[0], p[1], p[3]


def refuse(router):
    """A change for lines that live on the box's MikroTik: the message to show instead."""
    d = doc_for(router)
    return CHANGE_HERE.format(name=d['name'], box=router.name) if d else ''


def analysis(router):
    """The load-balancing analysis of the box's customers' MikroTik (cached per read of its tables), or None."""
    d = doc_for(router)
    if d is None:
        return None
    key = LB_KEY.format(router.pk, d.get('v') or '')
    hit = cache.get(key)
    if hit is not None:
        return hit
    from .mikrotik import redact
    from .routeros_analysis import analyze_wan
    t = d['tables']
    try:
        lb = redact(analyze_wan(
            routes=t.get('/ip/route', []), mangle=t.get('/ip/firewall/mangle', []), filter_rules=[], bonding=[],
            routing_tables=t.get('/routing/table', []), routing_rules=t.get('/routing/rule', []),
            addresses=t.get('/ip/address', []), dhcp_clients=t.get('/ip/dhcp-client', []),
            interfaces=t.get('/interface', []), hotspot_servers=t.get('/ip/hotspot', []), declared_wans=d.get('lines') or [],
            dns=[], arp=[], hints={w['check']: w['iface'] for w in d['balance'].get('lines', []) if w.get('check')}))
    except Exception:
        logger.exception('upstream analysis for %s', router)
        return None
    lb = dict(lb or {})
    lb['upstream'] = {'name': d['name'], 'box': router.name}
    if lb.get('description'):
        lb['description'] = f"{d['name']} (read by {router.name}): {lb['description']}"
    cache.set(key, lb, TTL)
    return lb


class DetectService:
    """What core.wan.detect reads, served from the box's read of its MikroTik (the Internet lines page's step 1)."""

    def __init__(self, router, d):
        self.router, self.d = router, d

    def _t(self, path):
        return [dict(r) for r in self.d['tables'].get(path, [])]

    def safe_get(self, path, **filters):
        rows = self._t(path)
        for k, v in filters.items():
            rows = [r for r in rows if _s(r.get(k.replace('_', '-'), r.get(k))) == _s(v)]
        return rows

    def ros_version(self):
        import re
        nums = [int(x) for x in re.findall(r'\d+', self.d.get('version') or '')[:3]]
        return tuple(nums + [0] * (3 - len(nums))) if nums else (7, 0, 0)

    def dhcp_clients(self):
        return self._t('/ip/dhcp-client')

    def addresses(self):
        return self._t('/ip/address')

    def interfaces(self):
        return self._t('/interface')

    def hotspot_servers(self):
        return self._t('/ip/hotspot')

    def analyze_load_balancing(self):
        return analysis(self.router) or {}

    def close(self):
        pass


def detect_service(router):
    d = doc_for(router)
    return DetectService(router, d) if d is not None else None


def interface_rows(router):
    """The router's interface rows with byte counters, and the time they were read (core/traffic.collect)."""
    d = doc_for(router)
    if d is None:
        return None, None
    return d['tables'].get('/interface', []), d['at']
