#!/usr/bin/env bash
# EasyHotSpot Link relay for TapTap — one-shot installer.
#
# Run as root inside the TapTap folder (the one with docker-compose.yml and .env):
#
#   cd /opt/taptap && bash install-link-relay.sh                 # phones use this server's public IP
#   cd /opt/taptap && bash install-link-relay.sh relay.example.com
#
# Options (passed on to tools/enable-link-relay.sh):
#   --ports 40000-40999   UDP range for phones          --kbps 20000   speed limit per phone (0 = none)
#   --no-start            only install files + .env      --no-firewall  leave ufw / firewalld alone
#
# What it does — safe to run again:
#   1. checks this is the TapTap folder and the EasyHotSpot appliance support is installed
#   2. backs up the files it touches to .link-relay-backup-<date>/
#   3. writes the relay files (core/ehs_relay.py, core/link_relay.py, the run_link_relay command,
#      the migration, tests, docker-compose.relay.yml, tools/enable-link-relay.sh, APPLY-link-relay.md)
#   4. adds the LinkRelayPair model, its import and the 3 API URLs (only if not there yet)
#   5. sets .env, opens the firewall, starts TapTap with the relay and checks it is listening
set -euo pipefail

ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗\033[0m %s\n' "$*"; exit 1; }

ROOT=$(pwd)
echo "EasyHotSpot Link relay installer — $ROOT"
[ -f docker-compose.yml ] && [ -f manage.py ] && [ -d core ] || die "run this inside the TapTap folder (e.g. cd /opt/taptap)"
[ -f .env ] || die ".env not found in $ROOT"
[ -f core/models_appliance.py ] && grep -q "class ApplianceClaim" core/models_appliance.py \
  || die "EasyHotSpot appliance support is missing: apply taptap-easyhotspot-appliances first"
command -v python3 >/dev/null || die "python3 is needed (apt install -y python3)"

STAMP=$(date +%Y%m%d-%H%M%S)
BK="$ROOT/.link-relay-backup-$STAMP"
mkdir -p "$BK"
for f in core/models.py core/models_appliance.py core/urls.py docker-compose.relay.yml core/ehs_relay.py core/link_relay.py; do
  [ -f "$f" ] && { mkdir -p "$BK/$(dirname "$f")"; cp -p "$f" "$BK/$f"; }
done
ok "backup: $(basename "$BK")/"

mkdir -p core/management/commands core/migrations core/tests tools
[ -f core/management/__init__.py ] || touch core/management/__init__.py
[ -f core/management/commands/__init__.py ] || touch core/management/commands/__init__.py
[ -f core/tests/__init__.py ] || touch core/tests/__init__.py

cat > 'core/ehs_relay.py' <<'EHS_FILE_CORE_EHS_RELAY_PY_END'
#!/usr/bin/env python3
"""
EasyHotSpot Link relay — lets a phone reach its EasyHotSpot box when neither has a public address
(carrier NAT, a 4G router, a hotel Wi-Fi…).

    python3 ehs_relay.py --secret <long random string> --public-host relay.example.com

What it does: for every paired phone it opens two UDP ports.  The phone's WireGuard sends to the first,
the box's WireGuard keeps the second open (keepalive every 25 s), and the relay copies packets across.
WireGuard is end-to-end encrypted between the phone and the box, so the relay only ever sees ciphertext:
it cannot read, change or inject traffic (a packet it altered would be dropped by WireGuard), and it
forwards nothing that is not shaped like WireGuard, so it cannot be abused as a general UDP reflector.

Control: the box asks for a port pair with a signed request (HMAC-SHA256 of the shared secret; the secret
never crosses the network), so plain HTTP is fine.  Several boxes / customers: --secrets-file with
"name secret" lines.  State (the port pairs) survives restarts, so phones keep their address.

Stdlib only, Python 3.9+.  Runs on any $5 VPS: open the control port (TCP, default 51831) and the
UDP range (default 40000-40999).
"""
import argparse
import asyncio
import hashlib
import hmac
import json
import logging
import os
import signal
import time

log = logging.getLogger("ehs-relay")
VERSION = "1.0"


# ======================================================================= forwarding
def looks_like_wireguard(data):
    """WireGuard messages: type 1-4, then three zero bytes; sizes are fixed for handshakes."""
    if len(data) < 32:
        return False
    t = data[0]
    if data[1:4] != b"\x00\x00\x00" or t not in (1, 2, 3, 4):
        return False
    return (t == 1 and len(data) == 148) or (t == 2 and len(data) == 92) or (t == 3 and len(data) == 64) or t == 4


class Bucket:
    def __init__(self, kbps):
        self.rate = kbps * 125.0                    # bytes per second
        self.tokens = self.rate
        self.at = time.monotonic()

    def take(self, n):
        if self.rate <= 0:
            return True
        now = time.monotonic()
        self.tokens = min(self.rate * 2, self.tokens + (now - self.at) * self.rate)
        self.at = now
        if self.tokens >= n:
            self.tokens -= n
            return True
        return False


class Pair:
    def __init__(self, key, phone_port, box_port, kbps=20000):
        self.key, self.phone_port, self.box_port = key, phone_port, box_port
        self.phone_addr = self.box_addr = None
        self.phone_t = self.box_t = None
        self.rx = self.tx = 0
        self.dropped = 0
        self.last = 0.0
        self.created = time.time()
        self.bucket = Bucket(kbps)

    def info(self):
        return {"key": self.key, "phone_port": self.phone_port, "box_port": self.box_port,
                "phone_seen": f"{self.phone_addr[0]}:{self.phone_addr[1]}" if self.phone_addr else "",
                "box_seen": f"{self.box_addr[0]}:{self.box_addr[1]}" if self.box_addr else "",
                "to_box": self.rx, "to_phone": self.tx, "dropped": self.dropped, "last": int(self.last)}


class _Side(asyncio.DatagramProtocol):
    def __init__(self, pair, side):
        self.pair, self.side = pair, side

    def datagram_received(self, data, addr):
        p = self.pair
        if not looks_like_wireguard(data) or not p.bucket.take(len(data)):
            p.dropped += 1
            return
        p.last = time.time()
        if self.side == "phone":
            p.phone_addr = addr
            if p.box_addr and p.box_t:
                p.box_t.sendto(data, p.box_addr)
                p.rx += len(data)
        else:
            p.box_addr = addr
            if p.phone_addr and p.phone_t:
                p.phone_t.sendto(data, p.phone_addr)
                p.tx += len(data)


class Relay:
    """Holds the port pairs.  Used by the standalone server below and by TapTap's run_link_relay."""

    def __init__(self, bind="0.0.0.0", ports=(40000, 40999), kbps=20000):
        self.bind, self.ports, self.kbps = bind, ports, kbps
        self.pairs = {}

    def used_ports(self):
        return {p for x in self.pairs.values() for p in (x.phone_port, x.box_port)}

    def free_pair(self):
        used = self.used_ports()
        lo, hi = self.ports
        for a in range(lo, hi, 2):
            if a not in used and a + 1 not in used:
                return a, a + 1
        raise RuntimeError("no free relay ports")

    async def ensure(self, key, phone_port=None, box_port=None):
        p = self.pairs.get(key)
        if p and (phone_port is None or (p.phone_port, p.box_port) == (phone_port, box_port)):
            return p
        if p:
            self.close(key)
        if phone_port is None:
            phone_port, box_port = self.free_pair()
        p = Pair(key, phone_port, box_port, self.kbps)
        loop = asyncio.get_running_loop()
        try:
            p.phone_t, _ = await loop.create_datagram_endpoint(lambda: _Side(p, "phone"), local_addr=(self.bind, phone_port))
            p.box_t, _ = await loop.create_datagram_endpoint(lambda: _Side(p, "box"), local_addr=(self.bind, box_port))
        except OSError:
            for t in (p.phone_t, p.box_t):
                if t:
                    t.close()
            raise
        self.pairs[key] = p
        log.info("pair %s: phone udp/%d ↔ box udp/%d", key, phone_port, box_port)
        return p

    def close(self, key):
        p = self.pairs.pop(key, None)
        if p:
            for t in (p.phone_t, p.box_t):
                if t:
                    t.close()

    async def sync(self, wanted):
        """wanted = {key: (phone_port, box_port)} — open what is missing, close what is gone."""
        for key in list(self.pairs):
            if key not in wanted:
                self.close(key)
        for key, (a, b) in wanted.items():
            try:
                await self.ensure(key, a, b)
            except OSError as exc:
                log.warning("pair %s ports %s/%s: %s", key, a, b, exc)


# ======================================================================= signed control API
def sign(secret, *parts):
    return hmac.new(secret.encode(), "|".join(str(p) for p in parts).encode(), hashlib.sha256).hexdigest()


class Server:
    def __init__(self, relay, secrets, public_host, state_file, max_pairs=500, idle_days=30):
        self.relay, self.secrets, self.public_host = relay, secrets, public_host
        self.state_file, self.max_pairs, self.idle_days = state_file, max_pairs, idle_days

    # ---- persistence
    def save(self):
        if not self.state_file:
            return
        data = {k: {"phone_port": p.phone_port, "box_port": p.box_port, "last": p.last, "created": p.created}
                for k, p in self.relay.pairs.items()}
        tmp = self.state_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.state_file)

    async def load(self):
        try:
            with open(self.state_file) as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            return
        for k, v in data.items():
            try:
                p = await self.relay.ensure(k, v["phone_port"], v["box_port"])
                p.last, p.created = v.get("last", 0), v.get("created", time.time())
            except (OSError, KeyError) as exc:
                log.warning("could not restore %s: %s", k, exc)

    # ---- requests
    def authorise(self, body):
        tenant, box, device, ts, sig = (body.get(k, "") for k in ("tenant", "box", "device", "ts", "sig"))
        secret = self.secrets.get(tenant or "default")
        if not secret:
            return None, "unknown tenant"
        try:
            if abs(time.time() - float(ts)) > 300:
                return None, "clock skew — check the box's time"
        except (TypeError, ValueError):
            return None, "bad timestamp"
        if not hmac.compare_digest(sign(secret, tenant or "default", box, device, ts), str(sig)):
            return None, "bad signature"
        if not (box and device) or len(box) > 64 or len(device) > 64:
            return None, "bad request"
        return f"{tenant or 'default'}:{box}:{device}", None

    async def handle(self, method, path, body):
        if path == "/v1/health":
            return 200, {"ok": True, "version": VERSION, "pairs": len(self.relay.pairs)}
        if method != "POST" or path not in ("/v1/alloc", "/v1/release", "/v1/status"):
            return 404, {"error": "not found"}
        key, err = self.authorise(body)
        if err:
            return 403, {"error": err}
        if path == "/v1/release":
            self.relay.close(key)
            self.save()
            return 200, {"released": True}
        if path == "/v1/status":
            p = self.relay.pairs.get(key)
            return 200, {"pair": p.info() if p else None}
        tenant = key.split(":", 1)[0]
        if key not in self.relay.pairs and sum(1 for k in self.relay.pairs if k.startswith(tenant + ":")) >= self.max_pairs:
            return 429, {"error": "too many phones for this tenant"}
        try:
            p = await self.relay.ensure(key)
        except (RuntimeError, OSError) as exc:
            return 503, {"error": str(exc)}
        p.last = p.last or time.time()
        self.save()
        return 200, {"host": self.public_host, "phone_port": p.phone_port, "box_port": p.box_port, **p.info()}

    async def http(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            lines = head.decode("latin-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            length = 0
            for l in lines[1:]:
                if l.lower().startswith("content-length:"):
                    length = min(int(l.split(":", 1)[1]), 8192)
            raw = await asyncio.wait_for(reader.readexactly(length), 10) if length else b""
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = {}
            code, out = await self.handle(method, path.split("?")[0], body if isinstance(body, dict) else {})
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ValueError, asyncio.LimitOverrunError):
            code, out = 400, {"error": "bad request"}
        data = json.dumps(out).encode()
        writer.write(f"HTTP/1.1 {code} {'OK' if code == 200 else 'Error'}\r\nContent-Type: application/json\r\n"
                     f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
        try:
            await writer.drain()
        finally:
            writer.close()

    async def janitor(self):
        while True:
            await asyncio.sleep(3600)
            cutoff = time.time() - self.idle_days * 86400
            for k, p in list(self.relay.pairs.items()):
                if max(p.last, p.created) < cutoff:
                    log.info("pair %s idle for %d days: closed", k, self.idle_days)
                    self.relay.close(k)
            self.save()


def load_secrets(a):
    out = {}
    if a.secret:
        out["default"] = a.secret
    if a.secrets_file:
        with open(a.secrets_file) as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and not line.startswith("#"):
                    out[parts[0]] = parts[1]
    if os.environ.get("EHS_RELAY_SECRET"):
        out["default"] = os.environ["EHS_RELAY_SECRET"]
    return out


async def amain(a):
    secrets = load_secrets(a)
    if not secrets:
        raise SystemExit("give --secret, --secrets-file or EHS_RELAY_SECRET")
    lo, hi = (int(x) for x in a.ports.split("-"))
    relay = Relay(a.bind, (lo, hi), a.kbps)
    srv = Server(relay, secrets, a.public_host, a.state, a.max_pairs, a.idle_days)
    await srv.load()
    server = await asyncio.start_server(srv.http, a.bind, a.control_port)
    asyncio.create_task(srv.janitor())
    log.info("EasyHotSpot relay %s — control tcp/%d, phones udp/%s, %d pair(s) restored, public host %s",
             VERSION, a.control_port, a.ports, len(relay.pairs), a.public_host)
    stop = asyncio.Event()
    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(s, stop.set)
        except NotImplementedError:
            pass
    async with server:
        await stop.wait()
    srv.save()


def main(argv=None):
    ap = argparse.ArgumentParser(description="EasyHotSpot Link relay (WireGuard-only UDP relay)")
    ap.add_argument("--secret", help="shared secret (also in the box: System → Phone app → Relay)")
    ap.add_argument("--secrets-file", help='several boxes / customers: lines of "name secret"')
    ap.add_argument("--public-host", required=True, help="the address phones and boxes use for this relay")
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--control-port", type=int, default=51831)
    ap.add_argument("--ports", default="40000-40999", help="UDP range for port pairs")
    ap.add_argument("--kbps", type=int, default=20000, help="speed limit per phone (0 = none)")
    ap.add_argument("--max-pairs", type=int, default=500, help="phones per tenant")
    ap.add_argument("--idle-days", type=int, default=30)
    ap.add_argument("--state", default=os.environ.get("EHS_RELAY_STATE", "/var/lib/ehs-relay/pairs.json"))
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    os.makedirs(os.path.dirname(a.state) or ".", exist_ok=True)
    asyncio.run(amain(a))


if __name__ == "__main__":
    main()
EHS_FILE_CORE_EHS_RELAY_PY_END
cat > 'core/link_relay.py' <<'EHS_FILE_CORE_LINK_RELAY_PY_END'
"""EasyHotSpot Link relay on TapTap.

EasyHotSpot boxes connected to TapTap ask here for a UDP port pair for each paired phone (their TapTap
token is the credential — nothing else to set up). `manage.py run_link_relay` (docker-compose.relay.yml)
opens the ports and copies WireGuard packets between the phone and the box. WireGuard is end to end, so
TapTap never sees what the phone and the box say to each other.

    POST /api/appliance/v1/link-relay/alloc     {"device": "phone-…"}   Authorization: Bearer ttl_…
    POST /api/appliance/v1/link-relay/release   {"device": "phone-…"}
    POST /api/appliance/v1/link-relay/health
"""
import os
import re

from django.db import IntegrityError, transaction

from . import agent as link
from .appliance import Refused, _api, _body
from .models import LinkRelayPair

MAX_PER_ROUTER = 50


def enabled():
    return os.getenv('TAPTAP_RELAY_ENABLED', '0') == '1'


def public_host():
    return os.getenv('TAPTAP_RELAY_HOST') or os.getenv('TAPTAP_WG_ENDPOINT', '')


def port_range():
    lo, _, hi = os.getenv('TAPTAP_RELAY_PORTS', '40000-40999').partition('-')
    return int(lo), int(hi)


def _agent(request):
    auth = request.META.get('HTTP_AUTHORIZATION', '')
    token = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
    agent = link.agent_for_token(token)
    if not agent:
        raise Refused(401, 'This appliance is not connected to TapTap (token unknown or revoked).', 'bad_token')
    if not enabled() or not public_host():
        raise Refused(503, 'The TapTap relay is not switched on on this server.', 'relay_off')
    return agent


def _device(data):
    d = str(data.get('device') or '')
    if not re.match(r'^[A-Za-z0-9_.:-]{1,64}$', d):
        raise Refused(400, 'device missing', 'bad_device')
    return d


def allocate(router, device):
    pair = LinkRelayPair.objects.filter(router=router, device=device).first()
    if pair:
        pair.save(update_fields=['refreshed_at'])
        return pair
    if LinkRelayPair.objects.filter(router=router).count() >= MAX_PER_ROUTER:
        raise Refused(429, 'Too many phones for this appliance.', 'too_many')
    lo, hi = port_range()
    for _ in range(3):
        used = set(LinkRelayPair.objects.values_list('phone_port', flat=True)) | \
            set(LinkRelayPair.objects.values_list('box_port', flat=True))
        a = next((p for p in range(lo, hi, 2) if p not in used and p + 1 not in used), None)
        if a is None:
            raise Refused(503, 'The relay is full.', 'full')
        try:
            with transaction.atomic():
                return LinkRelayPair.objects.create(router=router, device=device, phone_port=a, box_port=a + 1)
        except IntegrityError:          # two boxes asked at the same moment: try the next pair
            continue
    raise Refused(503, 'Try again.', 'busy')


@_api
def api_alloc(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    agent = _agent(request)
    p = allocate(agent.router, _device(_body(request)))
    return {'host': public_host(), 'phone_port': p.phone_port, 'box_port': p.box_port}


@_api
def api_release(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    agent = _agent(request)
    n, _ = LinkRelayPair.objects.filter(router=agent.router, device=_device(_body(request))).delete()
    return {'released': bool(n)}


@_api
def api_health(request):
    agent = _agent(request)
    return {'ok': True, 'host': public_host(), 'pairs': LinkRelayPair.objects.filter(router=agent.router).count()}
EHS_FILE_CORE_LINK_RELAY_PY_END
cat > 'core/management/commands/run_link_relay.py' <<'EHS_FILE_CORE_MANAGEMENT_COMMANDS_RUN_LINK_RELAY_PY_END'
"""Runs the EasyHotSpot Link relay: keeps one UDP port pair open per LinkRelayPair row (core/link_relay.py).

    docker compose -f docker-compose.yml -f docker-compose.relay.yml up -d --build
"""
import asyncio
import logging
import os

from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from core.ehs_relay import Relay
from core.link_relay import enabled, port_range
from core.models import LinkRelayPair

log = logging.getLogger('taptap.relay')


def _wanted():
    close_old_connections()
    return {str(p.pk): (p.phone_port, p.box_port) for p in LinkRelayPair.objects.all()}


def _save_stats(stats):
    close_old_connections()
    now = timezone.now()
    for pk, (rx, tx, last) in stats.items():
        LinkRelayPair.objects.filter(pk=pk).update(bytes_to_box=rx, bytes_to_phone=tx,
                                                  **({'last_traffic_at': now} if last else {}))


class Command(BaseCommand):
    help = 'Run the EasyHotSpot Link relay (phone ↔ box WireGuard packets).'

    def handle(self, *args, **opts):
        if not enabled():
            self.stdout.write(self.style.WARNING('TAPTAP_RELAY_ENABLED is off. Set it to 1 in the relay deployment.'))
            return
        kbps = int(os.getenv('TAPTAP_RELAY_KBPS', '20000'))
        self.stdout.write(self.style.SUCCESS(f'TapTap Link relay on UDP {"-".join(map(str, port_range()))}'))
        asyncio.run(self.loop(kbps))

    async def loop(self, kbps):
        relay = Relay(os.getenv('TAPTAP_RELAY_BIND', '0.0.0.0'), port_range(), kbps)
        seen = {}
        while True:
            try:
                await relay.sync(await sync_to_async(_wanted)())
                stats = {}
                for key, p in relay.pairs.items():
                    moved = (p.rx, p.tx) != seen.get(key)
                    seen[key] = (p.rx, p.tx)
                    stats[key] = (p.rx, p.tx, moved)
                await sync_to_async(_save_stats)(stats)
            except Exception:                         # the relay must keep running
                log.exception('relay pass failed')
            await asyncio.sleep(5)
EHS_FILE_CORE_MANAGEMENT_COMMANDS_RUN_LINK_RELAY_PY_END
cat > 'core/tests/test_link_relay.py' <<'EHS_FILE_CORE_TESTS_TEST_LINK_RELAY_PY_END'
"""EasyHotSpot Link relay on TapTap: boxes get stable UDP port pairs with their TapTap token."""
import asyncio
import json
import os
import struct
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from core import agent as link
from core.ehs_relay import Relay
from core.models import Business, Router, LinkRelayPair

ENV = {'TAPTAP_RELAY_ENABLED': '1', 'TAPTAP_RELAY_HOST': 'relay.taptap.test', 'TAPTAP_RELAY_PORTS': '41000-41010'}


@mock.patch.dict(os.environ, ENV)
class LinkRelayTests(TestCase):
    def setUp(self):
        u = User.objects.create_user('awa@example.com', 'awa@example.com', 'S3cure-pass!')
        biz = Business.objects.create(user=u, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=biz, name='Box', ip_address='0.0.0.0')
        self.token, _ = link.new_token(self.router)

    def post(self, path, data, token=None):
        return self.client.post('/api/appliance/v1/link-relay/' + path, json.dumps(data), content_type='application/json',
                                HTTP_AUTHORIZATION=f'Bearer {token or self.token}')

    def test_alloc_is_stable_and_needs_the_token(self):
        self.assertEqual(self.post('alloc', {'device': 'phone-1'}, token='ttl_wrong').status_code, 401)
        a = self.post('alloc', {'device': 'phone-1'}).json()
        self.assertEqual((a['host'], a['phone_port'], a['box_port']), ('relay.taptap.test', 41000, 41001))
        self.assertEqual(self.post('alloc', {'device': 'phone-1'}).json()['phone_port'], 41000)
        self.assertEqual(self.post('alloc', {'device': 'phone-2'}).json()['phone_port'], 41002)
        self.assertEqual(self.post('health', {}).json()['pairs'], 2)
        self.assertTrue(self.post('release', {'device': 'phone-1'}).json()['released'])
        self.assertEqual(LinkRelayPair.objects.count(), 1)

    def test_off_unless_enabled(self):
        with mock.patch.dict(os.environ, {'TAPTAP_RELAY_ENABLED': '0'}):
            self.assertEqual(self.post('alloc', {'device': 'phone-1'}).status_code, 503)

    def test_relay_copies_only_wireguard(self):
        hs = struct.pack('<I', 1) + b'\x11' * 144

        async def run():
            relay = Relay('127.0.0.1', (41100, 41110))
            await relay.sync({'1': (41100, 41101)})
            loop = asyncio.get_running_loop()
            got = []

            class P(asyncio.DatagramProtocol):
                def datagram_received(self, d, a):
                    got.append(d)
            box, _ = await loop.create_datagram_endpoint(P, local_addr=('127.0.0.1', 0))
            phone, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=('127.0.0.1', 0))
            box.sendto(struct.pack('<I', 4) + b'\0' * 28, ('127.0.0.1', 41101))
            await asyncio.sleep(0.05)
            phone.sendto(b'not wireguard' * 20, ('127.0.0.1', 41100))
            phone.sendto(hs, ('127.0.0.1', 41100))
            await asyncio.sleep(0.1)
            self.assertEqual(got, [hs])
            box.close()
            phone.close()
            await relay.sync({})
            self.assertEqual(relay.pairs, {})
        asyncio.run(run())
EHS_FILE_CORE_TESTS_TEST_LINK_RELAY_PY_END
cat > 'docker-compose.relay.yml' <<'EHS_FILE_DOCKER_COMPOSE_RELAY_YML_END'
# EasyHotSpot Link relay on TapTap: lets the EasyHotSpot phone app reach boxes behind carrier NAT.
# Start with (together with the tunnel overlay if you use it):
#   docker compose -f docker-compose.yml -f docker-compose.relay.yml up -d --build
#
# Required in .env:
#   TAPTAP_RELAY_ENABLED=1
#   TAPTAP_RELAY_HOST=<public IP or UNPROXIED DNS name of this server>   (falls back to TAPTAP_WG_ENDPOINT)
# Optional: TAPTAP_RELAY_PORTS=40000-40999   TAPTAP_RELAY_KBPS=20000 (per phone, 0 = no limit)
# Open UDP ${TAPTAP_RELAY_PORTS:-40000-40999} in any cloud firewall / security group.
# The web container must see TAPTAP_RELAY_ENABLED and TAPTAP_RELAY_HOST too (it hands out the ports).

x-relay-env: &relay-env
  TAPTAP_RELAY_ENABLED: "${TAPTAP_RELAY_ENABLED:-1}"
  TAPTAP_RELAY_HOST: "${TAPTAP_RELAY_HOST:-}"
  TAPTAP_RELAY_PORTS: "${TAPTAP_RELAY_PORTS:-40000-40999}"

services:
  db:
    ports:
      - "127.0.0.1:${TAPTAP_TUNNEL_DB_PORT:-5433}:5432"

  web:
    environment: *relay-env

  link-relay:
    build:
      context: .
      dockerfile: Dockerfile
    restart: unless-stopped
    mem_limit: ${RELAY_MEM_LIMIT:-192m}
    env_file: .env
    environment:
      <<: *relay-env
      POSTGRES_HOST: "127.0.0.1"
      POSTGRES_PORT: "${TAPTAP_TUNNEL_DB_PORT:-5433}"
    network_mode: host
    depends_on:
      db:
        condition: service_healthy
    entrypoint:
      - sh
      - -c
      - >
        until python manage.py migrate --check >/dev/null 2>&1;
        do echo 'relay: waiting for database migrations...'; sleep 5; done;
        exec python manage.py run_link_relay
EHS_FILE_DOCKER_COMPOSE_RELAY_YML_END
cat > 'tools/enable-link-relay.sh' <<'EHS_FILE_TOOLS_ENABLE_LINK_RELAY_SH_END'
#!/usr/bin/env bash
# Turns on the EasyHotSpot Link relay on this TapTap server (see APPLY-link-relay.md).
#
#   sudo bash tools/enable-link-relay.sh                    # finds this server's public IP by itself
#   sudo bash tools/enable-link-relay.sh relay.example.com  # or give the IP / DNS name phones should use
#
# Options:
#   --ports 40000-40999   UDP range for phones (default 40000-40999)
#   --kbps 20000          speed limit per phone in kbit/s (0 = none; default 20000)
#   --no-start            only write .env (and the firewall), don't restart the containers
#   --no-firewall         don't touch ufw / firewalld
#
# What it does:
#   1. backs up .env, then sets TAPTAP_RELAY_ENABLED=1, TAPTAP_RELAY_HOST, TAPTAP_RELAY_PORTS, TAPTAP_RELAY_KBPS
#      (existing lines are updated, nothing else in .env changes; safe to run again)
#   2. opens the UDP range in ufw or firewalld when one is active
#   3. starts TapTap with the relay overlay (and the tunnel overlay when this server uses the tunnel);
#      the web container runs the database migration by itself
#   4. checks the relay is listening
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$(pwd)
ENV_FILE="$ROOT/.env"

HOST=""
PORTS="40000-40999"
KBPS="20000"
START=1
FIREWALL=1
while [ $# -gt 0 ]; do
  case "$1" in
    --ports) PORTS="${2:?--ports needs a range like 40000-40999}"; shift 2 ;;
    --kbps) KBPS="${2:?--kbps needs a number}"; shift 2 ;;
    --no-start) START=0; shift ;;
    --no-firewall) FIREWALL=0; shift ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    -*) echo "Unknown option $1 (see --help)"; exit 1 ;;
    *) HOST="$1"; shift ;;
  esac
done

ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗\033[0m %s\n' "$*"; exit 1; }

echo "EasyHotSpot Link relay — $ROOT"

[ -f "$ENV_FILE" ] || die ".env not found in $ROOT (run this from the TapTap folder)"
[ -f "$ROOT/docker-compose.relay.yml" ] || die "docker-compose.relay.yml missing: unzip taptap-link-relay.zip here first"
[[ "$PORTS" =~ ^([0-9]{4,5})-([0-9]{4,5})$ ]] || die "--ports must look like 40000-40999"
LO=${BASH_REMATCH[1]}; HI=${BASH_REMATCH[2]}
{ [ "$LO" -ge 1024 ] && [ "$HI" -le 65535 ] && [ "$LO" -lt "$HI" ]; } || die "--ports: use a range between 1024 and 65535"
[ $(( (HI - LO + 1) % 2 )) -eq 0 ] || warn "odd number of ports: the last one stays unused (each phone takes 2)"
[[ "$KBPS" =~ ^[0-9]+$ ]] || die "--kbps must be a number"

env_get() { grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- | tr -d '"'"'"'\r' || true; }

# ── 1. which address phones use
public_ip() {
  local ip=""
  for u in https://api.ipify.org https://ifconfig.me https://icanhazip.com; do
    ip=$(curl -4 -fsS --max-time 6 "$u" 2>/dev/null | tr -d '[:space:]') || true
    [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] && { echo "$ip"; return; }
  done
}
MY_IP=$(public_ip || true)

if [ -z "$HOST" ]; then
  HOST=$(env_get TAPTAP_RELAY_HOST)
  [ -n "$HOST" ] || HOST=$(env_get TAPTAP_WG_ENDPOINT | sed -E 's/:[0-9]+$//')
  [ -n "$HOST" ] || HOST="$MY_IP"
fi
[ -n "$HOST" ] || die "could not find this server's public IP: run again with it, e.g. bash $0 203.0.113.10"
HOST=${HOST#http://}; HOST=${HOST#https://}; HOST=${HOST%%/*}; HOST=${HOST%%:*}

# a DNS name behind Cloudflare's orange cloud (or any proxy) can't carry UDP: phones would never get through
if ! [[ "$HOST" =~ ^[0-9.]+$ ]]; then
  RESOLVED=$(getent ahostsv4 "$HOST" 2>/dev/null | awk 'NR==1{print $1}' || true)
  if [ -z "$RESOLVED" ]; then
    warn "$HOST does not resolve yet — phones need it to point at this server"
  elif [ -n "$MY_IP" ] && [ "$RESOLVED" != "$MY_IP" ]; then
    warn "$HOST points to $RESOLVED, but this server is $MY_IP."
    warn "If it is behind Cloudflare's proxy (orange cloud), use a grey-cloud name or the IP: UDP can't pass the proxy."
  elif [ -n "$MY_IP" ]; then
    ok "$HOST points to this server ($RESOLVED)"
  else
    ok "$HOST resolves to $RESOLVED (could not look up this server's own public IP to compare)"
  fi
fi

# ── 2. .env
BACKUP="$ENV_FILE.bak-$(date +%Y%m%d-%H%M%S)"
cp -p "$ENV_FILE" "$BACKUP"

env_set() {  # update KEY=… in place, or add it at the end; keeps the file's owner and mode
  local tmp
  tmp=$(mktemp)
  awk -v k="$1" -v v="$2" '
    BEGIN { done = 0 }
    $0 ~ "^[[:space:]]*(export[[:space:]]+)?" k "=" { if (!done) print k "=" v; done = 1; next }
    { print }
    END { if (!done) print k "=" v }
  ' "$ENV_FILE" > "$tmp"
  cat "$tmp" > "$ENV_FILE"
  rm -f "$tmp"
}

# a final newline, so an added line never sticks to the last one
[ -z "$(tail -c1 "$ENV_FILE")" ] || echo >> "$ENV_FILE"
grep -q "EasyHotSpot Link relay" "$ENV_FILE" || printf '\n# EasyHotSpot Link relay (tools/enable-link-relay.sh)\n' >> "$ENV_FILE"
env_set TAPTAP_RELAY_ENABLED 1
env_set TAPTAP_RELAY_HOST "$HOST"
env_set TAPTAP_RELAY_PORTS "$PORTS"
env_set TAPTAP_RELAY_KBPS "$KBPS"
ok ".env: TAPTAP_RELAY_ENABLED=1, TAPTAP_RELAY_HOST=$HOST, TAPTAP_RELAY_PORTS=$PORTS, TAPTAP_RELAY_KBPS=$KBPS"
ok "backup of the old .env: $(basename "$BACKUP")"

# ── 3. firewall on this machine
if [ "$FIREWALL" = 1 ]; then
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep "Status: active" >/dev/null; then
    ufw allow "$LO:$HI/udp" comment 'EasyHotSpot Link relay' >/dev/null && ok "ufw: UDP $LO-$HI open"
  elif command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    firewall-cmd --permanent --add-port="$LO-$HI/udp" >/dev/null && firewall-cmd --reload >/dev/null \
      && ok "firewalld: UDP $LO-$HI open"
  else
    ok "no local firewall active (ufw / firewalld)"
  fi
fi

# ── 4. start
if [ "$START" = 1 ]; then
  if docker compose version >/dev/null 2>&1; then DC=(docker compose)
  elif command -v docker-compose >/dev/null 2>&1; then DC=(docker-compose)
  else die "docker compose not found (or run with --no-start)"; fi

  FILES=(-f docker-compose.yml)
  # keep the tunnel overlay if this server uses TapTap Tunnel
  if [ -f docker-compose.tunnel.yml ] && { [ -n "$(env_get TAPTAP_WG_ENDPOINT)" ] || docker ps --format '{{.Names}}' | grep -- '-tunnel-' >/dev/null; }; then
    FILES+=(-f docker-compose.tunnel.yml)
  fi
  FILES+=(-f docker-compose.relay.yml)
  echo "  … ${DC[*]} ${FILES[*]} up -d --build   (a few minutes)"
  "${DC[@]}" "${FILES[@]}" up -d --build
  ok "containers started"

  # the relay waits for the web container's migration, then opens its ports
  printf '  … waiting for the relay'
  READY=0
  for _ in $(seq 1 60); do
    if "${DC[@]}" "${FILES[@]}" logs --tail 50 link-relay 2>/dev/null | grep "TapTap Link relay on UDP" >/dev/null; then READY=1; break; fi
    printf '.'; sleep 3
  done
  echo
  if [ "$READY" = 1 ]; then
    ok "relay running on UDP $LO-$HI"
    PAIRS=$(ss -lun 2>/dev/null | awk -v lo="$LO" -v hi="$HI" '{n=split($4,a,":"); p=a[n]} p>=lo && p<=hi' | wc -l || true)
    ok "$PAIRS UDP port(s) open for phones now (2 per paired phone; 0 is normal before the first pairing)"
  else
    warn "the relay did not report ready in 3 minutes. Look at: ${DC[*]} ${FILES[*]} logs link-relay"
  fi
fi

cat <<EOF

Done. Still to do:
  • Cloud firewall / security group (AWS, Hetzner, DigitalOcean…): allow UDP $LO-$HI from anywhere.
    This machine's own firewall is handled above; the provider's is not.
  • On each EasyHotSpot box: System → Phone app & tunnel → Relay: "TapTap Network relay" → Save,
    then pair the phone again (Pair a phone → scan) so it learns the relay path.
EOF
EHS_FILE_TOOLS_ENABLE_LINK_RELAY_SH_END
cat > 'APPLY-link-relay.md' <<'EHS_FILE_APPLY_LINK_RELAY_MD_END'
# EasyHotSpot Link relay on TapTap

Lets the EasyHotSpot phone app reach EasyHotSpot boxes that sit behind carrier NAT. Boxes connected to
TapTap use their TapTap token; nothing else is set up on the box (System → Phone app & tunnel →
Relay: TapTap Network relay).

The relay copies WireGuard packets between the phone and the box and cannot read them. It forwards only
packets shaped like WireGuard, and it limits speed per phone.

## Apply — one command

```
sudo bash tools/enable-link-relay.sh            # or: … enable-link-relay.sh relay.example.com
```

It backs up `.env` and sets the relay lines in it, opens UDP 40000-40999 in ufw / firewalld, starts TapTap
with the relay (and the tunnel overlay if you use it), and checks the relay is listening. You still open
the UDP range in your cloud provider's firewall. Options: `--ports`, `--kbps`, `--no-start`, `--no-firewall`.

## Apply — by hand

1. `python manage.py migrate` (adds `core_linkrelaypair`).
2. In `.env`:
   ```
   TAPTAP_RELAY_ENABLED=1
   TAPTAP_RELAY_HOST=<public IP or UNPROXIED DNS name of this server>
   # optional: TAPTAP_RELAY_PORTS=40000-40999  TAPTAP_RELAY_KBPS=20000
   ```
3. Start: `docker compose -f docker-compose.yml -f docker-compose.relay.yml up -d --build`
   (add `-f docker-compose.tunnel.yml` too if you use the tunnel).
4. Open **UDP 40000-40999** in the cloud firewall.

## API (box → TapTap, `Authorization: Bearer ttl_…`)

- `POST /api/appliance/v1/link-relay/alloc` with `{"device": "phone-…"}` → `{host, phone_port, box_port}` (the ports stay the same for a phone)
- `POST /api/appliance/v1/link-relay/release` with `{"device": …}`
- `POST /api/appliance/v1/link-relay/health`

Tests: `core/tests/test_link_relay.py`. `core/ehs_relay.py` is the same file as `relay/ehs_relay.py` in
EasyHotSpot; keep the two in step.
EHS_FILE_APPLY_LINK_RELAY_MD_END
chmod +x core/ehs_relay.py tools/enable-link-relay.sh
ok "relay files written"

# ── the migration: numbered after this server's newest one
MIG_BODY=$(cat <<'EHS_MIGRATION_END'
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "__DEPENDS_ON__"),
    ]

    operations = [
        migrations.CreateModel(
            name="LinkRelayPair",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("device", models.CharField(help_text="The box's name for the phone (phone-<id>)", max_length=64)),
                ("phone_port", models.PositiveIntegerField(unique=True)),
                ("box_port", models.PositiveIntegerField(unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("refreshed_at", models.DateTimeField(auto_now=True)),
                ("last_traffic_at", models.DateTimeField(blank=True, null=True)),
                ("bytes_to_box", models.BigIntegerField(default=0)),
                ("bytes_to_phone", models.BigIntegerField(default=0)),
                ("router", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="link_relay_pairs",
                                             to="core.router")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=("router", "device"), name="one_relay_pair_per_phone")]},
        ),
    ]
EHS_MIGRATION_END
)
EXISTING=$(ls core/migrations/ | grep -E '^[0-9]{4}_link_relay_pair\.py$' || true)
if [ -n "$EXISTING" ]; then
  ok "migration already there: $EXISTING"
else
  LATEST=$(ls core/migrations/ | grep -E '^[0-9]{4}_.*\.py$' | sort | tail -1)
  [ -n "$LATEST" ] || die "no migrations found in core/migrations"
  NUM=$(printf '%04d' $((10#${LATEST:0:4} + 1)))
  printf '%s\n' "${MIG_BODY/__DEPENDS_ON__/${LATEST%.py}}" > "core/migrations/${NUM}_link_relay_pair.py"
  ok "migration core/migrations/${NUM}_link_relay_pair.py (after ${LATEST%.py})"
fi

# ── model, import, URLs (each only once)
python3 - <<'EHS_PATCH_END'
import re, sys
from pathlib import Path

def done(msg):
    print(f"  \033[32m✓\033[0m {msg}")

# 1. the model
p = Path("core/models_appliance.py"); s = p.read_text()
if "class LinkRelayPair" not in s:
    s = s.rstrip("\n") + '''


class LinkRelayPair(models.Model):
    """EasyHotSpot Link relay: one UDP port pair per phone paired with an appliance (core/link_relay.py).

    The relay process (manage.py run_link_relay) opens the ports; it only copies WireGuard packets between
    the phone and the box and cannot read them."""
    router = models.ForeignKey('core.Router', on_delete=models.CASCADE, related_name='link_relay_pairs')
    device = models.CharField(max_length=64, help_text="The box's name for the phone (phone-<id>)")
    phone_port = models.PositiveIntegerField(unique=True)
    box_port = models.PositiveIntegerField(unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    refreshed_at = models.DateTimeField(auto_now=True)
    last_traffic_at = models.DateTimeField(null=True, blank=True)
    bytes_to_box = models.BigIntegerField(default=0)
    bytes_to_phone = models.BigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['router', 'device'], name='one_relay_pair_per_phone')]

    def __str__(self):
        return f'{self.router} · {self.device} · udp/{self.phone_port}'
'''
    p.write_text(s); done("core/models_appliance.py: LinkRelayPair added")
else:
    done("core/models_appliance.py: LinkRelayPair already there")

# 2. the import in core/models.py
p = Path("core/models.py"); s = p.read_text()
if not re.search(r"from \.models_appliance import[^\n]*LinkRelayPair", s):
    new, n = re.subn(r"(from \.models_appliance import [^\n#]*?)(\s*#\s*noqa[^\n]*)?\n",
                     lambda m: m.group(1).rstrip() + ", LinkRelayPair" + (m.group(2) or "  # noqa: E402,F401") + "\n", s, count=1)
    if not n:
        new = s.rstrip("\n") + "\nfrom .models_appliance import LinkRelayPair  # noqa: E402,F401\n"
    p.write_text(new); done("core/models.py: LinkRelayPair imported")
else:
    done("core/models.py: import already there")

# 3. the URLs
p = Path("core/urls.py"); s = p.read_text()
if "link_relay.api_alloc" not in s:
    if not re.search(r"^from \. import link_relay\b", s, re.M):
        s, n = re.subn(r"^(from \. import appliance[^\n]*\n)", r"\1from . import link_relay\n", s, count=1, flags=re.M)
        if not n:
            s, n = re.subn(r"^(from \. import [^\n]*\n)", r"\1from . import link_relay\n", s, count=1, flags=re.M)
        if not n:
            sys.exit("core/urls.py: could not find where to import link_relay")
    urls = ("    path('api/appliance/v1/link-relay/alloc',link_relay.api_alloc,name='link_relay_alloc'), "
            "path('api/appliance/v1/link-relay/release',link_relay.api_release,name='link_relay_release'),\n"
            "    path('api/appliance/v1/link-relay/health',link_relay.api_health,name='link_relay_health'),\n")
    s, n = re.subn(r"(urlpatterns\s*=\s*\[[^\n]*\n)", lambda m: m.group(1) + urls, s, count=1)
    if not n:
        sys.exit("core/urls.py: could not find urlpatterns = [")
    p.write_text(s); done("core/urls.py: link-relay API added")
else:
    done("core/urls.py: link-relay API already there")
EHS_PATCH_END

python3 -m py_compile core/models_appliance.py core/models.py core/urls.py core/link_relay.py core/ehs_relay.py \
  core/management/commands/run_link_relay.py && ok "Python files compile"

echo
exec bash tools/enable-link-relay.sh "$@"
