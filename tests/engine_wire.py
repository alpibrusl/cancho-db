#!/usr/bin/env python3
"""The engine's server, over a socket, against the test program (docs/m3-engine.md 6al).

    python3 tests/engine_wire.py ENGINE_SERVER ENGINECHECK STATEMENTS SEED

The oracle is the test program (build/enginecheck), whose answers tests/engine_check.py holds against PostgreSQL's. A history (the differential's fixed statements, then
random ones from its generator) is run through the test program and through the server: a statement with parameters by the extended protocol as cancho-pg sends it
(Parse, Bind, Describe, Execute, Sync), the others as simple queries. For every statement
the two must agree: the command's tag, or the SQLSTATE, or the refusal's tag; the names and type oids of the columns; every row's text; the transaction's state. Then the
server is stopped and the test program reads THE SERVER'S page file: every table must answer as the test program's own file does.

Then, each on a server of its own:

  * killed (SIGKILL) right after a commit was acknowledged, restarted: the rows are there;
  * a connection closed inside a transaction: nothing of it is there, and the next connection writes what it wrote;
  * the extended protocol beyond what the history sends: statements prepared and run by name, each refusal with its tag, an error skipping to the Sync;
  * an SSLRequest is answered N and the startup goes on;
  * garbage (random bytes for a startup, a message of a huge length, of no known type, half a message and a close, a query that is no string): the server answers the next
    connection as if nothing had happened;
  * a login (6at): who is not let in and why, what a token that may only read, or only write one table, is refused, who and when in every record, and the log at L2;
  * more than one connection (6aq): statements interleaved, a statement that waits for another connection's transaction (to commit, to roll back, to be dropped), a
    transaction ended for idling while another waits, a 17th connection, a message over 1 MiB, a client that does not read its answer, eight clients at once.

If a PostgreSQL is reachable (PG_E2E_PORT) and `psql` is installed, a script is run with psql against both and what psql prints must be the same: a client this project did
not write. And cancho-pg's own example client, built from its repository if it is beside this one, the same. Without them those steps are skipped, and say so.
"""
import atexit
import difflib
import os
import random
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

SERVER, HARNESS, COUNT, SEED = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
VERIFIERS = sys.argv[5:] or ["python3 tools/l3a.py"]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.argv = ["engine_check.py", HARNESS, str(COUNT), str(SEED)]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_check as ec  # noqa: E402  (the generator, the fixed statements, and how the test program is run)

FAILED = []


def check(name, ok, detail=""):
    print("%-4s %s%s" % ("ok" if ok else "FAIL", name, ("   " + str(detail)[:700]) if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


STARTED = []


def stop_all():
    """No server this test started outlives it, however the test ends (a mutant of the server may loop for ever, and did, for 38 minutes of every processor, before this)."""
    for p in STARTED:
        if p.poll() is None:
            p.kill()
            p.wait()


atexit.register(stop_all)


def die_with_parent():
    """In the server, before it starts: if this test is killed (a mutant runner's time limit), the kernel kills the server too (Linux; elsewhere `stop_all` is what there is)."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").prctl(1, signal.SIGKILL)       # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


class Server:
    def __init__(self, path, *limits, key=True, login=False, fsize=None, revoked=None, tls=None, places=None, logins=None, erasing=False):
        self.path, self.port = path, free_port()
        args = [SERVER, path, str(self.port)]
        if key:
            # the seed of the key that signs the log (6as)
            with open(path + ".key", "w") as f:
                f.write(bytes(range(32)).hex() + "\n")
            args += [path + ".key"]
            root = "-"
            if login:
                # the root's public key: clients log in with a token it signed (6at)
                root = path + ".root"
                with open(root, "w") as f:
                    f.write(ROOT_KEY + "\n")
            if revoked is not None and not limits:
                limits = (30000, 10000)
            if login or limits:
                args += [root] + [str(x) for x in limits]
            if revoked is not None:
                # the root's list of revoked tokens (6bd)
                args += [revoked]
        if tls is not None:
            # the directory of the server's certificate and key (6bq)
            args += ["tls=" + tls]
        if places is not None:
            # how many connections at once (6bt)
            args += ["places=%d" % places]
        if logins is not None:
            # `challenge`: a client must log in by challenge (6de)
            args += ["logins=" + logins]
        if erasing:
            # every DELETE and UPDATE erases what it removes or writes over, with its past (6du)
            args += ["deletes=erase"]
        if key and os.environ.get("PURGE_CHECK", "1") != "0":
            # every erase's garbage is held to the sweep's walk before it is zeroed, and the server stops if they differ (6bh). (PURGE_CHECK=0: as a server is run, to measure it)
            args += ["check-purge"]
        def before():
            die_with_parent()
            if fsize is not None:
                # a disk that fills (6ay): the kernel refuses to let a file of this process grow past `fsize` bytes; a write that would is cut short or fails
                # (EFBIG), as on a full disk. The signal that comes with it is ignored, so that the write's own failure is what the server meets.
                import resource
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        self.p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, preexec_fn=before)
        STARTED.append(self.p)
        line = self.p.stderr.readline()
        if line != b"listening\n":
            raise SystemExit("engine_wire: the server did not start: %r (status %s)" % (line, self.p.poll()))

    def stop(self, sig=signal.SIGTERM):
        self.p.send_signal(sig)
        self.p.wait()
        self.p.stderr.close()

    def alive(self):
        return self.p.poll() is None


def message(t, body):
    return t + struct.pack(">I", len(body) + 4) + body


class Client:
    """The simple query protocol, and the bytes of anything else."""

    # the engine's descriptions and errors are held to the form it sends (no table, no modifier, four fields); PostgreSQL's say more
    strict = True
    last_params = None

    def __init__(self, port, ssl_first=False, rcvbuf=None, password=None, database="anything", tls=None, host="127.0.0.1", user="tester"):
        self.s = socket.socket()
        if rcvbuf:
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.s.settimeout(20)
        # as libpq does: a small write is not held for the acknowledgement of the one before it
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.s.connect((host, port))
        self.buf, self.status, self.names, self.params = b"", "?", [], {}
        if ssl_first:
            self.s.sendall(struct.pack(">II", 8, 80877103))
            self.ssl_answer = self.s.recv(1)
        if tls is not None:
            # TLS (6bq): asked for in clear, and everything after the server's `S` inside it. `tls` is an ssl.SSLContext
            self.s.sendall(struct.pack(">II", 8, 80877103))
            self.ssl_answer = self.s.recv(1)
            if self.ssl_answer != b"S":
                raise SystemExit("engine_wire: TLS was asked for and the server answered %r" % self.ssl_answer)
            self.s = tls.wrap_socket(self.s, server_hostname="localhost")
        body = struct.pack(">I", 196608) + b"user\0" + user.encode() + b"\0database\0" + database.encode() + b"\0\0"
        self.s.sendall(struct.pack(">I", len(body) + 4) + body)
        self.asked = None
        if password is not None:
            # a server with a login asks for a password (AuthenticationCleartextPassword) before anything else
            self.asked = self.msg()
            if self.asked[0] != b"E":
                # (after a refusal the server has closed: a password sent into it is answered by a reset, which can overtake what it said)
                self.s.sendall(message(b"p", password.encode() + b"\0"))
        self.first = self.until_ready()

    def msg(self):
        while len(self.buf) < 5 or len(self.buf) < 1 + struct.unpack(">I", self.buf[1:5])[0]:
            got = self.s.recv(65536)
            if not got:
                raise EOFError
            self.buf += got
        n = struct.unpack(">I", self.buf[1:5])[0]
        t, body, self.buf = self.buf[0:1], self.buf[5:1 + n], self.buf[1 + n:]
        return t, body

    def until_ready(self):
        out = []
        while True:
            try:
                t, body = self.msg()
            except EOFError:
                # the server closed the connection: what it said before is the answer (a login refused)
                self.status = "closed"
                return out
            out.append((t, body))
            if t == b"S":
                # (a value may be empty: PostgreSQL's application_name)
                k, _, v = body[:-1].partition(b"\0")
                v = v.rstrip(b"\0")
                self.params[k.decode()] = v.decode()
            if t == b"Z":
                self.status = body.decode()
                return out

    def answer(self, msgs):
        """(SQLSTATE or None, message, names, oids, rows, tag, which messages came)"""
        err, text, names, oids, rows, tag = None, None, None, None, [], None
        for t, body in msgs:
            if t == b"E":
                fields = body.split(b"\0")
                # severity twice (S, and V which is never translated), the SQLSTATE, the message; then the zero that ends the list
                if self.strict and ([f[:1] for f in fields] != [b"S", b"V", b"C", b"M", b"", b""] or fields[0][1:] != fields[1][1:] or fields[0][1:] not in (b"ERROR", b"FATAL")):
                    check("an error has its fields as PostgreSQL's protocol has them", False, body)
                for f in fields:
                    if f[:1] == b"C":
                        err = f[1:].decode()
                    elif f[:1] == b"M":
                        text = f[1:].decode()
            elif t == b"t":
                # a ParameterDescription (6da): the parameters' types, kept for a test to read
                self.last_params = list(struct.unpack(">" + "I" * struct.unpack(">H", body[:2])[0], body[2:]))
            elif t == b"T":
                n = struct.unpack(">H", body[:2])[0]
                at, names, oids = 2, [], []
                for _ in range(n):
                    end = body.index(b"\0", at)
                    names.append(body[at:end])
                    table, col, oid, size, mod, fmt = struct.unpack(">IHIhiH", body[end + 1:end + 19])
                    oids.append(oid)
                    if self.strict and ((table, col, mod, fmt) != (0, 0, -1, 0) or size != {16: 1, 19: 64, 20: 8, 21: 2, 23: 4, 2278: 4, 1114: 8, 1184: 8, 1186: 16}.get(oid, -1)):
                        check("a column is described as PostgreSQL's protocol has it", False, (table, col, oid, size, mod, fmt))
                    at = end + 19
            elif t == b"D":
                n = struct.unpack(">H", body[:2])[0]
                at, row = 2, []
                for _ in range(n):
                    ln = struct.unpack(">i", body[at:at + 4])[0]
                    at += 4
                    if ln < 0:
                        row.append(None)
                    else:
                        row.append(body[at:at + ln])
                        at += ln
                rows.append(row)
            elif t == b"C":
                if body[-1:] != b"\0" or b"\0" in body[:-1]:
                    check("a command's tag is a string", False, body)
                tag = body[:-1].decode()
        return err, text, names, oids, rows, tag, b"".join(t for t, _ in msgs)

    def query(self, sql):
        self.s.sendall(message(b"Q", sql.encode() + b"\0"))
        return self.answer(self.until_ready())

    def ask(self, sql):
        """Send a query and do not wait for its answer."""
        self.s.sendall(message(b"Q", sql.encode() + b"\0"))

    def answered(self, within):
        """Whether an answer comes within so many seconds: the answer, or None."""
        self.s.settimeout(within)
        try:
            return self.answer(self.until_ready())
        except (socket.timeout, TimeoutError):
            return None
        finally:
            self.s.settimeout(20)

    @staticmethod
    def bind(name, params):
        body = b"\0" + name + b"\0" + struct.pack(">HH", 0, len(params))
        for v in params:
            body += struct.pack(">i", -1) if v is None else struct.pack(">i", len(v.encode())) + v.encode()
        return message(b"B", body + struct.pack(">H", 0))

    def extended(self, sql, params):
        """As cancho-pg's `execute`: Parse (unnamed, no types), Bind (text), Describe the portal, Execute, Sync."""
        self.s.sendall(message(b"P", b"\0" + sql.encode() + b"\0" + struct.pack(">H", 0)) + self.bind(b"", params) + message(b"D", b"P\0") + message(b"E", b"\0" + struct.pack(">I", 0)) + message(b"S", b""))
        return self.answer(self.until_ready())

    def prepare(self, name, sql):
        """As cancho-pg's `parse_named`: Parse under a name, Sync."""
        self.s.sendall(message(b"P", name + b"\0" + sql.encode() + b"\0" + struct.pack(">H", 0)) + message(b"S", b""))
        return self.answer(self.until_ready())

    def run_named(self, name, params):
        """As cancho-pg's `bind_named`: Bind, Execute, Sync; no Describe."""
        self.s.sendall(self.bind(name, params) + message(b"E", b"\0" + struct.pack(">I", 0)) + message(b"S", b""))
        return self.answer(self.until_ready())

    def raw(self, data):
        self.s.sendall(data)
        return self.answer(self.until_ready())

    def close(self, terminate=True):
        if terminate:
            self.s.sendall(message(b"X", b""))
        self.s.close()


def harness_view(block):
    """A block of the test program's output as the client would see the same answer: (SQLSTATE or None, message, names, oids, rows, tag, state)."""
    head, state = block[0], block[-1].split()[1]
    if head.startswith("refused "):
        return "0A000", "cancho-db: refused " + head.split()[1], None, None, [], None, state
    if head.startswith("error "):
        return head.split()[1], None, None, None, [], None, state
    tag = [l[2:] for l in block if l.startswith("G ")][0]
    names = oids = None
    rows = []
    for l in block[1:]:
        if l == "N" or l.startswith("N "):
            names = [ec.unhex(x) for x in l.split()[1:]]
        elif l == "T" or l.startswith("T "):
            oids = [int(x) for x in l.split()[1:]]
        elif l == "R" or l.startswith("R "):
            rows.append([None if v == "-" else ec.unhex(v) for v in l.split()[1:]])
    return None, None, names, oids, rows, tag, state


def mint(*args):
    return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "mint.py")] + list(args), capture_output=True, text=True, check=True).stdout.strip()


ROOT_KEY = mint("root")
ALL = "r:*,w:*,d:*,c:*,n:*"


def verified(d, path, history, what, login=False):
    """The log the server left in its page file (6as), read out by the test program and given to the verifiers with the rows the file holds: the number of commits."""
    import hashlib
    tables = sorted(set(re.findall(r"create table (?:if not exists )?(\w+)", " ".join(history)) + re.findall(r"rename to (\w+)", " ".join(history))))
    out = [l for b in ec.run_engine(path, ["select 1 from nosuchtable"]) for l in b]      # (the file opens)
    r = subprocess.run([HARNESS, path], input="\n".join(["!records", "!store", "!tokens", "!stmts", "!mark"] + ["!rows " + t for t in tables]) + "\n", capture_output=True, text=True)
    out = r.stdout.split("\n")
    cut = out.index("mark")
    tokens = [bytes.fromhex(l.split()[1]) for l in out[:cut] if l.startswith("K ")]
    stmts = [bytes.fromhex(l.split()[1]) for l in out[:cut] if l.startswith("Y ")]
    recs = [bytes.fromhex(l.split()[1]) for l in out[:cut] if l.startswith("L ")]
    if not recs:
        check("%s: the server's page file has a log" % what, False, out[:3])
        return 0
    ids = [hashlib.sha256(b"cancho-db/commit/v1\0" + rec[4:4 + int.from_bytes(rec[:4], "big")]).digest() for rec in recs[1:]]
    lines, live, t = ["CHODBDL2"], ["CHODBLV2"], iter(tables)
    for l in out[:cut]:
        f = l.split()
        if f and f[0] == "X":
            lines.append("\t".join([str(len(lines) - 1), ids[int(f[1])].hex(), "public", f[2], f[3], "" if f[4] == "-" else f[4], "" if f[5] == "-" else f[5], "", "", "", "", "", ""]))
    table = next(t)
    for l in out[cut + 1:]:
        f = l.split()
        if f and f[0] == "D":
            live.append("\t".join(["public", table.encode().hex(), f[1], f[2], "" if f[3] == "." else f[3], f[4]]))
        elif f and f[0] == "rows":
            table = next(t, None)
    for name, data in (("log", b"".join(recs)), ("deltas", ("\n".join(lines) + "\n").encode()), ("live", ("\n".join(live) + "\n").encode())):
        with open(os.path.join(d, "v." + name), "wb") as fh:
            fh.write(data)
    v = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "verify.py"), os.path.join(d, "v.log")], capture_output=True, text=True).stdout.strip()
    check("%s: the log out of the server's page file verifies (chain, numbers, signatures; %d commits)" % (what, len(ids)), v.startswith("ok ") and "commits=%d" % len(ids) in v and len(ids) > 3, v)
    if login:
        # L2 (docs/spec/token.md): every commit was made under a token of the root's that allows what the commit records, and was not expired then
        with open(os.path.join(d, "v.tokens"), "wb") as fh:
            fh.write(b"CHODBTK1" + b"".join(struct.pack(">I", len(t)) + t for t in tokens))
        # and with the statements (6au): each commit's statements are in the store the file kept, and its effects are exactly what they infer
        with open(os.path.join(d, "v.stmts"), "wb") as fh:
            fh.write(b"CHODBST3" + b"".join(struct.pack(">I", len(x)) + x for x in stmts))
        l2 = lambda root, toks: subprocess.run([sys.executable, os.path.join(ROOT, "tools", "verify.py"), os.path.join(d, "v.log"), "--root", root, "--tokens", toks, "--stmts", os.path.join(d, "v.stmts")], capture_output=True, text=True).stdout.strip()
        with open(os.path.join(d, "v.none"), "wb") as fh:
            fh.write(b"CHODBTK1")
        v, other, none = l2(ROOT_KEY, os.path.join(d, "v.tokens")), l2("00" * 32, os.path.join(d, "v.tokens")), l2(ROOT_KEY, os.path.join(d, "v.none"))
        check("%s: the log verifies at L2 with statements under the root's key, with the tokens (%d) and the statements (%d) the file kept; not under another key, and not without the tokens" % (what, len(tokens), len(stmts)),
              v.startswith("ok ") and v.endswith("level=2+ir") and tokens and other.startswith("reject rule=token-bad-signature") and none.startswith("reject "), (v, other, none))
    for cmd in VERIFIERS:
        v = subprocess.run(cmd.split() + [os.path.join(d, "v.log"), "--deltas", os.path.join(d, "v.deltas"), "--live-dump", os.path.join(d, "v.live")], capture_output=True, text=True, cwd=ROOT)
        v = (v.stdout + v.stderr).strip()
        check("%s: %s: every commit's changes, every state, and the replay ends at the rows the file holds (%d facts, %d rows)" % (what, cmd, len(lines) - 1, len(live) - 1),
              v.startswith("ok commits=%d " % len(ids)) and v.endswith(" final"), v)
    return len(ids)


def differential(d, tls=None, between=None):
    """`tls`: None, or the directory of the server's certificate and the client's ssl.SSLContext (6bq, tests/engine_tls.py): the same history through TLS.
    `between`: None, or what is called after every statement with the server and the connection (6bs, tests/engine_beside.py): what another connection does meanwhile."""
    # the statements with parameters go as cancho-pg sends them (the extended protocol), the others as simple queries
    fixed = [sql for sql, _ in ec.FIXED]
    rnd = [st[0] for st in ec.generate(random.Random(SEED), COUNT)]
    history = fixed + rnd
    blocks = ec.run_engine(os.path.join(d, "harness.db"), ec.lines(history) + ["!commit"])
    if len(blocks) != len(history):
        raise SystemExit("engine_wire: %d answers of the test program for %d statements" % (len(blocks), len(history)))
    srv = Server(os.path.join(d, "server.db"), tls=tls[0] if tls else None)
    c = Client(srv.port, tls=tls[1] if tls else None)
    check("the startup is answered: AuthenticationOk, the parameters, a key, ReadyForQuery", b"".join(t for t, _ in c.first) == b"RSSSSSSKZ" and c.status == "I" and c.params.get("client_encoding") == "UTF8"
          and c.params.get("server_version", "").startswith("16."), (c.first, c.params))
    kinds, bad, sent = {}, 0, 0
    for i, sql in enumerate(history):
        params = getattr(sql, "params", None)
        if params is None:
            err, text, names, oids, rows, tag, seen = c.query(str(sql))
        else:
            sent += 1
            err, text, names, oids, rows, tag, seen = c.extended(str(sql), params)
        want = harness_view(blocks[i])
        got = (err, text if err == "0A000" else None, names, oids, rows, tag, c.status)
        k = "refused" if want[0] == "0A000" else "error" if want[0] else "rows" if want[2] is not None else "command"
        kinds[k] = kinds.get(k, 0) + 1
        if params is not None:
            # the order of the messages: PostgreSQL's for a statement that succeeds (6am)
            order = b"12EZ" if err else b"12T" + b"D" * len(rows) + b"CZ" if names is not None else b"12nCZ"
            # (6ey: a value the Bind reads as its parameter's type, an error there; a parameter's type in conflict, or none, an error of the Parse)
            if err in ("22P02", "22003") and seen == b"1EZ" or err in ("42P08", "42P18") and seen == b"EZ":
                order = seen
            if seen != order:
                got = (got, seen)
        if got != want:
            bad += 1
            if bad <= 5:
                print("FAIL %d: %s\n     server:       %s\n     test program: %s" % (i, sql[:200], str(got)[:500], str(want)[:500]))
        if between is not None:
            between(srv, c)
    check("%d statements, %d of them with parameters by the extended protocol: the server answers as the test program does (%s)" % (len(history), sent, ", ".join("%s %d" % kv for kv in sorted(kinds.items()))), bad == 0 and sent > 50, "%d differ" % bad)
    c.close()
    srv.stop()
    # the server's page file, read by the test program
    tables = sorted(set(re.findall(r"create table (?:if not exists )?(\w+)", " ".join(history))))
    dump = ["select * from %s order by 1" % t for t in tables]
    mine = ec.run_engine(os.path.join(d, "harness.db"), dump)
    theirs = ec.run_engine(os.path.join(d, "server.db"), dump)
    answered = sum(1 for b in mine if b and b[0].startswith("ok "))
    check("the server's page file holds what the test program's does (%d tables read)" % answered, mine == theirs and answered >= 3)
    # and the log of that session, which the server recorded as it went
    verified(d, os.path.join(d, "server.db"), [str(x) for x in history], "a session of %d statements over a socket" % len(history))


def durability(d):
    path = os.path.join(d, "kill.db")
    srv = Server(path)
    c = Client(srv.port)
    c.query("create table dur (k integer primary key, v text)")
    for k in range(40):
        c.query("insert into dur values (%d, 'row %d')" % (k, k))
    c.query("begin")
    c.query("update dur set v = 'seen' where k < 10")
    got = c.query("commit")
    srv.stop(signal.SIGKILL)                      # the commit was acknowledged: it is on the disk
    c.close(False)
    srv = Server(path)
    c = Client(srv.port)
    rows = c.query("select count(*) from dur where v = 'seen'")[4]
    all_rows = c.query("select count(*) from dur")[4]
    check("killed after an acknowledged commit, restarted: the commit is there", got[5] == "COMMIT" and rows == [[b"10"]] and all_rows == [[b"40"]], (got, rows, all_rows))
    # a connection that ends inside a transaction
    c.query("begin")
    c.query("insert into dur values (100, 'half')")
    c.query("update dur set v = 'half' where k = 1")
    c.close(False)
    c = Client(srv.port)
    a = c.query("select count(*) from dur where v = 'half'")[4]
    b = c.query("insert into dur values (100, 'whole')")
    check("a connection closed inside a transaction: nothing of it stays, and its key is free", a == [[b"0"]] and b[5] == "INSERT 0 1" and c.status == "I", (a, b))
    # what the lost transaction drew from a counter stays drawn, as after any rollback
    c.query("create table drawn (id integer generated always as identity primary key, v text)")
    first = c.query("insert into drawn (v) values ('a') returning id")[4]
    c.query("begin")
    lost = c.query("insert into drawn (v) values ('lost') returning id")[4]
    c.close(False)
    c = Client(srv.port)
    nxt = c.query("insert into drawn (v) values ('b') returning id")[4]
    check("a value drawn in a transaction the connection took with it is not given again", (first, lost, nxt) == ([[b"1"]], [[b"2"]], [[b"3"]]) and c.status == "I", (first, lost, nxt))
    # the same with a Terminate, after which the server closes its side
    c.query("begin")
    c.query("delete from dur")
    c.s.sendall(message(b"X", b""))
    c.s.settimeout(5)
    try:
        closed = c.s.recv(100) == b""
    except OSError:
        closed = False
    c.s.close()
    c = Client(srv.port)
    check("a Terminate ends the connection, and inside a transaction rolls it back", closed and c.query("select count(*) from dur")[4] == [[b"41"]], closed)
    # a message that arrives in two pieces, the second being its last byte, after a longer one has been through the buffer
    c.query("select count(*) from dur where v = '%s'" % ("x" * 300))
    whole = message(b"Q", b"select count(*) from dur\0")
    c.s.sendall(whole[:-1])
    time.sleep(0.3)
    c.s.sendall(whole[-1:])
    check("a message in two pieces is read when it is whole", c.answer(c.until_ready())[4] == [[b"41"]])
    # an empty query, and a statement that ends with a semicolon
    c.s.sendall(message(b"Q", b"  ;  \0"))
    seen = b"".join(t for t, _ in c.until_ready())
    semi = c.query("select count(*) from dur ; ")
    two = c.query("select count(*) from dur; select count(*) + 1 from dur")
    # (two statements were refused until 6cm; tests/engine_multi.py holds a message of several against PostgreSQL)
    check("an empty query is EmptyQueryResponse; one semicolon ends a statement; two statements are each answered", seen == b"IZ" and semi[4] == [[b"41"]] and two[4] == [[b"41"], [b"42"]] and two[6] == b"TDCTDCZ", (seen, semi, two))
    # an answer larger than the server's buffer (1 MiB): every row arrives, in order
    c.query("create table big (k integer primary key, v text)")
    for i in range(0, 30000, 500):
        c.query("insert into big values " + ", ".join("(%d, '%s')" % (k, "%06d" % k * 10) for k in range(i, i + 500)))
    rows = c.query("select * from big order by k")[4]
    check("an answer of 30,000 rows and 2.4 MB arrives whole and in order", [r[0] for r in rows] == [b"%d" % k for k in range(30000)] and all(r[1] == b"%06d" % k * 10 for k, r in enumerate(rows)), len(rows))
    # an answer is not a write for each of its messages (each would wait for the client's acknowledgement of the one before: 40 ms a query, as first built)
    t0 = time.time()
    for k in range(500):
        c.query("insert into dur values (%d, 'speed')" % (1000 + k))
    t1 = time.time()
    for k in range(500):
        c.query("select v from dur where k = %d" % (1000 + k))
    t2 = time.time()
    c.query("delete from dur where k >= 1000")
    print("     500 inserts, each committed to the disk before its answer: %.2f s; 500 selects of a row: %.2f s" % (t1 - t0, t2 - t1))
    check("500 selects of one row take under 5 s", t2 - t1 < 5, t2 - t1)
    c.close()
    extended_protocol(srv)
    statements_wire(srv)
    # an SSLRequest first
    c = Client(srv.port, ssl_first=True)
    check("an SSLRequest is answered N and the startup goes on", c.ssl_answer == b"N" and c.query("select count(*) from dur")[4] == [[b"41"]])
    c.close()
    # a client that is not on this machine's loopback is closed unread. The nearest thing a test has: this machine's other address
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))
        mine = probe.getsockname()[0]
    except OSError:
        mine = "127.0.0.1"
    probe.close()
    if mine.startswith("127."):
        print("skip a client from another address: this machine has only the loopback")
    else:
        try:
            far = socket.create_connection((mine, srv.port), timeout=10)
            body = struct.pack(">I", 196608) + b"user\0far\0\0"
            far.sendall(struct.pack(">I", len(body) + 4) + body)
            got = far.recv(100)
            far.close()
        except OSError:
            got = b""
        check("a client from another address (%s) is closed unread" % mine, got == b"", got)
    return srv


def statements_wire(srv):
    """`insert ... select`, a SELECT with no FROM and a writing `with` through the server, by the extended protocol with parameters (docs/m3-engine.md 6dk)."""
    c = Client(srv.port)
    c.query("create table sw1 (k bigint, n integer, v text, primary key (k, n))")
    c.query("create table sw2 (id bigint primary key, x integer)")
    c.query("insert into sw2 values (1, 10), (2, 20)")
    # the next number of a key, `$1` used twice with no cast; a row inserted only under a condition
    nxt = [c.extended("insert into sw1 (k, n, v) select $1, coalesce(max(n), 0) + 1, $2 from sw1 where k = $1 returning n", ["7", "a"]) for _ in range(3)]
    cond = [c.extended("insert into sw1 (k, n, v) select $1::bigint, 1, 'c' where not exists (select 1 from sw1 where k = $1::bigint)", [x]) for x in ("7", "8")]
    check("insert ... select by the extended protocol: the next number of a key three times (1, 2, 3), and a row under a condition (none, then one)",
          [(x[0], x[4], x[5]) for x in nxt] == [(None, [[b"1"]], "INSERT 0 1"), (None, [[b"2"]], "INSERT 0 1"), (None, [[b"3"]], "INSERT 0 1")]
          and [(x[0], x[5]) for x in cond] == [(None, "INSERT 0 0"), (None, "INSERT 0 1")], (nxt, cond))
    nofrom = c.extended("select $1::bigint + 1, (select count(*) from sw2), exists (select 1 from sw2 where id = $1::bigint)", ["2"])
    derived = c.extended("select sw2.x from sw2, (select $1::bigint as k) p where sw2.id = p.k", ["1"])
    bare = c.extended("select $1", ["abc"])
    check("a SELECT with no FROM of a parameter's cast, a subquery and an exists, one as a derived table, and a bare parameter typed text, as PostgreSQL types it (6ey), by the extended protocol",
          (nofrom[0], nofrom[2], nofrom[4], derived[4]) == (None, [b"?column?", b"count", b"exists"], [[b"3", b"2", b"t"]], [[b"10"]]) and (bare[0], bare[3], bare[4]) == (None, [25], [[b"abc"]]),
          (nofrom, derived, bare))
    wr = c.extended("with u as (update sw2 set x = x + $1::integer returning id) select count(*) from u", ["5"])
    after = c.query("select x from sw2 order by id")
    desc = c.raw(message(b"P", b"\0with u as (update sw2 set x = 0) select 1\0" + struct.pack(">H", 0)) + message(b"D", b"S\0") + message(b"S", b""))
    kept = c.query("select x from sw2 order by id")
    check("a writing with by the extended protocol: its count, its write committed; described before it runs, it is refused describe-statement and writes nothing",
          (wr[0], wr[4], wr[5]) == (None, [[b"2"]], "SELECT 1") and after[4] == [[b"15"], [b"25"]] and (desc[0], desc[1]) == ("0A000", "cancho-db: refused describe-statement")
          and kept[4] == [[b"15"], [b"25"]], (wr, after, desc, kept))
    c.query("drop table sw1")
    c.query("drop table sw2")
    c.close()


def extended_protocol(srv):
    """The extended protocol beyond what the differential sends: statements prepared by name, and what is refused (docs/m3-engine.md 6am)."""
    def M(t, body=b""):
        return message(t, body)
    parse = lambda name, sql: M(b"P", name + b"\0" + sql.encode() + b"\0" + struct.pack(">H", 0))
    execute = M(b"E", b"\0" + struct.pack(">I", 0))
    sync = M(b"S")
    c = Client(srv.port)
    c.query("create table ext (k integer primary key, v text, n integer)")
    a = c.prepare(b"ins", "insert into ext values ($1, $2, $3)")
    b = c.prepare(b"get", "select v, n from ext where k = $1")
    cc = c.prepare(b"upd", "update ext set n = n + $1 where k = $2 returning k, n")
    ok = [x[6] for x in (a, b, cc)] == [b"1Z"] * 3
    got = []
    for k in range(1, 6):
        got.append(c.run_named(b"ins", [str(k), None if k == 3 else "v%d" % k, str(k * 10)]))
    ok = ok and all(g[5] == "INSERT 0 1" and g[6] == b"2CZ" for g in got)
    r1 = c.run_named(b"get", ["3"])
    r2 = c.run_named(b"get", ["5"])
    r3 = c.run_named(b"upd", ["7", "5"])
    r4 = c.run_named(b"get", ["99"])
    dup = c.run_named(b"ins", ["1", "again", "0"])
    check("statements prepared by name and run by name: ParseComplete; then BindComplete, the rows with no description, the tag",
          ok and (r1[4], r1[6], r1[2]) == ([[None, b"30"]], b"2DCZ", None) and r2[4] == [[b"v5", b"50"]] and (r3[4], r3[5]) == ([[b"5", b"57"]], "UPDATE 1") and (r4[4], r4[5], r4[6]) == ([], "SELECT 0", b"2CZ")
          and (dup[0], dup[6]) == ("23505", b"2EZ"), (a, got[:1], r1, r2, r3, r4, dup))
    twice = c.prepare(b"get", "select 1 from ext")
    never = c.run_named(b"nope", [])
    closed = c.raw(M(b"C", b"Sget\0") + sync)
    gone = c.run_named(b"get", ["1"])
    again = c.prepare(b"get", "select n from ext where k = $1")
    back = c.run_named(b"get", ["2"])
    check("a name twice is 42P05, a name never prepared 26000; a statement closed is gone and its name free",
          (twice[0], twice[6]) == ("42P05", b"EZ") and (never[0], never[6]) == ("26000", b"EZ") and closed[6] == b"3Z" and gone[0] == "26000" and again[6] == b"1Z" and back[4] == [[b"20"]], (twice, never, closed, gone, again, back))
    # an error skips to the Sync; the next batch is answered
    skipped = c.raw(parse(b"", "select v from ext where k = $1") + Client.bind(b"nope", ["1"]) + M(b"D", b"P\0") + execute + parse(b"late", "select 1 from ext") + sync)
    after = c.run_named(b"late", [])
    fine = c.extended("select count(*) from ext", [])
    check("an error skips everything up to the Sync, and the next batch is answered", (skipped[0], skipped[6]) == ("26000", b"1EZ") and after[0] == "26000" and fine[4] == [[b"5"]] and fine[6] == b"12TDCZ", (skipped, after, fine))
    # what is refused, each with its tag
    refusals = [("describe-statement", parse(b"", "insert into ext values (9, $1) returning k") + M(b"D", b"S\0") + sync, b"1EZ"),
                ("parameter-types", M(b"P", b"\0select $1 from ext\0" + struct.pack(">HI", 1, 17)) + sync, b"EZ"),   # a type the engine has not (6cz): bytea
                ("binary-format", parse(b"", "select v from ext where k = -$1") + M(b"B", b"\0\0" + struct.pack(">HHHi", 1, 1, 1, 4) + struct.pack(">i", 1) + struct.pack(">H", 0)) + execute + sync, b"1EZ"),
                ("binary-format", parse(b"", "select v from ext") + M(b"B", b"\0\0" + struct.pack(">HHHH", 0, 0, 1, 2)) + execute + sync, b"1EZ"),   # a result format of 2
                # (a column whose binary form the engine does not write, 6ei 4: refused when it would be described)
                ("binary-format", parse(b"", "select v, interval '1 day' from ext") + M(b"B", b"\0\0" + struct.pack(">HHHH", 0, 0, 1, 1)) + execute + sync, b"12EZ"),
                ("named-portal", parse(b"", "select v from ext") + M(b"B", b"cur\0\0" + struct.pack(">HHH", 0, 0, 0)) + execute + sync, b"1EZ"),
                # (6fe: a row limit stops the rows at it and suspends the portal, which a second Execute would go on with: the engine keeps none)
                ("row-limit", parse(b"", "select v from ext") + Client.bind(b"", []) + M(b"E", b"\0" + struct.pack(">I", 2)) * 2 + sync, b"12DDsEZ"),
                ("pipeline", parse(b"", "insert into ext values (50, 'p', 0)") + Client.bind(b"", []) + execute + Client.bind(b"", []) + execute + sync, b"12C2EZ"),
                ("describe-before-execute", parse(b"", "select v from ext") + Client.bind(b"", []) + M(b"D", b"P\0") + M(b"H") + execute + sync, b"12EZ"),
                ("function-call", M(b"F", struct.pack(">IHHH", 1, 0, 0, 0)) + sync, b"EZ"),
                ("too-many-values", M(b"P", b"\0select v from ext\0" + struct.pack(">H", 65) + struct.pack(">I", 25) * 65) + Client.bind(b"", ["1"] * 65) + execute + sync, b"1EZ")]
    wrong = []
    for tag, data, order in refusals:
        r = c.raw(data)
        want_state = "54000" if tag == "too-many-values" else "0A000"
        if (r[0], r[1], r[6]) != (want_state, "cancho-db: refused " + tag, order):
            wrong.append((tag, r[0], r[1], r[6]))
    still = c.query("select count(*) from ext")
    check("refused with its tag, the connection going on: %s" % ", ".join(sorted(set(t for t, _, _ in refusals))), not wrong and still[4] == [[b"6"]], (wrong, still))
    # a portal is run once; with none bound an Execute is 34000; an empty statement is EmptyQueryResponse
    once = c.raw(parse(b"", "select count(*) from ext") + Client.bind(b"", []) + execute + sync + execute + sync)
    rest = c.answer(c.until_ready())
    empty = c.raw(parse(b"", " ; ") + Client.bind(b"", []) + M(b"D", b"P\0") + execute + sync)
    check("a portal is run once; an empty statement is NoData and EmptyQueryResponse", once[6] == b"12DCZ" and (rest[0], rest[6]) == ("34000", b"EZ") and empty[6] == b"12nIZ", (once, rest, empty))
    # a transaction opened by a simple query, written to by prepared statements; two Executes to a Sync are allowed inside it
    c.query("begin")
    t1 = c.raw(Client.bind(b"ins", ["60", "t", "1"]) + execute + Client.bind(b"ins", ["61", "t", "2"]) + execute + sync)
    t2 = c.run_named(b"ins", ["60", "t", "3"])
    t3 = c.run_named(b"ins", ["62", "t", "3"])
    c.query("rollback")
    t4 = c.query("select count(*) from ext")
    check("in a transaction: two Executes to a Sync; an error fails it and the next statement is 25P02; a rollback takes it all back",
          (t1[6], c.status) == (b"2C2CZ", "I") and t2[0] == "23505" and t3[0] == "25P02" and t4[4] == [[b"6"]], (t1, t2, t3, t4))
    # an error at an Execute skips what follows it too
    c.query("begin")
    t5 = c.raw(Client.bind(b"ins", ["1", "dup", "0"]) + execute + Client.bind(b"ins", ["63", "t", "0"]) + execute + sync)
    c.query("rollback")
    # Close of the unnamed statement, and of the portal
    k1 = c.raw(parse(b"", "select count(*) from ext") + M(b"C", b"S\0") + Client.bind(b"", []) + sync)
    k2 = c.raw(parse(b"", "select count(*) from ext") + Client.bind(b"", []) + M(b"C", b"P\0") + execute + sync)
    k3 = c.raw(parse(b"", "select count(*) from ext") + Client.bind(b"", []) + parse(b"", "select 1 from ext") + execute + sync)
    check("an error at an Execute skips to the Sync; the unnamed statement closed is gone, the portal closed is gone, and a portal does not outlive its statement",
          (t5[0], t5[6]) == ("23505", b"2EZ") and (k1[0], k1[6]) == ("26000", b"13EZ") and (k2[0], k2[6]) == ("34000", b"123EZ") and (k3[0], k3[6]) == ("34000", b"121EZ"), (t5, k1, k2, k3))
    # a simple query drops the unnamed statement
    c.raw(parse(b"", "select count(*) from ext") + sync)
    c.query("select 1 from ext")
    dropped = c.raw(Client.bind(b"", []) + execute + sync)
    # a statement longer than a prepared statement may be, and more named statements than a connection holds
    long = c.raw(parse(b"", "select '" + "x" * (1 << 20) + "' from ext") + sync)
    # three are prepared (ins, get, upd); a closed one's place is free again
    c.raw(M(b"C", b"Sget\0") + sync)
    c.prepare(b"get", "select n from ext where k = $1")
    many = [c.prepare(b"s%d" % i, "select %d from ext" % i) for i in range(70)]
    full = [m[1] for m in many if m[0]]
    for i in range(0, 40):
        c.raw(M(b"C", b"Ss%d\0" % i) + sync)
    churn = [c.prepare(b"r%d" % i, "select %d from ext" % i)[6] for i in range(40)]
    check("a simple query drops the unnamed statement; a statement over 1 MiB and a 65th name are refused, not cut; a closed statement's place is used again",
          dropped[0] == "26000" and (long[0], long[1]) == ("54000", "cancho-db: refused statement-too-long") and [m[6] for m in many].count(b"1Z") == 64 - 3 and full == ["cancho-db: refused too-many-statements"] * 9
          and many[-1][0] == "53200" and churn == [b"1Z"] * 40, (dropped, long[:2], [m[6] for m in many].count(b"1Z"), full[:2], churn.count(b"1Z")))
    c.close()
    # the statements of a connection end with it
    c = Client(srv.port)
    check("a new connection has none of the last one's statements", c.run_named(b"ins", ["70", "x", "1"])[0] == "26000")
    c.query("drop table ext")
    c.close()


def with_cancho_pg(d):
    """cancho-pg's own example client (examples/psql.cho, built from its repository beside this one) against the server and against PostgreSQL."""
    repo = os.environ.get("CANCHO_PG", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "cancho-pg"))
    cancho = os.environ.get("CANCHO", "cancho")
    port = int(os.environ.get("PG_E2E_PORT", "5532"))
    if not os.path.exists(os.path.join(repo, "examples", "psql.cho")) or shutil.which(cancho) is None or subprocess.run(["pg_isready", "-h", "127.0.0.1", "-p", str(port)], capture_output=True).returncode != 0:
        print("skip cancho-pg's client against the server: its repository is not beside this one (CANCHO_PG), or there is no compiler or no PostgreSQL")
        return
    exe = os.path.join(d, "cpsql")
    b = subprocess.run([cancho, "build", "--std", os.path.join(repo, "examples", "psql.cho"), os.path.join(repo, "src", "pg.cho"), "-o", exe], capture_output=True, text=True)
    if b.returncode != 0:
        check("cancho-pg's example client builds", False, b.stdout + b.stderr)
        return
    db = os.environ.get("E2E_DB", "cdb_e2e") + "_wire"
    subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", "-d", "postgres", "-q", "-c", "drop database if exists %s" % db, "-c", "create database %s" % db], capture_output=True)
    script = [["create table cp (k integer primary key, name text, n bigint, ok boolean)"],
              ["insert into cp values ($1, $2, $3, $4)", "1", "ana", "10", "true"],
              ["insert into cp values ($1, $2, $3, $4)", "2", "bo", "\\N", "f"],
              ["insert into cp values ($1, $2, $3, $4) returning k, name", "3", "c'y; drop table cp", "7", "\\N"],
              ["select k, name, n, ok from cp where k >= $1 order by k", "2"],
              ["update cp set n = n + $1 where k = $2", "5", "1"],
              ["select * from cp where name = $1", "ana"],
              ["select count(*) from cp where n > $1 or ok", "6"],
              ["delete from cp where k = $1 returning name", "2"],
              ["insert into cp values ($1, $2, $3, $4) on conflict do nothing", "1", "dup", "0", "t"],
              ["select k, name from cp order by k"],
              ["insert into cp values ($1, $2, $3, $4)", "1", "dup", "0", "t"],
              ["drop table cp"]]
    out = {}
    srv = Server(os.path.join(d, "cpg.db"))
    for name, p in (("server", srv.port), ("postgres", port)):
        lines = []
        for st in script:
            r = subprocess.run([exe, "127.0.0.1", str(p), "postgres", db, "-"] + st, capture_output=True, text=True)
            # an error's words are PostgreSQL's own; its SQLSTATE is what is compared
            lines += [l[:11] if l.startswith("ERROR ") else l for l in r.stdout.splitlines()] + ["status %d" % r.returncode]
        out[name] = lines
    srv.stop()
    check("cancho-pg's own client prints for the server what it prints for PostgreSQL (%d statements, %d lines)" % (len(script), len(out["postgres"])),
          out["server"] == out["postgres"] and len(out["postgres"]) > 25 and "ERROR 23505" in out["postgres"], "\n".join(difflib.unified_diff(out["server"], out["postgres"], "server", "postgres", lineterm="")))


def garbage(srv):
    rng = random.Random(SEED)
    startup = struct.pack(">I", 196608) + b"user\0g\0\0"
    startup = struct.pack(">I", len(startup) + 4) + startup
    cases = [("random bytes for a startup", bytes(rng.randrange(256) for _ in range(64))),
             ("a startup of no length", struct.pack(">I", 3)),
             ("a startup of another protocol", struct.pack(">II", 8, 131072)),
             ("a cancel request", struct.pack(">IIII", 16, 80877102, 1, 2)),
             ("nothing at all", b""),
             ("half a startup", startup[:7]),
             ("a message of a huge length", startup + b"Q" + struct.pack(">I", 1 << 30) + b"select"),
             ("a message of length 3", startup + b"Q" + struct.pack(">I", 3)),
             ("a message of no known type", startup + message(b"!", b"what")),
             ("half a query and a close", startup + message(b"Q", b"select count(*) from dur\0")[:12]),
             ("a query that is no string", startup + message(b"Q", b"select 1")),
             ("a query of bytes that are no text", startup + message(b"Q", bytes(rng.randrange(1, 256) for _ in range(300)) + b"\0")),
             ("many messages at once", startup + message(b"Q", b"select count(*) from dur\0") * 50),
             ("a COPY message", startup + message(b"d", b"data"))]
    for _ in range(40):
        cases.append(("random bytes after a startup", startup + bytes(rng.randrange(256) for _ in range(rng.randrange(1, 200)))))
    bad = []
    # what the server says before it closes: a message it cannot read past is a protocol violation, said so; and every whole message before the end is answered
    says = {"a message of a huge length": b"SERROR\0VERROR\0C54000\0", "a message of length 3": b"SFATAL\0VFATAL\0C08P01\0", "a message of no known type": b"C08P01\0", "a query that is no string": b"C08P01\0",
            "a COPY message": b"C08P01\0", "many messages at once": b"Z\0\0\0\x05I" * 51}
    for name, data in cases:
        s = socket.create_connection(("127.0.0.1", srv.port), timeout=20)
        reply = b""
        try:
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            while True:
                got = s.recv(65536)
                if not got:
                    break
                reply += got
        except OSError:
            pass
        s.close()
        if name in says and (says[name] not in reply if name != "many messages at once" else reply.count(b"Z\0\0\0\x05I") != 51):
            bad.append(name + ": the reply")
        try:
            c = Client(srv.port)
            if c.query("select count(*) from dur")[4] != [[b"41"]] or not srv.alive():
                bad.append(name)
            c.close()
        except (OSError, EOFError):
            bad.append(name)
            break
    check("garbage (%d kinds of it): the server answers the next connection as before" % len(cases), not bad, bad)


def several(d):
    """More than one connection (docs/m3-engine.md 6aq)."""
    srv = Server(os.path.join(d, "several.db"), 1500, 1500)       # a transaction may idle 1.5 s while another waits; a client may take none of its answer for 1.5 s
    a, b = Client(srv.port), Client(srv.port)
    a.query("create table sv (k integer primary key, who text)")
    got = []
    for k in range(40):
        got.append((a if k % 2 == 0 else b).query("insert into sv values (%d, '%s')" % (k, "ab"[k % 2]))[5])
    ra, rb = a.query("select count(*) from sv where who = 'b'")[4], b.query("select count(*) from sv where who = 'a'")[4]
    check("two connections, their statements interleaved: each is answered, and each sees what the other wrote", got == ["INSERT 0 1"] * 40 and ra == [[b"20"]] and rb == [[b"20"]], (got[:3], ra, rb))
    # a transaction has the database to itself: what another connection sends waits for it to end
    a.query("begin")
    a.query("insert into sv values (100, 'txn')")
    b.ask("insert into sv values (101, 'waits')")
    early = b.answered(0.4)
    c = Client(srv.port)                                           # a third connects meanwhile, and is answered its startup
    c.ask("select count(*) from sv")
    early_c = c.answered(3)                                        # a read does not wait (6bs): it is answered with what is committed
    done = a.query("commit")
    late, late_c = b.answered(5), c.query("select count(*) from sv")
    order = a.query("select k from sv where k >= 100 order by k")[4]
    check("a write of another connection waits for a transaction to commit and is answered then, a read is answered at once with what is committed; both writes are there",
          early is None and early_c is not None and early_c[4] == [[b"40"]] and done[5] == "COMMIT" and late is not None and late[5] == "INSERT 0 1" and late_c is not None and late_c[4] == [[b"42"]] and order == [[b"100"], [b"101"]], (early, early_c, late, late_c, order))
    a.query("begin")
    a.query("insert into sv values (200, 'undone')")
    # the one that waits is sent by the extended protocol this time: its Parse and Bind are answered, its Execute waits
    b.s.sendall(message(b"P", b"\0insert into sv values ($1, $2)\0" + struct.pack(">H", 0)) + Client.bind(b"", ["200", "mine"]) + message(b"E", b"\0" + struct.pack(">I", 0)) + message(b"S", b""))
    early = b.answered(0.4)
    a.query("rollback")
    late = b.answered(5)
    who = c.query("select who from sv where k = 200")[4]
    check("the same with a rollback: the waiting insert of the same key succeeds", early is None and late is not None and late[5] == "INSERT 0 1" and who == [[b"mine"]], (early, late, who))
    a.query("begin")
    a.query("delete from sv")
    b.ask("update sv set who = who where k < 0")                   # (a write: a read would not wait, 6bs)
    early = b.answered(0.4)
    a.close(False)                                                 # the one in the transaction goes away
    late = b.answered(5)
    left = b.query("select count(*) from sv")[4]
    check("the same when the connection in the transaction is closed: it is rolled back and the other is answered", early is None and late is not None and late[5] == "UPDATE 0" and left == [[b"43"]], (early, late, left))
    # a transaction that idles while another waits is ended; one that idles with nobody waiting is not
    a = Client(srv.port)
    a.query("begin")
    a.query("insert into sv values (300, 'idle')")
    time.sleep(2.2)
    still = a.query("insert into sv values (301, 'idle')")
    a.query("commit")
    a.query("begin")
    a.query("insert into sv values (302, 'ended')")
    t0 = time.time()
    b.ask("update sv set who = who where k < 0")
    late = b.answered(6)
    took = time.time() - t0
    left = b.query("select count(*) from sv")[4]
    a.s.settimeout(3)
    msgs = []
    try:
        while True:
            msgs.append(a.msg())
    except (EOFError, OSError):
        pass                                                       # the server closed it after the error
    fatal = a.answer(msgs) if msgs else None
    check("a transaction idle for the limit while another waits is ended with 25P03 and the other is answered; idle with nobody waiting, it is left alone",
          still[5] == "INSERT 0 1" and late is not None and late[5] == "UPDATE 0" and left == [[b"45"]] and 1.2 < took < 4 and fatal is not None and fatal[0] == "25P03", (still, late, left, took, fatal))
    b.close()
    c.close()
    # the 17th connection
    held = [Client(srv.port) for _ in range(16)]
    s17 = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
    try:
        told = s17.recv(200)
        rest = s17.recv(200)
    except OSError:
        told, rest = b"", b"?"
    s17.close()
    alive = [h.query("select count(*) from sv")[4] for h in held]
    held[3].close()
    time.sleep(0.2)
    again = Client(srv.port)
    check("a 17th connection is told 53300 and closed; the 16 go on, and a place given back is taken",
          b"C53300\0" in told and rest == b"" and alive == [[[b"45"]]] * 16 and again.query("select count(*) from sv")[4] == [[b"45"]], (told, rest, alive[:2]))
    for h in held[:3] + held[4:]:
        h.close()
    # a message longer than a connection's buffer is refused and read past
    long = again.query("select '" + "x" * (3 << 19) + "' from sv")
    after = again.query("select count(*) from sv")
    check("a query over 1 MiB is refused (54000) and the connection goes on", (long[0], long[1], again.status) == ("54000", "cancho-db: refused statement-too-long", "I") and after[4] == [[b"45"]], (long[:2], after))
    # a client that asks for a large answer and never reads it is dropped after the limit, and the others are served
    again.query("create table wide (k integer primary key, v text)")
    for i in range(0, 20000, 50):
        again.query("insert into wide values " + ", ".join("(%d, '%s')" % (k, "%08d" % k * 60) for k in range(i, i + 50)))
    deaf = Client(srv.port, rcvbuf=4096)
    deaf.ask("select * from wide")
    time.sleep(0.2)
    t0 = time.time()
    other = again.query("select count(*) from wide")
    took = time.time() - t0
    deaf.s.settimeout(5)
    n = 0
    try:
        while True:
            got = deaf.s.recv(1 << 20)
            if not got:
                break
            n += len(got)
    except OSError:
        pass
    check("a client that does not read its answer is dropped after the limit, and another is served (it waited %.1f s; the first got %.1f of about 10 MB)" % (took, n / 1e6),
          other[4] == [[b"20000"]] and took < 4 and 0 < n < 9500000, (other[4], took, n))
    again.close()
    # many clients at once, each with a table of its own, against the test program's answers for the same statements
    import threading
    scripts, results = [], [None] * 8
    for i in range(8):
        rng = random.Random(SEED * 100 + i)
        sc = ["create table mc%d (k integer primary key, v integer, t text)" % i]
        for _ in range(150):
            r = rng.random()
            k = rng.randrange(30)
            if r < 0.4:
                sc.append("insert into mc%d values (%d, %d, 't%d')" % (i, k, rng.randrange(100), k))
            elif r < 0.6:
                sc.append("update mc%d set v = v + %d where k < %d" % (i, rng.randrange(5), k))
            elif r < 0.7:
                sc.append("delete from mc%d where k = %d" % (i, k))
            elif r < 0.75:
                sc += ["begin", "update mc%d set t = 'x' where k = %d" % (i, k), rng.choice(["commit", "rollback"])]
            else:
                sc.append("select k, v, t from mc%d where v >= %d order by k" % (i, rng.randrange(100)))
        scripts.append(sc)

    def one(i):
        cl = Client(srv.port)
        out = []
        for sql in scripts[i]:
            r = cl.query(sql)
            out.append((r[0], r[2], r[3], r[4], r[5], cl.status))
        cl.close()
        results[i] = out

    threads = [threading.Thread(target=one, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    wrong = []
    for i in range(8):
        blocks = ec.run_engine(os.path.join(d, "mc%d.db" % i), scripts[i])
        want = [(v[0], v[2], v[3], v[4], v[5], v[6]) for v in (harness_view(b) for b in blocks)]
        if results[i] != want:
            wrong.append(i)
    check("8 clients at once, %d statements each with transactions among them: each is answered as the test program answers its statements alone" % len(scripts[0]), not wrong and all(results), wrong)
    check("the server is still running", srv.alive())
    srv.stop()
    # what 8 clients at once, the transactions that waited, the one that was ended and the connections that were dropped left behind: one log, and it verifies
    verified(d, os.path.join(d, "several.db"), ["create table sv ", "create table wide "] + [sc[0] for sc in scripts], "many connections")
    # with no key file the server serves and records nothing, and says so; with one that is no key it does not start
    quiet = Server(os.path.join(d, "nokey.db"), key=False)
    said = quiet.p.stderr.readline()
    c = Client(quiet.port)
    c.query("create table nk (k integer primary key)")
    wrote = c.query("insert into nk values (1)")
    c.close()
    quiet.stop()
    r = subprocess.run([HARNESS, os.path.join(d, "nokey.db")], input="!records\nselect count(*) from nk\n", capture_output=True, text=True)
    with open(os.path.join(d, "bad.key"), "w") as f:
        f.write("not a key\n")
    bad = subprocess.run([SERVER, os.path.join(d, "bad.db"), str(free_port()), os.path.join(d, "bad.key")], capture_output=True, text=True, timeout=20)
    missing = subprocess.run([SERVER, os.path.join(d, "bad.db"), str(free_port()), os.path.join(d, "nosuch.key")], capture_output=True, text=True, timeout=20)
    check("with no key file the server serves, records nothing and says so; with a file that is no key, or none where one is named, it does not start",
          b"not recorded" in said and wrote[5] == "INSERT 0 1" and "records 0" in r.stdout and "R 31" in r.stdout and bad.returncode == 2 and missing.returncode == 2 and "listening" not in bad.stderr + missing.stderr,
          (said, wrote, r.stdout[:100], bad.returncode, missing.returncode))
    # a REVOKEDFILE named that cannot be opened: no server, status 3 (docs/m3-engine.md 6bd, 6fg), not one served with no list
    with open(os.path.join(d, "good.key"), "w") as f:
        f.write(bytes(range(32)).hex() + "\n")
    with open(os.path.join(d, "good.root"), "w") as f:
        f.write(ROOT_KEY + "\n")
    try:
        norev = subprocess.run([SERVER, os.path.join(d, "norev.db"), str(free_port()), os.path.join(d, "good.key"), os.path.join(d, "good.root"), "30000", "10000", os.path.join(d, "nosuch.revoked")],
                               capture_output=True, text=True, timeout=20)
        said = (norev.returncode, norev.stderr[-200:])
    except subprocess.TimeoutExpired:
        said = (None, "still running after 20 s: it served")
    check("a REVOKEDFILE that cannot be opened is no server: status 3", said[0] == 3 and "listening" not in said[1], said)


def logins(d):
    """A login, what a token allows, and who and when in the log (docs/m3-engine.md 6at)."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import verify as l1  # noqa: E402  (to read a record's fields)
    import hashlib
    srv = Server(os.path.join(d, "login.db"), login=True)
    full = mint("password", "--effects", ALL)
    # who is not let in, each with the proxy's rule, and none of them served
    refused = [("no password, a query in its place", None, "main", "08P01", "cancho-db: a password was asked for"),
               ("a password that is no token", "nonsense", "main", "28P01", "cancho-db: refused login-bad-token"),
               ("a token another root signed", mint("password", "--effects", ALL, "--foreign"), "main", "28P01", "cancho-db: refused login-bad-signature"),
               ("a token without the seed of its last key", mint("password", "--effects", ALL, "--wrong-seed"), "main", "28P01", "cancho-db: refused login-bad-proof"),
               ("a token that has expired", mint("password", "--effects", ALL, "--expiry", "1000"), "main", "28P01", "cancho-db: refused login-expired"),
               ("a token for another branch", mint("password", "--effects", ALL, "--branch", "other"), "main", "3D000", "cancho-db: refused login-branch-denied"),
               ("a database that is no branch (6dc)", full, "postgres", "3D000", "cancho-db: refused login-branch-unknown")]
    wrong = []
    for name, password, database, state, text in refused:
        if password is None:
            c = Client.__new__(Client)
            c.s = socket.create_connection(("127.0.0.1", srv.port), timeout=20)
            c.buf, c.status, c.names, c.params = b"", "?", [], {}
            body = struct.pack(">I", 196608) + b"user\0x\0database\0main\0\0"
            c.s.sendall(struct.pack(">I", len(body) + 4) + body)
            asked = c.msg()
            c.s.sendall(message(b"Q", b"select 1 from nothing\0"))
            got = c.answer(c.until_ready())
        else:
            c = Client(srv.port, password=password, database=database)
            asked, got = c.asked, c.answer(c.first)
        if asked != (b"R", struct.pack(">I", 3)) or (got[0], got[1], got[6], c.status) != (state, text, b"E", "closed"):
            wrong.append((name, asked, got[0], got[1], got[6], c.status))
        c.s.close()
    check("not let in, each told why and closed with nothing served: %s" % "; ".join(r[0] for r in refused), not wrong, wrong)
    # let in: asked for a password, then served as before
    t0 = int(time.time() * 1000)
    a = Client(srv.port, password=full, database="main")
    made = [a.query("create table lt (k integer primary key, v text)"), a.query("create table lu (k integer primary key, v text)"), a.query("insert into lt values (1, 'a'), (2, 'b')"),
            a.query("insert into lu values (1, 'x')")]
    check("a token of the root's is let in: AuthenticationCleartextPassword, then the startup's answer, and it is served",
          a.asked == (b"R", struct.pack(">I", 3)) and b"".join(t for t, _ in a.first) == b"RSSSSSSKZ" and [m[5] for m in made] == ["CREATE TABLE", "CREATE TABLE", "INSERT 0 2", "INSERT 0 1"], (a.asked, a.first[:1], made))
    # what a token allows: a statement with an effect it does not is not run
    ro = Client(srv.port, password=mint("password", "--effects", "r:*"), database="main")
    r1 = [ro.query("select k, v from lt order by k"), ro.query("insert into lt values (3, 'c')"), ro.query("update lt set v = 'z'"), ro.query("delete from lt"), ro.query("truncate lt"),
          ro.query("create table lz (k integer primary key)"), ro.query("drop table lu"), ro.query("alter table lt rename to lr"), ro.query("alter table lt add column w integer"), ro.query("create sequence ls"),
          ro.query("create index li on lt (v)")]
    check("a token that may only read: it reads, and every write and every definition is 42501 effect-denied",
          r1[0][4] == [[b"1", b"a"], [b"2", b"b"]] and all((x[0], x[1]) == ("42501", "cancho-db: refused effect-denied") for x in r1[1:]) and ro.status == "I", [(x[0], x[1], x[5]) for x in r1])
    # the head of the log is asked for by a call (6ax): a token allows it by name, and one that may only read tables does not have it
    caller = Client(srv.port, password=mint("password", "--effects", "c:cancho_last_commit"), database="main")
    head = [caller.query("select cancho_last_commit()"), ro.query("select cancho_last_commit()"), a.query("select cancho_last_commit()"), caller.query("select k from lt"),
            caller.extended("select cancho_last_commit()", [])]
    check("cancho_last_commit(): a token that may call it is given the number of commits and the last one's id, by both protocols; one that may only read is 42501; one that may only call reads no table",
          head[0][4] == head[2][4] == head[4][4] and len(head[0][4]) == 1 and head[0][4][0][0] == b"4" and len(head[0][4][0][1]) == 64 and head[0][2] == [b"commits", b"id"]
          and (head[1][0], head[1][1]) == ("42501", "cancho-db: refused effect-denied") and head[3][0] == "42501", [(x[0], x[1], x[2], x[4]) for x in head])
    caller.close()
    one = Client(srv.port, password=mint("password", "--effects", "r:lt,r:lt.*,w:lt"), database="main")
    r2 = [one.query("insert into lt values (3, 'c')"), one.query("select v from lt where k = 3"), one.query("update lt set v = 'cc' where k = 3 returning k, v"), one.query("select v from lu"),
          one.query("insert into lu values (2, 'y')"), one.query("insert into lt values (4, 'd') returning k"), one.query("truncate lt")]
    check("a token for one table: it writes and reads that table, with RETURNING too, and no other",
          (r2[0][5], r2[1][4], r2[2][4], r2[5][4], r2[6][5]) == ("INSERT 0 1", [[b"c"]], [[b"3", b"cc"]], [[b"4"]], "TRUNCATE TABLE") and [x[0] for x in r2[3:5]] == ["42501", "42501"], [(x[0], x[4], x[5]) for x in r2])
    blind = Client(srv.port, password=mint("password", "--effects", "w:lt"), database="main")
    r3 = [blind.query("insert into lt values (5, 'e')"), blind.query("insert into lt values (6, 'f') returning v"), blind.query("update lt set v = 'g' where k = 5")]
    check("a token that may write a table and not read it: an insert, but not what it returns, nor an update that reads to find its rows",
          r3[0][5] == "INSERT 0 1" and [x[0] for x in r3[1:]] == ["42501", "42501"], [(x[0], x[5]) for x in r3])
    # what a subquery reads the statement reads (6co): of each kind the driver computes before the statement, a token for one table is refused one that reads another
    # through it, and a token for both is answered
    through = ["select k from lt where k in (select k from lu) order by k", "select k from lt where exists (select 1 from lu where lu.k = lt.k) order by k",
               "select k, (select count(*) from lu) from lt order by k", "select k from lt where k = (select max(k) from lu)",
               "select k, exists (select 1 from lu where lu.k = lt.k) from lt order by k", "update lt set v = 'q' where k in (select k from lu)",
               # and a derived table's (6dj): alone, joined with the statement's own table, inside a subquery, nested, a DISTINCT ON
               "select k from (select k from lu) d order by k", "select lt.k from lt join (select k from lu) d on d.k = lt.k order by lt.k",
               "select k from lt where k in (select k from (select k from lu) d) order by k", "select count(*) from (select * from (select k from lu) a) b",
               "select distinct on (v) v from lu order by v",
               # and a statement over a derived table of its own table that reads the other itself: what it read of the stored tables is asked too
               "select d.k, lu.v from (select k from lt) d join lu on lu.k = d.k order by d.k"]
    denied = [one.query(q) for q in through]
    allowed = [a.query(q) for q in through]
    own = one.query("select k from lt where k in (select k from lt) order by k")
    owned = one.query("select k from (select k from (select k from lt) a) b order by k")
    # and so does each SELECT of a UNION (6ct)
    joined = [one.query("select k from lt union select k from lu"), a.query("select k from lt union select k from lu"), one.query("select k from lt union all select k from lt")]
    # and of one ordered and cut as a whole (6dp 1), whose reads are its own: after a statement whose subquery read another table, it is answered
    ordered = [one.query("select k from lt union select k from lu order by 1 limit 2"), a.query("select k from lt union select k from lu order by 1 limit 2"),
               one.query("select k from lt where k in (select k from lu)"), one.query("select k from lt union all select k from lt order by 1 desc limit 2")]
    check("each SELECT of a UNION is held to the token: one for one table is refused a UNION with another, one for both is answered, and one of its own table alone too;"
          " ordered and cut as a whole the same, its reads its own",
          (joined[0][0], joined[0][1]) == ("42501", "cancho-db: refused effect-denied") and joined[1][0] is None and joined[2][0] is None
          and (ordered[0][0], ordered[0][1]) == ("42501", "cancho-db: refused effect-denied") and ordered[1][0] is None and ordered[2][0] == "42501"
          and ordered[3][0] is None and len(ordered[3][4]) == 2, [x[:2] for x in joined + ordered])
    check("a subquery's reads are the statement's: a token for one table is refused each kind of subquery of another (in, exists, scalar, an item, in an update), and one for both is answered",
          all((x[0], x[1]) == ("42501", "cancho-db: refused effect-denied") for x in denied) and all(x[0] is None for x in allowed) and own[0] is None and own[4] == [[b"5"]]
          and owned[0] is None and owned[4] == [[b"5"]],
          [(x[0], x[1]) for x in denied] + [(x[0], x[1]) for x in allowed] + [own[:2], owned[:2]])
    # an `insert ... select ... from` reads what its SELECT reads (6dk 4): a token that may write lt and not read lu is refused one from lu, by both protocols, and one
    # for both is answered; a writing `with` is held to the token for its write and for what its SELECT reads
    isel = [one.query("insert into lt (k, v) select k + 100, v from lu where k > 1000"), one.extended("insert into lt (k, v) select k + $1::integer, v from lu where k > 1000", ["100"]),
            a.query("insert into lt (k, v) select k + 100, v from lu where k > 1000"), one.query("insert into lt (k, v) select k + 100, v from lt where k > 1000"),
            one.query("with u as (update lt set v = v where k = 999 returning k) select count(*) from u"), one.query("with u as (update lt set v = v where k = 999 returning k) select count(*) from lu"),
            blind.query("with u as (update lt set v = v where k = 999 returning k) select count(*) from u")]
    check("insert ... select and a writing with hold to the token what they read: a token for lt alone is refused one from lu (both protocols), one for both is answered, "
          "lt from lt is; a writing with of lt is answered, one that reads lu refused, and one for a token that may not read lt refused",
          [(x[0], x[1]) for x in isel[:2]] == [("42501", "cancho-db: refused effect-denied")] * 2 and (isel[2][0], isel[2][5], isel[3][0], isel[3][5]) == (None, "INSERT 0 0", None, "INSERT 0 0")
          and (isel[4][0], isel[4][4]) == (None, [[b"0"]]) and [(x[0], x[1]) for x in isel[5:]] == [("42501", "cancho-db: refused effect-denied")] * 2, [(x[0], x[1], x[5]) for x in isel])
    # in a transaction a statement that is not allowed fails it; by the extended protocol it is the same refusal
    one.query("begin")
    t1 = [one.query("insert into lt values (7, 'h')"), one.query("insert into lu values (7, 'h')"), one.query("select v from lt"), one.query("commit")]
    ext = one.extended("insert into lu values ($1, $2)", ["8", "i"])
    here = a.query("select k from lt order by k")[4]
    there = a.query("select k from lu order by k")[4]
    check("a statement not allowed fails its transaction, and nothing of it stays; by the extended protocol the same refusal",
          (t1[0][5], t1[1][0], t1[2][0], t1[3][5]) == ("INSERT 0 1", "42501", "25P02", "ROLLBACK") and (ext[0], ext[1], ext[6]) == ("42501", "cancho-db: refused effect-denied", b"12EZ")
          and here == [[b"5"]] and there == [[b"1"]], (t1, ext, here, there))
    # and what it read is in the record of its commit (6co): the last commit, a transaction that wrote one table and read the other only through a subquery
    told = [a.query("begin"), a.query("insert into lt values (9, 'r')"), a.query("select k from lt where k in (select k from lu)"), a.query("commit")]
    # and what a UNION's SELECTs read is in the record of its commit (6ct): the last commit
    told2 = [a.query("begin"), a.query("insert into lt values (10, 's')"), a.query("select k from lt where k = 10 union select k from lu"), a.query("commit")]
    # and what a derived table read (6dj): the last commit
    told3 = [a.query("begin"), a.query("insert into lt values (11, 't')"), a.query("select count(*) from (select v from lu) d"), a.query("commit")]
    for c in (a, ro, one, blind):
        c.close()
    t9 = int(time.time() * 1000)
    srv.stop()
    # who and when: every record names the token it was made under and the time, and the file kept each token
    r = subprocess.run([HARNESS, os.path.join(d, "login.db")], input="!records\n!tokens\n", capture_output=True, text=True).stdout.split("\n")
    recs = [bytes.fromhex(l.split()[1]) for l in r if l.startswith("L ")][1:]
    kept = [bytes.fromhex(l.split()[1]) for l in r if l.startswith("K ")]
    ids = set(hashlib.sha256(b"cancho-db/token/v1\0" + t).digest() for t in kept)
    infos = [l1.decode(rec[4:4 + int.from_bytes(rec[:4], "big")])[3] for rec in recs]
    times = [i[4] for i in infos]
    check("every record names its token and its time: %d commits under %d tokens (the read-only one made none), each time within the test's and none before the one before" % (len(recs), len(kept)),
          len(recs) >= 6 and len(kept) == 3 and all(i[2] in ids for i in infos) and len(set(i[2] for i in infos)) == 3 and all(t0 - 1000 <= t <= t9 + 1000 for t in times) and times == sorted(times)
          and all(i[1] == bytes(32) for i in infos), (len(recs), len(kept), times[:3], t0, t9))
    check("a read made only through a subquery is in the record of its commit, with the statement's own effects",
          [x[5] for x in told] == ["BEGIN", "INSERT 0 1", "SELECT 0", "COMMIT"] and (0, b"lu") in infos[-3][3] and (1, b"lt") in infos[-3][3], (told, infos[-3][3]))
    check("a read made only through a UNION is in the record of its commit",
          [x[5] for x in told2] == ["BEGIN", "INSERT 0 1", "SELECT 2", "COMMIT"] and (0, b"lu") in infos[-2][3] and (1, b"lt") in infos[-2][3], (told2, infos[-2][3]))
    check("a read made only through a derived table is in the record of its commit: the table and the column it named, and nothing of the derived table",
          [x[5] for x in told3] == ["BEGIN", "INSERT 0 1", "SELECT 1", "COMMIT"] and (0, b"lu") in infos[-1][3] and (0, b"lu.v") in infos[-1][3] and (1, b"lt") in infos[-1][3]
          and not any(t.startswith(b"#") for _, t in infos[-1][3]), (told3, infos[-1][3]))
    verified(d, os.path.join(d, "login.db"), ["create table lt ", "create table lu "], "a server with a login", login=True)
    # the whole of a random history under a login, against the test program's answers (which is asked nothing about who): a token that allows everything changes no answer
    srv = Server(os.path.join(d, "login2.db"), login=True)
    c = Client(srv.port, password=full, database="main")
    history = [st[0] for st in ec.generate(random.Random(SEED + 7), min(COUNT, 600))]
    blocks = ec.run_engine(os.path.join(d, "login2h.db"), ec.lines(history))
    bad = 0
    for i, sql in enumerate(history):
        params = getattr(sql, "params", None)
        got = c.query(str(sql)) if params is None else c.extended(str(sql), params)
        want = harness_view(blocks[i])
        if (got[0], got[1] if got[0] == "0A000" else None, got[2], got[3], got[4], got[5], c.status) != want:
            bad += 1
            if bad <= 3:
                print("FAIL %d: %s\n     server:       %s\n     test program: %s" % (i, str(sql)[:200], str(got)[:400], str(want)[:400]))
    check("%d random statements under a login with a token that allows everything: answered as the test program answers them" % len(history), bad == 0, bad)
    c.close()
    srv.stop()
    verified(d, os.path.join(d, "login2.db"), [str(x) for x in history], "a random history under a login", login=True)
    # taking the log's oldest part out of the file (6ba) is a call too: for a token that names it, and not for one that reads, or that may take the head.
    # (Last: what it takes out, the checks above read.)
    srv = Server(os.path.join(d, "login2.db"), login=True)
    ro = Client(srv.port, password=mint("password", "--effects", "r:*"), database="main")
    caller = Client(srv.port, password=mint("password", "--effects", "c:cancho_last_commit"), database="main")
    keeper = Client(srv.port, password=mint("password", "--effects", "c:cancho_log_archive"), database="main")
    head = caller.query("select cancho_last_commit()")[4]
    n = int(head[0][0]) if head else 0
    arch = [ro.query("select cancho_log_archive(1)"), caller.query("select cancho_log_archive(1)"), keeper.query("select cancho_log_archive(%d)" % (n + 1)), keeper.query("select cancho_log_archive(1)"),
            keeper.extended("select cancho_log_archive(2)", []), caller.query("select cancho_last_commit()")]
    trimmer = Client(srv.port, password=mint("password", "--effects", "c:cancho_history_trim"), database="main")
    trim = [ro.query("select cancho_history_trim()"), keeper.query("select cancho_history_trim()"), trimmer.query("select cancho_history_trim()"), trimmer.extended("select cancho_history_trim()", []),
            trimmer.query("select cancho_history_trim(1)"), trimmer.query("select cancho_log_archive(1)")]
    check("cancho_history_trim(): refused to a token that reads and to one that may archive (42501); a token that names it takes the history out (some entries, then none, by both protocols) "
          "and may do nothing else; with an argument it is no such call; a call that took something out is itself a transaction, and the next names the one after",
          [x[0] for x in trim[:2]] == ["42501", "42501"] and trim[2][2] == [b"removed", b"transaction"] and int(trim[2][4][0][0]) > 0 and trim[3][4][0][0] == b"0" and int(trim[3][4][0][1]) == int(trim[2][4][0][1]) + 1
          and (trim[4][0], trim[4][1]) == ("0A000", "cancho-db: refused engine-unsupported") and trim[5][0] == "42501", [(x[0], x[1], x[4]) for x in trim])
    trimmer.close()
    srv.stop(signal.SIGKILL)                                      # the answer was given: what was taken out stays out
    for cl in (ro, caller, keeper):
        cl.close(False)
    srv = Server(os.path.join(d, "login2.db"), login=True)
    keeper = Client(srv.port, password=mint("password", "--effects", "c:cancho_log_archive"), database="main")
    again = keeper.query("select cancho_log_archive(1)")
    keeper.close()
    srv.stop()
    # (each call that took a commit out is a commit of the log itself, 6bk: the second answers one commit more, and the head after them is the second call's)
    check("cancho_log_archive(): refused to a token that reads and to one that may only take the head (42501); a token that names it takes commits out, by both protocols (the floor 1, then 2, of %d, "
          "each call a commit: the head after them is 2 commits on and another id); more than there are is archive-ahead; killed after the answer and started again, the floor is where it was "
          "and a call that takes nothing adds none" % n,
          n > 3 and [x[0] for x in arch[:2]] == ["42501", "42501"] and (arch[2][0], arch[2][1]) == ("0A000", "cancho-db: refused archive-ahead") and arch[3][4] == [[b"1", str(n).encode()]]
          and arch[3][2] == [b"floor", b"commits"] and arch[4][4] == [[b"2", str(n + 1).encode()]] and int(arch[5][4][0][0]) == n + 2 and arch[5][4][0][1] != head[0][1]
          # (after them the trim that took something was a commit too, and the one that found nothing was not: 3 commits on in all)
          and again[4] == [[b"2", str(n + 3).encode()]],
          [(x[0], x[1], x[4]) for x in arch] + [again[4], head])


def with_psql(d):
    port = int(os.environ.get("PG_E2E_PORT", "5532"))
    if shutil.which("psql") is None or subprocess.run(["pg_isready", "-h", "127.0.0.1", "-p", str(port)], capture_output=True).returncode != 0:
        print("skip psql against the server and against PostgreSQL: no psql, or no PostgreSQL on port %d" % port)
        return
    db = os.environ.get("E2E_DB", "cdb_e2e") + "_wire"
    subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", "-d", "postgres", "-q", "-c", "drop database if exists %s" % db, "-c", "create database %s" % db], capture_output=True)
    script = ["create table ps (k integer primary key, name text not null, n bigint, ok boolean)",
              "insert into ps values (1, 'ana', 10, true), (2, 'bo', null, false), (3, 'c''y', -5, null)",
              "select * from ps order by k",
              "select name, n + 1 as m from ps where ok or n < 0 order by name desc",
              "update ps set n = coalesce(n, 0) + k returning k, n",
              "begin", "delete from ps where k = 2", "select count(*), sum(k), min(k), max(k) from ps", "rollback",
              "select count(*) from ps",
              "insert into ps values (4, 'd', 1, true) on conflict do nothing",
              "select k, name from ps where name like '%a%' or k in (3, 4) order by k limit 3",
              "alter table ps add column extra text default 'x'",
              "select * from ps order by k desc",
              # psql's own commands, whose statements read `pg_catalog` (docs/m3-engine.md 6ee): the list of relations, of tables, of schemas
              "create table pt (id bigserial primary key, label text)",
              "\\d", "\\dt", "\\dn",
              "drop table pt",
              "drop table ps"]
    version = subprocess.run(["psql", "--version"], capture_output=True, text=True).stdout.split()
    if len(version) > 2 and version[2].startswith("16."):
        # `\d TABLE` whole, as psql 16 writes its statements (docs/m3-engine.md 6eg: another major's text is not read), `\di` and `\df` (6ek;
        # `\du` lists the cluster's roles, which other tests may have made: tests/engine_pglists.py holds it to PostgreSQL 16's answer), the `+`
        # forms and name patterns that have no size (6en; `\l` names the database, which is the branch's `main` on one side alone), and `\dv`, `\ds`,
        # `\dT` and `\dx` (6ep: `\dx+` names plpgsql by the oid each side answered)
        script[-2:-2] = ["create table depot (id integer primary key, code text not null unique, label text default 'x', qty integer default 5 "
                         "check (qty >= 0))",
                         "create index depot_label_idx on depot (label)",
                         "create table crate (id integer primary key, depot_id integer references depot(id) on delete cascade, note text)",
                         "create index crate_note_idx on crate (note)", "\\d depot", "\\d crate", "\\di", "\\df", "\\d+ depot", "\\d+ crate",
                         "\\dn+", "\\dt dep*", "\\dt public.c*", "\\dt \"Dep\"*", "\\d dep?t", "\\di *_pkey", "\\di public.*", "\\df foo",
                         "\\df public.*", "\\dn pub*", "\\dn+ pub*",
                         "create table bin (id serial primary key, depot_id integer references depot(id))", "create sequence bin_no",
                         "\\dv", "\\ds", "\\ds bin*", "\\dT", "\\dT+", "\\dT dep*", "\\dx", "\\dx+", "\\dx plpgsql",
                         # `generated by default as identity` (6es): its \\d, and a value given beside the counter's
                         "create table ledger (id bigint generated by default as identity primary key, n integer)", "\\d ledger", "\\d+ ledger",
                         "insert into ledger (id, n) values (5, 1)", "insert into ledger (n) values (2), (3)",
                         "insert into ledger (id, n) values (default, 4) returning id", "select * from ledger order by id", "\\ds",
                         "drop table ledger", "drop table bin", "drop table crate", "drop table depot"]
    args = []
    for s in script:
        args += ["-c", s]
    srv = Server(os.path.join(d, "psql.db"))
    theirs = subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(srv.port), "-U", "postgres", "-d", db, "-X"] + args, capture_output=True, text=True)
    srv.stop()
    pg = subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", "-d", db, "-X"] + args, capture_output=True, text=True)
    check("psql prints for the server what it prints for PostgreSQL (%d statements, %d lines)" % (len(script), len(pg.stdout.splitlines())),
          theirs.returncode == 0 and pg.returncode == 0 and theirs.stdout == pg.stdout and theirs.stderr == pg.stderr and len(pg.stdout.splitlines()) > 30,
          "\n".join(difflib.unified_diff((theirs.stdout + theirs.stderr).splitlines(), (pg.stdout + pg.stderr).splitlines(), "server", "postgres", lineterm="")))


def beside(d):
    """The export tool (6av) run again and again beside a server that clients write to: each run is whole and verifies, or says it raced a commit; never something else."""
    import threading
    import time
    tool = os.environ.get("LOGEXPORT", os.path.join(ROOT, "build", "logexport"))
    path = os.path.join(d, "beside")
    srv = Server(path)
    c = Client(srv.port)
    for i in range(4):
        c.query("create table w%d (k integer primary key, v text)" % i)
    c.query("insert into w0 values (-1, 'a first row')")
    mine = c.query("select cancho_last_commit()")[4]               # what a client holds a later log to (6ax)
    c.close()
    done = [0]

    def writer(i):
        cl = Client(srv.port)
        for k in range(120):
            cl.query("insert into w%d values (%d, 'row %d of writer %d')" % (i, k, k, i))
            time.sleep(0.004 * (1 + (k * 7 + i) % 5))
        cl.close()
        done[0] += 1
    ths = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for t in ths:
        t.start()

    def run(*what):
        r = subprocess.run([tool, path] + [str(x) for x in what], capture_output=True)
        return r.returncode, r.stdout, r.stderr.decode().strip()

    def judged(name, data, more=()):
        with open(os.path.join(d, name), "wb") as fh:
            fh.write(data)
        return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "verify.py" if not more else "l3a.py"), os.path.join(d, name)] + list(more), capture_output=True, text=True).stdout.strip()
    whole, raced, sets, odd, last = 0, 0, 0, [], 0
    while done[0] < 4:
        st, out, err = run("anchor")
        if st == 0:
            n = int(out.split()[1])
            if n < last:
                odd.append(("the log got shorter", n, last))
            last = n
            a, b = run("log", n), run("facts", n)
            for st2, data, err2 in (a, b):
                if st2 == 0:
                    whole += 1
                elif (st2, err2) == (1, "refused export-raced"):
                    raced += 1
                else:
                    odd.append((st2, err2))
            if a[0] == 0:
                v = judged("b.log", a[1])
                if not v.startswith("ok commits=%d " % n):
                    odd.append(("log", n, v))
            if a[0] == 0 and b[0] == 0 and n > 0:
                with open(os.path.join(d, "b.facts"), "wb") as fh:
                    fh.write(b[1])
                v = judged("b.log", a[1], ["--deltas", os.path.join(d, "b.facts")])
                sets += 1
                if not v.startswith("ok commits=%d " % n):
                    odd.append(("facts", n, v))
        elif (st, err) == (1, "refused export-raced"):
            raced += 1
        else:
            odd.append((st, err))
    for t in ths:
        t.join()
    check("the export tool beside a server 4 clients write to: %d runs whole, each log verifies and each log with its facts (%d sets) has every commit's changes; %d runs say they raced a commit; nothing else"
          % (whole, sets, raced), not odd and whole >= 3 and sets >= 1, odd[:3] or (whole, sets, raced))
    # the writers done: one anchor, and everything at it
    st, out, err = run("anchor")
    n = int(out.split()[1]) if st == 0 else -1
    files = {w: run(w, n) if w in ("log", "facts", "live") else run(w) for w in ("log", "facts", "tokens", "stmts", "live")}
    for w in files:
        with open(os.path.join(d, "e." + w), "wb") as fh:
            fh.write(files[w][1])
    good = n == 4 + 1 + 4 * 120 and all(files[w][0] == 0 for w in files)
    c = Client(srv.port)
    now = c.query("select cancho_last_commit()")[4]
    c.close()
    v = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "verify.py"), os.path.join(d, "e.log"), "--expect", mine[0][1].decode() if mine and mine[0][1] else "00" * 32], capture_output=True, text=True).stdout.strip()
    v2 = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "verify.py"), os.path.join(d, "e.log"), "--expect", "ab" * 32], capture_output=True, text=True).stdout.strip()
    check("the id a client was given by cancho_last_commit() after the tables were made and the first row put in is in the log exported at the end (--expect), an id it was not given is not; the server's answer now is the tool's anchor",
          mine and mine[0][0] == b"5" and v.startswith("ok commits=%d " % n) and v2.startswith("reject rule=expected-missing") and now == [[str(n).encode(), out.split()[2]]], (mine, v, v2, now, out))
    for cmd in VERIFIERS:
        v = subprocess.run(cmd.split() + [os.path.join(d, "e.log"), "--deltas", os.path.join(d, "e.facts"), "--live-dump", os.path.join(d, "e.live")], capture_output=True, text=True, cwd=ROOT)
        v = (v.stdout + v.stderr).strip()
        check("%s, on what the tool wrote beside the server once the writers are done (%d commits): ok, the rows compared" % (cmd, n), good and v.startswith("ok commits=%d " % n) and v.endswith(" final"), v)
    srv.stop()


def reclaiming(d):
    """The server takes back the pages its commits leave behind (6aw): the file stays within a bound whatever the number of commits, through kills and restarts, and loses nothing."""
    import time
    path = os.path.join(d, "grow.db")
    srv = Server(path)
    c = Client(srv.port)
    c.query("create table g (a integer primary key, b text)")
    sizes, slowest, acked, kills = [], 0.0, 0, 0
    history = ["create table g (a integer primary key, b text)"]
    for i in range(3000):
        sql = "insert into g values (%d, 'row %d')" % (i, i) if i < 2000 else "update g set b = 'again %d' where a = %d" % (i, i % 50)
        t = time.time()
        got = c.query(sql)
        slowest = max(slowest, time.time() - t)
        if got[5] not in ("INSERT 0 1", "UPDATE 1"):
            check("a statement of the load is answered", False, (i, got))
            break
        acked += 1
        history.append(sql)
        if (i + 1) % 500 == 0:
            sizes.append(os.path.getsize(path))
        if i in (700, 1300, 1900, 2400, 2900):
            # killed wherever it is (a sweep is somewhere near: the file passed its mark several times), restarted: a page zeroed that a tree names would show now
            srv.stop(signal.SIGKILL)
            c.close(False)
            kills += 1
            srv = Server(path)
            c = Client(srv.port)
    n = c.query("select count(*) from g")[4]
    again = c.query("select count(*) from g where b like 'again %'")[4]
    top = c.query("select b from g where a = 49")[4]
    c.close()
    srv.stop()
    mib = 1048576
    check("3,000 commits of one row and %d kills: the page file ends at %.1f MiB (never over %.1f; without the sweeps 140), every acknowledged row is there; the slowest answer %.2f s"
          % (kills, sizes[-1] / mib, max(sizes) / mib, slowest),
          acked == 3000 and len(sizes) == 6 and max(sizes) < 20 * mib and n == [[b"2000"]] and again == [[b"50"]] and top == [[b"again 2999"]] and slowest < 5, (sizes, n, again, top, slowest))
    verified(d, path, history, "after the sweeps and the kills")


def disk_full(d):
    """The page file cannot grow any more (6ay): the commit that meets it is not acknowledged, the server stops, and the file is whole at the last acknowledged commit;
    started again on the same full disk, it takes back what its own file has free and serves again."""
    mib = 1048576
    outcomes = []
    for limit in (3 * mib, 3 * mib + 1500, 5 * mib + 4096 * 7 + 100, 9 * mib):
        path = os.path.join(d, "full%d.db" % limit)
        acked, lives, bad = 0, [], []
        for life in range(3):
            srv = Server(path, fsize=limit)
            c = Client(srv.port)
            if life == 0:
                made = c.query("create table f (a integer primary key, b text)")
            before, last = acked, None
            for i in range(4000):
                try:
                    got = c.query("insert into f values (%d, 'row %d of a disk that fills')" % (acked, acked))
                except Exception as e:                           # the connection may end with the server
                    got = ("closed", str(e), None, None, None, None, None)
                if got[5] == "INSERT 0 1":
                    acked += 1
                else:
                    last = got
                    break
            c.close(False)
            try:
                status = srv.p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                status = None
                srv.p.kill()
                srv.p.wait()
            srv.p.stderr.close()
            lives.append(acked - before)
            if last is None or (last[0], last[1]) != ("58030", "cancho-db: the page file cannot be written") or status != 7 or os.path.getsize(path) > limit:
                bad.append((life, last and last[:2], status, os.path.getsize(path)))
        # started again with room: what was acknowledged is there, and nothing else
        srv2 = Server(path)
        c = Client(srv2.port)
        n = c.query("select count(*) from f")[4]
        top = c.query("select max(a) from f")[4]
        more = c.query("insert into f values (100000, 'after')")[5]
        head = c.query("select cancho_last_commit()")[4]
        c.close()
        srv2.stop()
        ok = (made[5] == "CREATE TABLE" and not bad and min(lives) > 0 and n == [[str(acked).encode()]] and top == [[str(acked - 1).encode()]] and more == "INSERT 0 1"
              and bool(head) and head[0][0] == str(acked + 2).encode())
        outcomes.append((limit, lives, ok, bad, n, top, more, head and head[0][0]))
        if ok:
            verified(d, path, ["create table f (a integer primary key, b text)"], "a disk full at %d bytes, three times, after %d commits" % (limit, acked))
    check("a page file that cannot grow past 4 different sizes: the commit that meets the limit is answered 58030 and not made and the server stops with status 7; started again on "
          "the same full disk it serves again, each of 3 times (commits: %s); with room at last it has exactly the acknowledged rows and goes on"
          % "; ".join("+".join(str(x) for x in o[1]) for o in outcomes), all(o[2] for o in outcomes), [o for o in outcomes if not o[2]][:2])


def raced(d):
    """What disturbs a reader of the page file and what does not (6az): the export tool held in the middle of its reading (its output not taken) while the server commits,
    and then while it sweeps."""
    import time
    tool = os.environ.get("LOGEXPORT", os.path.join(ROOT, "build", "logexport"))
    path = os.path.join(d, "raced.db")
    srv = Server(path)
    c = Client(srv.port)
    c.query("create table r (a integer primary key, b text)")
    for i in range(1500):
        c.query("insert into r values (%d, 'a row for a log longer than a pipe holds %d')" % (i, i))

    def say(what):
        r = subprocess.run([tool, path, what], capture_output=True)
        return r.stdout.decode().split()

    def held():
        p = subprocess.Popen([tool, path, "log"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(0.5)                                           # it has read the head and is stopped at a write nobody takes
        return p

    def let_go(p):
        out, err = p.communicate()
        return p.returncode, out, err.decode().strip()
    n0, s0 = int(say("anchor")[1]), int(say("sweeps")[1])
    # commits alone: the reader's pages are not written again
    a = held()
    stuck = a.poll() is None
    for i in range(20):
        c.query("update r set b = 'changed under a reader %d' where a = %d" % (i, i))
    s1 = int(say("sweeps")[1])
    st, out, err = let_go(a)
    with open(os.path.join(d, "r.log"), "wb") as fh:
        fh.write(out)
    v = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "verify.py"), os.path.join(d, "r.log")], capture_output=True, text=True).stdout.strip()
    check("a reader held in the middle of the log while 20 commits are made, no sweep among them: its log is whole, the %d commits there were when it began, and verifies" % n0,
          stuck and s1 == s0 and (st, err) == (0, "") and v.startswith("ok commits=%d " % n0), (stuck, s0, s1, st, err, v))
    # a sweep: the server says in the tree that one is coming, and the reader that began before is told it raced
    b = held()
    stuck = b.poll() is None
    more = 0
    while int(say("sweeps")[1]) == s1 and more < 6000:
        for i in range(50):
            c.query("update r set b = 'until the file is swept %d' where a = %d" % (more, more % 1500))
            more += 1
    s2 = int(say("sweeps")[1])
    for i in range(300):
        # the pages the sweep freed are written again
        c.query("update r set b = 'over the pages the reader had not yet read %d' where a = %d" % (i, i))
    st, out, err = let_go(b)
    check("a reader held in the middle of the log while the server sweeps (after %d more commits) and writes the freed pages again: refused export-raced, status 1" % more,
          stuck and s2 == s1 + 1 and (st, err) == (1, "refused export-raced"), (stuck, s1, s2, st, err, len(out)))
    c.close(False)
    # the server killed and started again: it sweeps before it serves (6ay), with no commit to say so; its first commit says it
    s3 = int(say("sweeps")[1])
    e = held()
    stuck = e.poll() is None
    srv.stop(signal.SIGKILL)
    srv = Server(path)
    c = Client(srv.port)
    for i in range(5):
        # few enough that no other sweep comes: the pages the start's sweep freed are far from used up
        c.query("update r set b = 'after a start %d' where a = %d" % (i, i))
    s4 = int(say("sweeps")[1])
    st, out, err = let_go(e)
    check("a reader held in the middle of the log while the server is killed, starts again (its sweep) and commits: refused export-raced; the first commit of a run raises the number",
          stuck and s4 == s3 + 1 and (st, err) == (1, "refused export-raced"), (stuck, s3, s4, st, err, len(out)))
    c.close()
    srv.stop()


def revocations(d):
    """The root's list of revoked tokens, read by the server as it grows (6bd): a token on it, or made from one on it, is not let in and runs nothing more."""
    import time
    listed = os.path.join(d, "revoked")
    with open(listed, "wb") as fh:
        fh.write(b"CHODBRV1")
    srv = Server(os.path.join(d, "rev.db"), login=True, revoked=listed)
    pa = mint("password", "--effects", ALL)
    pb = mint("password", "--effects", "r:*", "--blocks", "2")
    pc = mint("password", "--effects", ALL, "--expiry", "99999999999999")

    def add(*entry):
        with open(listed, "ab") as fh:
            fh.write(bytes.fromhex(mint("revoke", *entry)))
        time.sleep(1.3)                                           # the server looks at its file at every turn, and turns at least once a second

    def refused(password):
        c = Client(srv.port, password=password, database="main")
        got = c.answer(c.first)
        c.s.close()
        return got[0], got[1], c.status
    now = int(time.time() * 1000)
    a = Client(srv.port, password=pa, database="main")
    b = Client(srv.port, password=pb, database="main")
    c = Client(srv.port, password=pc, database="main")
    first = [a.query("create table rv (k integer primary key, v text)")[5], a.query("insert into rv values (1, 'before')")[5], b.query("select v from rv")[4], c.query("select v from rv")[4]]
    # the token B's was made from, revoked: B runs nothing more and is not let in again; the others go on
    add(pb, str(now - 1000), "--prefix", "1")
    after_b = [b.query("select v from rv"), a.query("insert into rv values (2, 'a goes on')")[5], c.query("select count(*) from rv")[4]]
    check("an empty list lets everyone in; a token made from one that is then revoked runs nothing more (28P01 token-revoked, its connection ended) and is not let in again (login-revoked); "
          "the tokens not on the list go on",
          first == ["CREATE TABLE", "INSERT 0 1", [[b"before"]], [[b"before"]]] and (after_b[0][0], after_b[0][1], b.status) == ("28P01", "cancho-db: refused token-revoked", "closed")
          and after_b[1:] == ["INSERT 0 1", [[b"2"]]] and refused(pb) == ("28P01", "cancho-db: refused login-revoked", "closed"), (first, after_b[0][:2], b.status, after_b[1:], refused(pb)))
    # a revocation from a time that has not come changes nothing yet
    add(pc, str(now + 3600000))
    later = [c.query("select count(*) from rv")[4], refused(pc)[2]]
    # revoked inside a transaction: what it wrote is not there
    a.query("begin")
    a.query("insert into rv values (3, 'in a transaction of a token about to be revoked')")
    # (from this moment, not from before: a revocation dated back would make the commits the token made before it revoked too, which is what the verifier would say)
    add(pa, str(int(time.time() * 1000)))
    ended = a.query("commit")
    rows = c.query("select k from rv order by k")[4]
    check("a revocation from a time not yet come changes nothing; a token revoked while its transaction is open commits nothing of it (the commit is refused, the connection ended, the row not there)",
          later == [[[b"2"]], "I"] and (ended[0], ended[1], a.status) == ("28P01", "cancho-db: refused token-revoked", "closed") and rows == [[b"1"], [b"2"]], (later, ended[:2], a.status, rows))
    # the verifier, given the same list, accepts what the server let through
    c.close()
    time.sleep(0.2)
    v = l2_says(d, "rev", "--revoked", listed)
    check("the verifier, given the server's log, its tokens and the same list, accepts every commit: none was made under a token after it was revoked", v.startswith("ok commits=3 ") and v.endswith("level=2"), v)
    # a list that does not check is no list to go by: nobody is let in, and who is in runs nothing more
    c = Client(srv.port, password=pc, database="main")
    with open(listed, "ab") as fh:
        fh.write(bytes.fromhex(mint("revoke", pc, str(now - 1000), "--foreign")))
    time.sleep(1.3)
    bad = [c.query("select count(*) from rv"), refused(mint("password", "--effects", "r:rv"))]
    check("an entry the root did not sign makes the list one not to go by: nobody is let in (login-revocations-unreadable) and who is in runs nothing more (revocations-unreadable)",
          (bad[0][0], bad[0][1], c.status) == ("28P01", "cancho-db: refused revocations-unreadable", "closed") and bad[1] == ("28P01", "cancho-db: refused login-revocations-unreadable", "closed"),
          (bad[0][:2], c.status, bad[1]))
    check("the server is still running", srv.alive())
    srv.stop()


def expiry(d):
    """A token's expiry holds for the connection it opened, not only at the login (6bd): after it nothing is read, written or committed, and the log verifies."""
    import time
    srv = Server(os.path.join(d, "exp.db"), login=True)
    keeps = Client(srv.port, password=mint("password", "--effects", ALL), database="main")
    keeps.query("create table ex (k integer primary key, v text)")
    keeps.query("insert into ex values (1, 'before')")
    ends = int(time.time() * 1000) + 4000
    short = mint("password", "--effects", ALL, "--expiry", str(ends))
    child = mint("password", "--effects", ALL, "--expiry", str(ends), "--blocks", "2")         # (its own block has no expiry: the one it was made from has)

    def into(password): return Client(srv.port, password=password, database="main")
    reads, writes, named, made, opened, waits = into(short), into(short), into(short), into(child), into(short), into(short)
    named.prepare(b"n", "select v from ex where k = $1")
    early = [reads.query("select v from ex")[4], writes.query("insert into ex values (2, 'in time')")[5], named.run_named(b"n", ["1"])[4], made.query("select count(*) from ex")[4]]
    opened.query("begin")
    early.append(opened.query("insert into ex values (3, 'in a transaction open when its token expires')")[5])
    waits.ask("insert into ex values (4, 'waited past its expiry')")
    early.append(waits.answered(0.5))
    in_time = time.time() * 1000 < ends
    time.sleep(max(0, ends / 1000 - time.time()) + 0.2)
    late = [opened.query("commit"), reads.query("select v from ex"), writes.query("insert into ex values (5, 'late')"), named.run_named(b"n", ["1"]), made.query("select count(*) from ex")]
    late.append(waits.answered(5) or (None, None))
    gone = ("28P01", "cancho-db: refused token-expired")
    check("a token's expiry holds for the connections it opened: until then they read, write and run a prepared statement; after it a read, a write, a prepared statement, one of a token made "
          "from it, the commit of a transaction open when it came and a statement that was waiting are each refused 28P01 token-expired and the connection ended",
          in_time and early == [[[b"before"]], "INSERT 0 1", [[b"before"]], [[b"2"]], "INSERT 0 1", None] and [x[:2] for x in late] == [gone] * 6
          and [c.status for c in (reads, writes, named, made, opened, waits)] == ["closed"] * 6, (in_time, early, [x[:2] for x in late]))
    again = into(short)
    rows = [keeps.query("select k from ex order by k")[4], keeps.query("insert into ex values (6, 'a token with no expiry goes on')")[5]]
    check("nothing of what was refused is there; the token is not let in again (login-expired), and one with no expiry goes on",
          rows == [[[b"1"], [b"2"]], "INSERT 0 1"] and again.answer(again.first)[:2] == ("28P01", "cancho-db: refused login-expired"), (rows, again.answer(again.first)[:2]))
    keeps.close()
    time.sleep(0.2)
    v = l2_says(d, "exp")
    check("the verifier accepts every commit of it: none was made under a token after its expiry", v.startswith("ok commits=4 ") and v.endswith("level=2"), v)
    srv.stop()


def l2_says(d, name, *more):
    """What tools/verify.py says at L2 of the log in the page file `name`.db."""
    r = subprocess.run([HARNESS, os.path.join(d, name + ".db")], input="!records\n!tokens\n", capture_output=True, text=True).stdout.split("\n")
    log, toks = os.path.join(d, name + ".log"), [bytes.fromhex(l.split()[1]) for l in r if l.startswith("K ")]
    with open(log, "wb") as fh:
        fh.write(b"".join(bytes.fromhex(l.split()[1]) for l in r if l.startswith("L ")))
    with open(log + ".tok", "wb") as fh:
        fh.write(b"CHODBTK1" + b"".join(struct.pack(">I", len(t)) + t for t in toks))
    return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "verify.py"), log, "--root", ROOT_KEY, "--tokens", log + ".tok", *more], capture_output=True, text=True).stdout.strip()


def history(d):
    """A client reads a table as it was at a commit it holds the id of (6be), by both protocols, and a token that may read the table may read its past."""
    srv = Server(os.path.join(d, "asof.db"), login=True)
    a = Client(srv.port, password=mint("password", "--effects", ALL), database="main")
    a.query("create table h (k integer primary key, v text)")
    a.query("insert into h values (1, 'as it was'), (2, 'gone later')")
    c1 = a.query("select cancho_last_commit()")[4][0][1].decode()
    a.query("update h set v = 'as it is' where k = 1")
    a.query("delete from h where k = 2")
    a.query("create table other (k integer primary key)")
    # (docs/spec/ir.md section 6.1: a token's pattern matches the name as written, `h@<commit>`; one for the rows as they are does not reach the past)
    reader = Client(srv.port, password=mint("password", "--effects", "r:h@*"), database="main")
    stranger = Client(srv.port, password=mint("password", "--effects", "r:h,r:h.*"), database="main")
    got = [a.query("select k, v from h as of '%s' order by k" % c1), a.extended("select v from h as of '%s' where k = $1" % c1, ["2"]), a.query("select k, v from h order by k"),
           reader.query("select v from h as of '%s' order by k" % c1), stranger.query("select v from h as of '%s'" % c1), a.query("select v from h as of '%s'" % ("cd" * 32)),
           reader.query("select v from h"), stranger.query("select v from h"),
           a.query("insert into h values (3, 'the server goes on')")]
    check("a table read as of a commit a client held the id of: the rows as they were, by both protocols, beside the rows as they are; a token for the table's past reads it and not its present, "
          "and one for its present not its past (42501 each: the specification's rule); a commit nobody made is refused asof-unknown-commit; the branch is as it was after",
          got[0][4] == [[b"1", b"as it was"], [b"2", b"gone later"]] and got[1][4] == [[b"gone later"]] and got[2][4] == [[b"1", b"as it is"]]
          and got[3][4] == [[b"as it was"], [b"gone later"]] and got[4][0] == "42501" and (got[5][0], got[5][1]) == ("0A000", "cancho-db: refused asof-unknown-commit")
          and got[6][0] == "42501" and got[7][4] == [[b"as it is"]] and got[8][5] == "INSERT 0 1", [(x[0], x[1], x[4], x[5]) for x in got])
    # reading the past builds a tree to read and forget: its pages are given back, so that reading alone does not make the file grow
    # (enough rows changed since, and enough reads, that the pages the reads build are more than the whole file: no pages left free by a sweep can hide them)
    a.query("create table wide (k integer primary key, v text)")
    a.query("insert into wide values " + ", ".join("(%d, 'row %d as it was')" % (k, k) for k in range(200)))
    c2 = a.query("select cancho_last_commit()")[4][0][1].decode()
    for i in range(1000):
        a.query("update wide set v = 'again %d' where k = %d" % (i, i % 200))
    size0 = os.path.getsize(os.path.join(d, "asof.db"))
    seen = set()
    for i in range(800):
        seen.add(a.query("select count(*) from wide as of '%s' where v like '%%as it was'" % c2)[4][0][0])
    size1 = os.path.getsize(os.path.join(d, "asof.db"))
    check("800 reads of a table of 200 rows as it was 1,000 commits ago: each finds the 200 as they were, and the page file is not a page larger for them (%.1f MiB)" % (size1 / 1048576),
          seen == {b"200"} and size1 == size0, (seen, size0, size1))
    for cl in (a, reader, stranger):
        cl.close()
    srv.stop()
    verified(d, os.path.join(d, "asof.db"), ["create table h ", "create table other ", "create table wide "], "a server whose clients read the past", login=True)


def erasing(d):
    """A client erases a row (6bf): `select cancho_erase('<table>', '<key>')`. The row and its past are gone from the page file when the answer comes, the log says who erased and
    still verifies, and the rows not erased are whole."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import verify as l1  # noqa: E402
    path = os.path.join(d, "erase.db")
    srv = Server(path, login=True)
    a = Client(srv.port, password=mint("password", "--effects", ALL), database="main")
    a.query("create table person (name text primary key, note text)")
    a.query("create table contact (id integer primary key, mail text, who text)")
    a.query("create index contact_mail on contact (mail)")
    people = [("zq-ada-%02d-lovelace" % i, "zq-note-%02d-first" % i, "zq-note-%02d-later" % i, "zq-mail-%02d@example.test" % i) for i in range(40)]
    people[7] = ("zq-o'brien-07", "zq-it's-07-first", "zq-it's-07-later", "zq-mail-07@example.test")
    esc = lambda t: t.replace("'", "''")
    for i, (name, note, later, mail) in enumerate(people):
        a.query("insert into person values ('%s', '%s')" % (esc(name), esc(note)))
        a.query("insert into contact values (%d, '%s', '%s')" % (i, mail, esc(name)))
        a.query("update person set note = '%s' where name = '%s'" % (esc(later), esc(name)))
    before = a.query("select cancho_last_commit()")[4][0]
    a.query("delete from person where name = '%s'" % people[3][0])       # deleted by an ordinary statement first: only its past is left to erase

    def key(text):
        return "[\"%s\"]" % text.replace("\\", "\\\\").replace('"', '\\"')
    gone = [3, 7, 11, 12, 30]
    got = []
    for i in gone:
        got.append(a.query("select cancho_erase('person', '%s')" % esc(key(people[i][0]))))
        got.append(a.extended("select cancho_erase('contact', '[%d]')" % i, []))
    again = a.query("select cancho_erase('person', '%s')" % esc(key(people[11][0])))
    head = a.query("select cancho_last_commit()")[4][0]
    data = open(path, "rb").read()                                # the file as it is while the server runs: the erase was answered, so it is done
    found = [(i, t) for i in gone for t in people[i] if t.encode() in data or t.encode()[:10] in data]
    kept = [i for i in range(40) if i not in gone]
    rows = a.query("select name, note from person order by name")[4]
    mails = a.query("select who from contact where mail = '%s'" % people[20][3])[4]
    past = a.query("select count(*) from person as of '%s'" % before[1].decode())[4]
    check("5 rows of each of two tables erased by key (a text key with a quote in it, a number, one row deleted before): each answers whether the row was there and how much of its "
          "past went; a second erase finds nothing; when the last is answered no byte of any erased key, value, earlier value or indexed value is in the page file",
          [g[2] for g in got] == [[b"row", b"past"]] * 10 and [g[4][0][0] for g in got] == [b"0"] + [b"1"] * 9 and all(int(g[4][0][1]) >= 1 for g in got)
          and again[4] == [[b"0", b"0"]] and not found, ([g[4] for g in got][:4], again[4], found[:3]))
    check("the rows not erased are whole (35 of each), found by key and by the index; the table as it was before the erases no longer has the erased rows, and has the others",
          rows == sorted([[people[i][0].encode(), people[i][2].encode()] for i in kept]) and mails == [[people[20][0].encode()]] and past == [[b"35"]], (len(rows), mails, past))
    # what is refused: in a transaction, not a table and a key, a token without the call, a token with the call and no right to the table
    a.query("create table pair (a integer, b text, v text, primary key (a, b))")
    a.query("insert into pair values (1, 'x', 'kept')")
    a.query("begin")
    intx = a.query("select cancho_erase('person', '%s')" % key(people[0][0]))
    a.query("rollback")
    shapes = [a.query(q) for q in ("select cancho_erase('person', '[1]')", "select cancho_erase('contact', '[\"1\"]')", "select cancho_erase('person', '%s')" % people[0][0],
                                    "select cancho_erase('nosuch', '[1]')", "select cancho_erase('person')", "select cancho_erase('contact', '[1, 2]')",
                                    "select cancho_erase('contact', '[1.5]')", "select cancho_erase('person', '[\"a\\nb\"]')", "select cancho_erase('pair', '[\"x\"]')")]
    pair = a.query("select v from pair")[4]
    nocall = Client(srv.port, password=mint("password", "--effects", "r:*,w:*"), database="main")
    notable = Client(srv.port, password=mint("password", "--effects", "r:contact,r:contact.*,w:contact,c:cancho_erase"), database="main")
    denied = [nocall.query("select cancho_erase('contact', '[1]')"), notable.query("select cancho_erase('person', '%s')" % key(people[1][0])), notable.query("select cancho_erase('contact', '[39]')")]
    still = a.query("select count(*) from person")[4]
    check("refused: in a transaction (25001 erase-in-transaction); nine shapes that are not a table and its key, a table keyed by two columns among them (erase-malformed); a token without the call, and one with the call "
          "and no right to the table (42501); a token with both erases; nothing else was erased",
          (intx[0], intx[1]) == ("25001", "cancho-db: refused erase-in-transaction") and all((x[0], x[1]) == ("0A000", "cancho-db: refused erase-malformed") for x in shapes)
          and [x[0] for x in denied[:2]] == ["42501", "42501"] and denied[2][4] and denied[2][4][0][0] == b"1" and int(denied[2][4][0][1]) >= 1 and still == [[b"35"]] and pair == [[b"kept"]],
          ((intx[0], intx[1]), [(x[0], x[1]) for x in shapes], [(x[0], x[4]) for x in denied], still))
    # the log: every erase that removed something is a commit that names the call, and no other statement
    for cl in (nocall, notable):
        cl.close()
    srv.stop(signal.SIGKILL)                                      # (killed after the answers: what was erased stays erased)
    a.close(False)
    r = subprocess.run([HARNESS, path], input="!records\n", capture_output=True, text=True).stdout.split("\n")
    recs = [bytes.fromhex(l.split()[1]) for l in r if l.startswith("L ")][1:]
    effects = [sorted(l1.decode(x[4:4 + int.from_bytes(x[:4], "big")])[3][3]) for x in recs]
    erases = [e for e in effects if (3, b"cancho_erase") in e]
    data = open(path, "rb").read()
    found = [(i, t) for i in gone for t in people[i] if t.encode() in data or t.encode()[:10] in data]
    check("each of the 11 erases that removed something is a commit whose only effect is the call cancho_erase (the one that found nothing is none); after a kill the file still holds nothing of the erased rows",
          len(erases) == 11 and all(e == [(3, b"cancho_erase")] for e in erases) and int(head[0]) == int(before[0]) + 1 + 10 and not found, (len(erases), erases[:2], head[0], before[0], found[:2]))
    verified(d, path, ["create table person ", "create table contact ", "create table pair "], "a server whose clients erased rows", login=True)


def erasing_after_the_past(d):
    """An erase finds its garbage from what was written since the last one (6bh), and a read of the past writes pages too: a tree is built to be read and its pages given
    back, free and not zeroed. They hold what the tree held. The next erase zeroes them, once; and a page of them is free once, not twice. The read here rebuilds most
    leaves of the table, many more pages than the erases after it take from the free list, so that pages it gave back are still free when they come."""
    path = os.path.join(d, "erase2.db")
    srv = Server(path)
    a = Client(srv.port)
    n = 1500
    a.query("create table person (id integer primary key, secret text not null)")
    first = ["zw-first-%04d-%s" % (i, "bcdfghjklm"[i % 10] * 24) for i in range(n)]
    later = ["zw-later-%04d-%s" % (i, "npqrstvwxz"[i % 10] * 24) for i in range(n)]
    for lo in range(0, n, 100):
        a.query("insert into person values " + ", ".join("(%d, '%s')" % (i, first[i]) for i in range(lo, lo + 100)))
    a.query("select cancho_erase('person', '[0]')")              # the first erase after a start sweeps: from here there is a base
    want = {i: first[i] for i in range(1, n)}
    found, bad, gone = [], [], []
    for turn in range(3):
        at = a.query("select cancho_last_commit()")[4][0][1].decode()
        for i in range(10 + turn, n, 10):
            if i in want:
                want[i] = later[i] + str(turn)
                a.query("update person set secret = '%s' where id = %d" % (want[i], i))
        # the table as it was before those updates: every leaf that holds one of the rows is written again, with the secret the row had, into pages that are then given back
        was = a.query("select count(*) from person as of '%s'" % at)
        for i in (10 + turn, 400 + turn, 800 + turn, 1200 + turn, 1490 + turn):
            got = a.query("select cancho_erase('person', '[%d]')" % i)
            gone.append(i)
            del want[i]
            if not got[4] or got[4][0][0] != b"1":
                bad.append((i, got[:2], got[4]))
            data = open(path, "rb").read()                       # the server running: the erase was answered
            found += [(g, t[:13]) for g in gone for t in (first[g], later[g]) if t.encode() in data or t.encode()[:13] in data]
        if was[4] != [[str(len(want) + 5).encode()]]:
            bad.append((turn, was[:2], was[4]))
    check("three times: 150 rows updated, the table read as it was before, and 5 of the rows erased. When each erase is answered the file has neither secret of any erased row, "
          "in the pages the read of the past gave back either", not bad and not found and srv.alive(), (bad[:2], found[:3], srv.alive()))
    # pages enough are written after it that every page made free is handed out again: one that was made free twice would be two pages of the tree
    ids = sorted(want)
    for k in range(1200):
        i = ids[(k * 37) % len(ids)]
        want[i] = "zw-round-%04d-%04d-%s" % (k, i, "y" * 20)
        a.query("update person set secret = '%s' where id = %d" % (want[i], i))
    rows = []
    for lo in range(0, n, 500):
        rows += a.query("select id, secret from person where id >= %d and id < %d order by id" % (lo, lo + 500))[4]
    one = [a.query("select secret from person where id = %d" % i)[4] for i in (ids[0], ids[700], ids[-1])]
    check("1,200 updates after them, and the %d rows not erased are read whole, all of them and by key: no page was handed out twice" % len(want),
          rows == [[str(i).encode(), want[i].encode()] for i in ids] and one == [[[want[i].encode()]] for i in (ids[0], ids[700], ids[-1])] and srv.alive(), (len(rows), one, srv.alive()))
    a.close()
    srv.stop(signal.SIGKILL)
    verified(d, path, ["create table person "], "a server whose clients read the past and erased")


def sync_failing(d):
    """A sync that fails under the server (6bm): the n-th `fsync` of the process answers EIO and every later one succeeds (tests/shim/fsync_fail.c, loaded with LD_PRELOAD).
    The server makes no call after it: the statement is refused, the connection ended, the server gone; and what was acknowledged is there after a start without the fault."""
    lib = os.path.join(d, "fsync_fail.so")
    built = subprocess.run(["cc", "-shared", "-fPIC", "-O1", "-o", lib, os.path.join(ROOT, "tests", "shim", "fsync_fail.c"), "-ldl"], capture_output=True, text=True)
    if built.returncode != 0:
        check("the shim that makes a sync fail is built", False, built.stderr[:300])
        return
    plan = ["create table t (k integer primary key, v text)"] + ["insert into t values (%d, 'v%d')" % (k, k) for k in range(1, 6)] + ["select cancho_erase('t', '[2]')", "insert into t values (9, 'v9')"]
    odd, reached, later, unusable, n = [], 0, 0, [], 0
    while n < 60:
        n += 1
        path, note = os.path.join(d, "sync%d.db" % n), os.path.join(d, "sync%d.calls" % n)
        os.environ.update(LD_PRELOAD=lib, FSYNC_FAIL_AT=str(n), FSYNC_COUNT_FILE=note)
        acked, flight, started, status, said = 0, None, True, None, None
        try:
            try:
                srv = Server(path)
            except SystemExit:
                # (the status when the process has ended, not when its error stream closed: the two are not the same moment)
                started, said = False, STARTED[-1].wait(timeout=10)
            if started:
                c = Client(srv.port)
                for q in plan:
                    got = c.query(q)
                    if got[0] or c.status == "closed":
                        flight, said = q, (got[0], got[1], c.status)
                        break
                    acked += 1
                if flight is None:
                    c.close()
                    srv.stop()
                else:
                    c.close(False)
                    try:
                        status = srv.p.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        srv.stop(signal.SIGKILL)
                        status = "still running"
        finally:
            for k in ("LD_PRELOAD", "FSYNC_FAIL_AT", "FSYNC_COUNT_FILE"):
                os.environ.pop(k, None)
        calls = int(open(note).read()) if os.path.exists(note) else 0
        if started and flight is None:
            # the failure was never reached: the server made fewer calls than n in all, and every statement was done
            if calls >= n:
                odd.append((n, "all done, and yet", calls, "calls"))
            break
        reached += 1
        if calls != n:
            odd.append((n, "calls after the one that failed", calls))
        if started and (said != ("58030", "cancho-db: the page file cannot be written", "closed") or status != 7):
            odd.append((n, "the statement under it", said, status))
        if not started and said != 5:
            odd.append((n, "the start under it", said))
        # a start without the fault
        try:
            srv = Server(path)
        except SystemExit:
            unusable.append(n)
            again = STARTED[-1].wait(timeout=10)
            if started or n != 1 or again != 5:
                odd.append((n, "does not start again", again))
            continue
        c = Client(srv.port)
        rows = c.query("select k, v from t order by k")
        c.close()
        srv.stop()
        # what the statements acknowledged leave, and what they leave with the one in flight done too
        def state(k):
            keys = [i for i in range(1, 6)][:max(0, min(k, 6) - 1)]
            if k >= 7:
                keys.remove(2)
            if k >= 8:
                keys.append(9)
            return [[str(i).encode(), b"v%d" % i] for i in keys]
        have = rows[4] if not rows[0] else None
        if started and acked >= 1:
            if have not in (state(acked), state(acked + 1)):
                odd.append((n, "rows after", acked, have))
            if have == state(acked + 1):
                later += 1
            if acked >= 4:
                # (the verifiers are held to a log of more than 3 commits)
                verified(d, path, ["create table t "], "after the sync %d failed" % n)
        elif rows[0] is None and rows[4] not in ([], state(1)) or rows[0] not in (None, "0A000", "42P01"):
            odd.append((n, "rows after", acked, rows[:2], rows[4]))
    check("a sync made to fail, the 1st to the %dth of a server that makes a table, inserts 5 rows, erases one and inserts another: the server makes no call after the one that "
          "failed, the statement under it is refused 58030 and the server ends (status 7; 5 if it had not begun to serve); after a start without the fault every row acknowledged "
          "is there and none but those and the one in flight (%d times the commit the client was told had failed was there: its second sync is the one that failed)" % (reached, later),
          not odd and reached >= 12 and later >= 1, odd[:4])
    check("a new file whose first sync failed is refused at every start after, not taken for an empty database (it has a catalog page and no superblock); no other is",
          unusable == [1], unusable)


def copying(d):
    """A copy of the page file that a server can be started on, taken while the server runs (6bn): `logexport PAGEFILE pages`. Every copy it says is whole is started as a
    server of its own and held to what must be so whatever the moment it was taken; a copy it could not make whole it refuses (`export-raced`), and how often is counted."""
    import threading
    tool = os.environ.get("LOGEXPORT", os.path.join(ROOT, "build", "logexport"))
    path = os.path.join(d, "copy.db")
    srv = Server(path)
    c = Client(srv.port)
    c.query("create table acct (id integer primary key, cents integer not null)")
    c.query("create table journal (tid bigint primary key, src integer not null)")
    c.query("create table person (id integer primary key, secret text not null)")
    c.query("create table bulk (id integer primary key, v text not null)")
    c.query("insert into acct values " + ", ".join("(%d, 1000)" % k for k in range(200)))
    nb = 0
    while os.path.getsize(path) < 24 * 1048576:
        c.query("insert into bulk values " + ", ".join("(%d, '%s')" % (k, "x" * 200) for k in range(nb, nb + 200)))
        nb += 200
    c.close()
    st = {"stop": False, "pause": 0.02, "acked": [0, 0, 0], "odd": []}

    def writer(w):
        rng, cl, n = random.Random(SEED * 100 + w), Client(srv.port), 0
        while not st["stop"]:
            a, b = rng.randrange(200), rng.randrange(200)
            got = [cl.query(q) for q in ("begin", "update acct set cents = cents - 1 where id = %d" % a, "update acct set cents = cents + 1 where id = %d" % b,
                                         "insert into journal values (%d, %d)" % (w * 10 ** 8 + n, a), "update bulk set v = 'w%d' where id = %d" % (n, rng.randrange(nb)), "commit")]
            if got[-1][5] != "COMMIT":
                st["odd"].append((w, n, got[-1][:2], got[-1][5]))
                break
            n += 1
            st["acked"][w] = n
        cl.close()

    def eraser():
        cl, i = Client(srv.port), 0
        while not st["stop"]:
            i += 1
            cl.query("insert into person values (%d, 'secret-%d')" % (i, i))
            cl.query("select cancho_erase('person', '[%d]')" % i)
            time.sleep(st["pause"])
        cl.close()
    threads = [threading.Thread(target=writer, args=(w,)) for w in range(3)] + [threading.Thread(target=eraser)]
    for t in threads:
        t.start()
    bad, counts, checked_log = [], [], [False]

    def attempt(k):
        """One run of the tool: "raced", or the copy started as a server and looked at ("whole"), or what was wrong with it."""
        before = list(st["acked"])
        cp = os.path.join(d, "copy%d.db" % k)
        with open(cp, "wb") as out:
            r = subprocess.run([tool, path, "pages"], stdout=out, stderr=subprocess.PIPE)
        if r.returncode != 0:
            os.remove(cp)
            return "raced" if (r.returncode, r.stderr.decode().strip()) == (1, "refused export-raced") else ("the tool", r.returncode, r.stderr.decode().strip())
        with open(cp, "rb") as f:
            f.seek(4096)
            supers = [f.read(4096), f.read(4096)]
        if sorted(x == bytes(4096) for x in supers) != [False, True]:
            # (the state before the one copied is not in a copy, 6bn: an erase zeroes what only that state named)
            return ("the copy has not one superblock and one page of zeros where the two are", [x[:16].hex() for x in supers])
        try:
            s2 = Server(cp)
        except SystemExit as e:
            return ("said whole, and no server starts on it", str(e)[-40:])
        c2 = Client(s2.port)
        got = [c2.query("select sum(cents), count(*) from acct"), c2.query("select count(*) from bulk")]
        got += [c2.query("select count(*), max(tid) - min(tid) + 1 from journal where tid >= %d and tid < %d" % (w * 10 ** 8, (w + 1) * 10 ** 8)) for w in range(3)]
        c2.close()
        s2.stop()
        js = [g[4][0] if g[4] else [b"0", b"0"] for g in got[2:]]
        ok = (not [g for g in got if g[0]] and got[0][4] == [[b"200000", b"200"]] and got[1][4] == [[str(nb).encode()]]
              and all((j[0] == j[1] or j == [b"0", None]) and int(j[0]) >= before[w] for w, j in enumerate(js)))
        if ok and not checked_log[0] and sum(before) > 10:
            checked_log[0] = True
            verified(d, cp, ["create table acct ", "create table journal ", "create table person ", "create table bulk "], "a copy taken while the server ran")
        os.remove(cp)
        return "whole" if ok else ("said whole, and is not", [(g[0], g[1], g[4]) for g in got], before)

    # an erase every 20 ms: a sweep is announced about as often as a copy can be made
    hard = [attempt(k) for k in range(8)]
    # an erase a second: copies get through
    st["pause"] = 1.0
    easy = []
    while len(easy) < 40 and easy.count("whole") < 4:
        easy.append(attempt(100 + len(easy)))
    st["stop"] = True
    for t in threads:
        t.join()
    srv.stop()
    bad = [x for x in hard + easy if x not in ("whole", "raced")]
    check("a copy of the page file by the export tool while three clients write and one erases: under an erase every 20 ms, %d of 8 runs say they were raced and %d give a copy; "
          "under an erase a second, %d of %d give a copy. No run gives a copy that is not one: each copy is started as a server, the accounts sum to what they began with, "
          "the table nobody inserts into has its rows, each writer's journal has no gap and has every transfer acknowledged before the copy was begun"
          % (hard.count("raced"), hard.count("whole"), easy.count("whole"), len(easy)),
          not bad and not st["odd"] and easy.count("whole") >= 4 and checked_log[0], (bad[:2], st["odd"][:2], hard, easy))


def clock(d):
    """now() through the server (docs/m3-engine.md 6bp): the server's clock when the transaction began, the same for every statement of it, and later for the next."""
    import datetime
    srv = Server(os.path.join(d, "clock.db"))
    c = Client(srv.port)

    def now():
        g = c.query("select now() from one")
        return datetime.datetime.strptime(g[4][0][0].decode()[:19], "%Y-%m-%d %H:%M:%S"), g[4][0][0]
    c.query("create table ev (k integer primary key, at timestamptz not null default now())")
    c.query("create table one (k integer primary key)")
    c.query("insert into one values (1)")
    wall = datetime.datetime.utcnow()
    first = now()
    c.query("begin")
    a = now()
    c.query("insert into ev (k) values (1)")
    time.sleep(1.1)
    c.query("insert into ev (k) values (2)")
    b = now()
    inside = c.query("select count(*) from ev where at = now()")[4]
    c.query("commit")
    time.sleep(0.01)
    after = now()
    rows = c.query("select k from ev where at < now() order by k")[4]
    # intervals by the extended protocol and its parameters (docs/m3-engine.md 6di): a row a month ahead, one a day back by an insert's select, a window of
    # minutes from a parameter, and what the server answers of them, held to the test's own clock
    ins = c.extended("insert into ev (k, at) values ($1, now() + interval '30 days')", ["3"])
    sel = c.extended("insert into ev (k, at) select $1::int, now() - interval '1 day'", ["4"])
    window = c.extended("select k from ev where at >= now() - ($1::int * interval '1 minute') order by k", ["5"])
    day = c.extended("select k from ev where at > now() - interval '24 hours' order by k", [])
    told = c.extended("select k, at - now() > interval '29 days 23 hours', to_char(at at time zone 'utc', 'YYYY-MM-DD'), at at time zone $2, $3::interval * 2 from ev where k = $1", ["3", "UTC", "1 day 01:00"])
    ahead = (wall + datetime.timedelta(days=30)).strftime("%Y-%m-%d")
    c.close()
    srv.stop()
    check("intervals through the server by the extended protocol: now() plus 30 days in an insert's values, minus a day in an insert's select, a window of $1 minutes and of 24 hours "
          "back from now(), to_char and at time zone of the rows, an interval sent as PostgreSQL describes and writes it",
          ins[0] is None and sel[0] is None and window[4] == [[b"1"], [b"2"], [b"3"]] and day[4] == [[b"1"], [b"2"], [b"3"]] and told[0] is None and told[3] == [23, 16, 25, 1114, 1186]
          and told[4][0][:2] == [b"3", b"t"] and told[4][0][4] == b"2 days 02:00:00" and told[4][0][2].decode() in (ahead, (wall + datetime.timedelta(days=30, seconds=5)).strftime("%Y-%m-%d")),
          (ins, sel, window, day, told, ahead))
    check("now() through the server is the server's clock (within 5 s of the test's, in UTC), one time for the statements of a transaction more than a second apart and for the "
          "rows it inserts by default, and a later one for the statement after it",
          abs((first[0] - wall).total_seconds()) < 5 and a[1] == b[1] and inside == [[b"2"]] and after[1] > b[1] and (after[0] - a[0]).total_seconds() >= 1 and rows == [[b"1"], [b"2"]],
          (wall, first, a, b, inside, after, rows))


def subqueries(d):
    """Subqueries in FROM, within each other, and a scalar one with ORDER BY ... LIMIT through the server (docs/m3-engine.md 6dj): by the extended protocol, with
    parameters inside them; commits made by statements that read through them, whose log a login's tokens and the three verifiers hold."""
    path = os.path.join(d, "subq.db")
    srv = Server(path, login=True)
    c = Client(srv.port, password=mint("password", "--effects", ALL), database="main")
    made = [c.query("create table st (k integer primary key, g integer, v text)"), c.query("create table su (k integer primary key, n bigint)"),
            c.query("insert into st values (1, 1, 'a'), (2, 1, 'b'), (3, 2, 'c'), (4, null, 'd')")]
    got = [c.extended("select * from (select k, v from st where g = $1) d order by k", ["1"]),
           c.extended("select k, (select max(k) from (select k from st where k < $1) d) from st where k = $2", ["3", "1"]),
           c.extended("select distinct on (g) g, k from st where k > $1 order by g, k desc", ["0"]),
           c.extended("select k, (select k from st order by k limit $1) from st where k = 1", ["1"]),
           c.extended("select k, (select k from st order by k limit $1) from st where k = 1", ["2"]),
           c.extended("select count(*) from (select * from (select k from st where g = $1) a) b", ["1"]),
           c.extended("insert into su values ($1, (select count(*) from (select k from st where g = $2) d))", ["10", "1"]),
           c.extended("update su set n = (select max(k) from (select k from (select k from st where k < $1) a) b) where k = $2", ["4", "10"]),
           c.extended("select * from su", [])]
    c.query("begin")
    inside = [c.query("insert into su values (11, 0)"), c.query("select count(*) from (select v from st) d"), c.query("commit")]
    c.close()
    srv.stop()
    check("subqueries through the server by the extended protocol, with parameters inside: a derived table, a nested one, DISTINCT ON, a scalar subquery with LIMIT $1 "
          "of one row and of two (21000), an insert and an update that read through derived tables",
          [m[0] for m in made] == [None] * 3 and got[0][4] == [[b"1", b"a"], [b"2", b"b"]] and got[1][4] == [[b"1", b"2"]] and got[2][4] == [[b"1", b"2"], [b"2", b"3"], [None, b"4"]]
          and got[3][4] == [[b"1", b"1"]] and got[4][0] == "21000" and got[5][4] == [[b"2"]] and got[6][5] == "INSERT 0 1" and got[7][5] == "UPDATE 1" and got[8][4] == [[b"10", b"3"]]
          and got[0][2] == [b"k", b"v"] and [x[5] for x in inside] == ["INSERT 0 1", "SELECT 1", "COMMIT"], [(x[0], x[2], x[4], x[5]) for x in got] + [x[5] for x in inside])
    verified(d, path, ["create table st ", "create table su "], "a server whose commits read through derived tables", login=True)


def functions(d):
    """A table joined with itself, md5, left and count(distinct ...) through the server by the extended protocol (docs/m3-engine.md 6dl); a token that may read one
    of the table's columns is answered a self-join by it and refused one that names another; a table read as of a commit joined with itself is refused."""
    srv = Server(os.path.join(d, "fn.db"), login=True)
    c = Client(srv.port, password=mint("password", "--effects", ALL), database="main")
    made = [c.query("create table fs (k integer primary key, g integer, v text)"), c.query("insert into fs values (1, 1, 'a'), (2, 1, 'b'), (3, 2, 'é')")]
    got = [c.extended("select b.k from fs a join fs b on a.g = b.g where a.k = $1 order by 1", ["1"]), c.extended("select md5($1::text), left($1::text, $2::integer)", ["é1", "1"]),
           c.extended("select count(distinct g), count(distinct v) from fs where k >= $1", ["1"])]
    # (a table read as of a commit joined with itself stays refused, 6dl 1)
    c1 = c.query("select cancho_last_commit()")[4][0][1].decode()
    past = c.query("select a.k, b.k from fs as of '%s' a join fs as of '%s' b on a.k = b.k" % (c1, c1))
    c.close()
    two = Client(srv.port, password=mint("password", "--effects", "r:fs,r:fs.k"), database="main")
    tk = [two.query("select a.k, b.k from fs a join fs b on a.k = b.k order by 1"), two.query("select a.k, b.k from fs a join fs b on a.g = b.g")]
    check("a self-join, md5, left and count(distinct ...) by the extended protocol; a token for one column answered a self-join by it, refused one that names another; one as of a commit refused",
          [m[0] for m in made] == [None, None] and got[0][4] == [[b"1"], [b"2"]] and got[1][4] == [[b"cefc32b6fa695882037a9719399663fa", "é".encode()]] and got[2][4] == [[b"2", b"3"]]
          and len(tk[0][4]) == 3 and tk[1][0] == "42501" and (past[0], past[1]) == ("0A000", "cancho-db: refused engine-unsupported"), [(x[0], x[1], x[4]) for x in got + tk + [past]])
    two.close()
    srv.stop()


def jsons(d):
    """JSON built by the server (docs/m3-engine.md 6dm) by the extended protocol: json_build_object around a scalar json_agg(... ORDER BY ...) with a parameter
    used in two subqueries, coalesce with '[]'::json, the columns described as json (114), jsonb (3802) and text (25), jsonb_pretty, arithmetic between scalar
    subqueries; a commit that writes a built object into a text column, whose log a login's tokens and the three verifiers hold. (Each answer is PostgreSQL 16's.)"""
    path = os.path.join(d, "json.db")
    srv = Server(path, login=True)
    c = Client(srv.port, password=mint("password", "--effects", ALL), database="main")
    made = [c.query("create table jw (k integer primary key, g integer, v text, n integer)"), c.query("create table jx (k integer primary key, doc text)"),
            c.query("insert into jw values (1, 1, 'x', 10), (2, 1, 'y\"z', 20), (3, 2, null, 30)")]
    built = ("select json_build_object('k', $1::integer, 'items', coalesce((select json_agg(json_build_object('v', v, 'n', n) order by k desc) from jw where g = $2), "
             "'[]'::json), 'total', (select sum(n) from jw where g = $2))")
    got = [c.extended(built, ["7", "1"]), c.extended(built, ["7", "5"]),
           c.extended("select json_build_object('a', 1), '{\"b\": 2, \"a\": [1, 2.50]}'::jsonb, json_build_object('a', 1)::text", []),
           c.extended("select jsonb_pretty('{\"b\":[1,2],\"a\":null}'::jsonb)", []),
           c.extended("select (select count(*) from jw where g = $1) * 100 / (select count(*) from jw), (select json_agg(lower(v) order by k)::jsonb from jw where g = $1)", ["1"]),
           c.extended("insert into jx values ($1, (select json_build_object('n', sum(n), 'v', json_agg(v order by k))::text from jw where g = $2))", ["1", "1"]),
           c.extended("select doc from jx", [])]
    c.close()
    srv.stop()
    check("json built by the extended protocol: a parameter used in two subqueries, json_agg ordered in a scalar subquery, coalesce to '[]'::json, the columns described "
          "114, 3802 and 25, jsonb_pretty, arithmetic between scalar subqueries, and a built object inserted into a text column",
          [m[0] for m in made] == [None] * 3
          and got[0][4] == [[b'{"k" : 7, "items" : [{"v" : "y\\"z", "n" : 20}, {"v" : "x", "n" : 10}], "total" : 30}']] and got[0][3] == [114]
          and got[1][4] == [[b'{"k" : 7, "items" : [], "total" : null}']]
          and got[2][4] == [[b'{"a" : 1}', b'{"a": [1, 2.50], "b": 2}', b'{"a" : 1}']] and got[2][3] == [114, 3802, 25]
          and got[3][4] == [[b'{\n    "a": null,\n    "b": [\n        1,\n        2\n    ]\n}']] and got[3][3] == [25]
          and got[4][4] == [[b"66", b'["x", "y\\"z"]']] and got[4][3] == [20, 3802]
          and got[5][5] == "INSERT 0 1" and got[6][4] == [[b'{"n" : 30, "v" : ["x", "y\\"z"]}']], [(x[0], x[1], x[3], x[4], x[5]) for x in got])
    verified(d, path, ["create table jw ", "create table jx "], "a server whose commits read and write json built by the engine", login=True)


def drawn(d):
    """SELECTs that draw from sequences through the server (docs/m3-engine.md 6dn): by the simple and the extended protocol, a Describe of the statement (one
    column `nextval`, bigint, drawing nothing), two connections, a transaction rolled back (its draws not given back), 2200H and 42P01, a token without the call
    refused 42501; the server stopped and started again goes on from the value after the last drawn; and its log, whose commits are the draws, verified."""
    path = os.path.join(d, "drawn.db")
    srv = Server(path, login=True)
    c = Client(srv.port, password=mint("password", "--effects", ALL), database="main")
    e = Client(srv.port, password=mint("password", "--effects", ALL), database="main")
    made = [c.query("create sequence dw1"), c.query("create sequence dw2 minvalue 0 start 0 maxvalue 1"), c.query("create table dwt (k bigint primary key, v text)")]
    desc = c.raw(message(b"P", b"\0select nextval('dw1')\0" + struct.pack(">H", 0)) + message(b"D", b"S\0") + message(b"S", b""))
    got = [c.query("select nextval('dw1')"), c.extended("select nextval('dw1'), $1::int as a", ["5"]), e.query("select nextval('dw1'), nextval('dw2')"),
           e.extended("select (nextval('dw1'))::text, nextval('dw2')", []), c.query("select nextval('dw2')"), c.query("select nextval('nope')"),
           c.query("insert into dwt values (nextval('dw1'), 'a') returning k")]
    # (the other connection's draw waits for the transaction, as a write does: 6bs)
    tx = [c.query("begin"), c.query("select nextval('dw1')")]
    e.ask("select nextval('dw1')")
    waited = e.answered(0.5) is None
    tx += [c.query("rollback"), e.answered(10), c.query("select nextval('dw1')")]
    ro = Client(srv.port, password=mint("password", "--effects", "r:*,w:*,d:*"), database="main")
    denied = ro.query("select nextval('dw1')")
    ro.close()
    c.close()
    e.close()
    srv.stop()
    srv = Server(path, login=True)
    c = Client(srv.port, password=mint("password", "--effects", ALL), database="main")
    again = c.extended("select nextval('dw1')", [])
    c.close()
    srv.stop()
    rows = lambda a: [[None if v is None else v.decode() for v in r] for r in a[4]]
    check("SELECTs that draw from sequences through the server: a Describe of the statement is one column nextval of type 20 and draws nothing; by the simple and "
          "the extended protocol and from two connections, the values in order; 2200H past the maximum, 42P01 of a sequence that is not there; a transaction's draws "
          "not given back by its rollback, and another connection's draw waiting for it; a token without the call refused 42501; and after a restart the next value",
          [m[0] for m in made] == [None] * 3 and desc[0] is None and desc[2] == [b"nextval"] and desc[3] == [20]
          and rows(got[0]) == [["1"]] and got[0][2] == [b"nextval"] and got[0][3] == [20]
          and rows(got[1]) == [["2", "5"]] and got[1][3] == [20, 23] and rows(got[2]) == [["3", "0"]] and rows(got[3]) == [["4", "1"]] and got[3][3] == [25, 20]
          and got[4][0] == "2200H" and got[5][0] == "42P01" and rows(got[6]) == [["5"]]
          and waited and [t[0] for t in tx] == [None] * 5 and rows(tx[1]) == [["6"]] and rows(tx[3]) == [["7"]] and rows(tx[4]) == [["8"]]
          and denied[0] == "42501" and rows(again) == [["9"]],
          (made, desc[:4], [(x[0], x[2], x[3], x[4]) for x in got], waited, [(x[0], x[4]) for x in tx], denied[:2], again[:5]))
    verified(d, path, ["create table dwt "], "a server whose commits drew from sequences", login=True)


def main():
    with tempfile.TemporaryDirectory() as d:
        differential(d)
        srv = durability(d)
        garbage(srv)
        check("the server is still running at the end", srv.alive())
        srv.stop()
        several(d)
        beside(d)
        raced(d)
        reclaiming(d)
        disk_full(d)
        logins(d)
        revocations(d)
        expiry(d)
        history(d)
        erasing(d)
        erasing_after_the_past(d)
        sync_failing(d)
        copying(d)
        clock(d)
        subqueries(d)
        functions(d)
        jsons(d)
        drawn(d)
        with_psql(d)
        with_cancho_pg(d)
    if FAILED:
        print("FAIL engine wire: %d failed" % len(FAILED))
        return 1
    print("PASS engine wire")
    return 0


if __name__ == "__main__":
    sys.exit(main())
