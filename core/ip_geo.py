"""Where an internet address is — for the EasyHotSpot fleet map (core/ehs_fleet.py).

Asked once per address (a box keeps its location until its address changes, or for 30 days), in this order:

1. a MaxMind GeoLite2 / GeoIP2 City file, if ``GEOIP_CITY_DB`` points at one and the ``maxminddb`` package is
   installed — offline, no limits, nobody else learns the addresses (recommended for production);
2. IPinfo, if ``IPINFO_TOKEN`` is set (city level needs a paid plan; the free Lite plan gives the country);
3. ipwho.is — no key, HTTPS, city level; free use is limited per day, which a fleet that is asked once per address
   stays far below (``IP_GEO_ONLINE=0`` turns online lookups off);
4. the offline country table (core/data/ipgeo, from the RIRs via ip-location-db, CC BY 4.0): the country's centre.

Private and carrier-grade NAT addresses have no place. Nothing here raises: a failed lookup returns None.
"""
import bisect
import functools
import ipaddress
import json
import logging
import os
import struct
import urllib.error
import urllib.parse
import urllib.request
import zlib
from array import array
from pathlib import Path

log = logging.getLogger('taptap.ipgeo')
DATA = Path(__file__).resolve().parent / 'data' / 'ipgeo'
TIMEOUT = 6
_PRIVATE = [ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '100.64.0.0/10',
                                                '169.254.0.0/16', '127.0.0.0/8', '0.0.0.0/8', '224.0.0.0/4')]


def public(ip):
    """The address, normalised, when it is a public one — '' otherwise."""
    try:
        a = ipaddress.ip_address(str(ip or '').strip())
    except ValueError:
        return ''
    if a.version == 4 and any(a in n for n in _PRIVATE):
        return ''
    if a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved:
        return ''
    return str(a)


def _get(url, params=None):
    """(status, JSON) — standard library only (TapTap has no requests package)."""
    if params:
        url += '?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'TapTap-fleet/1'})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, json.loads(r.read(65536) or b'{}')
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read(65536) or b'{}')
        except ValueError:
            return e.code, {}


def _place(lat, lng, city='', region='', country='', cc='', isp='', source=''):
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180) or (lat == 0 and lng == 0):
        return None
    return {'lat': round(lat, 4), 'lng': round(lng, 4), 'city': str(city or '')[:120], 'region': str(region or '')[:120],
            'country': str(country or '')[:80], 'cc': str(cc or '')[:2].upper(), 'isp': str(isp or '')[:160],
            'source': source}


# ─────────────────────────── providers ───────────────────────────
def _maxmind(ip):
    path = os.getenv('GEOIP_CITY_DB', '')
    if not path or not os.path.exists(path):
        return None
    try:
        import maxminddb
    except ImportError:
        log.info('GEOIP_CITY_DB is set but the maxminddb package is not installed')
        return None
    with maxminddb.open_database(path) as db:
        r = db.get(ip) or {}
    loc, city = r.get('location') or {}, (r.get('city') or {}).get('names', {}).get('en', '')
    sub = ((r.get('subdivisions') or [{}])[0].get('names') or {}).get('en', '')
    c = r.get('country') or {}
    return _place(loc.get('latitude'), loc.get('longitude'), city, sub, (c.get('names') or {}).get('en', ''),
                  c.get('iso_code', ''), '', 'maxmind')


def _ipinfo(ip):
    token = os.getenv('IPINFO_TOKEN', '')
    if not token:
        return None
    status, d = _get(f'https://api.ipinfo.io/lookup/{ip}', {'token': token})
    if status in (403, 404):                                   # the free Lite plan has no /lookup: country only
        status, d = _get(f'https://api.ipinfo.io/lite/{ip}', {'token': token})
        c = _country_point(d.get('country_code', '')) if status == 200 else None
        return dict(c, isp=str(d.get('as_name', ''))[:160], source='ipinfo') if c else None
    if status != 200:
        return None
    geo, as_ = d.get('geo') or d, d.get('as') or {}
    return _place(geo.get('latitude'), geo.get('longitude'), geo.get('city'), geo.get('region'), geo.get('country'),
                  geo.get('country_code'), as_.get('name', ''), 'ipinfo')


def _ipwho(ip):
    if os.getenv('IP_GEO_ONLINE', '1') != '1':
        return None
    status, d = _get(f'https://ipwho.is/{ip}')
    if status != 200 or not d.get('success', False):
        if d.get('message'):
            log.info('ipwho.is %s: %s', ip, d.get('message'))
        return None
    conn = d.get('connection') or {}
    return _place(d.get('latitude'), d.get('longitude'), d.get('city'), d.get('region'), d.get('country'),
                  d.get('country_code'), conn.get('isp') or conn.get('org') or '', 'ipwho')


PROVIDERS = (_maxmind, _ipinfo, _ipwho)


def locate(ip):
    """{lat, lng, city, region, country, cc, isp, source} or None."""
    ip = public(ip)
    if not ip:
        return None
    for fn in PROVIDERS:
        try:
            p = fn(ip)
        except (urllib.error.URLError, ValueError, OSError) as e:
            log.info('%s %s: %s', fn.__name__, ip, e)
            p = None
        except Exception:                                        # a provider's surprise never stops the next one
            log.exception('%s %s', fn.__name__, ip)
            p = None
        if p:
            return p
    return country_place(ip)


# ─────────────────────────── offline: country table ───────────────────────────
@functools.lru_cache(maxsize=1)
def _table():
    raw = (DATA / 'ipv4-country.bin').read_bytes()
    if not raw.startswith(b'EHSGEO1\n'):
        raise ValueError('not an EasyHotSpot country table')
    nl = raw.index(b'\n', 8)
    head = json.loads(raw[8:nl])
    body = zlib.decompress(raw[nl + 1:])
    n = head['n']
    deltas = struct.unpack(f'<{n}I', body[:4 * n])
    starts, s = array('I'), 0
    for d in deltas:
        s += d
        starts.append(s)
    return head, starts, body[4 * n:]


@functools.lru_cache(maxsize=1)
def _countries():
    return json.loads((DATA / 'countries.json').read_text())['countries']


def country_code(ip):
    try:
        a = ipaddress.ip_address(public(ip))
    except ValueError:
        return ''
    if a.version != 4:
        return ''
    try:
        head, starts, idx = _table()
    except (OSError, ValueError):
        return ''
    i = bisect.bisect_right(starts, int(a)) - 1
    k = idx[i] if i >= 0 else 0
    return head['codes'][k - 1] if k else ''


def _country_point(cc):
    c = _countries().get(str(cc or '').upper()) if cc else None
    if not c or c[1] is None:
        return None
    return _place(c[1], c[2], '', '', c[0], cc, '', 'country')


def country_place(ip):
    return _country_point(country_code(ip))


def flag(cc):
    if not cc or len(cc) != 2 or not cc.isalpha():
        return ''
    return ''.join(chr(0x1F1E6 + ord(ch) - 65) for ch in cc.upper())
