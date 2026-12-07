#!/usr/bin/env python3
"""The post-quantum key exchange of the engine's server (docs/m3-engine.md 6ec).

    python3 tests/engine_pq.py ENGINE_SERVER ENGINECHECK STATEMENTS SEED

(The last three are tests/engine_wire.py's, which this imports; they are not used.) A P-256 certificate is made for the run. The judge of the group is not
the client: every connection goes through a relay that copies its bytes both ways and reads what is in clear, the client's `supported_groups` and
`key_share`, the server's (a ServerHello's or a HelloRetryRequest's), and an alert sent before the keys. Clients:

  * one with the group: Python's `ssl` where it is on OpenSSL 3.5 or later, left to its defaults (the hybrid first, with a share); and Go's
    `crypto/tls` (tests/pqclient, Go 1.24 or later) told its groups. If neither is here the test fails: its main case cannot run;
  * classical ones: Python's `ssl` held to X25519 and to P-256, Go held to X25519, and psql (libpq on the OpenSSL it was built with).

Then, by the server's word: none and `pq=offer` take the hybrid from a client that sends a share of it and serve a classical client as before;
`pq=require` serves the hybrid, refuses a classical client with alert 71 (`insufficient_security`) and serves the next, and still serves a client of
this machine in clear; `pq=off` agrees on X25519 with a client that offered the hybrid, and refuses one that has only the hybrid. A word that is none
of the three, and `pq=` without `tls=`, do not start.
"""
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_tls as et  # noqa: E402  (the certificate, and through it tests/engine_wire.py: the server, the client, the checks)
from cryptography.hazmat.primitives.asymmetric import ec as curves  # noqa: E402

ew = et.ew
check = ew.check
HYBRID, X25519, P256 = 0x11EC, 0x001D, 0x0017
NAMES = {HYBRID: "X25519MLKEM768", X25519: "X25519", P256: "P-256", 0x0018: "P-384", 0x0019: "P-521"}
HRR = bytes.fromhex("CF21AD74E59A6111BE1D8C021E65B891C2A211167ABB8C5E079E09E2C8A8339C")


class Relay:
    """Between a client and the server: every byte copied both ways, and kept, a connection's in `conns` (client to server, server to client)."""

    def __init__(self, port):
        self.port, self.conns = port, []
        self.ls = socket.socket()
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(16)
        self.at = self.ls.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                c, _ = self.ls.accept()
            except OSError:
                return
            s = socket.create_connection(("127.0.0.1", self.port))
            for x in (c, s):
                x.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            kept = (bytearray(), bytearray())
            done = [threading.Event(), threading.Event()]
            self.conns.append((kept, done))
            threading.Thread(target=self.pump, args=(c, s, kept[0], done[0]), daemon=True).start()
            threading.Thread(target=self.pump, args=(s, c, kept[1], done[1]), daemon=True).start()

    @staticmethod
    def pump(a, b, keep, done):
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                if len(keep) < 1 << 16:
                    keep += data
                b.sendall(data)
        except OSError:
            pass
        for x in (b, a):
            try:
                x.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        done.set()

    def last(self):
        """What the last connection's two directions read, once both have ended (or after five seconds)."""
        return self.at_(len(self.conns) - 1)

    def at_(self, i):
        kept, done = self.conns[i]
        for e in done:
            e.wait(5)
        return read_hellos(bytes(kept[0]), bytes(kept[1]))

    def close(self):
        self.ls.close()


def plain(stream, skip):
    """The handshake bytes and alerts of a direction, up to its first record that is encrypted: (handshake bytes, [alert descriptions])."""
    hs, alerts, at = b"", [], skip
    while at + 5 <= len(stream):
        kind, n = stream[at], struct.unpack(">H", stream[at + 3:at + 5])[0]
        body = stream[at + 5:at + 5 + n]
        if len(body) < n or kind == 23:
            break
        if kind == 22:
            hs += body
        elif kind == 21 and len(body) == 2:
            alerts.append(body[1])
        at += 5 + n
    return hs, alerts


def extensions(msg, at):
    """A hello's extensions from `at`: {type: data}."""
    out, end = {}, at + 2 + struct.unpack(">H", msg[at:at + 2])[0]
    at += 2
    while at + 4 <= end:
        t, n = struct.unpack(">HH", msg[at:at + 4])
        out[t] = msg[at + 4:at + 4 + n]
        at += 4 + n
    return out


def read_hellos(c2s, s2c):
    """What the two hellos of a connection said: the groups the client listed and those it sent shares of (its last ClientHello), the server's
    answers ([(a HelloRetryRequest?, group)]) and the alerts it sent in clear."""
    out = {"listed": [], "shares": [], "chosen": [], "alerts": [], "answer": s2c[:1]}
    if c2s[:8] != et.SSL_REQUEST or s2c[:1] != b"S":
        return out
    for side, stream, skip in (("client", c2s, 8), ("server", s2c, 1)):
        hs, alerts = plain(stream, skip)
        if side == "server":
            out["alerts"] = alerts
        at = 0
        while at + 4 <= len(hs):
            t, n = hs[at], int.from_bytes(hs[at + 1:at + 4], "big")
            m = hs[at + 4:at + 4 + n]
            at += 4 + n
            if t == 1 and len(m) > 38:
                p = 34 + 1 + m[34]
                p += 2 + struct.unpack(">H", m[p:p + 2])[0]
                p += 1 + m[p]
                ext = extensions(m, p)
                g = ext.get(0x000A, b"")
                out["listed"] = [struct.unpack(">H", g[i:i + 2])[0] for i in range(2, len(g) - 1, 2)]
                ks, shares, i = ext.get(0x0033, b""), [], 2
                while i + 4 <= len(ks):
                    grp, kn = struct.unpack(">HH", ks[i:i + 4])
                    shares.append(grp)
                    i += 4 + kn
                out["shares"] = shares
            elif t == 2 and len(m) > 38:
                p = 34 + 1 + m[34] + 3
                ks = extensions(m, p).get(0x0033, b"")
                if len(ks) >= 2:
                    out["chosen"].append((m[2:34] == HRR, struct.unpack(">H", ks[:2])[0]))
    return out


def said(h):
    names = lambda gs: ",".join(NAMES.get(g, hex(g)) for g in gs)  # noqa: E731
    return "listed %s; shares %s; server %s; alerts %s" % (names(h["listed"]), names(h["shares"]),
                                                           " then ".join(("retry " if r else "") + NAMES.get(g, hex(g)) for r, g in h["chosen"]) or "-", h["alerts"])


def agreed(h):
    """The group the server agreed on (its last ServerHello that is no retry), or None."""
    final = [g for r, g in h["chosen"] if not r]
    return final[-1] if final else None


# ---- the clients


def python_hybrid():
    """None if Python's `ssl` here offers X25519MLKEM768 when left alone, else why not."""
    if ssl.OPENSSL_VERSION_INFO < (3, 5):
        return "Python's ssl is on %s, which has no ML-KEM" % ssl.OPENSSL_VERSION
    return None


def go_client(d):
    """tests/pqclient built here, or None and why not (no Go, or a Go before 1.24, which has no X25519MLKEM768)."""
    if shutil.which("go") is None:
        return None, "no go"
    exe = os.path.join(d, "pqclient")
    r = subprocess.run(["go", "build", "-o", exe, os.path.join(ew.ROOT, "tests", "pqclient", "main.go")], capture_output=True, text=True, cwd=d,
                       env=dict(os.environ, GOTOOLCHAIN="local"))
    if r.returncode != 0:
        return None, "tests/pqclient does not build: " + (r.stdout + r.stderr).strip()[-200:]
    return exe, None


def python(relay, ident, curve=None):
    """Python's `ssl` through the relay, held to `curve` or left to its own groups: (served `select 1`, what went wrong, the hellos)."""
    ctx = et.context(ident)
    if curve:
        ctx.set_ecdh_curve(curve)
    try:
        c = ew.Client(relay.at, tls=ctx)
        ok = c.query("select 1")[4] == [[b"1"]]
        c.close()
        err = ""
    except (OSError, EOFError, ssl.SSLError, SystemExit) as e:
        ok, err = False, repr(e)
    return ok, err, relay.last()


def go(relay, exe, ident, groups):
    r = subprocess.run([exe, "127.0.0.1:%d" % relay.at, os.path.join(ident, "chain.pem"), "localhost", groups], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and r.stdout.strip() == "ok", (r.stdout + r.stderr).strip(), relay.last()


def psql(relay, ident, mode):
    r = subprocess.run(["psql", "host=localhost hostaddr=127.0.0.1 port=%d dbname=x user=u sslmode=%s sslrootcert=%s" % (relay.at, mode, os.path.join(ident, "chain.pem")),
                        "-X", "-At", "-c", "select 1"], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and r.stdout.strip() == "1", (r.stdout + r.stderr).strip(), relay.last()


class Server(ew.Server):
    """tests/engine_wire.py's server with no key file, a certificate, and the word `pq=` when `pq` is given."""

    def __init__(self, path, ident, pq):
        self.path, self.port = path, ew.free_port()
        args = [ew.SERVER, path, str(self.port), "tls=" + ident] + (["pq=" + pq] if pq is not None else [])
        self.p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, preexec_fn=ew.die_with_parent)
        ew.STARTED.append(self.p)
        line = self.p.stderr.readline()
        if line != b"listening\n":
            raise SystemExit("engine_pq: the server did not start: %r (status %s)" % (line, self.p.poll()))


def start(d, name, ident, pq):
    try:
        srv = Server(os.path.join(d, name + ".db"), ident, pq)
    except SystemExit as e:
        check("the server starts with %s" % ("pq=" + pq if pq is not None else "no pq= word"), False, e)
        return None, None
    return srv, Relay(srv.port)


def offered(d, ident, exe, pq):
    """No word, or `pq=offer`: the hybrid taken from a client with a share of it; a classical client served as before."""
    word = "pq=" + pq if pq else "no pq= word"
    srv, relay = start(d, "offer%s" % pq, ident, pq)
    if srv is None:
        return
    if python_hybrid() is None:
        ok, err, h = python(relay, ident)
        check("%s: Python's ssl on %s, left to its groups, offers the hybrid with a share, agrees on 0x11ec and is served" % (word, ssl.OPENSSL_VERSION),
              ok and HYBRID in h["shares"] and agreed(h) == HYBRID and not any(r for r, _ in h["chosen"]), (err, said(h)))
    if exe:
        ok, out, h = go(relay, exe, ident, "X25519MLKEM768,X25519")
        check("%s: Go with the hybrid first agrees on 0x11ec and is served" % word, ok and agreed(h) == HYBRID, (out, said(h)))
    for curve, want in (("X25519", X25519), ("prime256v1", P256)):
        ok, err, h = python(relay, ident, curve)
        check("%s: Python's ssl held to %s, a client with no hybrid, agrees on it and is served as before" % (word, curve),
              ok and HYBRID not in h["listed"] and agreed(h) == want, (err, said(h)))
    if pq is None and shutil.which("psql"):
        ok, out, h = psql(relay, ident, "verify-full")
        check("%s: psql with sslmode=verify-full is served, on the group its libpq has (%s)" % (word, NAMES.get(agreed(h), agreed(h))),
              ok and agreed(h) in ((HYBRID,) if HYBRID in h["shares"] else (X25519, P256, 0x0018)), (out, said(h)))
    check("%s: the server is running" % word, srv.alive())
    relay.close()
    srv.stop()


def required(d, ident, exe):
    """`pq=require`: the hybrid served; a client with no share of it refused with alert 71, and the next served; a client of this machine in clear served."""
    srv, relay = start(d, "require", ident, "require")
    if srv is None:
        return
    if python_hybrid() is None:
        ok, err, h = python(relay, ident)
        check("pq=require: Python's ssl on %s, left to its groups, agrees on 0x11ec and is served" % ssl.OPENSSL_VERSION, ok and agreed(h) == HYBRID, (err, said(h)))
    if exe:
        ok, out, h = go(relay, exe, ident, "X25519MLKEM768,X25519")
        check("pq=require: Go with the hybrid first agrees on 0x11ec and is served", ok and agreed(h) == HYBRID, (out, said(h)))
        ok, out, h = go(relay, exe, ident, "X25519")
        check("pq=require: Go held to X25519 is sent alert 71 (insufficient_security) and is not served",
              not ok and h["alerts"] == [71] and agreed(h) is None and "insufficient security" in out, (out, said(h)))
    for curve in ("X25519", "prime256v1"):
        ok, err, h = python(relay, ident, curve)
        check("pq=require: Python's ssl held to %s is sent alert 71 and is not served" % curve,
              not ok and h["alerts"] == [71] and agreed(h) is None and "INSUFFICIENT_SECURITY" in err, (err, said(h)))
    if shutil.which("psql"):
        ok, out, h = psql(relay, ident, "require")
        if HYBRID in h["shares"]:
            check("pq=require: psql's libpq offers the hybrid, and is served on it", ok and agreed(h) == HYBRID, (out, said(h)))
        else:
            check("pq=require: psql with sslmode=require (its libpq has no hybrid) is sent alert 71 and says so",
                  not ok and h["alerts"] == [71] and "insufficient security" in out, (out, said(h)))
            n = len(relay.conns)
            ok, out, h = psql(relay, ident, "prefer")
            first = relay.at_(n) if len(relay.conns) > n + 1 else {}
            check("pq=require: psql with sslmode=prefer is sent alert 71, then connects again in clear and is served (this machine's client, 6bq)",
                  ok and len(relay.conns) == n + 2 and first.get("alerts") == [71] and h["answer"] != b"S" and bytes(relay.conns[-1][0][0][:8]) != et.SSL_REQUEST, (out, said(h), first))
    c = ew.Client(srv.port)
    check("pq=require: a client of this machine that does not ask for TLS is served in clear, as 6bq chose", c.query("select 1")[4] == [[b"1"]])
    c.close()
    ok, err, _ = python(relay, ident, "X25519")
    if python_hybrid() is None:
        ok2, err2, _ = python(relay, ident)
    else:
        ok2, err2, _ = go(relay, exe, ident, "X25519MLKEM768,X25519") if exe else (False, "no client with the hybrid", None)
    check("pq=require: after a refusal the server is running, and the next client with the hybrid is served", srv.alive() and not ok and ok2, (err, err2))
    relay.close()
    srv.stop()


def turned_off(d, ident, exe):
    """`pq=off`: a client that offered the hybrid agrees on X25519; one with only the hybrid is refused."""
    srv, relay = start(d, "off", ident, "off")
    if srv is None:
        return
    if python_hybrid() is None:
        ok, err, h = python(relay, ident)
        check("pq=off: Python's ssl, which offers the hybrid with a share, agrees on X25519 and is served",
              ok and HYBRID in h["shares"] and agreed(h) == X25519 and not any(r for r, _ in h["chosen"]), (err, said(h)))
    if exe:
        ok, out, h = go(relay, exe, ident, "X25519MLKEM768,X25519")
        check("pq=off: Go with the hybrid first agrees on X25519 and is served", ok and HYBRID in h["shares"] and agreed(h) == X25519, (out, said(h)))
        ok, out, h = go(relay, exe, ident, "X25519MLKEM768")
        check("pq=off: Go with only the hybrid has no group in common, and is not served", not ok and agreed(h) is None and h["alerts"], (out, said(h)))
    check("pq=off: the server is running", srv.alive())
    relay.close()
    srv.stop()


def not_started(d, ident):
    """A word that is none of the three, and `pq=` with no certificate: no server, status 2, the tag."""
    cases = [("pq=bogus", ["tls=" + ident, "pq=bogus"], b"engine: refused pq-value"),
             ("pq= (empty)", ["tls=" + ident, "pq="], b"engine: refused pq-value"),
             ("pq=Offer", ["tls=" + ident, "pq=Offer"], b"engine: refused pq-value"),
             ("pq=require with no tls=", ["pq=require"], b"engine: refused pq-without-tls"),
             ("pq=offer with no tls=", ["pq=offer"], b"engine: refused pq-without-tls")]
    bad = []
    for name, words, reason in cases:
        path = os.path.join(d, "ns.db")
        try:
            r = subprocess.run([ew.SERVER, path, str(ew.free_port())] + words, capture_output=True, timeout=15)
        except subprocess.TimeoutExpired:
            # it started and is serving (run kills it)
            bad.append((name, "running after 15 s", os.path.exists(path)))
            if os.path.exists(path):
                os.remove(path)
            continue
        if r.returncode != 2 or reason not in r.stderr or b"listening" in r.stderr or os.path.exists(path):
            bad.append((name, r.returncode, r.stderr[-200:], os.path.exists(path)))
    check("a server given a pq= word it cannot keep is not started, says why, and opens no page file (%d cases)" % len(cases), not bad, bad)


def main():
    with tempfile.TemporaryDirectory() as d:
        p256 = curves.generate_private_key(curves.SECP256R1())
        ident = et.identity(d, "id", p256, et.certificate(p256))
        exe, why = go_client(d)
        if why:
            print("not run: Go's client: %s" % why)
        if python_hybrid():
            print("not run: %s" % python_hybrid())
        check("a client with X25519MLKEM768 is here (Python's ssl on OpenSSL 3.5 or later, or Go 1.24 or later)", exe is not None or python_hybrid() is None)
        offered(d, ident, exe, None)
        offered(d, ident, exe, "offer")
        required(d, ident, exe)
        turned_off(d, ident, exe)
        not_started(d, ident)
    if ew.FAILED:
        print("FAIL engine pq: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine pq")
    return 0


if __name__ == "__main__":
    sys.exit(main())
