#!/usr/bin/env python3
"""Sealed pages (docs/m3-engine.md 6ed, slice X1): src/seal.cho, through build/sealcheck, held to tools/seal.py, an independent reading over Python's
`cryptography` written from C2SP's XAES-256-GCM specification and the page's layout of 6ed, and to C2SP's own vectors.

    python3 tests/seal_check.py build/sealcheck [PAGES [SEED]]

- C2SP's two vectors (both values of L's first bit), every intermediate value: K1 and Kx, Kx by the hardware path and by the software one;
- C2SP's accumulated vectors of 10,000 and (with PAGES 10,000 or more) 1,000,000 iterations, the ciphertexts of both implementations hashed;
- generated messages: texts of 0 to 300 bytes, additional data of 0 to 100, sealed by each and opened by the other, and the keys derived both ways;
- PAGES random pages (default 10,000) sealed by each and opened by the other, the page numbers from 0 to 2^62;
- what must be refused, by both: a bit of the tag (each of its 16 bytes), of the nonce (each of its 24 bytes), of the key id, of the ciphertext; another
  page number, file id or key; a page of zeros; the same for a wrapped data key (its key id, its context, its nonce, ciphertext and tag, another KEK);
- shapes that are not a page, a key, a nonce: refused with `seal-shape`, never a crash.
"""
import hashlib
import os
import random
import subprocess
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import seal  # noqa: E402

EXE = sys.argv[1]
PAGES = int(sys.argv[2]) if len(sys.argv) > 2 else 10000
SEED = int(sys.argv[3]) if len(sys.argv) > 3 else 1
rng = random.Random(SEED)
fails = 0


def check(name, ok, detail=""):
    global fails
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "   " + repr(detail)[:300]))
    fails += 0 if ok else 1


def h(b):
    return b.hex() if len(b) else "-"


def ask(lines):
    """Every line answered by one run of the program, in order."""
    r = subprocess.run([EXE], input=("\n".join(lines) + "\n").encode(), capture_output=True, timeout=1800)
    out = r.stdout.decode().split("\n")
    if r.returncode != 0 or len(out) < len(lines):
        return ["crash rc=%d %s" % (r.returncode, r.stderr.decode()[:200])] * len(lines)
    return out[:len(lines)]


def rb(n):
    return bytes(rng.getrandbits(8) for _ in range(n))


def flip(b, at, bit=0):
    b = bytearray(b)
    b[at] ^= 1 << bit
    return bytes(b)


def py_refuses(f, *a):
    try:
        f(*a)
        return False
    except seal.Refused:
        return True


# ---- C2SP's vectors
lines = []
for v in seal.VECTORS:
    lines.append("d %s %s" % (v["K"], h(v["N"])))
    lines.append("x %s %s %s %s" % (v["K"], h(v["N"]), h(v["A"]), h(v["P"])))
    lines.append("o %s %s %s %s" % (v["K"], h(v["N"]), h(v["A"]), v["C"]))
out = ask(lines)
for i, v in enumerate(seal.VECTORS):
    d, x, o = out[3 * i:3 * i + 3]
    name = "C2SP vector %d (MSB of L %d)" % (i + 1, int(v["L"][:2], 16) >> 7)
    check(name + ": K1", d.split(" ")[0] == v["K1"], d)
    check(name + ": Kx, the hardware path where there is one", d.split(" ")[1:2] == [v["Kx"]], d)
    check(name + ": Kx, the software path", d.split(" ")[2:3] == [v["Kx"]], d)
    check(name + ": the ciphertext", x == v["C"], x)
    check(name + ": opened", o == "ok " + h(v["P"]), o)
check("tools/seal.py: C2SP's vectors and the accumulated 10,000", seal.selftest(10000) == "ok", seal.selftest(10000))

# ---- C2SP's accumulated vector: 10,000 iterations of inputs read from SHAKE-128, the ciphertexts hashed
inputs = list(seal.accumulated_inputs(10000))
out = ask(["x %s %s %s %s" % (h(k), h(n), h(a), h(p)) for k, n, p, a in inputs])
got = seal.accumulate(bytes.fromhex(c) if c != "-" and not c.startswith(("refused", "?", "crash")) else c.encode() for c in out)
check("C2SP's accumulated vector, 10,000 iterations, src/seal.cho", got == seal.ACCUMULATED[10000], got)

# ---- the accumulated vector of 1,000,000 iterations, streamed (about 12 s for src/seal.cho, 17 s for tools/seal.py); left out with fewer than 10,000 pages,
# as the mutants run it
if PAGES >= 10000:
    p = subprocess.Popen([EXE], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def feed():
        for k, n, pt, a in seal.accumulated_inputs(1000000):
            p.stdin.write(("x %s %s %s %s\n" % (h(k), h(n), h(a), h(pt))).encode())
        p.stdin.close()

    threading.Thread(target=feed).start()
    acc = hashlib.shake_128()
    for line in p.stdout:
        acc.update(bytes.fromhex(line.strip().decode()) if not line.startswith((b"refused", b"?")) else line)
    p.wait()
    check("C2SP's accumulated vector, 1,000,000 iterations, src/seal.cho", acc.hexdigest(32) == seal.ACCUMULATED[1000000], acc.hexdigest(32))
    check("C2SP's accumulated vector, 1,000,000 iterations, tools/seal.py", seal.selftest(1000000) == "ok")

# ---- generated messages, each way
msgs = [(rb(32), rb(24), rb(rng.randrange(0, 301)), rb(rng.randrange(0, 101))) for _ in range(1000)]
out = ask(["x %s %s %s %s" % (h(k), h(n), h(a), h(p)) for k, n, p, a in msgs])
bad = [i for i, (k, n, p, a) in enumerate(msgs) if out[i] != h(seal.xaes_seal(k, n, p, a))]
check("1,000 generated messages: src/seal.cho's ciphertext is tools/seal.py's", not bad, bad[:3] and (msgs[bad[0]], out[bad[0]]))
out = ask(["o %s %s %s %s" % (h(k), h(n), h(a), h(seal.xaes_seal(k, n, p, a))) for k, n, p, a in msgs])
bad = [i for i, (k, n, p, a) in enumerate(msgs) if out[i] != "ok " + h(p)]
check("1,000 generated messages sealed by tools/seal.py are opened by src/seal.cho", not bad, bad[:3] and out[bad[0]])
out = ask(["d %s %s" % (h(k), h(n)) for k, n, p, a in msgs])
bad = [i for i, (k, n, p, a) in enumerate(msgs) if out[i] != "%s %s %s" % (seal.derive(k, n)[1].hex(), seal.derive(k, n)[2].hex(), seal.derive(k, n)[2].hex())]
check("1,000 keys derived: K1 and Kx, both paths, are tools/seal.py's", not bad, bad[:3] and out[bad[0]])

# ---- pages, each way
keys = [rb(32) for _ in range(16)]
file_ids = [rb(16) for _ in range(4)]


def a_page():
    pno = rng.choice([0, 1, 2, rng.randrange(3, 1 << 20), rng.randrange(1 << 32, 1 << 62)])
    return rng.randrange(16), rng.randrange(0, 1 << 32), rng.randrange(4), pno, rb(24), rb(seal.TEXT)


pages = [a_page() for _ in range(PAGES)]
out = ask(["s %s %d %s %d %s %s" % (h(keys[k]), kid, h(file_ids[f]), pno, h(n), h(t)) for k, kid, f, pno, n, t in pages])
by_cho = [bytes.fromhex(o) if len(o) == 2 * seal.PAGE else None for o in out]
bad = [i for i, (k, kid, f, pno, n, t) in enumerate(pages) if by_cho[i] is None or py_refuses(seal.open_page, keys[k], file_ids[f], pno, by_cho[i])
       or seal.open_page(keys[k], file_ids[f], pno, by_cho[i]) != t]
check("%d pages sealed by src/seal.cho are opened by tools/seal.py" % PAGES, not bad, bad[:3] and out[bad[0]][:80])
same = [i for i, (k, kid, f, pno, n, t) in enumerate(pages) if by_cho[i] == seal.seal_page(keys[k], kid, file_ids[f], pno, n, t)]
check("%d pages: src/seal.cho's sealed page is tools/seal.py's, byte for byte" % PAGES, len(same) == PAGES, PAGES - len(same))
by_py = [seal.seal_page(keys[k], kid, file_ids[f], pno, n, t) for k, kid, f, pno, n, t in pages]
out = ask(["p %s %s %d %s" % (h(keys[k]), h(file_ids[f]), pno, h(by_py[i])) for i, (k, kid, f, pno, n, t) in enumerate(pages)])
bad = [i for i, (k, kid, f, pno, n, t) in enumerate(pages) if out[i] != "ok " + h(t)]
check("%d pages sealed by tools/seal.py are opened by src/seal.cho" % PAGES, not bad, bad[:3] and out[bad[0]][:80])
check("a page's key id is in its first four bytes, big-endian", all(seal.page_key_id(by_py[i]) == p[1] for i, p in enumerate(pages[:100])))

# ---- what must be refused: each change to a sealed page, by both
cases = []
for i in range(64):
    k, kid, f, pno, n, t = pages[i]
    page = by_py[i]
    cases.append(("a bit of the tag, byte %d" % (i % 16), keys[k], file_ids[f], pno, flip(page, seal.PAGE - 16 + i % 16, i % 8)))
    cases.append(("a bit of the tag's last 8 bytes, byte %d" % (8 + i % 8), keys[k], file_ids[f], pno, flip(page, seal.PAGE - 8 + i % 8, (i + 3) % 8)))
    cases.append(("a bit of the nonce's first half, byte %d" % (i % 12), keys[k], file_ids[f], pno, flip(page, 4 + i % 12, i % 8)))
    cases.append(("a bit of the nonce's second half, byte %d" % (12 + i % 12), keys[k], file_ids[f], pno, flip(page, 16 + i % 12, i % 8)))
    cases.append(("a bit of the key id, byte %d" % (i % 4), keys[k], file_ids[f], pno, flip(page, i % 4, i % 8)))
    cases.append(("a bit of the ciphertext", keys[k], file_ids[f], pno, flip(page, 28 + rng.randrange(seal.TEXT), rng.randrange(8))))
    cases.append(("another page number (+1)", keys[k], file_ids[f], pno + 1, page))
    cases.append(("another page number (a high bit)", keys[k], file_ids[f], pno ^ (1 << 61), page))
    cases.append(("another file id (one bit)", keys[k], flip(file_ids[f], i % 16, i % 8), pno, page))
    cases.append(("another key", keys[(k + 1) % 16], file_ids[f], pno, page))
    cases.append(("a page of zeros", keys[k], file_ids[f], pno, bytes(seal.PAGE)))
out = ask(["p %s %s %d %s" % (h(key), h(fid), pno, h(page)) for _, key, fid, pno, page in cases])
for kind in sorted(set(c[0].split(", byte")[0] for c in cases)):
    mine = [i for i, c in enumerate(cases) if c[0].split(", byte")[0] == kind]
    check("refused by src/seal.cho: %s (%d pages)" % (kind, len(mine)), all(out[i] == "refused seal-unauthentic" for i in mine),
          [(cases[i][0], out[i][:40]) for i in mine if out[i] != "refused seal-unauthentic"][:3])
    check("refused by tools/seal.py: %s (%d pages)" % (kind, len(mine)), all(py_refuses(seal.open_page, *cases[i][1:]) for i in mine))

# ---- data keys wrapped under the KEK, each way, and what must be refused
wraps = [(rb(32), rng.randrange(0, 1 << 32), rb(24), rb(rng.randrange(0, 200)), rb(32)) for _ in range(300)]
out = ask(["w %s %d %s %s %s" % (h(kek), kid, h(n), h(c), h(d)) for kek, kid, n, c, d in wraps])
bad = [i for i, (kek, kid, n, c, d) in enumerate(wraps) if out[i] != h(seal.wrap_key(kek, kid, n, c, d))]
check("300 data keys wrapped: src/seal.cho's is tools/seal.py's", not bad, bad[:3] and out[bad[0]])
out = ask(["u %s %d %s %s" % (h(kek), kid, h(c), h(seal.wrap_key(kek, kid, n, c, d))) for kek, kid, n, c, d in wraps])
bad = [i for i, (kek, kid, n, c, d) in enumerate(wraps) if out[i] != "ok " + h(d)]
check("300 data keys wrapped by tools/seal.py are unwrapped by src/seal.cho", not bad, bad[:3] and out[bad[0]])
cases = []
for i, (kek, kid, n, c, d) in enumerate(wraps[:60]):
    w = seal.wrap_key(kek, kid, n, c, d)
    cases.append(("another key id", kek, kid ^ (1 << (i % 32)), c, w))
    cases.append(("another context", kek, kid, c + b"\x00" if i % 2 else (flip(c, 0) if c else b"\x01"), w))
    cases.append(("a bit of the nonce", kek, kid, c, flip(w, i % 24, i % 8)))
    cases.append(("a bit of the ciphertext", kek, kid, c, flip(w, 24 + i % 32, i % 8)))
    cases.append(("a bit of the tag", kek, kid, c, flip(w, 56 + i % 16, i % 8)))
    cases.append(("another KEK", wraps[i + 1][0], kid, c, w))
out = ask(["u %s %d %s %s" % (h(kek), kid, h(c), h(w)) for _, kek, kid, c, w in cases])
for kind in sorted(set(c[0] for c in cases)):
    mine = [i for i, c in enumerate(cases) if c[0] == kind]
    check("a wrapped data key refused by src/seal.cho: %s" % kind, all(out[i] == "refused seal-unauthentic" for i in mine), [out[i][:40] for i in mine][:3])
    check("a wrapped data key refused by tools/seal.py: %s" % kind, all(py_refuses(seal.unwrap_key, *cases[i][1:]) for i in mine))

# ---- shapes: refused with their tag, never a crash
k, kid, f, pno, n, t = pages[0]
shapes = [
    ("a key of 31 bytes", "s %s %d %s %d %s %s" % (h(keys[k][:31]), kid, h(file_ids[f]), pno, h(n), h(t))),
    ("a key of 16 bytes (AES-128 is not offered)", "x %s %s - -" % (h(keys[k][:16]), h(n))),
    ("a key of none", "x - %s - -" % h(n)),
    ("a nonce of 12 bytes", "x %s %s - -" % (h(keys[k]), h(n[:12]))),
    ("a nonce of 23 bytes", "s %s %d %s %d %s %s" % (h(keys[k]), kid, h(file_ids[f]), pno, h(n[:23]), h(t))),
    ("a text of 4,051 bytes", "s %s %d %s %d %s %s" % (h(keys[k]), kid, h(file_ids[f]), pno, h(n), h(t[:-1]))),
    ("a text of 4,053 bytes", "s %s %d %s %d %s %s" % (h(keys[k]), kid, h(file_ids[f]), pno, h(n), h(t + b"\x00"))),
    ("a file id of 15 bytes", "s %s %d %s %d %s %s" % (h(keys[k]), kid, h(file_ids[f][:15]), pno, h(n), h(t))),
    ("a key id of 2^32", "s %s %d %s %d %s %s" % (h(keys[k]), 1 << 32, h(file_ids[f]), pno, h(n), h(t))),
    ("a page of 4,095 bytes", "p %s %s %d %s" % (h(keys[k]), h(file_ids[f]), pno, h(by_py[0][:-1]))),
    ("a page of 4,097 bytes", "p %s %s %d %s" % (h(keys[k]), h(file_ids[f]), pno, h(by_py[0] + b"\x00"))),
    ("a page of none", "p %s %s %d -" % (h(keys[k]), h(file_ids[f]), pno)),
    ("a sealed message shorter than its tag", "o %s %s - %s" % (h(keys[k]), h(n), "00" * 15)),
    ("a data key of 31 bytes", "w %s 1 %s - %s" % (h(keys[k]), h(n), "00" * 31)),
    ("a wrapped key of 71 bytes", "u %s 1 - %s" % (h(keys[k]), "00" * 71)),
    ("a wrapping key id of 2^32", "w %s %d %s - %s" % (h(keys[k]), 1 << 32, h(n), "00" * 32)),
]
out = ask([line for _, line in shapes])
for (name, _), o in zip(shapes, out):
    check("refused with its tag: %s" % name, o == "refused seal-shape", o[:60])

print("%d failed" % fails if fails else "all passed")
sys.exit(1 if fails else 0)
