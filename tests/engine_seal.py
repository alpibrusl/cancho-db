#!/usr/bin/env python3
"""Sealed page files (docs/m3-engine.md 6ed, slice X2): the server, the export tool and the test program with `pagekey=FILE`, and `keys pagekey`.

    python3 tests/engine_seal.py build/engine build/enginecheck build/logexport build/keys

- `keys pagekey` makes a key file of 64 hexadecimal digits, mode 0600, never over one;
- a sealed server is written, stopped and started again, and answers what it was given; page 0 is the header, every other page names its data key;
- what must be refused at start, each with its tag on standard error, status 4 and nothing listened on: a sealed file with no key (`engine-key-missing`),
  a key on a plain file (`engine-key-plain`), another key (`engine-key-wrong`), a key file of mode 0640 or a link (`engine-key-mode`), not 64 hexadecimal
  digits or not there (`engine-key-unreadable`), both header slots damaged (`engine-key-damaged`); a page swapped with another of the file, a page of another
  file sealed under the same key, a bit flipped in a page's key id, nonce, ciphertext or tag (`engine-page-unauthentic`); the file cut in a page and at a
  page boundary (`engine-damaged`, status 5); one slot damaged is not a refusal;
- the same in `logexport` (`export-key-*`, `export-page-unauthentic`, status 1), and `logexport pages` copying the sealed bytes, a server started on the copy;
- a page that does not open, met by a statement: `engine-page-unauthentic`;
- the needle test: 600 rows of planted values in a table of a planted name, half erased, a commit and a sweep; no planted value, no table name and no salt in
  the sealed file, where the same run on a plain file finds them (so that the test can fail).
"""
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import hashlib

SERVER, HARNESS, EXPORT, KEYS = sys.argv[1:5]
sys.argv = ["engine_wire.py", SERVER, HARNESS, "1", "1"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_wire as ew  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import seal as xr  # noqa: E402  (tools/seal.py: X1's independent reading of C2SP, not the engine's code)

FAILED = []
rng = random.Random(7)


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "   " + repr(detail)[:400]), flush=True)
    if not ok:
        FAILED.append(name)


def keyfile(path, hexkey=None, mode=0o600):
    with open(path, "w") as f:
        f.write((hexkey if hexkey is not None else os.urandom(32).hex()) + "\n")
    os.chmod(path, mode)
    return path


def start(path, *words, log=True):
    """A server on `path` with `words` after its port: (process, port) if it listens, else (status, what it said)."""
    port = ew.free_port()
    args = [SERVER, path, str(port)]
    if log:
        with open(path + ".log.key", "w") as f:
            f.write(bytes(range(32)).hex() + "\n")
        args.append(path + ".log.key")
    p = subprocess.Popen(args + list(words), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, preexec_fn=ew.die_with_parent)
    line = p.stderr.readline()
    if line == b"listening\n":
        ew.STARTED.append(p)
        return p, port
    try:
        rest = p.communicate(timeout=30)[1]
    except subprocess.TimeoutExpired:
        p.kill()
        rest = p.communicate()[1]
    return p.returncode, (line + rest).decode(errors="replace")


def stop(p):
    p.send_signal(signal.SIGTERM)
    p.wait()
    p.stderr.close()


def refused(name, path, words, tag, status=4, log=True):
    got = start(path, *words, log=log)
    if not isinstance(got[0], int):
        stop(got[0])
        check(name + ": refused " + tag, False, "it listened")
        return
    check(name + ": refused %s, status %d, nothing listened on" % (tag, status), got[0] == status and ("engine: refused %s\n" % tag) in got[1] and "listening" not in got[1], got)


def export(path, what, *words):
    r = subprocess.run([EXPORT, path, what] + list(words), capture_output=True, timeout=60)
    return r.returncode, r.stdout, r.stderr.decode(errors="replace")


def export_refused(name, path, words, tag):
    st, out, err = export(path, "anchor", *words)
    check("logexport, " + name + ": refused " + tag, st == 1 and ("refused %s\n" % tag) in err and not out, (st, err, out[:60]))


def pages_of(path):
    data = open(path, "rb").read()
    return data, [i for i in range(3, len(data) // 4096) if data[4096 * i:4096 * i + 4096] != bytes(4096)]


def write_page(path, i, page):
    with open(path, "r+b") as f:
        f.seek(4096 * i)
        f.write(page)


def flip(path, at, bit=0):
    with open(path, "r+b") as f:
        f.seek(at)
        b = f.read(1)[0]
        f.seek(at)
        f.write(bytes([b ^ (1 << bit)]))


def fill(port, table, n, tag):
    c = ew.Client(port)
    c.query("create table %s (k integer primary key, v text)" % table)
    for i in range(n):
        c.query("insert into %s values (%d, '%s%05d')" % (table, i, tag, i))
    c.close()


def rows(port, table):
    c = ew.Client(port)
    got = c.query("select k, v from %s order by k" % table)
    c.close()
    return got[4]


with tempfile.TemporaryDirectory() as d:
    j = lambda *a: os.path.join(d, *a)

    # ---- keys pagekey
    r = subprocess.run([KEYS, "pagekey", j("made.key")], capture_output=True, text=True)
    text = open(j("made.key")).read() if os.path.exists(j("made.key")) else ""
    mode = os.stat(j("made.key")).st_mode & 0o777 if os.path.exists(j("made.key")) else None
    check("keys pagekey makes a key file: 64 lowercase hexadecimal digits and a newline, mode 0600, nothing on either stream",
          r.returncode == 0 and len(text) == 65 and all(c in "0123456789abcdef" for c in text[:64]) and text[64] == "\n" and mode == 0o600 and not r.stdout and not r.stderr,
          (r.returncode, r.stderr, len(text), oct(mode or 0)))
    again = subprocess.run([KEYS, "pagekey", j("made.key")], capture_output=True, text=True)
    check("keys pagekey never writes over a file: keys-exists, status 1, the key as it was", again.returncode == 1 and "keys-exists" in again.stderr and open(j("made.key")).read() == text,
          (again.returncode, again.stderr))
    other = subprocess.run([KEYS, "pagekey", j("other.key")], capture_output=True, text=True)
    check("two keys made are not the same", other.returncode == 0 and open(j("other.key")).read() != text)
    K = j("made.key")
    PK = "pagekey=" + K

    # ---- a sealed server: written, stopped, started again
    got = start(j("s.db"), PK)
    ok = not isinstance(got[0], int)
    check("a server starts on a new file with pagekey=", ok, got)
    if not ok:
        print("%d failed" % 1)
        sys.exit(1)
    fill(got[1], "secretive", 200, "planted")
    stop(got[0])
    p, port = start(j("s.db"), PK)
    back = rows(port, "secretive")
    stop(p)
    check("started again with its key it answers the 200 rows it was given", back == [[b"%d" % i, b"planted%05d" % i] for i in range(200)], back[:3])
    p, port = start(j("s.db"), PK)
    stop(p)
    data, named = pages_of(j("s.db"))
    check("page 0 is the header: the magic in both slots", data[0:8] == b"CHODBPK1" and data[2048:2056] == b"CHODBPK1", data[:16])
    check("every page after the header names data key 1 in its first four bytes (%d pages)" % (len(data) // 4096 - 1),
          all(data[4096 * i:4096 * i + 4] == b"\0\0\0\1" for i in range(1, len(data) // 4096) if data[4096 * i:4096 * i + 4096] != bytes(4096)))
    check("nothing the server was given is in the sealed file: no planted value, no table name", b"planted" not in data and b"secretive" not in data)
    # the file read by tools/seal.py alone: the KEK's fingerprint, the data key unwrapped from slot 0 with the slot's first 70 bytes as its context, and
    # every page opened under the header's file id and its own number
    kek = bytes.fromhex(open(K).read().strip())
    slot = data[:2048]
    fid = slot[17:33]
    try:
        dek = xr.unwrap_key(kek, 1, slot[:70], slot[74:146])
    except xr.Refused:
        dek = None
    check("the independent reading: the header's fingerprint is SHA-256 of the KEK's domain and the KEK, and its data key unwraps", slot[33:65] == hashlib.sha256(b"cancho-db/kek/v1\0" + kek).digest() and dek is not None)
    texts, shut = {}, []
    for i in range(1, len(data) // 4096):
        if data[4096 * i:4096 * i + 4096] != bytes(4096):
            try:
                texts[i] = xr.open_page(dek or bytes(32), fid, i, data[4096 * i:4096 * i + 4096])
            except xr.Refused:
                shut.append(i)
    check("the independent reading opens every page (%d) under the header's file id and its own number" % len(texts), not shut and len(texts) > 20, shut[:5])
    plain_text = b"".join(texts.values())
    check("and what it opens holds the rows the server was given (the sealed file is the database, not noise)", b"planted00199" in plain_text and b"secretive" in plain_text)
    nonces = [data[4096 * i + 4:4096 * i + 28] for i in range(1, len(data) // 4096) if data[4096 * i:4096 * i + 4096] != bytes(4096)]
    check("every page has a nonce of its own: no two of the %d share one" % len(nonces), len(set(nonces)) == len(nonces))

    # ---- a plain file beside it, for the refusals that need one
    p, port = start(j("plain.db"))
    fill(port, "openly", 20, "clear")
    stop(p)
    pdata = open(j("plain.db"), "rb").read()
    check("the same on a plain file is there to be found (the check above can fail)", b"clear00001" in pdata and b"openly" in pdata)

    # ---- refusals at start
    def copy(name):
        shutil.copy(j("s.db"), j(name))
        return j(name)

    refused("a sealed file with no key", copy("nokey.db"), [], "engine-key-missing")
    refused("a key on a plain file", j("plain.db"), [PK], "engine-key-plain")
    refused("another key", copy("other.db"), ["pagekey=" + j("other.key")], "engine-key-wrong")
    refused("a key file of mode 0640", copy("m.db"), ["pagekey=" + keyfile(j("loose.key"), open(K).read().strip(), 0o640)], "engine-key-mode")
    os.symlink(K, j("link.key"))
    refused("a key file that is a link", copy("l.db"), ["pagekey=" + j("link.key")], "engine-key-mode")
    for why, body in (("not hexadecimal", "not a key at all, not 64 digits of hex, padding" + "x" * 15), ("63 digits", open(K).read()[:63]),
                      ("upper case", open(K).read()[:64].upper()), ("65 digits", open(K).read()[:64] + "a")):
        refused("a key file of " + why, copy("u.db"), ["pagekey=" + keyfile(j("bad.key"), body)], "engine-key-unreadable")
    refused("a key file that is not there", copy("n.db"), ["pagekey=" + j("nosuch.key")], "engine-key-unreadable")
    both = copy("both.db")
    flip(both, 120)
    flip(both, 2048 + 120)
    refused("both header slots damaged", both, [PK], "engine-key-damaged")
    tails = copy("tails.db")
    flip(tails, 1000)
    flip(tails, 2048 + 1000)
    refused("a byte after the last key changed in both slots (no tag covers it: the slot must be zeros there)", tails, [PK], "engine-key-damaged")
    one = copy("one.db")
    flip(one, 120)
    flip(one, 1000)
    got = start(one, PK)
    check("one header slot damaged: the other is the header, and the server starts", not isinstance(got[0], int), got)
    if not isinstance(got[0], int):
        check("and answers its rows", rows(got[1], "secretive")[-1:] == [[b"199", b"planted00199"]])
        stop(got[0])
    fresh = j("torn.db")
    with open(fresh, "wb") as f:
        f.write(bytes(1000))
    got = start(fresh, PK)
    check("a file of fewer than 4,096 bytes and no header (a header torn as it was first written): a header made again, the server starts", not isinstance(got[0], int), got)
    if not isinstance(got[0], int):
        stop(got[0])

    a, b = rng.sample(named, 2)
    sw = copy("swap.db")
    write_page(sw, a, data[4096 * b:4096 * b + 4096])
    write_page(sw, b, data[4096 * a:4096 * a + 4096])
    refused("two pages of the file swapped (%d and %d)" % (a, b), sw, [PK], "engine-page-unauthentic")
    # a file of its own under the same key, written the same way: its page of a number put in this one at that number
    p, port = start(j("twin.db"), PK)
    fill(port, "secretive", 200, "planted")
    stop(p)
    p, port = start(j("twin.db"), PK)
    stop(p)
    tdata, tnamed = pages_of(j("twin.db"))
    tnonces = set(tdata[4096 * i + 4:4096 * i + 28] for i in range(1, len(tdata) // 4096) if tdata[4096 * i:4096 * i + 4096] != bytes(4096))
    check("two files under one key, written the same way, share no nonce", not (tnonces & set(nonces)), len(tnonces & set(nonces)))
    both_named = sorted(set(named) & set(tnamed))
    x = both_named[len(both_named) // 2]
    fo = copy("foreign.db")
    write_page(fo, x, tdata[4096 * x:4096 * x + 4096])
    refused("page %d of another file sealed under the same key, at its own number" % x, fo, [PK], "engine-page-unauthentic")
    for what, off in (("the key id", 3), ("the nonce's first half", 9), ("the nonce's second half", 22), ("the ciphertext", 2000), ("the ciphertext's last byte", 4079), ("the tag", 4080), ("the tag's last byte", 4095)):
        for i in rng.sample(named, 2):
            fl = copy("flip.db")
            flip(fl, 4096 * i + off, rng.randrange(8))
            refused("a bit flipped in %s of page %d" % (what, i), fl, [PK], "engine-page-unauthentic")
    last = max(named)
    cut = copy("cut.db")
    os.truncate(cut, 4096 * last + 2000)
    refused("the file cut inside page %d, the last a tree names" % last, cut, [PK], "engine-damaged", status=5)
    cut2 = copy("cut2.db")
    os.truncate(cut2, 4096 * last)
    refused("the file cut at the boundary before page %d" % last, cut2, [PK], "engine-damaged", status=5)

    # ---- a page that does not open, met by the test program: it reads the superblocks and the catalog when it starts, and the rest when a statement needs it.
    # Half the pages a tree names, flipped, until a run whose start read none of them (the catalog is one page): that run's statements meet them
    met = None
    loaded = 0
    for attempt in range(12):
        st = copy("stmt.db")
        for i in rng.sample(named, len(named) // 2):
            flip(st, 4096 * i + 1000)
        r = subprocess.run([HARNESS, st, PK], input="select count(*) from secretive\nselect k from secretive where k = 150\n", capture_output=True, text=True, timeout=60)
        if r.returncode == 4 and r.stdout == "refused engine-page-unauthentic\n":
            loaded += 1
            continue
        met = r
        break
    # a file the test program wrote and committed (its catalog the last page, as no sweep has freed one), cut inside that page: the start reads it short,
    # which is a file cut, not a page that does not open
    cs = j("cutstmt.db")
    subprocess.run([HARNESS, cs, PK], input="create table c (k integer primary key)\ninsert into c values (1)\n!commit\n", capture_output=True, text=True, timeout=60)
    os.truncate(cs, os.path.getsize(cs) - 2000)
    r = subprocess.run([HARNESS, cs, PK], input="select k from c\n", capture_output=True, text=True, timeout=60)
    check("a file cut inside its catalog page, read by the test program as it starts: damaged (status 5), not unauthentic (%s)" % r.stdout.split("\n")[0],
          r.returncode == 5 and "unauthentic" not in r.stdout + r.stderr, (r.returncode, r.stdout[:200]))
    allf = copy("allflip.db")
    for i in named:
        flip(allf, 4096 * i + 1000)
    r = subprocess.run([HARNESS, allf, PK], input="select count(*) from secretive\n", capture_output=True, text=True, timeout=60)
    check("every page a tree names flipped: the test program refuses engine-page-unauthentic as it starts (the catalog), status 4, and runs nothing",
          r.returncode == 4 and r.stdout == "refused engine-page-unauthentic\n", (r.returncode, r.stdout[:200]))
    check("a statement that meets a page that does not open is refused engine-page-unauthentic, and answers nothing of it",
          met is not None and met.returncode == 0 and met.stdout.count("refused engine-page-unauthentic\n") == 2 and "err " not in met.stdout and "planted" not in met.stdout and "engine-damaged" not in met.stdout, met and (met.returncode, met.stdout[:300], met.stderr[:200]))
    r = subprocess.run([HARNESS, copy("h.db")], input="select count(*) from secretive\n", capture_output=True, text=True, timeout=60)
    check("the test program on a sealed file with no key: refused engine-key-missing, status 4", r.returncode == 4 and "engine-key-missing" in r.stderr, (r.returncode, r.stderr))

    # a new sealed file stopped while its first commit was written (the test program's crash hook): its superblocks were never written, which is no page
    # that did not open but a file that is not a database yet, as on a plain file
    for n in (1, 2):
        nf = j("new%d.db" % n)
        subprocess.run([HARNESS, nf, str(n), "0", PK], input="create table t (k integer primary key)\n", capture_output=True, text=True, timeout=60)
        r = subprocess.run([HARNESS, nf, PK], input="select k from t\n", capture_output=True, text=True, timeout=60)
        check("a new sealed file stopped at step %d: not a page that did not open (%s)" % (n, r.stdout.split("\n")[0]), "unauthentic" not in r.stdout + r.stderr and r.returncode in (0, 5), (r.returncode, r.stdout[:200]))

    # ---- logexport
    st_, out, err = export(j("s.db"), "anchor", PK)
    check("logexport with the key exports from a sealed file", st_ == 0 and out.startswith(b"anchor "), (st_, err))
    export_refused("a sealed file with no key", j("s.db"), [], "export-key-missing")
    export_refused("a key on a plain file", j("plain.db"), [PK], "export-key-plain")
    export_refused("another key", j("s.db"), ["pagekey=" + j("other.key")], "export-key-wrong")
    export_refused("a key file of mode 0640", j("s.db"), ["pagekey=" + j("loose.key")], "export-key-mode")
    export_refused("a key file that is a link", j("s.db"), ["pagekey=" + j("link.key")], "export-key-mode")
    export_refused("a key file that is not one", j("s.db"), ["pagekey=" + j("bad.key")], "export-key-unreadable")
    export_refused("both header slots damaged", both, [PK], "export-key-damaged")
    export_refused("every page a tree names with a bit flipped (anchor reads the log's head only)", allf, [PK], "export-page-unauthentic")
    st_, out, err = export(j("s.db"), "live", PK)
    check("logexport live from the sealed file holds the rows (in hexadecimal, as the dump writes values)", st_ == 0 and b"planted00042".hex().encode() in out, (st_, err))
    st_, out, err = export(j("s.db"), "pages", PK)
    cur, _ = pages_of(j("s.db"))
    same_pages = st_ == 0 and len(out) == len(cur) and out[:4096] == cur[:4096] and all(out[4096 * i:4096 * i + 4096] == cur[4096 * i:4096 * i + 4096] for i in range(3, len(cur) // 4096))
    check("logexport pages copies the sealed bytes as they are: the header and every page after the superblocks", same_pages, (st_, err, len(out), len(cur)))
    check("and the copy holds no planted value", b"planted" not in out and b"secretive" not in out)
    with open(j("copy.db"), "wb") as f:
        f.write(out)
    got = start(j("copy.db"), PK)
    check("a server starts on the copy with the same key, and answers the rows", not isinstance(got[0], int) and rows(got[1], "secretive")[-1:] == [[b"199", b"planted00199"]], got)
    if not isinstance(got[0], int):
        stop(got[0])
    st_, out, err = export(j("s.db"), "pages")
    check("logexport pages with no key: refused export-key-missing", st_ == 1 and "export-key-missing" in err and not out, (st_, err))

    # ---- the needle test, through the test program
    def needle(path, words):
        name = "needle_" + "".join(rng.choice("bcdfghjklmnpqrstvwxz") for _ in range(12))
        vals = ["nd%04d%s" % (i, "".join(rng.choice("bcdfghjklmnpqrstvwxz") for _ in range(24))) for i in range(600)]
        lines = ["!log " + bytes(range(32)).hex(), "create table %s (k text primary key, v text)" % name]
        lines += ["insert into %s values ('k%s', '%s')" % (name, v[2:14], v) for v in vals]
        lines += ["!commit"]
        gone = sorted(rng.sample(range(600), 300))
        lines += ["!erase delete from %s where k = 'k%s'" % (name, vals[i][2:14]) for i in gone]
        lines += ["!commit", "!commit", "!sweep", "!rows " + name]
        r = subprocess.run([HARNESS, path] + words, input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=600)
        out = r.stdout.split("\n")
        salts = [bytes.fromhex(l.split()[2]) for l in out if l.startswith("D ")] + [bytes.fromhex(l.split()[4]) for l in out if l.startswith("D ")]
        erased = sum(1 for l in out if l.startswith("ok ERASE"))
        kept = [vals[i] for i in range(600) if i not in set(gone)]
        filedata = open(path, "rb").read()
        found_vals = sum(1 for v in kept if v.encode() in filedata)
        found_gone = sum(1 for i in gone if vals[i].encode() in filedata)
        found_salts = sum(1 for s in salts if s in filedata)
        return r.returncode, erased, len(salts), found_vals, found_gone, found_salts, name.encode() in filedata, out[-3:]

    sealed = needle(j("needle-sealed.db"), [PK])
    plain = needle(j("needle-plain.db"), [])
    check("the needle test, plain: 300 rows erased, the live half's 300 values, the table's name and the salts are in the file (it can fail)",
          plain[1] == 300 and plain[3] == 300 and plain[4] == 0 and plain[5] > 0 and plain[6], plain)
    check("the needle test, sealed: 300 rows erased; no value (of 600), no table name and none of the %d salts in the file" % sealed[2],
          sealed[0] == 0 and sealed[1] == 300 and sealed[2] >= 600 and sealed[3] == 0 and sealed[4] == 0 and sealed[5] == 0 and not sealed[6], sealed)

ew.stop_all()
print("%d failed" % len(FAILED) if FAILED else "all passed")
sys.exit(1 if FAILED else 0)
