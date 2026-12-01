#!/usr/bin/env python3
"""A login by challenge on the engine's server (docs/m3-engine.md 6de, its first piece): the client proves it holds its token's last key without sending it.

    python3 tests/engine_challenge.py ENGINE_SERVER ENGINECHECK

  * A login by challenge (PostgreSQL's SASL, mechanism CANCHO-ED25519) lets the client in, and what it writes is committed under its token; the bytes it sent hold
    no seed of any key.
  * Refused, each with its tag, and nothing served: a signature that is not one, one over another nonce, one replayed from an earlier login, a token whose chain
    does not verify, an expired token, a branch the token does not allow, a database that is no branch, another mechanism, a response that is not a signature.
  * Two logins are asked to sign two different nonces, and the log's key the server names is the log's.
  * Without the startup parameter the password login is as it was; a server told `logins=challenge` refuses it (`login-challenge-required`) and takes the
    challenge.
  * The log of a session logged in by challenge verifies at L2 for the three verifiers.
"""
import base64
import os
import socket
import struct
import sys
import tempfile

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine_wire as ew  # noqa: E402
import engine_branches as eb  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402

check, Server, Client, mint, message = ew.check, ew.Server, ew.Client, ew.mint, ew.message
ALL = "r:*,w:*,d:*,c:*,n:*"
MECH = b"CANCHO-ED25519"


def split(password):
    raw = base64.urlsafe_b64decode(password + "=" * (-len(password) % 4))
    return raw[:-32], raw[-32:]


def log_key():
    sk = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    return sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


class Challenge:
    """A client that logs in by challenge, keeping every byte it sent. `sign(data, database)` makes the signature; a test passes another to break it."""

    def __init__(self, port, token, seed, database="main", sign=None, mechanism=MECH, response=None, param=b"1"):
        self.sent = b""
        self.s = socket.create_connection(("127.0.0.1", port), timeout=20)
        self.buf = b""
        body = struct.pack(">I", 196608) + b"user\0agent\0database\0" + database.encode() + b"\0"
        if param is not None:
            body += b"cancho.attest\0" + param + b"\0"
        body += b"\0"
        self.send(struct.pack(">I", len(body) + 4) + body)
        self.first = []
        t, b = self.msg()
        self.offer = (t, b)
        if t != b"R" or struct.unpack(">I", b[:4])[0] != 10:
            self.first = [(t, b)] + self.rest()
            return
        self.send(message(b"p", mechanism + b"\0" + struct.pack(">I", len(token)) + token))
        t, b = self.msg()
        if t != b"R" or struct.unpack(">I", b[:4])[0] != 11:
            self.first = [(t, b)] + self.rest()
            return
        self.data = b[4:]
        key = Ed25519PrivateKey.from_private_bytes(seed)
        sig = (sign or (lambda data, db: key.sign(b"cancho-db/login/v1\0" + data + db.encode())))(self.data, database)
        self.send(message(b"p", sig if response is None else response))
        self.first = self.rest()

    def send(self, b):
        self.sent += b
        self.s.sendall(b)

    def msg(self):
        while len(self.buf) < 5 or len(self.buf) < 1 + struct.unpack(">I", self.buf[1:5])[0]:
            got = self.s.recv(65536)
            if not got:
                raise EOFError
            self.buf += got
        n = struct.unpack(">I", self.buf[1:5])[0]
        t, body, self.buf = self.buf[0:1], self.buf[5:1 + n], self.buf[1 + n:]
        return t, body

    def rest(self):
        out = []
        try:
            while True:
                t, b = self.msg()
                out.append((t, b))
                if t == b"Z":
                    return out
        except (EOFError, OSError):
            return out

    def verdict(self):
        """`ok`, or the SQLSTATE and the rule of the error the login ended in."""
        if any(t == b"Z" for t, _ in self.first) and any(t == b"R" and b[:4] == b"\0\0\0\0" for t, b in self.first):
            return "ok"
        for t, b in self.first:
            if t == b"E":
                f = dict((x[:1], x[1:].decode()) for x in b.split(b"\0") if x)
                return (f.get(b"C"), f.get(b"M"))
        return ("?", repr(self.first[:3]))

    def query(self, sql):
        self.send(message(b"Q", sql.encode() + b"\0"))
        out = self.rest()
        for t, b in out:
            if t == b"E":
                return "error " + b.decode(errors="replace")
        return "ok"


def refused(rule, state="28P01"):
    return (state, "cancho-db: refused " + rule)


def main_cases(d):
    path = os.path.join(d, "ch.db")
    srv = Server(path, login=True)
    pw = mint("password", "--effects", ALL)
    tok, seed = split(pw)
    c = Challenge(srv.port, tok, seed)
    v = c.verdict()
    ok_final = any(t == b"R" and b[:4] == struct.pack(">I", 12) for t, b in c.first)
    check("a login by challenge lets the client in, after AuthenticationSASLFinal", v == "ok" and ok_final, (v, c.first[:3]))
    check("the bytes the client sent hold no seed of its key", seed not in c.sent and pw.encode() not in c.sent, len(c.sent))
    check("the server named the mechanism, asked for a 32-byte nonce and the log's key", c.offer[1][4:] == MECH + b"\0\0" and len(c.data) == 64 and c.data[32:] == log_key(),
          (c.offer, c.data.hex()))
    w1 = c.query("create table t (k integer primary key, v text)")
    w2 = c.query("insert into t values (1, 'a')")
    check("what it writes is committed under its token", (w1, w2) == ("ok", "ok"), (w1, w2))
    nonce1 = c.data[:32]
    replay_sig = Ed25519PrivateKey.from_private_bytes(seed).sign(b"cancho-db/login/v1\0" + c.data + b"main")
    c.s.close()
    c2 = Challenge(srv.port, tok, seed)
    check("two logins are asked to sign two different nonces", c2.verdict() == "ok" and c2.data[:32] != nonce1, (c2.data[:32].hex(), nonce1.hex()))
    c2.s.close()
    # refusals
    other = Ed25519PrivateKey.generate()
    cases = [
        ("a signature by another key", Challenge(srv.port, tok, seed, sign=lambda data, db: other.sign(b"cancho-db/login/v1\0" + data + db.encode())), refused("login-bad-proof")),
        ("a signature over another nonce", Challenge(srv.port, tok, seed, sign=lambda data, db: Ed25519PrivateKey.from_private_bytes(seed).sign(
            b"cancho-db/login/v1\0" + bytes(32) + data[32:] + db.encode())), refused("login-bad-proof")),
        ("a signature replayed from an earlier login", Challenge(srv.port, tok, seed, sign=lambda data, db: replay_sig), refused("login-bad-proof")),
        ("a signature over another database", Challenge(srv.port, tok, seed, sign=lambda data, db: Ed25519PrivateKey.from_private_bytes(seed).sign(
            b"cancho-db/login/v1\0" + data + b"other")), refused("login-bad-proof")),
        ("a response that is not 64 bytes", Challenge(srv.port, tok, seed, response=b"\x01" * 63), refused("login-bad-proof")),
        ("another mechanism, of the same length", Challenge(srv.port, tok, seed, mechanism=b"CANCHO-ED25520"), refused("login-bad-token")),
        ("another mechanism", Challenge(srv.port, tok, seed, mechanism=b"SCRAM-SHA-256"), refused("login-bad-token")),
        ("a token whose chain does not verify", Challenge(srv.port, tok[:-1] + bytes([tok[-1] ^ 1]), seed), refused("login-bad-signature")),
    ]
    exp_tok, exp_seed = split(mint("password", "--effects", ALL, "--expiry", "1000"))
    cases.append(("an expired token", Challenge(srv.port, exp_tok, exp_seed), refused("login-expired")))
    br_tok, br_seed = split(mint("password", "--effects", ALL, "--branch", "other"))
    cases.append(("a branch the token does not allow", Challenge(srv.port, br_tok, br_seed), refused("login-branch-denied", "3D000")))
    cases.append(("a database that is no branch", Challenge(srv.port, tok, seed, database="nosuch"), refused("login-branch-unknown", "3D000")))
    for name, cl, want in cases:
        got = cl.verdict()
        check("refused: %s" % name, got == want, (got, want))
        cl.s.close()
    raw = socket.create_connection(("127.0.0.1", srv.port), timeout=20)
    body = struct.pack(">I", 196608) + b"user\0agent\0database\0main\0cancho.attest\x001\0\0"
    raw.sendall(struct.pack(">I", len(body) + 4) + body + message(b"Q", b"select 1\0"))
    got = b""
    try:
        while True:
            more = raw.recv(65536)
            if not more:
                break
            got += more
    except OSError:
        pass
    raw.close()
    check("a message that is no SASL response, where one was asked for, ends the login (08P01)", b"E" in got and b"C08P01" in got and b"SASL response" in got, got[-120:])
    zero = Challenge(srv.port, tok, seed, param=b"0")
    check("a startup parameter other than 1 asks for the password login (AuthenticationCleartextPassword)",
          zero.offer[0] == b"R" and zero.offer[1] == struct.pack(">I", 3), zero.offer)
    zero.s.close()
    # the password login, as it was
    old = Client(srv.port, password=pw, database="main")
    check("without the startup parameter, the password login is as it was", old.status == "I", old.first[-2:])
    old.close()
    srv.stop()
    out = eb.verify_all(path, "challenge")
    check("the log of a session logged in by challenge verifies at L2 for the three verifiers", all(o.startswith("ok") and "level=2" in o for o in out), out)


def challenge_only(d):
    srv = Server(os.path.join(d, "only.db"), login=True, logins="challenge")
    pw = mint("password", "--effects", ALL)
    old = Client(srv.port, password=pw, database="main")
    # (the client takes the server's first message for the password request: here it is the refusal)
    errs = [b for t, b in [old.asked] + old.first if t == b"E"]
    check("a server told logins=challenge refuses the password that carries the key (28000 login-challenge-required)",
          old.status == "closed" and errs and b"login-challenge-required" in errs[0] and b"C28000" in errs[0], old.first)
    tok, seed = split(pw)
    c = Challenge(srv.port, tok, seed)
    check("and takes the login by challenge", c.verdict() == "ok", c.verdict())
    c.s.close()
    srv.stop()


def main():
    with tempfile.TemporaryDirectory() as d:
        main_cases(d)
        challenge_only(d)
    if ew.FAILED:
        print("FAIL engine challenge: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine challenge")
    return 0


if __name__ == "__main__":
    sys.exit(main())
