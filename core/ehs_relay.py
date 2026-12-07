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
