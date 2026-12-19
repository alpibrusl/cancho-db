#!/usr/bin/env python3
"""Real root keys and login tokens (docs/m3-engine.md 6dv): `build/keys` makes a root from the system's randomness, mints tokens and revokes them, and the server
takes what it makes. No key here comes from Python: every root, token and revocation is the tool's.

    python3 tests/engine_keys.py ENGINE_SERVER ENGINECHECK          (KEYS names the tool, default build/keys; SIDECAR and LOGEXPORT as elsewhere)

  * Two roots are two different keys; the private key is made 0600 and the public 0644, and neither is ever written over.
  * A minted token logs in through the test's client, psql, psycopg (when build/venv has it), TLS (Python's ssl and psql verify-full) and the sidecar, and does
    what its grants say: a read-only token is refused a write, one for a table another table, one without `ddl` a table made (42501 effect-denied).
  * Refused at the login, each with its tag: an expired token, one of another root, a byte changed, a revoked token (and the connection it had), every token
    minted from a revoked issuing token, another database.
  * Refused by the tool, each with its tag and nothing written: a private key the group or others may read (and a link), keys and passwords that are none,
    grants, expiries and principals that are none, a file of --out that is there, a list of another root, a full list, a command line it does not take.
  * The private keys are in no output of the tool, of psql, and in no other file (passwords, lists, page files, every export of the log).
  * The log of these sessions, its tokens and the tool's list verify at L2 for the three verifiers under the tool's root, and not under another.
  * The grant kinds a typical application's statements need (6fh): an aggregate or another function `call`, `now()` `nondet`, each refused effect-denied without.
  * The lengths of the passwords for typical grants, printed (a client of this project takes at most 255 characters, 6at).
"""
import base64
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import engine_wire as ew  # noqa: E402
import engine_tls as et  # noqa: E402  (certificates)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402

check, Server, Client = ew.check, ew.Server, ew.Client
KEYS = os.environ.get("KEYS", os.path.join(ROOT, "build/keys"))
LOGEXPORT = os.environ.get("LOGEXPORT", os.path.join(ROOT, "build/logexport"))
ALL = "read:*,write:*,ddl:*,call:*,nondet:*"
SAID = []      # everything the tool, psql and the drivers wrote to their two streams, searched for the private keys at the end


def keys(*args, cwd=None):
    """The tool: (status, standard output, standard error)."""
    r = subprocess.run([KEYS] + list(args), capture_output=True, cwd=cwd, timeout=60)
    SAID.append(r.stdout + r.stderr)
    return r.returncode, r.stdout.decode(errors="replace"), r.stderr.decode(errors="replace")


def tagged(r, tag, status=1):
    return r[0] == status and ("keys: refused %s:" % tag) in r[2]


def mint(d, key, grants, *more, name=None):
    """A password minted under the private key `key` (a path), with an hour to live unless `more` says otherwise: (password, token id)."""
    exp = [] if any(m.startswith("--expires") or m == "--no-expiry" for m in more) else ["--expires-in", "3600"]
    args = ["mint", "--key", key, "--grants", grants] + exp + list(more)
    r = keys(*args, cwd=d)
    if r[0] != 0:
        raise SystemExit("engine_keys: mint refused: %r" % (r,))
    return r[1].strip(), r[2].split("keys: token ")[1].split()[0]


class Refused:
    """In place of a client that was not let in: every query is answered by nothing, so that a check fails and the test goes on."""
    status = "closed"

    def query(self, sql):
        return ("not let in", None, None, None, [], None, "")

    def close(self):
        pass


def login(port, password, database="main", tls=None):
    """A connection, and the login's verdict: ("ok", client) or ((SQLSTATE, message), a stand-in that answers nothing)."""
    c = Client(port, password=password, database=database, tls=tls)
    if c.status == "I":
        return "ok", c
    got = c.answer(c.first)
    c.s.close()
    return (got[0], got[1]), Refused()


def refused(rule, state="28P01"):
    return (state, "cancho-db: refused " + rule)


def tamper(password, at):
    raw = bytearray(base64.urlsafe_b64decode(password + "=" * (-len(password) % 4)))
    raw[at] ^= 1
    return base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()


def public_of(seed_hex):
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(seed_hex)).public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def read(path):
    """A file's bytes, or none if it is not there (a fault in the tool is a check that fails, not a test that stops)."""
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return b""


def roots(d):
    """Two runs, two keys; the modes; never written over."""
    r1, r2 = keys("root", "a.key", "a.pub", cwd=d), keys("root", "b.key", "b.pub", cwd=d)
    a, b = read(os.path.join(d, "a.key")), read(os.path.join(d, "b.key"))
    pa, pb = read(os.path.join(d, "a.pub")), read(os.path.join(d, "b.pub"))
    form = all(len(x) == 65 and x.endswith(b"\n") and all(c in b"0123456789abcdef" for c in x[:64]) for x in (a, b, pa, pb))
    check("two runs of `keys root` make two different keys, each in the server's form (64 hex digits and a newline), the public key the seed's",
          r1[0] == r2[0] == 0 and form and a != b and pa != pb and public_of(a[:64].decode()) == pa[:64].decode() and public_of(b[:64].decode()) == pb[:64].decode()
          and r1[1] == r1[2] == "", (r1, r2, form))
    modes = [stat.S_IMODE(os.stat(os.path.join(d, n)).st_mode) for n in ("a.key", "a.pub")]
    check("the private key is made with mode 0600, the public with 0644", modes == [0o600, 0o644], [oct(m) for m in modes])
    again = keys("root", "a.key", "c.pub", cwd=d)
    half = keys("root", "c.key", "a.pub", cwd=d)
    check("a root over a file that is there is refused (keys-exists), and nothing is written: neither file is changed, no new one is made",
          tagged(again, "keys-exists") and tagged(half, "keys-exists") and read(os.path.join(d, "a.key")) == a and read(os.path.join(d, "a.pub")) == pa
          and not os.path.exists(os.path.join(d, "c.pub")) and not os.path.exists(os.path.join(d, "c.key")), (again, half))
    usage = [keys(*w, cwd=d) for w in (("root", "x.key"), ("root", "x.key", "x.key"), ("root", "x.key", "dir/"), (), ("rotate",), ("mint", "--key"), ("mint", "--bogus", "1"))]
    check("a command line the tool does not take is status 2, keys-usage", all(tagged(u, "keys-usage", 2) for u in usage) and not os.path.exists(os.path.join(d, "x.key")),
          [u[:1] + (u[2][:80],) for u in usage])
    return a[:64].decode(), b[:64].decode(), pa[:64].decode(), pb[:64].decode()


def decoded(d, full, a_hex):
    """What the tool minted, read by the Python verifier's own decoder: the fields asked for, in the specification's order, the last key the password's seed's."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import verify as vf

    def parts(password):
        raw = base64.urlsafe_b64decode(password + "=" * (-len(password) % 4))
        return vf.decode_token(raw[:-32]), raw[-32:]
    principal = "5a" * 32
    pw, ident = mint(d, "a.key", "nondet:*,w:orders,r:orders,r:orders.total,ddl:*,call:f", "--no-expiry", "--principal", principal, "--database", "agent/*")
    try:
        (blocks, seed), (fb, fseed) = parts(pw), parts(full)
    except vf.Reject as e:
        check("a minted token decodes as the specification says", False, e)
        return
    b = blocks[0]
    root_pk = bytes.fromhex(public_of(a_hex))
    check("a minted token decodes as the specification says: the principal and database asked for, the grants in order, no expiry, the last key the seed's, the id printed",
          len(blocks) == 1 and b[0] == bytes.fromhex(principal) and b[1] == b"agent/*" and b[2] == [(0, b"orders"), (0, b"orders.total"), (1, b"orders"), (2, b"*"), (3, b"f"), (4, b"*")]
          and b[3] == 2**64 - 1 and b[4].hex() == public_of(seed.hex()) and vf.chain_valid(blocks, root_pk) and vf.prefix_id(blocks, 1).hex() == ident
          and fb[0][0] == bytes(32) and fb[0][1] == b"main" and int(time.time() * 1000) + 3500 * 1000 < fb[0][3] < int(time.time() * 1000) + 3601 * 1000, (b, fb[0][:4]))
    pw2, _ = mint(d, "a.key", "nondet:*,w:orders,r:orders,r:orders.total,ddl:*,call:f", "--no-expiry", "--principal", principal, "--database", "agent/*")
    s2 = parts(pw2)[1]
    check("two tokens of the same grants have two different last keys, neither zeros", seed != s2 and seed != bytes(32) and s2 != bytes(32) and fseed not in (seed, s2), (seed.hex(), s2.hex()))


def served(d, pa, a_hex):
    """Tokens minted by the tool, through every client, held to their grants; and refused at the login."""
    ew.ROOT_KEY = pa
    listed = os.path.join(d, "revoked")
    open(listed, "wb").close()
    srv = Server(os.path.join(d, "keys.db"), login=True, revoked=listed)
    full, full_id = mint(d, "a.key", ALL)
    # (read:*,read:t1 is a password of 191 bytes, the one length a base64 text ends in three characters; the grants of `one` are given out of
    # order). Its last character holds the low four bits of its last byte, which is random: minted until they are not zero, so a wrong last
    # character (the mutant "base64 of two bytes left over") always makes a password that does not log in, not one time in sixteen
    for _ in range(20):
        ro, _ = mint(d, "a.key", "read:*,read:t1")
        if base64.urlsafe_b64decode(ro + "=" * (-len(ro) % 4))[-1] % 16:
            break
    check("a 191-byte password whose last byte has low bits was minted in 20 tries", base64.urlsafe_b64decode(ro + "=" * (-len(ro) % 4))[-1] % 16 != 0, ro[-4:])
    one, _ = mint(d, "a.key", "w:t1,r:t1x,r:t1")
    noddl, _ = mint(d, "a.key", "read:*,write:*")
    decoded(d, full, a_hex)
    v, c = login(srv.port, full)
    ok = v == "ok" and c.query("create table t1 (k integer primary key, v text)")[5] == "CREATE TABLE" and c.query("create table t2 (k integer primary key)")[5] == "CREATE TABLE" \
        and c.query("insert into t1 values (1, 'one')")[5] == "INSERT 0 1"
    check("a token the tool minted with every grant logs in and makes tables and rows", ok, v)
    _, r = login(srv.port, ro)
    denied, seen = r.query("insert into t1 values (2, 'no')"), r.query("select v from t1")
    r.close()
    check("a read-only token reads, and is refused a write: 42501 effect-denied", denied[:2] == ("42501", "cancho-db: refused effect-denied") and seen[4] == [[b"one"]],
          (denied[:2], seen[:2]))
    _, o = login(srv.port, one)
    mine, other = o.query("insert into t1 values (3, 'three')"), o.query("insert into t2 values (1)")
    o.close()
    _, n = login(srv.port, noddl)
    made, wrote = n.query("create table t3 (k integer primary key)"), n.query("insert into t2 values (5)")
    n.close()
    check("a token for one table writes it and is refused another; a token without ddl writes and is refused a table made",
          mine[5] == "INSERT 0 1" and other[0] == "42501" and made[0] == "42501" and wrote[5] == "INSERT 0 1", (mine[:2], other[:2], made[:2], wrote[:2]))
    # psql, a client this project did not write
    if shutil.which("psql"):
        base = "host=127.0.0.1 port=%d dbname=main user=agent sslmode=disable" % srv.port
        p = subprocess.run(["psql", base, "-X", "-c", "insert into t1 values (4, 'psql')", "-c", "select count(*) from t1"], capture_output=True, text=True,
                           env=dict(os.environ, PGPASSWORD=full), timeout=60)
        q = subprocess.run(["psql", base, "-X", "-c", "insert into t1 values (5, 'no')"], capture_output=True, text=True, env=dict(os.environ, PGPASSWORD=ro), timeout=60)
        w = subprocess.run(["psql", base, "-X", "-c", "select 1"], capture_output=True, text=True, env=dict(os.environ, PGPASSWORD=tamper(full, 9)), timeout=60)
        SAID.extend(x.encode() for x in (p.stdout, p.stderr, q.stdout, q.stderr, w.stdout, w.stderr))
        check("psql logs in with a minted token and writes; with a read-only one it is refused the write (effect-denied); with a byte changed it is not let in",
              p.returncode == 0 and "INSERT 0 1" in p.stdout and " 3\n" in p.stdout and q.returncode != 0 and "effect-denied" in q.stderr
              and w.returncode != 0 and "login-bad-signature" in w.stderr, (p.stdout + p.stderr, q.stderr, w.stderr))
    else:
        print("skip psql: none installed")
    # psycopg 3 and psycopg2, from the venv of scripts/drivers_setup.sh when it is there
    venv = os.path.join(ROOT, "build/venv/bin/python")
    if os.path.exists(venv):
        script = ("import sys\nimport psycopg, psycopg2\nport, full, ro = int(sys.argv[1]), sys.argv[2], sys.argv[3]\n"
                  "c = psycopg.connect(host='127.0.0.1', port=port, user='agent', dbname='main', password=full, sslmode='disable')\n"
                  "c.execute('insert into t1 values (%s, %s)', (6, 'psycopg')); c.commit(); print(c.execute('select count(*) from t1').fetchone()[0]); c.close()\n"
                  "c = psycopg2.connect(host='127.0.0.1', port=port, user='agent', dbname='main', password=ro, sslmode='disable')\n"
                  "cur = c.cursor()\ntry:\n    cur.execute('insert into t1 values (7, %s)', ('no',)); print('wrote')\nexcept Exception as e:\n    print(e.pgcode)\n")
        r = subprocess.run([venv, "-c", script, str(srv.port), full, ro], capture_output=True, text=True, timeout=60)
        SAID.append((r.stdout + r.stderr).encode())
        check("psycopg 3 logs in with a minted token and writes; psycopg2 with a read-only one is refused the write (42501)", r.stdout.split() == ["4", "42501"], r.stdout + r.stderr)
    else:
        print("skip psycopg: no build/venv (scripts/drivers_setup.sh)")
    # refused at the login
    short, _ = mint(d, "a.key", "read:*", "--expires-in", "1")
    early = login(srv.port, short)[0]
    time.sleep(1.6)
    late = login(srv.port, short)[0]
    foreign, _ = mint(d, "b.key", ALL)
    other_db, _ = mint(d, "a.key", "read:*", "--database", "main")
    agents, _ = mint(d, "a.key", "read:*", "--database", "agent/*")
    got = [login(srv.port, foreign)[0], login(srv.port, tamper(full, 4 + 5))[0], login(srv.port, tamper(full, 106 + 10))[0],
           login(srv.port, tamper(full, len(base64.urlsafe_b64decode(full + "=" * (-len(full) % 4))) - 1))[0], login(srv.port, other_db, database="other")[0],
           login(srv.port, agents)[0]]
    check("refused at the login, each with its tag: an expired token (login-expired, let in before), another root's (login-bad-signature), a byte of the principal "
          "or of the signature changed (login-bad-signature), a byte of the seed (login-bad-proof), another database or a branch the pattern does not allow (login-branch-denied)",
          early == "ok" and late == refused("login-expired") and got == [refused("login-bad-signature"), refused("login-bad-signature"), refused("login-bad-signature"),
                                                                           refused("login-bad-proof"), refused("login-branch-denied", "3D000"),
                                                                           refused("login-branch-denied", "3D000")], (early, late, got))
    # revoked: a connection that is in, its next login, and every token minted from a revoked issuing token
    victim, victim_id = mint(d, "a.key", ALL)
    _, vc = login(srv.port, victim)
    before = vc.query("insert into t1 values (10, 'before its revocation')")[5]
    issuer, issuer_id = mint(d, "a.key", ALL, "--out", "issuer.pw")
    child = keys("mint", "--from", "issuer.pw", "--grants", "read:t1,write:t1", "--expires-in", "600", cwd=d)
    child_pw = child[1].strip()
    cv, cc = login(srv.port, child_pw)
    child_ok = cv == "ok" and cc.query("insert into t1 values (11, 'from the issuing key')")[5] == "INSERT 0 1" and cc.query("insert into t2 values (11)")[0] == "42501"
    cc.close()
    check("a token minted --from an issuing token (two blocks, without the root's key) logs in and is held to its own grants as well as the issuer's",
          child[0] == 0 and child_ok, (child[0], child[2][:200], cv))
    time.sleep(0.01)
    r1 = keys("revoke", "--key", "a.key", "--list", "revoked", "--id", victim_id, cwd=d)
    time.sleep(1.4)
    after = vc.query("select count(*) from t1")
    again = login(srv.port, victim)[0]
    r2 = keys("revoke", "--key", "a.key", "--list", "revoked", "--password-file", "issuer.pw", cwd=d)
    time.sleep(1.4)
    gone = [login(srv.port, child_pw)[0], login(srv.port, read(os.path.join(d, "issuer.pw")).decode().strip())[0]]
    still = login(srv.port, full)
    check("a token revoked by the tool (--id) runs nothing more (28P01 token-revoked) and is not let in again (login-revoked); one revoked by its password file "
          "(--password-file) takes every token minted from it; the others go on",
          before == "INSERT 0 1" and r1[0] == 0 and (after[0], after[1], vc.status) == ("28P01", "cancho-db: refused token-revoked", "closed") and again == refused("login-revoked")
          and r2[0] == 0 and gone == [refused("login-revoked")] * 2 and still[0] == "ok", (before, r1, after[:2], vc.status, again, r2, gone, still[0]))
    still[1].close()
    srv.stop()
    return listed


# The grant kinds a statement needs beyond `read`, `write` and `ddl` (docs/m3-engine.md 6fh): a function, an aggregate among them, is `call` of its name, and
# `now()` is `nondet now` (docs/spec/ir.md sections 3 and 6). In order, on one server: each is refused 42501 effect-denied by every login of fewer kinds, and
# run by the first that has them.
NEEDS = [
    ("create table widget (part_no bigint primary key, name text, note text)", ""),
    ("insert into widget values (1, 'bolt', 'x 1 y'), (2, 'nut', 'x 2 y'), (3, 'cog', 'z')", ""),
    ("select name from widget where note like 'x%' order by part_no", ""),
    ("select name || '!', part_no::text from widget", ""),
    ("select name from widget where part_no in (select part_no from widget where note = 'z')", ""),
    ("select exists (select 1 from widget)", ""),
    ("update widget set note = note || '.' where part_no = 1", ""),
    ("select count(*) from widget", "call"),
    ("select count(name) from widget", "call"),
    ("select string_agg(name, ',' order by name) from widget", "call"),
    ("select min(part_no), max(part_no) from widget", "call"),
    ("select name, count(*) from widget group by name", "call"),
    ("select upper(name) from widget", "call"),
    ("select length(name) from widget", "call"),
    ("select json_build_object('n', name) from widget where part_no = 1", "call"),
    ("select name from widget where lower(name) = 'bolt'", "call"),
    ("select coalesce(note, '-') from widget", "call"),
    ("update widget set note = lower(note) where part_no = 1", "call"),
    ("insert into widget values (4, upper('pin'), null)", "call"),
    ("delete from widget where part_no = 4", ""),
    ("create sequence widget_seq", ""),
    ("select nextval('widget_seq')", "call"),
    ("create table gadget (id bigint primary key, made timestamptz not null default now())", ""),
    ("insert into gadget (id) values (1)", ""),
    ("insert into gadget (id, made) values (2, now())", "nondet"),
    ("update gadget set made = now() where id = 1", "nondet"),
    ("select id from gadget where made <= now()", "nondet"),
    ("select count(*) from gadget where made <= now()", "call,nondet"),
    ("create table thing (id bigserial primary key, label text)", ""),
    ("insert into thing (label) values ('a') returning id", ""),
    ("create table counted (id bigint generated always as identity primary key, label text)", ""),
    ("insert into counted (label) values ('b')", ""),
    ("create index widget_name on widget (name)", ""),
    ("alter table widget add column qty integer not null default 0", ""),
    ("drop table counted", ""),
]


def needs(d):
    srv = Server(os.path.join(d, "needs.db"), login=True)
    base = "read:*,write:*,ddl:*"
    kinds = [("", base), ("call", base + ",call:*"), ("nondet", base + ",nondet:*"), ("call,nondet", ALL)]
    conns = [(k, login(srv.port, mint(d, "a.key", g)[0])[1]) for k, g in kinds]
    wrong = []
    for sql, need in NEEDS:
        for k, c in conns:
            got = c.query(sql)
            if k == need:
                if got[0] is not None:
                    wrong.append((sql, k, got[:2]))
                break
            if got[:2] != ("42501", "cancho-db: refused effect-denied"):
                wrong.append((sql, k, got[:2]))
                break
    # a grant may name the function: `call:count` runs a count and not `upper`
    _, n = login(srv.port, mint(d, "a.key", "read:*,call:count")[0])
    named = [n.query("select count(*) from widget")[4], n.query("select upper(name) from widget")[:2]]
    for _, c in conns:
        c.close()
    n.close()
    srv.stop()
    check("%d statements need the grant kinds recorded (none, call, nondet, or both: 42501 effect-denied with fewer); call:count runs count(*) and not upper()"
          % len(NEEDS), not wrong and named == [[[b"3"]], ("42501", "cancho-db: refused effect-denied")], (wrong, named))


def through_tls(d, pa):
    ident = os.path.join(d, "tls")
    if not os.path.exists(ident):
        key = et.curves.generate_private_key(et.curves.SECP256R1())
        et.identity(d, "tls", key, et.certificate(key))
    ctx = et.context(ident)
    ew.ROOT_KEY = pa
    srv = Server(os.path.join(d, "tls.db"), login=True, tls=ident)
    full, _ = mint(d, "a.key", ALL)
    ro, _ = mint(d, "a.key", "read:*")
    v, c = login(srv.port, full, tls=ctx)
    ok = v == "ok" and c.query("create table s (k integer primary key)")[5] == "CREATE TABLE" and c.query("insert into s values (1)")[5] == "INSERT 0 1"
    c.close()
    _, r = login(srv.port, ro, tls=ctx)
    denied = r.query("insert into s values (2)")[:2]
    r.close()
    psql_ok = None
    if shutil.which("psql"):
        base = "host=localhost port=%d dbname=main user=agent sslmode=verify-full sslrootcert=%s" % (srv.port, os.path.join(ident, "chain.pem"))
        p = subprocess.run(["psql", base, "-X", "-c", "insert into s values (3)", "-c", "select count(*) from s", "-c", "\\conninfo"], capture_output=True, text=True,
                           env=dict(os.environ, PGPASSWORD=full), timeout=60)
        SAID.append((p.stdout + p.stderr).encode())
        psql_ok = p.returncode == 0 and " 2\n" in p.stdout and et.through_tls(p.stdout)
    check("through TLS a minted token logs in (Python's ssl, and psql with verify-full), writes, and a read-only one is refused the write",
          ok and denied == ("42501", "cancho-db: refused effect-denied") and psql_ok in (True, None), (v, denied, psql_ok))
    srv.stop()


def sidecar(d, pa):
    side = os.environ.get("SIDECAR", os.path.join(ROOT, "build/sidecar"))
    if not os.path.exists(side) or not shutil.which("psql"):
        print("skip the sidecar: no build/sidecar or no psql")
        return
    ew.ROOT_KEY = pa
    srv = Server(os.path.join(d, "side.db"), login=True)
    r = keys("mint", "--key", "a.key", "--grants", ALL, "--expires-in", "600", "--out", "agent.pw", cwd=d)
    port = ew.free_port()
    p = subprocess.Popen([side, str(port), "127.0.0.1", str(srv.port), os.path.join(d, "agent.pw")], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    ew.STARTED.append(p)
    up = p.stderr.readline().strip() == "sidecar: listening"
    q = subprocess.run(["psql", "host=127.0.0.1 port=%d dbname=main user=agent sslmode=disable" % port, "-X", "-c", "create table sc (k integer primary key)",
                        "-c", "insert into sc values (1)"], capture_output=True, text=True, timeout=60)
    SAID.append((q.stdout + q.stderr).encode())
    time.sleep(0.3)
    p.kill()
    SAID.append(p.stderr.read().encode())
    check("the sidecar takes the file of `mint --out` as its password file, logs in by challenge and writes",
          r[0] == 0 and up and q.returncode == 0 and "INSERT 0 1" in q.stdout, (r, up, q.stdout + q.stderr))
    srv.stop()


def tool_refusals(d, a_hex):
    """What the tool refuses, each with its tag, and nothing written."""
    key = os.path.join(d, "a.key")
    out = []
    for mode in (0o640, 0o604, 0o660, 0o602):
        os.chmod(key, mode)
        out.append((oct(mode), keys("mint", "--key", "a.key", "--grants", "read:*", "--no-expiry", cwd=d), keys("revoke", "--key", "a.key", "--list", "loose.list", "--id", "00" * 32, cwd=d)))
    os.chmod(key, 0o600)
    os.symlink("a.key", os.path.join(d, "link.key"))
    link = keys("mint", "--key", "link.key", "--grants", "read:*", "--no-expiry", cwd=d)
    with open(os.path.join(d, "issuer.copy"), "w") as f:
        f.write(read(os.path.join(d, "issuer.pw")).decode())
    os.chmod(os.path.join(d, "issuer.copy"), 0o644)
    loose_from = keys("mint", "--from", "issuer.copy", "--grants", "read:*", "--no-expiry", cwd=d)
    check("a private key, or a password given to --from, that the group or others may read or write, and a link to a key, is refused keys-key-mode: nothing printed, no list made",
          all(tagged(m, "keys-key-mode") and m[1] == "" and tagged(v, "keys-key-mode") for _, m, v in out) and tagged(link, "keys-key-mode") and tagged(loose_from, "keys-key-mode")
          and not os.path.exists(os.path.join(d, "loose.list")), [(o, m[2][:90], v[2][:90]) for o, m, v in out] + [link[2], loose_from[2]])
    for name, text in (("short.key", "abcd\n"), ("upper.key", "zz" * 32 + "\n"), ("long.key", "0" * 9000), ("pw.key", "0" * 64 + "\n\n"), ("tail.key", "0" * 64 + "x")):
        with open(os.path.join(d, name), "w") as f:
            f.write(text)
        os.chmod(os.path.join(d, name), 0o600)
    bad_keys = [keys("mint", "--key", n, "--grants", "read:*", "--no-expiry", cwd=d) for n in ("short.key", "upper.key", "long.key", "pw.key", "tail.key", "none.key")]
    bad_keys.append(keys("revoke", "--key", "short.key", "--list", "x.list", "--id", "00" * 32, cwd=d))
    check("a private key that is not 64 hexadecimal digits and a newline, or no file, is refused keys-key-unreadable",
          all(tagged(r, "keys-key-unreadable") for r in bad_keys) and not os.path.exists(os.path.join(d, "x.list")), [r[2][:90] for r in bad_keys])
    many = ",".join("read:t%d" % i for i in range(33))
    grants = ["", "x:*", "read", "read:", "read:a,r:a", many, "read:" + "a" * 128, "read:a,", ",read:a", "write:*,,read:*"]
    bad_grants = [keys("mint", "--key", "a.key", "--grants", g, "--no-expiry", cwd=d) for g in grants]
    fine = keys("mint", "--key", "a.key", "--grants", ",".join("read:t%d" % i for i in range(31)) + ",read:" + "b" * 127, "--no-expiry", cwd=d)
    check("grants that are not grants are refused keys-bad-grant (an empty one, an unknown kind, no target, one twice, 33, a target of 128 bytes); 32 and 127 are taken",
          all(tagged(r, "keys-bad-grant") and r[1] == "" for r in bad_grants) and fine[0] == 0 and fine[1].strip() != "", [r[2][:60] for r in bad_grants] + [fine[2][:80]])
    exp = [keys("mint", "--key", "a.key", "--grants", "read:*", *e, cwd=d) for e in (["--expires-at", "1000"], ["--expires-in", "0"], ["--expires-at", str(int(time.time() * 1000) - 5)])]
    bad_exp = [keys("mint", "--key", "a.key", "--grants", "read:*", *e, cwd=d) for e in (["--expires-in", "x"], ["--expires-at", "-5"], ["--expires-in", "9" * 16], ["--expires-in", "3153600001"])]
    no_exp = [keys("mint", "--key", "a.key", "--grants", "read:*", *e, cwd=d) for e in ([], ["--no-expiry", "--expires-in", "5"], ["--expires-in", "5", "--expires-at", "99999999999999"])]
    check("an expiry not after now is refused keys-expiry-past, one that is no number keys-bad-expiry, and no expiry said, or two, is keys-usage",
          all(tagged(r, "keys-expiry-past") for r in exp) and all(tagged(r, "keys-bad-expiry") for r in bad_exp) and all(tagged(r, "keys-usage", 2) for r in no_exp),
          [r[2][:70] for r in exp + bad_exp + no_exp])
    others = [(keys("mint", "--key", "a.key", "--grants", "read:*", "--no-expiry", "--principal", p, cwd=d), "keys-bad-principal") for p in ("ab", "zz" * 32, "00" * 33)]
    others += [(keys("mint", "--key", "a.key", "--grants", "read:*", "--no-expiry", "--database", db, cwd=d), "keys-bad-database") for db in ("", "d" * 64)]
    others += [(keys("revoke", "--key", "a.key", "--list", "x.list", "--id", i, cwd=d), "keys-bad-id") for i in ("00", "gg" * 32)]
    others += [(keys("revoke", "--key", "a.key", "--list", "x.list", "--id", "00" * 32, "--since", s, cwd=d), "keys-bad-since") for s in ("x", "-1")]
    with open(os.path.join(d, "junk.pw"), "w") as f:
        f.write("not a password\n")
    os.chmod(os.path.join(d, "junk.pw"), 0o600)
    with open(os.path.join(d, "wrongseed.pw"), "w") as f:
        f.write(tamper(read(os.path.join(d, "issuer.pw")).decode().strip(), len(base64.urlsafe_b64decode(read(os.path.join(d, "issuer.pw")).decode().strip() + "==")) - 1) + "\n")
    os.chmod(os.path.join(d, "wrongseed.pw"), 0o600)
    others += [(keys("mint", "--from", p, "--grants", "read:*", "--no-expiry", cwd=d), "keys-bad-password") for p in ("junk.pw", "wrongseed.pw")]
    others += [(keys("revoke", "--key", "a.key", "--list", "x.list", "--password-file", p, cwd=d), "keys-bad-password") for p in ("junk.pw", "none.pw")]
    others += [(keys(*w, cwd=d), "keys-usage") for w in (("mint", "--key", "a.key", "--from", "issuer.pw", "--grants", "read:*", "--no-expiry"),
                                                         ("mint", "--grants", "read:*", "--no-expiry"), ("mint", "--key", "a.key", "--no-expiry"),
                                                         ("revoke", "--key", "a.key", "--list", "x.list"), ("revoke", "--key", "a.key", "--id", "00" * 32),
                                                         ("revoke", "--list", "x.list", "--id", "00" * 32),
                                                         ("revoke", "--key", "a.key", "--list", "x.list", "--id", "00" * 32, "--password-file", "issuer.pw"),
                                                         ("revoke", "--key", "a.key", "--list", "x.list", "--id", "00" * 32, "--grants", "read:*"),
                                                         ("mint", "--key", "a.key", "--grants", "read:*", "--no-expiry", "--list", "x.list"),
                                                         ("mint", "--key", "a.key", "--key", "a.key", "--grants", "read:*", "--no-expiry"))]
    check("a principal, a database, an id, a time, a password file that is none, and options the command does not take, are refused with their tags; no list is made",
          all(tagged(r, t, 2 if t == "keys-usage" else 1) for r, t in others) and not os.path.exists(os.path.join(d, "x.list")),
          [(t, r[0], r[2][:70]) for r, t in others if not tagged(r, t, 2 if t == "keys-usage" else 1)])
    with open(os.path.join(d, "taken.pw"), "w") as f:
        f.write("mine\n")
    over = keys("mint", "--key", "a.key", "--grants", "read:*", "--no-expiry", "--out", "taken.pw", cwd=d)
    made = keys("mint", "--key", "a.key", "--grants", "read:*", "--no-expiry", "--out", "made.pw", cwd=d)
    check("--out over a file that is there is refused keys-exists and the file is as it was; a file made by --out is 0600 and holds the password and a newline",
          tagged(over, "keys-exists") and read(os.path.join(d, "taken.pw")) == b"mine\n" and made[0] == 0 and made[1] == ""
          and stat.S_IMODE(os.stat(os.path.join(d, "made.pw")).st_mode) == 0o600 and read(os.path.join(d, "made.pw")).count(b"\n") == 1, (over, made))


def lists(d, listed):
    """The list: of another root, damaged, full."""
    keys("root", "c.key", "c.pub", cwd=d)
    first = keys("revoke", "--key", "b.key", "--list", "other.list", "--id", "11" * 32, cwd=d)
    before = read(os.path.join(d, "other.list"))
    other = keys("revoke", "--key", "a.key", "--list", "other.list", "--id", "22" * 32, cwd=d)
    with open(os.path.join(d, "cut.list"), "wb") as f:
        f.write(read(listed)[:-1])
    cut = keys("revoke", "--key", "a.key", "--list", "cut.list", "--id", "22" * 32, cwd=d)
    with open(os.path.join(d, "magic.list"), "wb") as f:
        f.write(b"CHODBRV2")
    magic = keys("revoke", "--key", "a.key", "--list", "magic.list", "--id", "22" * 32, cwd=d)
    check("a list made by another root, cut short or of another magic is refused keys-revocations-unreadable and left as it was; a list not there is made with the magic",
          first[0] == 0 and before[:8] == b"CHODBRV1" and len(before) == 112 and tagged(other, "keys-revocations-unreadable") and read(os.path.join(d, "other.list")) == before
          and tagged(cut, "keys-revocations-unreadable") and read(os.path.join(d, "cut.list")) == read(listed)[:-1] and tagged(magic, "keys-revocations-unreadable")
          and read(os.path.join(d, "magic.list")) == b"CHODBRV2", (first, other, cut, magic))
    open(os.path.join(d, "full.list"), "wb").close()
    bad = []
    for i in range(256):
        r = keys("revoke", "--key", "c.key", "--list", "full.list", "--id", "%064x" % i, "--since", str(i), cwd=d)
        if r[0] != 0:
            bad.append((i, r))
    full = read(os.path.join(d, "full.list"))
    over = keys("revoke", "--key", "c.key", "--list", "full.list", "--id", "%064x" % 999, cwd=d)
    check("an empty list takes 256 entries, the magic once, and then refuses another (keys-revocations-full) and is left as it was",
          not bad and len(full) == 8 + 256 * 104 and full[:8] == b"CHODBRV1" and full.count(b"CHODBRV1") == 1 and tagged(over, "keys-revocations-full")
          and read(os.path.join(d, "full.list")) == full, (bad[:2], len(full), over))
    # the server takes a full list the tool made, and refuses no one for it
    ew.ROOT_KEY = read(os.path.join(d, "c.pub")).decode().strip()
    srv = Server(os.path.join(d, "full.db"), login=True, revoked=os.path.join(d, "full.list"))
    pw, _ = mint(d, "c.key", "read:*")
    v = login(srv.port, pw)
    check("a server given the full list the tool made lets in a token not on it", v[0] == "ok", v[0])
    v[1].close()
    srv.stop()


def verified(d, listed, pa, pb):
    """The log of the served session, its tokens and the tool's list, for the three verifiers."""
    db = os.path.join(d, "keys.db")
    for k in ("log", "tokens", "stmts"):
        with open(os.path.join(d, "v." + k), "wb") as f:
            f.write(subprocess.run([LOGEXPORT, db, k], capture_output=True, check=True).stdout)
    got = {}
    for name, cmd in (("python", [sys.executable, os.path.join(ROOT, "tools/verify.py")]), ("cancho", [os.path.join(ROOT, "build/verify")]), ("go", [os.path.join(ROOT, "build/verify-go")])):
        if not os.path.exists(cmd[-1]):
            got[name] = "missing"
            continue
        line = []
        for root in (pa, pb):
            # (under the other root without the list, so that what is refused is the tokens' chain, not the list's signatures, which are checked first)
            r = subprocess.run(cmd + [os.path.join(d, "v.log"), "--root", root, "--tokens", os.path.join(d, "v.tokens"), "--stmts", os.path.join(d, "v.stmts")]
                               + (["--revoked", listed] if root == pa else []), capture_output=True, text=True)
            line.append((r.stdout + r.stderr).strip().splitlines()[0] if (r.stdout + r.stderr).strip() else "")
        got[name] = line
    ok = all(isinstance(v, list) and v[0].startswith("ok ") and "level=2" in v[0] and v[1].startswith("reject rule=token-bad-signature ") for v in got.values()) and "go" in got and got["go"] != "missing"
    check("the log made under the tool's tokens, its tokens and the tool's list verify at L2 for the three verifiers under the tool's root, and are refused under another",
          ok, got)
    for name, v in got.items():
        print("verified %-6s %s" % (name, v))
    commits = int(got["python"][0].split("commits=")[1].split()[0]) if ok else 0
    check("that log has the sessions' commits (more than 5)", commits > 5, got.get("python"))


def secrets(d, seeds):
    """The private keys are in no output and no file but their own."""
    owners = {"a.key", "b.key", "c.key", "link.key"}
    for db in ("keys.db", "tls.db", "side.db", "full.db"):
        path = os.path.join(d, db)
        if os.path.exists(path):
            for k in ("log", "tokens", "stmts", "facts", "live"):
                r = subprocess.run([LOGEXPORT, path, k], capture_output=True)
                with open(os.path.join(d, "%s.export.%s" % (db, k)), "wb") as f:
                    f.write(r.stdout)
    needles = []
    for s in seeds:
        needles += [s.encode(), s.upper().encode(), bytes.fromhex(s), base64.urlsafe_b64encode(bytes.fromhex(s)).rstrip(b"=")]
    found, files = [], 0
    for dirpath, _, names in os.walk(d):
        for n in names:
            p = os.path.join(dirpath, n)
            if n in owners or os.path.islink(p):
                continue
            files += 1
            data = read(p)
            for nd in needles:
                if nd in data:
                    found.append(n)
    said = sum(1 for out in SAID for nd in needles if nd in out)
    check("the private keys (hex, upper case, raw, base64url) are in none of %d files and none of %d outputs of the tool, psql and the drivers" % (files, len(SAID)),
          not found and said == 0 and files > 20, (found, said, files))


def lengths(d):
    """The passwords for typical grants: their lengths (the newline not counted)."""
    rows = []
    for label, grants, more in (("read:*", "read:*", []), ("read:*,write:*", "read:*,write:*", []), ("read:*,write:*,call:*", "r:*,w:*,c:*", []),
                                ("read:*,write:*,call:* --database '*'", "r:*,w:*,c:*", ["--database", "*"]),
                                ("all five kinds, *", ALL, []), ("all five kinds, * --database '*'", ALL, ["--database", "*"]),
                                ("read and write two tables", "read:cabinets,read:crates,write:cabinets,write:crates", []),
                                ("read:*,write:*,ddl:*,nondet:* (a service that migrates and calls now())", "read:*,write:*,ddl:*,nondet:*", [])):
        pw, _ = mint(d, "a.key", grants, *more)
        rows.append((label, len(pw)))
    child = keys("mint", "--from", "issuer.pw", "--grants", "read:*,write:*", "--expires-in", "600", cwd=d)[1].strip()
    rows.append(("read:*,write:* --from an issuing token of all five kinds (two blocks)", len(child)))
    for label, n in rows:
        print("length %4d %s %s" % (n, "fits 255" if n <= 255 else "over 255", label))
    check("the lengths are what the encoding says: read:*,write:* on main is 254 characters, all five kinds 270", rows[1][1] == 254 and rows[4][1] == 270, rows)


def main():
    if not os.path.exists(KEYS):
        print("FAIL engine keys: no tool at %s" % KEYS)
        return 1
    with tempfile.TemporaryDirectory() as d:
        os.chmod(d, 0o700)
        a, b, pa, pb = roots(d)
        listed = served(d, pa, a)
        needs(d)
        through_tls(d, pa)
        sidecar(d, pa)
        tool_refusals(d, a)
        lists(d, listed)
        verified(d, listed, pa, pb)
        lengths(d)
        c = read(os.path.join(d, "c.key"))[:64].decode()
        secrets(d, [a, b, c])
    if ew.FAILED:
        print("FAIL engine keys: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine keys")
    return 0


if __name__ == "__main__":
    sys.exit(main())
