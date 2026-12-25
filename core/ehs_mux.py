"""One encrypted line between an EasyHotSpot box and TapTap that carries many connections (visitors of the box's public
web apps). The same file on both sides: apps/docker/share/mux.py (box) and core/ehs_mux.py (TapTap).

The box calls out over TCP, so nothing is opened on it. The session key comes over HTTPS with a one-time ticket
(POST /api/appliance/v1/app-relay/open); every frame is ChaCha20-Poly1305 with a key per direction and a counter as
nonce: nobody on the way can read, change, repeat or reorder one.

    wire     length (4) · sealed frame
    frame    kind (1) · stream (4) · payload
    kinds    OPEN {json} · DATA bytes · END (no more from this side) · CLOSE · CREDIT n (may send n more) · PING · PONG

Each stream may have WINDOW bytes on the way: one slow visitor never fills the memory or holds up the others."""
import asyncio
import json
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

OPEN, DATA, END, CLOSE, CREDIT, PING, PONG = range(1, 8)
WINDOW = 512 * 1024
CHUNK = 32 * 1024
MAX_FRAME = 70 * 1024
MAX_HEAD = 32 * 1024


class MuxError(ConnectionError):
    pass


def _key(secret, side):
    return ChaCha20Poly1305(HKDF(algorithm=hashes.SHA256(), length=32, salt=b"ehs-app-relay-1", info=side).derive(secret))


class Stream:
    def __init__(self, mux, sid, info=None):
        self.mux, self.sid, self.info = mux, sid, info or {}
        self.inbox = asyncio.Queue()
        self.credit, self.may_send = WINDOW, asyncio.Event()
        self.may_send.set()
        self.closed = self.ended = False
        self.waiting = 0                                   # bytes in the inbox

    async def read(self):
        """The next bytes, or b"" at the end."""
        if self.ended and self.inbox.empty():
            return b""
        data = await self.inbox.get()
        if data:
            self.waiting -= len(data)
            if not self.closed:
                await self.mux.send(CREDIT, self.sid, struct.pack("!I", len(data)))
        return data

    async def write(self, data):
        view = memoryview(data)
        while view:
            while self.credit <= 0 and not self.closed:
                self.may_send.clear()
                await self.may_send.wait()
            if self.closed:
                raise MuxError("the other side closed it")
            n = min(len(view), CHUNK, self.credit)
            self.credit -= n
            await self.mux.send(DATA, self.sid, bytes(view[:n]))
            view = view[n:]

    async def end(self):
        if not self.closed:
            await self.mux.send(END, self.sid)

    async def close(self):
        if not self.closed:
            self._gone()
            self.mux.streams.pop(self.sid, None)
            try:
                await self.mux.send(CLOSE, self.sid)
            except (MuxError, OSError):
                pass

    def _gone(self):
        self.closed = self.ended = True
        self.inbox.put_nowait(b"")
        self.may_send.set()


class Mux:
    """``side``: b"box" or b"relay". ``on_open``: async function(stream) for connections the other side starts."""

    def __init__(self, reader, writer, secret, side, on_open=None, max_streams=1024):
        other = b"relay" if side == b"box" else b"box"
        self.reader, self.writer = reader, writer
        self.seal, self.unseal = _key(secret, side), _key(secret, other)
        self.out_n = self.in_n = 0
        self.streams, self.next_id = {}, 1
        self.on_open, self.max_streams = on_open, max_streams
        self.lock = asyncio.Lock()
        self.tasks = set()
        self.closed = False
        self.rx = self.tx = 0

    async def send(self, kind, sid=0, payload=b""):
        async with self.lock:                              # one frame at a time, in the order of its number
            if self.closed:
                raise MuxError("the line is closed")
            box = self.seal.encrypt(struct.pack("!4xQ", self.out_n), struct.pack("!BI", kind, sid) + payload, None)
            self.out_n += 1
            self.writer.write(struct.pack("!I", len(box)) + box)
            self.tx += len(payload)
            await self.writer.drain()

    async def open(self, info):
        sid, self.next_id = self.next_id, self.next_id + 1
        s = self.streams[sid] = Stream(self, sid, info)
        await self.send(OPEN, sid, json.dumps(info).encode())
        return s

    async def run(self, idle=75):
        """Read until the line ends. Nothing for ``idle`` seconds (each side pings every 25): it is dead."""
        ping = asyncio.ensure_future(self._pings())
        try:
            while True:
                try:
                    head = await asyncio.wait_for(self.reader.readexactly(4), idle)
                    n = struct.unpack("!I", head)[0]
                    if not 21 <= n <= MAX_FRAME:
                        raise MuxError("bad frame")
                    raw = await asyncio.wait_for(self.reader.readexactly(n), idle)
                    plain = self.unseal.decrypt(struct.pack("!4xQ", self.in_n), raw, None)
                except InvalidTag:
                    raise MuxError("the line was tampered with") from None
                except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError):
                    return
                self.in_n += 1
                kind, sid = struct.unpack("!BI", plain[:5])
                await self._frame(kind, sid, plain[5:])
        finally:
            ping.cancel()
            await self.close()

    async def _frame(self, kind, sid, payload):
        s = self.streams.get(sid)
        if kind == DATA:
            self.rx += len(payload)
            if s and not s.closed:
                s.waiting += len(payload)
                if s.waiting > WINDOW + CHUNK:             # it sends more than it may
                    raise MuxError("too much on one stream")
                s.inbox.put_nowait(payload)
        elif kind == CREDIT and s:
            s.credit += struct.unpack("!I", payload)[0]
            s.may_send.set()
        elif kind == END and s:
            if not s.ended:
                s.ended = True
                s.inbox.put_nowait(b"")
        elif kind == CLOSE and s:
            self.streams.pop(sid, None)
            s._gone()
        elif kind == OPEN and self.on_open and not s:
            try:
                info = json.loads(payload)
            except ValueError:
                raise MuxError("bad open") from None
            s = self.streams[sid] = Stream(self, sid, info if isinstance(info, dict) else {})
            if len(self.streams) > self.max_streams:
                await s.close()
                return
            t = asyncio.ensure_future(self._serve(s))
            self.tasks.add(t)
            t.add_done_callback(self.tasks.discard)
        elif kind == PING:
            await self.send(PONG)

    async def _serve(self, s):
        try:
            await self.on_open(s)
        except (MuxError, OSError, asyncio.TimeoutError):
            pass
        finally:
            await s.close()

    async def _pings(self):
        try:
            while True:
                await asyncio.sleep(25)
                await self.send(PING)
        except (MuxError, OSError):
            pass

    async def close(self):
        if self.closed:
            return
        self.closed = True
        for s in list(self.streams.values()):
            s._gone()
        self.streams.clear()
        for t in list(self.tasks):
            t.cancel()
        self.writer.close()


async def pipe(stream, reader, writer, last, idle=900):
    """A stream and an ordinary connection, both ways. ``last`` is the way the answer goes ("out": connection → stream,
    on the box; "back": stream → connection, at TapTap): when that is done, so is the exchange. An error either way, or
    nothing for ``idle`` seconds, ends it too."""
    async def out():
        while True:
            data = await asyncio.wait_for(reader.read(CHUNK), idle)
            if not data:
                return await stream.end()
            await stream.write(data)

    async def back():
        while True:
            data = await stream.read()
            if not data:
                return
            writer.write(data)
            await writer.drain()

    ways = {"out": asyncio.ensure_future(out()), "back": asyncio.ensure_future(back())}
    left = set(ways.values())
    try:
        while left:
            done, left = await asyncio.wait(left, return_when=asyncio.FIRST_COMPLETED)
            if ways[last] in done or any(t.exception() for t in done):
                break
    finally:
        for t in ways.values():
            t.cancel()
        await asyncio.gather(*ways.values(), return_exceptions=True)
        writer.close()


# ─────────────────────────────── the first lines of a request ───────────────────────────────
async def read_head(read, first=b"", timeout=15):
    """→ (head without the empty line, what came after it). ``read``: async function giving bytes, b"" at the end."""
    buf = first
    while b"\r\n\r\n" not in buf:
        if len(buf) > MAX_HEAD:
            raise MuxError("the request's head is too long")
        more = await asyncio.wait_for(read(), timeout)
        if not more:
            raise MuxError("no request")
        buf += more
    head, _, rest = buf.partition(b"\r\n\r\n")
    if len(head) > MAX_HEAD:
        raise MuxError("the request's head is too long")
    return head, rest


def parse(head):
    """→ (method, target, version, [(name, value)]). Anything odd (folded lines, spaces before the colon, two lengths)
    is refused: two servers reading one request differently is how requests are smuggled."""
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[0].isalpha() or not parts[2].startswith("HTTP/1.") or any(c in lines[0] for c in "\r\n\0"):
        raise MuxError("not an HTTP request")
    headers = []
    for ln in lines[1:]:
        name, colon, value = ln.partition(":")
        if not colon or not name or name != name.strip() or any(c in ln for c in "\r\n\0") or any(c <= " " for c in name):
            raise MuxError("odd header")
        headers.append((name, value.strip()))
    low = [n.lower() for n, _ in headers]
    if low.count("content-length") > 1 or low.count("host") > 1 or low.count("transfer-encoding") > 1 or \
            ("content-length" in low and "transfer-encoding" in low):
        raise MuxError("odd request")
    return parts[0], parts[1], parts[2], headers


def build(method, target, version, headers):
    return (f"{method} {target} {version}\r\n" + "".join(f"{n}: {v}\r\n" for n, v in headers) + "\r\n").encode("latin-1")


def get(headers, name):
    return next((v for n, v in headers if n.lower() == name.lower()), "")


def without(headers, *names):
    names = {n.lower() for n in names}
    return [(n, v) for n, v in headers if n.lower() not in names]
