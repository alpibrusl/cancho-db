#!/usr/bin/env python3
"""An independent reading of sealed pages (docs/m3-engine.md 6ed, sections 3.2 to 3.5), over Python's `cryptography`.

Written from two texts and nothing else: the XAES-256-GCM specification (C2SP, https://c2sp.org/XAES-256-GCM, "Detailed key derivation
algorithm", read from the editor's copy at github.com/C2SP/C2SP, XAES-256-GCM.md, on 2026-12-07) and the page's layout and additional data of
docs/m3-engine.md 6ed. Not from src/seal.cho: tests/seal_check.py holds one to the other.

    seal.py selftest      # C2SP's two vectors and its accumulated vector of 10,000 iterations; prints `ok` or the first difference

Used as a module by tests/seal_check.py.
"""
import hashlib
import struct
import sys

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY = 32
NONCE = 24
TAG = 16
PAGE = 4096
TEXT = PAGE - 4 - NONCE - TAG  # 4,052: the tree's page (6ed 3.2)
FILE_ID = 16
WRAPPED = NONCE + KEY + TAG  # 72: a data key's nonce, ciphertext and tag (6ed 3.6)
PAGE_DOMAIN = b"cancho-db/page/v1\x00"  # 6ed 3.4
KEY_DOMAIN = b"cancho-db/key/v1\x00"  # 6ed, "X1, as built": the additional data of a wrapped data key


class Refused(Exception):
    pass


def _aes(key, block):
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return e.update(block) + e.finalize()


def derive(key, nonce):
    """C2SP's steps 1 to 6: (L, K1, Kx, Nx)."""
    assert len(key) == KEY and len(nonce) == NONCE
    l = _aes(key, bytes(16))  # 1. L = AES-256_K(0^128)
    k1 = int.from_bytes(l, "big") << 1  # 2. K1 = L << 1, and (0, ..., 0, 0x87) XORed in if MSB_1(L) = 1
    if l[0] & 0x80:
        k1 ^= 0x87
    k1 = (k1 & ((1 << 128) - 1)).to_bytes(16, "big")
    m1 = bytes([0x00, 0x01, 0x58, 0x00]) + nonce[:12]  # 3.
    m2 = bytes([0x00, 0x02, 0x58, 0x00]) + nonce[:12]  # 4.
    kx = _aes(key, bytes(a ^ b for a, b in zip(m1, k1))) + _aes(key, bytes(a ^ b for a, b in zip(m2, k1)))  # 5.
    return l, k1, kx, nonce[12:]  # 6. Nx = N[12:]


def xaes_seal(key, nonce, plaintext, aad):
    _, _, kx, nx = derive(key, nonce)
    return AESGCM(kx).encrypt(nx, plaintext, aad)


def xaes_open(key, nonce, sealed, aad):
    _, _, kx, nx = derive(key, nonce)
    try:
        return AESGCM(kx).decrypt(nx, sealed, aad)
    except InvalidTag:
        raise Refused("unauthentic")


def page_aad(file_id, page_no, key_id):
    """6ed 3.4: "cancho-db/page/v1" || 0x00 || file id (16) || page number (u64) || data key id (u32), the integers big-endian."""
    return PAGE_DOMAIN + bytes(file_id) + struct.pack(">QI", page_no, key_id)


def seal_page(key, key_id, file_id, page_no, nonce, text):
    """6ed 3.2: key id (4), nonce (24), ciphertext (4,052), tag (16)."""
    if len(text) != TEXT or len(file_id) != FILE_ID or len(nonce) != NONCE:
        raise Refused("shape")
    return struct.pack(">I", key_id) + bytes(nonce) + xaes_seal(key, nonce, text, page_aad(file_id, page_no, key_id))


def page_key_id(page):
    return struct.unpack(">I", page[:4])[0]


def open_page(key, file_id, page_no, page):
    if len(page) != PAGE or len(file_id) != FILE_ID:
        raise Refused("shape")
    return xaes_open(key, page[4:4 + NONCE], page[4 + NONCE:], page_aad(file_id, page_no, page_key_id(page)))


def wrap_aad(key_id, context):
    return KEY_DOMAIN + struct.pack(">I", key_id) + bytes(context)


def wrap_key(kek, key_id, nonce, context, dek):
    """A data key sealed under the KEK: nonce (24), ciphertext (32), tag (16)."""
    if len(dek) != KEY or len(nonce) != NONCE:
        raise Refused("shape")
    return bytes(nonce) + xaes_seal(kek, nonce, dek, wrap_aad(key_id, context))


def unwrap_key(kek, key_id, context, wrapped):
    if len(wrapped) != WRAPPED:
        raise Refused("shape")
    return xaes_open(kek, wrapped[:NONCE], wrapped[NONCE:], wrap_aad(key_id, context))


# ---- C2SP's vectors ("Test vectors"), copied from the specification

VECTORS = [
    dict(K="01" * 32, N=b"ABCDEFGHIJKLMNOPQRSTUVWX", L="7298caa565031eadc6ce23d23ea66378", K1="e531954aca063d5b8d9c47a47d4cc6f0",
         Kx="c8612c9ed53fe43e8e005b828a1631a0bbcb6ab2f46514ec4f439fcfd0fa969b", Nx="4d4e4f505152535455565758",
         P=b"XAES-256-GCM", A=b"", C="ce546ef63c9cc60765923609b33a9a1974e96e52daf2fcf7075e2271"),
    dict(K="03" * 32, N=b"ABCDEFGHIJKLMNOPQRSTUVWX", L="91c08762876dccf9ba204a33768fa5fe", K1="23810ec50edb99f374409466ed1f4b7b",
         Kx="e9c621d4cdd9b11b00a6427ad7e559aeedd66b3857646677748f8ca796cb3fd8", Nx="4d4e4f505152535455565758",
         P=b"XAES-256-GCM", A=b"c2sp.org/XAES-256-GCM", C="986ec1832593df5443a179437fd083bf3fdb41abd740a21f71eb769d"),
]
ACCUMULATED = {10000: "e6b9edf2df6cec60c8cbd864e2211b597fb69a529160cd040d56c0c210081939",
               1000000: "2163ae1445985a30b60585ee67daa55674df06901b890593e824b8a7c885ab15"}


class Shake:
    """C2SP's deterministic RNG: one SHAKE-128 instance with an empty input, read as a stream (its first bytes 7f9c2ba4e88f827d616045507605853e)."""

    def __init__(self, n):
        self.data, self.at = hashlib.shake_128(b"").digest(n), 0

    def read(self, n):
        out = self.data[self.at:self.at + n]
        assert len(out) == n, "the stream is too short"
        self.at += n
        return out


def accumulated_inputs(iterations):
    """The (key, nonce, plaintext, aad) of each iteration: opaque key[32]; opaque nonce[24]; opaque plaintext<0..255>; opaque aad<0..255>
    (RFC 8446 section 3: a vector of up to 255 bytes is one byte of length, then the bytes)."""
    rng = Shake(iterations * (32 + 24 + 1 + 255 + 1 + 255))
    assert rng.data[:16].hex() == "7f9c2ba4e88f827d616045507605853e"
    for _ in range(iterations):
        key = rng.read(32)
        nonce = rng.read(24)
        plaintext = rng.read(rng.read(1)[0])
        aad = rng.read(rng.read(1)[0])
        yield key, nonce, plaintext, aad


def accumulate(ciphertexts):
    """The hash: a separate SHAKE-128 instance over every ciphertext, 32 bytes of it read."""
    h = hashlib.shake_128()
    for c in ciphertexts:
        h.update(c)
    return h.hexdigest(32)


def selftest(iterations=10000):
    for v in VECTORS:
        key, nonce = bytes.fromhex(v["K"]), v["N"]
        l, k1, kx, nx = derive(key, nonce)
        for name, got in (("L", l), ("K1", k1), ("Kx", kx), ("Nx", nx), ("C", xaes_seal(key, nonce, v["P"], v["A"]))):
            if got.hex() != v[name]:
                return "vector %s: %s is %s, not %s" % (v["K"][:2], name, got.hex(), v[name])
        if xaes_open(key, nonce, bytes.fromhex(v["C"]), v["A"]) != v["P"]:
            return "vector %s does not open" % v["K"][:2]
    got = accumulate(xaes_seal(k, n, p, a) for k, n, p, a in accumulated_inputs(iterations))
    if got != ACCUMULATED[iterations]:
        return "accumulated %d: %s, not %s" % (iterations, got, ACCUMULATED[iterations])
    return "ok"


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "selftest":
        r = selftest(int(sys.argv[2]) if len(sys.argv) > 2 else 10000)
        print(r)
        sys.exit(0 if r == "ok" else 1)
    print(__doc__.strip(), file=sys.stderr)
    sys.exit(2)
