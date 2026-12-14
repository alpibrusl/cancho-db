#!/usr/bin/env python3
"""Commits the agent attests (docs/m3-engine.md 6de): the server sends each commit's record to a session that logged in by challenge, the sidecar
(proxy/sidecar.cho, built as build/sidecar) checks it and attests it, and the verifier holds the log to the attestations.

    python3 tests/engine_attest.py ENGINE_SERVER ENGINECHECK

  * Through the sidecar, every commit is attested: statements one at a time, a transaction, a fork, a write on the branch and a merge; the log, its tokens,
    statements and attestations verified with `--require-attest`.
  * The store altered: an attestation dropped (`commit-unattested`), one altered and one copied onto another commit (`attest-bad-signature`), one for no commit
    (`attest-unknown-commit`), a wrong magic and a cut store.
  * A commit the server makes in the agent's name (a login with the seed, as a server that kept it could): `commit-unattested`.
  * A record changed between the server and the sidecar (a shim that re-signs it with the log's key): another token, branch, time, an earlier seq, one statement
    more, an effect the token does not allow, and one not re-signed: the sidecar attests none of them, says why, and the verifier reports the commit unattested.
  * The server refuses an attestation that is not 96 bytes, one for no commit, one not signed by the token's last key, and one from a password login.
  * A commit made before its token expired is attested after it.
"""
import hashlib
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import engine_wire as ew  # noqa: E402
import engine_branches as eb  # noqa: E402
import engine_challenge as ec  # noqa: E402
import verify as vf  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

check, Server, Client, mint, message = ew.check, ew.Server, ew.Client, ew.mint, ew.message
ALL = "r:*,w:*,d:*,c:*,n:*"
LOG_KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))


class Sidecar:
    def __init__(self, d, server_port, password):
        pwf = os.path.join(d, "pw%d" % server_port)
        with open(pwf, "w") as f:
            f.write(password)
        self.port = ew.free_port()
        self.p = subprocess.Popen([os.environ.get("SIDECAR", os.path.join(ROOT, "build/sidecar")), str(self.port), "127.0.0.1", str(server_port), pwf],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        ew.STARTED.append(self.p)  # ended however the test ends, or it holds the runner's pipe open (a mutant waited out its 900 s so)
        assert self.p.stderr.readline().strip() == "sidecar: listening"

    def stop(self):
        time.sleep(0.3)
        self.p.kill()
        return self.p.stderr.read()


def exported(path):
    """The log and its stores out of the page file, the three verifiers' first lines (as engine_branches checks them), and the attestations."""
    d = os.path.dirname(path)
    eb.verify_all(path, "attest")
    with open(os.path.join(d, "attest"), "wb") as f:
        f.write(subprocess.run([os.environ.get("LOGEXPORT", os.path.join(ROOT, "build/logexport")), path, "attest"], capture_output=True, check=True).stdout)
    return d


def verdict(d, attest=None, require=True):
    """verify.py over the exported log with the attestations (`attest`: other bytes in their place)."""
    a = os.path.join(d, "attest")
    if attest is not None:
        a = os.path.join(d, "attest.alt")
        with open(a, "wb") as f:
            f.write(attest)
    args = [sys.executable, os.path.join(ROOT, "tools/verify.py"), os.path.join(d, "log"), "--root", mint("root"), "--tokens", os.path.join(d, "tokens"),
            "--stmts", os.path.join(d, "stmts"), "--attest", a] + (["--require-attest"] if require else [])
    return subprocess.run(args, capture_output=True, text=True).stdout.strip()


def entries(data):
    out, at = [], 8
    while at < len(data):
        (n,) = struct.unpack(">I", data[at:at + 4])
        out.append(data[at + 4:at + 4 + n])
        at += 4 + n
    return out


def store(items):
    return b"CHODBAT1" + b"".join(struct.pack(">I", len(x)) + x for x in items)


def through_sidecar(d):
    path = os.path.join(d, "a.db")
    srv = Server(path, login=True)
    pw = mint("password", "--effects", ALL)
    sc = Sidecar(d, srv.port, pw)
    m = Client(sc.port, database="main")
    m.query("create table t (k integer primary key, v text)")
    m.query("insert into t values (1, 'a')")
    m.query("insert into t values (2, 'b'); insert into t values (3, 'c')")
    # more commits than the server's queue of attestations holds (16): each written and the queue emptied, or the 17th would be refused
    for k in range(100, 120):
        m.query("insert into t values (%d, 'n')" % k)
    m.query("delete from t where k >= 100")
    m.query("begin")
    m.query("update t set v = 'B' where k = 2")
    m.query("delete from t where k = 3")
    m.query("commit")
    # as a driver writes: the extended protocol, an unnamed statement and a named one (the sidecar counts each Execute)
    m.extended("insert into t values ($1, $2)", ["4", "d"])
    m.prepare(b"del", "delete from t where k = $1")
    m.run_named(b"del", ["4"])
    fork = m.query("select cancho_fork('feat')")
    f = Client(sc.port, database="feat")
    f.query("insert into t values (10, 'f')")
    merged = m.query("select cancho_merge('feat')")
    check("a session through the sidecar works as any: writes, a transaction, a fork, a branch, a merge", fork[4] == [[b"feat"]] and merged[4] == [[b"1"]]
          and m.query("select k, v from t order by k")[4] == [[b"1", b"a"], [b"2", b"B"], [b"10", b"f"]], (fork[:5], merged[:5]))
    m.close()
    f.close()
    said = sc.stop()
    srv.stop()
    d2 = exported(path)
    v = verdict(d2)
    n = int(v.split("commits=")[1].split()[0]) if v.startswith("ok") else -1
    check("every commit attested: the three verifiers' L2, and verify.py with --require-attest (attested = commits)",
          v.startswith("ok") and "attested=%d" % n in v and n == said.count("sidecar: attested"), (v, said[-300:]))
    data = open(os.path.join(d2, "attest"), "rb").read()
    items = entries(data)
    ids = vf.commit_ids(open(os.path.join(d2, "log"), "rb").read())
    other = [i for i in ids if i != items[0][:32]][0]
    cases = [
        ("an attestation dropped (every copy: a fork carries those before it)", store([x for x in items if x[:32] != items[0][:32]]), "reject rule=commit-unattested"),
        ("a signature altered", store([items[0][:40] + bytes([items[0][40] ^ 1]) + items[0][41:]] + items[1:]), "reject rule=attest-bad-signature"),
        ("one copied onto another commit", store([other + items[0][32:]] + items[1:]), "reject rule=attest-bad-signature"),
        ("one for no commit", store(items + [bytes(32) + items[0][32:]]), "reject rule=attest-unknown-commit"),
        ("a store with another magic", b"CHODBAT2" + data[8:], "reject rule=attest-bad-magic"),
        ("a store cut short", data[:-10], "reject rule=attest-truncated"),
        ("an entry that is not 96 bytes", store(items + [items[0][:95]]), "reject rule=attest-bad-encoding"),
    ]
    for name, alt, want in cases:
        got = verdict(d2, alt)
        check("the store altered, %s: %s" % (name, want), got.startswith(want), got)
    without = verdict(d2, store([x for x in items if x[:32] != items[0][:32]]), require=False)
    check("without --require-attest the verdict counts the attested commits", without.startswith("ok") and "attested=%d" % (len({x[:32] for x in items}) - 1) in without, without)


def impersonated(d):
    path = os.path.join(d, "i.db")
    srv = Server(path, login=True)
    pw = mint("password", "--effects", ALL)
    sc = Sidecar(d, srv.port, pw)
    m = Client(sc.port, database="main")
    m.query("create table t (k integer primary key)")
    m.close()
    sc.stop()
    # what a server that kept the seed could do: a login with it, and a commit in the agent's name
    s = Client(srv.port, password=pw, database="main")
    s.query("insert into t values (666)")
    s.close()
    srv.stop()
    v = verdict(exported(path))
    check("a commit made in the agent's name without the agent (a login with the seed): commit-unattested, at that commit", v == "reject rule=commit-unattested record=1", v)


def fields(enc):
    """Where the fields a shim changes are in a commit's encoding."""
    r = vf.Reader(enc)
    r.u16()
    r.take(32 * r.count())
    at = {"branch": r.at}
    r.take(r.u16())
    at["seq"] = r.at
    r.u64()
    r.take(32)
    at["stmts"] = r.at
    r.take(32 * r.count())
    at["effects"] = r.at
    for _ in range(r.count()):
        r.u8()
        r.b16()
    at["token"] = r.at
    return at


def change(enc, how):
    f = fields(enc)
    if how == "token":
        return enc[:f["token"]] + bytes([enc[f["token"]] ^ 1]) + enc[f["token"] + 1:]
    if how == "branch":
        n = struct.unpack(">H", enc[f["branch"]:f["branch"] + 2])[0]
        return enc[:f["branch"]] + struct.pack(">H", 4) + b"feat" + enc[f["branch"] + 2 + n:]
    if how == "time":
        t = struct.unpack(">Q", enc[-8:])[0]
        return enc[:-8] + struct.pack(">Q", t + 60000)
    if how == "seq":
        return enc[:f["seq"]] + struct.pack(">Q", 0) + enc[f["seq"] + 8:]
    if how == "stmts":
        n = struct.unpack(">I", enc[f["stmts"]:f["stmts"] + 4])[0]
        return enc[:f["stmts"]] + struct.pack(">I", n + 1) + enc[f["stmts"] + 4:f["stmts"] + 4 + 32 * n] + bytes(32) + enc[f["stmts"] + 4 + 32 * n:]
    if how == "effect":
        r = vf.Reader(enc[f["effects"]:])
        effs = [(r.u8(), r.b16()) for _ in range(r.count())]
        effs = sorted(effs + [(1, b"other")])
        new = struct.pack(">I", len(effs)) + b"".join(bytes([k]) + struct.pack(">H", len(t)) + t for k, t in effs)
        return enc[:f["effects"]] + new + enc[f["token"]:]
    return enc


class Shim:
    """A relay between the sidecar and the server that changes the record of the `nth` commit it sees, and re-signs it with the log's key (unless `how` is
    `unsigned`)."""

    def __init__(self, server_port, how, nth):
        self.how, self.nth, self.seen = how, nth, 0
        self.ls = socket.socket()
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(4)
        self.port, self.server = self.ls.getsockname()[1], server_port
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            c, _ = self.ls.accept()
            s = socket.create_connection(("127.0.0.1", self.server))
            threading.Thread(target=self.pump, args=(c, s), daemon=True).start()
            threading.Thread(target=self.down, args=(s, c), daemon=True).start()

    @staticmethod
    def end(a, b):
        """One side ended: so do both, as a relay must (else the sidecar waits on a server that has gone)."""
        for x in (a, b):
            try:
                x.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def pump(self, a, b):
        try:
            while True:
                x = a.recv(65536)
                if not x:
                    return
                b.sendall(x)
        except OSError:
            return
        finally:
            self.end(a, b)

    def down(self, s, c):
        buf = b""
        try:
            while True:
                x = s.recv(65536)
                if not x:
                    return
                buf += x
                out = b""
                while len(buf) >= 5 and len(buf) >= 1 + struct.unpack(">I", buf[1:5])[0]:
                    n = 1 + struct.unpack(">I", buf[1:5])[0]
                    m, buf = buf[:n], buf[n:]
                    if m[:1] == b"S" and m[5:].startswith(b"cancho_commit\0"):
                        self.seen += 1
                        if self.seen == self.nth:
                            rec = bytes.fromhex(m[5 + 14:].rstrip(b"\0").decode())
                            ln = struct.unpack(">I", rec[:4])[0]
                            enc = change(rec[4:4 + ln], self.how)
                            sig = rec[4 + ln:] if self.how == "unsigned" else LOG_KEY.sign(hashlib.sha256(vf.DOMAIN + enc).digest())
                            if self.how == "unsigned":
                                enc = change(rec[4:4 + ln], "time")
                            body = b"cancho_commit\0" + (struct.pack(">I", len(enc)) + enc + sig).hex().encode() + b"\0"
                            m = message(b"S", body)
                    out += m
                c.sendall(out)
        except OSError:
            return
        finally:
            self.end(s, c)


def shimmed(d):
    for how, why, token in [
            ("token", "another token", ALL), ("branch", "another branch", ALL), ("time", "a time more than 30 s", ALL),
            ("seq", "a seq not after the last attested", ALL), ("stmts", "more statements than were sent", ALL),
            ("effect", "an effect the token does not allow", "r:*,w:t,d:*"), ("unsigned", "not signed by the log key", ALL)]:
        path = os.path.join(d, "s_%s.db" % how)
        srv = Server(path, login=True)
        shim = Shim(srv.port, how, 2)
        sc = Sidecar(d, shim.port, mint("password", "--effects", token))
        try:
            m = Client(sc.port, database="main")
            m.query("create table t (k integer primary key)")
            m.query("insert into t values (1)")
            m.query("insert into t values (2)")
            m.close()
        except (EOFError, OSError) as e:
            print("note: the connection through the sidecar ended (%s): %r" % (how, e))
        said = sc.stop()
        srv.stop()
        v = verdict(exported(path))
        check("a record changed in flight (%s): the sidecar does not attest it (%s), and the commit is unattested" % (how, why),
              why in said and v == "reject rule=commit-unattested record=1", (v, said[-400:]))


def refused_by_server(d):
    srv = Server(os.path.join(d, "r.db"), login=True)
    pw = mint("password", "--effects", ALL)
    tok, seed = ec.split(pw)
    key = Ed25519PrivateKey.from_private_bytes(seed)
    c = ec.Challenge(srv.port, tok, seed)
    c.query("create table t (k integer primary key)")
    c.s.close()
    s = Client(srv.port, password=pw, database="main")
    last = s.query("select cancho_last_commit()")[4][0][1].decode()
    s.close()
    ident = bytes.fromhex(last)
    cases = [
        ("an attestation that is not 96 bytes", ident + key.sign(vf.ATTEST_DOMAIN + ident)[:63], "attest-malformed"),
        ("one for no commit", bytes(32) + key.sign(vf.ATTEST_DOMAIN + bytes(32)), "attest-unknown-commit"),
        ("one not signed by the token's last key", ident + Ed25519PrivateKey.generate().sign(vf.ATTEST_DOMAIN + ident), "attest-bad-signature"),
    ]
    for name, body, tag in cases:
        c = ec.Challenge(srv.port, tok, seed)
        c.send(message(b"a", body))
        got = c.rest()
        errs = [b for t, b in got if t == b"E"]
        check("the server refuses %s (%s) and ends the connection" % (name, tag), errs and tag.encode() in errs[0], got[:2])
        c.s.close()
    p = Client(srv.port, password=pw, database="main")
    p.s.sendall(message(b"a", ident + key.sign(vf.ATTEST_DOMAIN + ident)))
    got = p.until_ready() if False else []
    try:
        while True:
            t, b = p.msg()
            got.append((t, b))
            if t == b"E":
                break
    except (EOFError, OSError):
        pass
    errs = [b for t, b in got if t == b"E"]
    check("and one from a session that logged in with the password (attest-malformed)", errs and b"attest-malformed" in errs[0], got[:2])
    srv.stop()


def records(c, sql):
    """A query on a raw challenge session: the commit records the server sent (as ParameterStatus) and the rest."""
    c.send(message(b"Q", sql.encode() + b"\0"))
    recs = []
    for t, b in c.rest():
        if t == b"S" and b.startswith(b"cancho_commit\0"):
            rec = bytes.fromhex(b[14:].rstrip(b"\0").decode())
            n = struct.unpack(">I", rec[:4])[0]
            recs.append(hashlib.sha256(vf.DOMAIN + rec[4:4 + n]).digest())
    return recs


def timing(d):
    """An attestation that arrives while its session is in a transaction, or while another connection's transaction holds the database, is written once
    those end, and survives them."""
    path = os.path.join(d, "w.db")
    srv = Server(path, login=True)
    pw = mint("password", "--effects", ALL)
    tok, seed = ec.split(pw)
    key = Ed25519PrivateKey.from_private_bytes(seed)
    c = ec.Challenge(srv.port, tok, seed)
    first = records(c, "create table t (k integer primary key)")
    c.send(message(b"Q", b"begin\0"))
    c.rest()
    c.send(message(b"a", first[0] + key.sign(vf.ATTEST_DOMAIN + first[0])))
    second = records(c, "insert into t values (1)") + records(c, "commit")
    c.send(message(b"a", second[0] + key.sign(vf.ATTEST_DOMAIN + second[0])))
    # another connection's transaction holds the database while the third attestation arrives
    third = records(c, "insert into t values (2)")
    other = Client(srv.port, password=pw, database="main")
    other.query("begin")
    c.send(message(b"a", third[0] + key.sign(vf.ATTEST_DOMAIN + third[0])))
    time.sleep(0.3)
    other.query("insert into t values (3)")
    other.query("commit")
    other.close()
    c.query("select 1 from t")
    c.s.close()
    srv.stop()
    d2 = exported(path)
    got = {x[:32] for x in entries(open(os.path.join(d2, "attest"), "rb").read())}
    check("one sent in its own transaction is written after it, and kept", first[0] in got, (first[0].hex()[:16], len(got)))
    check("one sent while another connection's transaction holds the database is written after it, and kept", second[0] in got and third[0] in got, len(got))
    plain = Client(Server(os.path.join(d, "p.db"), login=True).port, password=pw, database="main")
    plain.query("create table u (k integer primary key)")
    check("a session that logged in with the password is sent no record", "cancho_commit" not in plain.params, list(plain.params))


def expiring(d):
    """A commit made while its token was good is attested after the token has expired (6bd): the attestation is taken, and nothing else is."""
    path = os.path.join(d, "x.db")
    srv = Server(path, login=True)
    ends = int(time.time() * 1000) + 1500
    tok, seed = ec.split(mint("password", "--effects", ALL, "--expiry", str(ends)))
    key = Ed25519PrivateKey.from_private_bytes(seed)
    c = ec.Challenge(srv.port, tok, seed)
    made = records(c, "create table t (k integer primary key)")
    time.sleep(max(0, ends / 1000 - time.time()) + 0.2)
    c.send(message(b"a", made[0] + key.sign(vf.ATTEST_DOMAIN + made[0])))
    late = c.query("insert into t values (1)")
    c.s.close()
    srv.stop()
    v = verdict(exported(path))
    check("a commit attested after its token expired: the attestation is taken, the statement after it refused (token-expired), and the log verifies with --require-attest",
          "token-expired" in late and v.startswith("ok commits=1 ") and "attested=1" in v, (late, v))


def main():
    with tempfile.TemporaryDirectory() as d:
        through_sidecar(d)
        impersonated(d)
        shimmed(d)
        refused_by_server(d)
        timing(d)
        expiring(d)
    if ew.FAILED:
        print("FAIL engine attest: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine attest")
    return 0


if __name__ == "__main__":
    sys.exit(main())
