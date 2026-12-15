"""TapTap CDN — the format both sides share (TapTap: core/cdn_crypto.py, the box: apps/cdn/crypto.py — keep them equal).

A file is cut in CHUNK-sized pieces. Each piece is kept and moved encrypted with AES-256-GCM under the file's own key
(32 random bytes TapTap makes for it) and a nonce made of the file's salt (8 random bytes) and the piece number, so
every box that encrypts a piece gets exactly the same bytes: boxes pass pieces to each other as they are, never
decrypted, and check them against the fingerprints TapTap published:

* ``plain``  — sha256 of each piece as the origin (TapTap, the vendor, the partner) serves it;
* ``cipher`` — sha256 of each encrypted piece (what a box keeps and what boxes send each other);
* ``oid``    — sha256 of the whole file: its name in the CDN.

TapTap signs (Ed25519) the manifests and the tickets that let a box fetch from another box or serve a customer; boxes
check them with TapTap's CDN key, pinned at their first sync."""
import base64
import hashlib
import json
import os

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CHUNK = 1 << 20                     # 1 MiB — also the slice size of the box's update cache
TAG = 16
VERSION = b'ehs-cdn-v1'
HEX64 = set('0123456789abcdef')


def pieces(size, chunk=CHUNK):
    return (size + chunk - 1) // chunk if size > 0 else 0


def piece_len(size, i, chunk=CHUNK):
    return max(0, min(chunk, size - i * chunk))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def is_hex64(v):
    return isinstance(v, str) and len(v) == 64 and set(v) <= HEX64


def new_key():
    return os.urandom(32), os.urandom(8).hex()


def _nonce(salt, i):
    return bytes.fromhex(salt) + int(i).to_bytes(4, 'big')


def _aad(salt, i):
    return VERSION + b'|' + salt.encode() + b'|' + str(int(i)).encode()


def seal(key, salt, i, plain):
    return AESGCM(key).encrypt(_nonce(salt, i), plain, _aad(salt, i))


def unseal(key, salt, i, cipher):
    """The piece, or None when it is not this file's piece i (wrong key, damaged, swapped)."""
    try:
        return AESGCM(key).decrypt(_nonce(salt, i), cipher, _aad(salt, i))
    except (InvalidTag, ValueError):
        return None


def split(hexes):
    """'aabb…' (64 hex a piece) → ['aa…', …]."""
    return [hexes[i:i + 64] for i in range(0, len(hexes or ''), 64)]


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def unb64(text):
    text = str(text or '')
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


# ─────────────────────────── signatures (Ed25519 over sha256 of the canonical JSON) ───────────────────────────
def sign(private_key, claims):
    """Ed25519PrivateKey, dict → 'claims.signature' (both base64url)."""
    body = canonical(claims)
    return b64(body) + '.' + b64(private_key.sign(hashlib.sha256(body).digest()))


def verify(pub_hex, token):
    """The claims of a token TapTap signed, or None."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        body_b64, sig_b64 = str(token).split('.', 1)
        body = unb64(body_b64)
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(unb64(sig_b64), hashlib.sha256(body).digest())
        claims = json.loads(body)
        return claims if isinstance(claims, dict) else None
    except (ValueError, TypeError, InvalidSignature, UnicodeDecodeError):
        return None


def sign_manifest(private_key, manifest):
    m = {k: v for k, v in manifest.items() if k != 'sig'}
    return {**m, 'sig': b64(private_key.sign(hashlib.sha256(canonical(m)).digest()))}


def manifest_ok(pub_hex, manifest):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if not isinstance(manifest, dict) or not manifest.get('sig'):
        return False
    m = {k: v for k, v in manifest.items() if k != 'sig'}
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(unb64(manifest['sig']),
                                                                        hashlib.sha256(canonical(m)).digest())
    except (ValueError, TypeError, InvalidSignature):
        return False
    n = pieces(int(m.get('size') or 0), int(m.get('chunk') or CHUNK))
    return (is_hex64(m.get('oid')) and len(m.get('plain') or '') == 64 * n and len(m.get('cipher') or '') == 64 * n)
