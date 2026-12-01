#!/usr/bin/env python3
"""The agent's side of docs/m3-engine.md 6de: it holds a token and its last key, logs in to Cancho DB's server by challenge, relays an unmodified PostgreSQL
driver's messages, and attests each commit made in its name after checking the commit's record.

    python3 tools/sidecar.py --listen PORT --server HOST:PORT --password FILE [--tls-ca FILE]

  --listen PORT      where drivers connect, on 127.0.0.1 only: the key's boundary is this machine
  --server HOST:PORT the engine's server
  --password FILE    the token and the seed of its last key, as `tools/mint.py password` prints them (base64url); the seed never leaves this process
  --tls-ca FILE      TLS to the server, trusting this certificate (the server asks it of every client not on its own machine)

A driver connects with any user and no password, naming its branch as the database. Before it attests a commit the sidecar checks that the record is signed by
the log key the server named at the login, that its token, principal and branch are this session's, that its time is within 30 seconds of this machine's clock,
that its `seq` comes after the last it attested, that it names no more statements than the driver sent since then, and that every effect is allowed by every
block of its token. A record that fails any check is not attested, and the reason is written to standard error: the verifier then reports the commit as
`commit-unattested`.
"""
import argparse
import base64
import hashlib
import os
import socket
import ssl
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import verify as vf  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

MECH = b"CANCHO-ED25519"
WINDOW_MS = 30000


def log(*parts):
    print("sidecar:", *parts, file=sys.stderr, flush=True)


def message(t, body):
    return t + struct.pack(">I", len(body) + 4) + body


class Stream:
    """Whole messages from a socket, with or without a type byte first."""

    def __init__(self, s):
        self.s, self.buf = s, b""

    def need(self, n):
        while len(self.buf) < n:
            got = self.s.recv(65536)
            if not got:
                raise EOFError
            self.buf += got

    def startup(self):
        self.need(4)
        n = struct.unpack(">I", self.buf[:4])[0]
        self.need(n)
        body, self.buf = self.buf[4:n], self.buf[n:]
        return body

    def msg(self):
        self.need(5)
        n = struct.unpack(">I", self.buf[1:5])[0]
        self.need(1 + n)
        t, body, self.buf = self.buf[0:1], self.buf[5:1 + n], self.buf[1 + n:]
        return t, body


def statements(sql):
    """How many statements a simple query holds: cut at semicolons outside strings, quoted names and comments, empty ones dropped."""
    n, cur, i, q = 0, "", 0, None
    while i < len(sql):
        c = sql[i]
        if q:
            cur += c
            if c == q:
                q = None
        elif c in "'\"":
            q = c
            cur += c
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = len(sql) if j < 0 else j
            continue
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = len(sql) if j < 0 else j + 2
            continue
        elif c == ";":
            n += 1 if cur.strip() else 0
            cur = ""
        else:
            cur += c
        i += 1
    return n + (1 if cur.strip() else 0)


class Session:
    def __init__(self, args, client, token, seed):
        self.args, self.client, self.token, self.key = args, client, token, Ed25519PrivateKey.from_private_bytes(seed)
        self.blocks = vf.decode_token(token)
        self.token_id = vf.prefix_id(self.blocks, len(self.blocks))
        named = [b[0] for b in self.blocks if b[0] != bytes(32)]
        self.principal = named[0] if named else bytes(32)
        self.lock = threading.Lock()
        self.sent = 0
        self.last_seq = -1

    def run(self):
        driver = Stream(self.client)
        body = driver.startup()
        while struct.unpack(">I", body[:4])[0] in (80877103, 80877104):
            self.client.sendall(b"N")
            body = driver.startup()
        params = body[4:].split(b"\0")
        kv = dict(zip(params[0:-1:2], params[1::2]))
        self.database = kv.get(b"database", kv.get(b"user", b"")).decode()
        host, port = self.args.server.rsplit(":", 1)
        up = socket.create_connection((host, int(port)), timeout=30)
        up.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.args.tls_ca:
            up.sendall(struct.pack(">II", 8, 80877103))
            if up.recv(1) != b"S":
                raise SystemExit("sidecar: the server will not speak TLS")
            ctx = ssl.create_default_context(cafile=self.args.tls_ca)
            up = ctx.wrap_socket(up, server_hostname=host)
        start = body[:4] + body[4:].rstrip(b"\0") + b"\0cancho.attest\x001\0\0"
        up.sendall(struct.pack(">I", len(start) + 4) + start)
        self.up, server = up, Stream(up)
        t, b = server.msg()
        if t != b"R" or b[:4] != struct.pack(">I", 10):
            self.client.sendall(message(t, b))
            return
        up.sendall(message(b"p", MECH + b"\0" + struct.pack(">I", len(self.token)) + self.token))
        t, b = server.msg()
        if t != b"R" or b[:4] != struct.pack(">I", 11):
            self.client.sendall(message(t, b))
            return
        data = b[4:]
        self.log_key = data[32:64]
        up.sendall(message(b"p", self.key.sign(b"cancho-db/login/v1\0" + data + self.database.encode())))
        t, b = server.msg()
        if not (t == b"R" and b[:4] == struct.pack(">I", 12)):
            self.client.sendall(message(t, b))
            return
        threading.Thread(target=self.from_driver, args=(driver,), daemon=True).start()
        while True:
            t, b = server.msg()
            if t == b"S" and b.startswith(b"cancho_commit\0"):
                self.attest(bytes.fromhex(b[len(b"cancho_commit\0"):].rstrip(b"\0").decode()))
                continue
            self.client.sendall(message(t, b))

    def from_driver(self, driver):
        try:
            while True:
                t, b = driver.msg()
                with self.lock:
                    if t == b"Q":
                        self.sent += statements(b.rstrip(b"\0").decode(errors="replace"))
                    elif t == b"E":
                        self.sent += 1
                    self.up.sendall(message(t, b))
                if t == b"X":
                    return
        except (EOFError, OSError):
            try:
                self.up.close()
            except OSError:
                pass

    def check(self, rec):
        """Why the record may not be attested, or None."""
        n = struct.unpack(">I", rec[:4])[0]
        enc, sig = rec[4:4 + n], rec[4 + n:4 + n + 64]
        ident = hashlib.sha256(vf.DOMAIN + enc).digest()
        if len(rec) != 4 + n + 64 or not vf.sig_ok(self.log_key, sig, ident):
            return ident, "not signed by the log key the server named at the login"
        branch, seq, parents, info = vf.decode(enc)
        _, principal, token, effects, when, stmts = info
        if token != self.token_id:
            return ident, "another token"
        if principal != self.principal:
            return ident, "another principal"
        if branch.decode(errors="replace") != self.database:
            return ident, "another branch"
        if abs(when - int(time.time() * 1000)) > WINDOW_MS:
            return ident, "a time more than 30 s from this machine's clock"
        if seq <= self.last_seq:
            return ident, "a seq not after the last attested"
        if len(stmts) > self.sent:
            return ident, "more statements than were sent"
        for e in effects:
            if not all(vf.block_permits_effect(b, e) for b in self.blocks):
                return ident, "an effect the token does not allow"
        return ident, None

    def attest(self, rec):
        try:
            ident, why = self.check(rec)
        except vf.Reject as e:
            log("not attested: a record that does not decode (%s)" % e.rule)
            return
        if why:
            log("not attested %s: %s" % (ident.hex()[:16], why))
            return
        branch, seq, _, info = vf.decode(rec[4:4 + struct.unpack(">I", rec[:4])[0]])
        with self.lock:
            self.last_seq = seq
            self.sent = 0
            self.up.sendall(message(b"a", ident + self.key.sign(vf.ATTEST_DOMAIN + ident)))
        log("attested %s seq=%d" % (ident.hex()[:16], seq))


def main():
    ap = argparse.ArgumentParser(description="the agent's side of a login by challenge and of attested commits")
    ap.add_argument("--listen", type=int, required=True)
    ap.add_argument("--server", required=True)
    ap.add_argument("--password", required=True)
    ap.add_argument("--tls-ca")
    args = ap.parse_args()
    pw = open(args.password).read().strip()
    raw = base64.urlsafe_b64decode(pw + "=" * (-len(pw) % 4))
    token, seed = raw[:-32], raw[-32:]
    ls = socket.socket()
    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(("127.0.0.1", args.listen))
    ls.listen(16)
    log("listening")
    while True:
        c, _ = ls.accept()
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        def serve(c=c):
            try:
                Session(args, c, token, seed).run()
            except (EOFError, OSError):
                pass
            finally:
                c.close()
        threading.Thread(target=serve, daemon=True).start()


if __name__ == "__main__":
    main()
