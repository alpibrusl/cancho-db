#!/usr/bin/env python3
"""The gate of J5a, the proxy's tee (docs/m3-engine.md 6dy, "6dy J5a: the tee, refined before its code"), against a real PostgreSQL.

    PG_E2E_PORT=5532 python3 tests/tee_e2e.py PROXY_BINARY

PostgreSQL must be on 127.0.0.1:$PG_E2E_PORT with trust login for `postgres` and max_prepared_transactions > 0 (scripts/pg_throwaway.sh). Each run
of the proxy is given a database of its own, made empty here (`$E2E_DB` followed by `_tee` and a number) and dropped at the end, and a log directory
of its own. A stub comparator (tests/tee_stub.py) connects to the tee and keeps every byte; this test parses them. The same workload, the same
clients, is run with no shadow and then with a stub that reads, one that never reads, one stopped by SIGSTOP, one that reads slowly, one that closes
after a few bytes and one killed by SIGKILL: what every client receives must be equal in every run (BackendKeyData and the table oids of a RowDescription blanked), and no statement may
wait more than 1 s longer than the slowest of the run with no shadow. With the stub that reads, the records must be exactly what each client sent
and received and what the log committed. Exit status 1 if any check fails.
"""
import atexit
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "tools"))
from pgtee import ensure_database  # noqa: E402
import verify as pyverify  # noqa: E402

PG_PORT = int(os.environ.get("PG_E2E_PORT", "5532"))
BASE = os.environ.get("E2E_DB", "cdb_e2e")
ensure_database(PG_PORT, BASE)
PROXY = sys.argv[1]
STUB = [sys.executable, str(ROOT_DIR / "tests" / "tee_stub.py")]
FAILED = []
STARTED_US = (time.time() - 60) * 1e6     # (6ea) a C's time of a write is the machine's, in this run's span
MARKERS = (b"zq-marker-7341", b"918273645")
BIG = 30            # selects of `tbig` (about 770 KB each) in a run: about 23 MB of records, past the 4 MiB queue and the kernel's buffers


def check(name, ok, detail=""):
    print("%-4s %s%s" % ("ok" if ok else "FAIL", name, ("   " + str(detail)[:600]) if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


def mint(*args):
    return subprocess.run([sys.executable, str(ROOT_DIR / "tools" / "mint.py")] + list(args), capture_output=True, text=True, check=True).stdout.strip()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def pg(sql, db="postgres"):
    return subprocess.run(["psql", "-q", "-At", "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", "-d", db, "-c", sql], capture_output=True, text=True)


ROOT = mint("root")
TOKEN = mint("password", "--effects", "r:*,w:*,d:*,c:*,n:*")
WORK = Path(tempfile.mkdtemp())
(WORK / "key").write_bytes(bytes(range(32)))
RUNS = [0]
DBS = []
PROCS = []


@atexit.register
def _reap():
    for p in PROCS:
        if p.poll() is None:
            p.kill()


def fresh_db():
    RUNS[0] += 1
    name = "%s_tee%d" % (BASE, RUNS[0])
    pg("drop database if exists %s with (force)" % name)
    pg("create database %s" % name)
    DBS.append(name)
    # a table of large rows, made before the proxy starts (the capture tracks it when the proxy installs itself)
    pg("create table tbig (k integer primary key, v text); insert into tbig select g, repeat(md5(g::text), 60) from generate_series(1, 400) g", name)
    # (6ea) a column whose default reads the clock, which the proxy refuses in a definition: an insert that leaves it out stores the transaction's now()
    pg("create table tdef (k integer primary key, at timestamptz default now())", name)
    return name


def start_proxy(db, shadow=None, extra=None):
    """A proxy on a database and a log directory of its own; standard error to a file. `extra` replaces the eleventh word."""
    ldir = WORK / ("log%d" % RUNS[0])
    ldir.mkdir(exist_ok=True)
    port = free_port()
    err = WORK / ("err%d" % RUNS[0])
    argv = [PROXY, str(port), "127.0.0.1", str(PG_PORT), "main", ROOT, "postgres", db, str(ldir), str(WORK / "key")]
    if extra is not None:
        argv.append(extra)
    elif shadow is not None:
        argv.append("shadow=%d" % shadow)
    p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=open(err, "wb"))
    PROCS.append(p)
    for _ in range(200):
        if p.poll() is not None:
            break
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    return p, port, ldir, err


# ---------------------------------------------------------------------------------------------------- a raw client that keeps its bytes
def msg(t, body=b""): return t + struct.pack(">I", len(body) + 4) + body
def cs(x): return x.encode() + b"\0"


def Parse(name, sql): return msg(b"P", cs(name) + cs(sql) + struct.pack(">H", 0))


def Bind(portal, stmt, params):
    body = cs(portal) + cs(stmt) + struct.pack(">H", 0) + struct.pack(">H", len(params))
    for v in params:
        body += struct.pack(">i", len(v)) + v
    return msg(b"B", body + struct.pack(">H", 0))


def Execute(portal=""): return msg(b"E", cs(portal) + struct.pack(">I", 0))
def Sync(): return msg(b"S")
def Query(sql): return msg(b"Q", cs(sql))


class Client:
    """`sent` is every byte sent after the password message; `got` every byte received after the password request."""

    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=60)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        body = struct.pack(">I", 196608) + b"user\0agent\0database\0main\0\0"
        self.s.sendall(struct.pack(">I", len(body) + 4) + body)
        self.buf = b""
        while len(self.buf) < 5 or len(self.buf) < 1 + struct.unpack(">I", self.buf[1:5])[0]:
            d = self.s.recv(65536)
            if not d:
                raise EOFError("closed before the password request")
            self.buf += d
        n = 1 + struct.unpack(">I", self.buf[1:5])[0]
        assert self.buf[:1] == b"R"
        self.got = self.buf[n:]
        self.buf = self.buf[n:]
        self.s.sendall(msg(b"p", cs(TOKEN)))
        self.sent = b""
        self.lat = []
        self.z()

    def one(self):
        while len(self.buf) < 5 or len(self.buf) < 1 + struct.unpack(">I", self.buf[1:5])[0]:
            d = self.s.recv(65536)
            if not d:
                raise EOFError("closed")
            self.got += d
            self.buf += d
        n = struct.unpack(">I", self.buf[1:5])[0]
        m = (chr(self.buf[0]), self.buf[5:1 + n])
        self.buf = self.buf[1 + n:]
        return m

    def z(self):
        out = []
        while True:
            m = self.one()
            out.append(m)
            if m[0] == "Z":
                return out

    def run(self, *ms):
        data = b"".join(ms)
        t0 = time.perf_counter()
        self.s.sendall(data)
        self.sent += data
        out = self.z()
        self.lat.append(time.perf_counter() - t0)
        return out

    def q(self, sql):
        return self.run(Query(sql))

    def close(self):
        self.s.sendall(msg(b"X"))
        self.sent += msg(b"X")
        while True:
            try:
                d = self.s.recv(65536)
            except OSError:
                d = b""
            if not d:
                break
            self.got += d
        self.s.close()


def blanked(data):
    """The bytes with BackendKeyData's process and secret zeroed, and each RowDescription's table oids: PostgreSQL's own, different in every run
    (each run's database is a new one, and its tables have new oids)."""
    out, at = bytearray(data), 0
    while at + 5 <= len(data):
        n = struct.unpack(">I", data[at + 1:at + 5])[0]
        if data[at:at + 1] == b"K":
            out[at + 5:at + 1 + n] = bytes(n - 4)
        elif data[at:at + 1] == b"T" and at + 1 + n <= len(data):
            f, q = struct.unpack(">H", data[at + 5:at + 7])[0], at + 7
            for _ in range(f):
                q = data.index(b"\0", q) + 1
                out[q:q + 4] = bytes(4)
                q += 18
        at += 1 + n
    return bytes(out)


def workload(c, i):
    for sql in ("create table tw%d (k integer primary key, v text, n integer, t timestamptz)",
                "insert into tw%d (k, v, n) values (1, 'zq-marker-7341', 918273645)",
                "select v, n from tw%d where k = 1",
                "begin", "update tw%d set n = n + 1 where k = 1", "select n from tw%d where k = 1", "commit",
                "insert into tw%d (k, v, n) values (1, 'dup', 0)",
                "select x from nowhere_at_all_%d",
                "begin", "insert into tw%d (k, v, n) values (2, 'gone', 2)", "rollback",
                "insert into tw%d (k, v, n, t) values (3, 'clock', 3, now())",
                "select k, v from tw%d where k = 1",
                "insert into tdef (k) values (%d)"):
        c.q(sql % ((i,) * sql.count("%d")) if "%d" in sql else sql)
    c.run(Parse("", "select v from tw%d where k = $1" % i), Bind("", "", [b"1"]), Execute(), Sync())
    c.run(Parse("s%d" % i, "insert into tw%d (k, v, n) values ($1, 'ext', 4)" % i), Bind("", "s%d" % i, [b"4"]), Execute(), Sync())
    c.q("select count(*) from tw%d" % i)


def run_clients(port, hook=None):
    """The workload, the same in every run: client 0 alone (its statements, then BIG selects of `tbig`), then clients 1 to 4 at once, then 5 and 6
    one after the other. `hook(stage)` is called between the parts. Answers {client: Client}."""
    out = {}
    c = Client(port)
    workload(c, 0)
    if hook:
        hook("big")
    for _ in range(BIG):
        c.q("select k, v from tbig")
        if hook:
            hook("select", c)
    c.close()
    out[0] = c
    if hook:
        hook("four")
    errs = []

    def one(i):
        try:
            d = Client(port)
            workload(d, i)
            d.close()
            out[i] = d
        except Exception as e:  # noqa: BLE001
            errs.append("client %d: %r" % (i, e))
    th = [threading.Thread(target=one, args=(i,)) for i in (1, 2, 3, 4)]
    for t in th:
        t.start()
    for t in th:
        t.join()
    for i in (5, 6):
        d = Client(port)
        d.q("select count(*) from tbig")
        d.close()
        out[i] = d
    if errs:
        raise RuntimeError("; ".join(errs))
    return out


# ---------------------------------------------------------------------------------------------------- the records
def parse(data):
    recs, at = [], 0
    while at + 15 <= len(data):
        kind = chr(data[at])
        slot, clk, n = struct.unpack(">HQI", data[at + 1:at + 15])
        if at + 15 + n > len(data):
            break
        recs.append((kind, slot, clk, data[at + 15:at + 15 + n]))
        at += 15 + n
    return recs, len(data) - at


def log_commits(ldir):
    data = (Path(ldir) / "log").read_bytes()
    ids = pyverify.commit_ids(data)
    out, at = [], 40
    while at < len(data):
        n = struct.unpack(">I", data[at:at + 4])[0]
        enc = data[at + 4:at + 4 + n]
        effects = pyverify.decode(enc)[3][3]
        out.append((ids[len(out)], any(k in (1, 2, 3) for k, _ in effects), nondet_values(enc)))
        at += 4 + n + 64
    return out


def nondet_values(enc):
    """A commit's nondet values (tests/proxy_e2e.py's walk over the encoding)."""
    at = 2
    at += 4 + 32 * struct.unpack(">I", enc[at:at + 4])[0]
    at += 2 + struct.unpack(">H", enc[at:at + 2])[0] + 8 + 32
    at += 4 + 32 * struct.unpack(">I", enc[at:at + 4])[0]
    n = struct.unpack(">I", enc[at:at + 4])[0]
    at += 4
    for _ in range(n):
        at += 1 + 2 + struct.unpack(">H", enc[at + 1:at + 3])[0]
    at += 64
    at += 4 + 32 * struct.unpack(">I", enc[at:at + 4])[0]
    n = struct.unpack(">I", enc[at:at + 4])[0]
    at += 4
    vals = []
    for _ in range(n):
        tag = enc[at]
        if tag == 1:
            vals.append(struct.unpack(">q", enc[at + 1:at + 9])[0])
            at += 9
        elif tag == 0:
            at += 1
        else:
            at += 5 + struct.unpack(">I", enc[at + 1:at + 5])[0]
    return vals


def segments(recs):
    """Per slot, its O to its X: (slot, O payload, the Ms' bytes, the As' bytes, closed, index of O, index of X). And whether every M, A and C
    fell inside one."""
    open_, segs, stray = {}, [], []
    for i, (kind, slot, clk, body) in enumerate(recs):
        if kind == "O":
            if slot in open_:
                stray.append("O twice in slot %d" % slot)
            open_[slot] = [slot, body, b"", b"", False, i, None]
        elif kind in "MAC":
            if slot not in open_:
                stray.append("%s outside its slot's O and X (slot %d)" % (kind, slot))
            elif kind == "M":
                open_[slot][2] += body
            elif kind == "A":
                open_[slot][3] += body
        elif kind == "X":
            if slot not in open_:
                stray.append("X without O (slot %d)" % slot)
            else:
                s = open_.pop(slot)
                s[4], s[6] = True, i
                segs.append(s)
    return segs + list(open_.values()), stray


def messages(data):
    out, at = [], 0
    while at + 5 <= len(data):
        n = struct.unpack(">I", data[at + 1:at + 5])[0]
        if at + 1 + n > len(data):
            break
        out.append((data[at:at + 1], data[at + 5:at + 1 + n], at + 1 + n))
        at += 1 + n
    return out


def check_records(label, data, clients, ldir):
    recs, rest = parse(data)
    check("%s: the stream is whole records (%d of them, %d bytes)" % (label, len(recs), len(data)), rest == 0 and len(recs) > 0, rest)
    if not recs:
        return
    check("%s: H first, `CHODBTE1` and the log's count (0, a new log)" % label,
          recs[0][0] == "H" and recs[0][1] == 65535 and recs[0][3] == b"CHODBTE1" + struct.pack(">Q", 0), recs[0])
    check("%s: one H, and every other kind is O, M, A, C or X" % label,
          sum(1 for r in recs if r[0] == "H") == 1 and all(r[0] in "HOMACX" for r in recs), sorted(set(r[0] for r in recs)))
    check("%s: the clocks never go back, and they move (%d ms from the first record to the last)" % (label, recs[-1][2] - recs[0][2]),
          all(recs[i][2] <= recs[i + 1][2] for i in range(len(recs) - 1)) and recs[-1][2] - recs[0][2] >= 100)
    check("%s: each M is one message, whole" % label,
          all(len(r[3]) >= 5 and len(r[3]) == 1 + struct.unpack(">I", r[3][1:5])[0] for r in recs if r[0] == "M"))
    segs, stray = segments(recs)
    check("%s: every M, A and C is in its slot between an O and an X, and every O has its X" % label, not stray and all(s[4] for s in segs), stray[:5])
    check("%s: an O of a client paired while the tee was connected says so, between units, on the first branch" % label,
          all(s[1] == bytes([0, 0, 0]) for s in segs), [s[1] for s in segs][:5])
    matched = {}
    for i, c in clients.items():
        hits = [s for s in segs if s[2] == c.sent and s[3] == c.got]
        matched[i] = hits
    check("%s: each client's Ms are every byte it sent after its password, and its As every byte it received after the request for it (%d clients)"
          % (label, len(clients)), all(len(h) == 1 for h in matched.values()) and len(segs) == len(clients),
          {i: len(h) for i, h in matched.items()})
    slots = [s[0] for s in segs]
    check("%s: a slot used again after its X has a new O" % label, len(set(slots)) < len(slots), slots)
    crossed = False
    for s in segs:
        if s[6] is not None and any(recs[j][1] != s[0] and recs[j][0] in "MAC" for j in range(s[5], s[6])):
            crossed = True
    check("%s: the records of clients at once interleave, each under its own slot" % label, crossed)
    commits = log_commits(ldir)
    cs_ = [r for r in recs if r[0] == "C"]
    ok = len(cs_) == len(commits) and len(commits) > 0
    detail = "%d C, %d commits" % (len(cs_), len(commits))
    for n, r in enumerate(cs_):
        if not ok:
            break
        b = r[3]
        idx, cid, wrote, hasnow, now = struct.unpack(">Q", b[:8])[0], b[8:40], b[40], b[41], struct.unpack(">Q", b[42:50])[0]
        want_id, want_wrote, want_now = commits[n]
        # byte 41 (6ea): 1 the commit's own now(), 2 the transaction's now() for the tee only, for a commit that wrote with none of its own, 0 none
        want_has = 1 if want_now else (2 if want_wrote else 0)
        if len(b) != 50 or idx != n or cid != want_id or wrote != int(want_wrote) or hasnow != want_has \
                or (want_now and now != want_now[0]) or (want_has == 2 and not STARTED_US <= now <= time.time() * 1e6) or (want_has == 0 and now != 0):
            ok, detail = False, "commit %d: %r against %r" % (n, (len(b), idx, cid.hex()[:8], wrote, hasnow, now), (want_id.hex()[:8], want_wrote, want_now))
    check("%s: one C for each commit of the log, in its order, with its index, id, whether it wrote and its now(), or for a write with none the "
          "transaction's, of this run's time (%s)" % (label, detail), ok, detail)
    # (6ea) the time of a write with no now() of its own is its transaction's: the C of each insert into tdef (one by each of clients 0 to 4) says
    # exactly what its default stored
    db = DBS[-1]
    stored = dict(tuple(x.split("|")) for x in pg("select encode(commit_id, 'hex'), (extract(epoch from (new_row->>'at')::timestamptz) * 1000000)::bigint "
                                                    "from cdb.delta where tbl = 'tdef'", db).stdout.split())
    by_id = {r[3][8:40].hex(): (r[3][41], struct.unpack(">Q", r[3][42:50])[0]) for r in cs_ if len(r[3]) == 50}
    check("%s: the C of each insert that took a default of now() carries the time it stored, flag 2 (%d)" % (label, len(stored)),
          len(stored) == 5 and all(by_id.get(h) == (2, int(v)) for h, v in stored.items()), (stored, [by_id.get(h) for h in stored]))
    check("%s: ... among them writes, reads and a now()" % label,
          any(c[1] for c in commits) and any(not c[1] for c in commits) and any(c[2] for c in commits))
    # each C comes before the A that carries its unit's ReadyForQuery, which is I
    nz, pend, before = {}, {}, []
    for i, (kind, slot, clk, body) in enumerate(recs):
        if kind == "O":
            nz[slot], pend[slot] = 0, b""
        elif kind == "A":
            # the ReadyForQuery messages this slot's bytes have completed so far, counted as they come
            buf = pend[slot] + body
            at = 0
            while at + 5 <= len(buf) and at + 1 + struct.unpack(">I", buf[at + 1:at + 5])[0] <= len(buf):
                if buf[at:at + 1] == b"Z":
                    nz[slot] += 1
                at += 1 + struct.unpack(">I", buf[at + 1:at + 5])[0]
            pend[slot] = buf[at:]
        elif kind == "C":
            before.append((slot, nz.get(slot, 0), i))
    order_ok = True
    for slot, nz, i in before:
        later = [s for s in segs if s[0] == slot and s[5] < i and (s[6] is None or s[6] > i)]
        ztext = [m[1] for m in messages(later[0][3]) if m[0] == b"Z"] if later else []
        if len(ztext) <= nz or ztext[nz] != b"I":
            order_ok = False
    check("%s: each C comes before the A that carries its unit's ReadyForQuery (I)" % label, order_ok and before)


def stream(path):
    return Path(path).read_bytes() if Path(path).exists() else b""


def ended(path):
    p = Path(str(path) + ".end")
    return p.read_text() if p.exists() else None


def wait_for(cond, secs=30.0):
    t = time.time() + secs
    while time.time() < t:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def stderr_of(err):
    return Path(err).read_bytes()


def tags(err):
    return re.findall(rb"proxy: tee (tee-[a-z-]+)", stderr_of(err))


# ---------------------------------------------------------------------------------------------------- the runs
RESULTS = {}
CLOSED_AT = {}      # per run, how many bytes client 0 had received when the proxy was first seen to have closed the tee


def session(label, mode=None, stop=False, kill_at=None):
    """One run of the proxy and the workload, with a stub of `mode` (None: no shadow). Answers (clients, stream, stderr path, log dir)."""
    db = fresh_db()
    sport = free_port() if mode else None
    p, port, ldir, err = start_proxy(db, sport)
    out = WORK / ("stub%d" % RUNS[0])
    go = WORK / ("go%d" % RUNS[0])
    stub = None
    if mode:
        argv = STUB + [str(sport), str(out)] + {"read": ["read"], "pause": ["pause", str(go)], "slow": ["slow"], "close": ["close", "5000"]}[mode]
        stub = subprocess.Popen(argv)
        PROCS.append(stub)
        check("%s: the stub is connected (tee-connected)" % label, wait_for(lambda: b"tee-connected" in tags(err), 15), tags(err))
        if mode != "pause":
            check("%s: ... and given H" % label, wait_for(lambda: len(stream(out)) >= 31 or ended(out) is not None, 15))
        if stop:
            stub.send_signal(signal.SIGSTOP)

    def hook(stage, c=None):
        if stage == "select" and label not in CLOSED_AT and b"tee-overflow" in tags(err):
            CLOSED_AT[label] = len(c.got)
        if kill_at == stage and stub is not None:
            stub.kill()
            stub.wait()
    try:
        clients = run_clients(port, hook)
    except Exception as e:  # noqa: BLE001
        check("%s: the workload runs to its end" % label, False, repr(e))
        clients = None
    if stub is not None and stop:
        stub.send_signal(signal.SIGCONT)
    go.write_text("go")
    return p, port, ldir, err, stub, out, clients, sport


def finish(p, stub):
    p.terminate()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    if stub is not None:
        try:
            stub.wait(timeout=15)
        except subprocess.TimeoutExpired:
            stub.kill()
            stub.wait()


def same_bytes(label, clients, base):
    if clients is None or base is None:
        check("%s: every client receives what it did with no shadow" % label, False, "a run did not finish")
        return
    diff = [i for i in base if i not in clients or blanked(clients[i].got) != blanked(base[i].got)]
    where = ""
    if diff and diff[0] in clients:
        a, b = messages(blanked(clients[diff[0]].got)), messages(blanked(base[diff[0]].got))
        first = [j for j in range(min(len(a), len(b))) if a[j][:2] != b[j][:2]]
        if first:
            where = "client %d, message %d: %r against %r" % (diff[0], first[0], a[first[0]][:2], b[first[0]][:2])
        else:
            where = "client %d: %d messages against %d" % (diff[0], len(a), len(b))
    check("%s: every client receives, byte for byte, what it did with no shadow (%d clients, %d bytes)"
          % (label, len(base), sum(len(c.got) for c in base.values())), not diff, (diff, where))


def latency(label, clients, base):
    if clients is None or base is None:
        return
    worst = max(max(c.lat) for c in base.values())
    here = max(max(c.lat) for c in clients.values())
    check("%s: no statement waits more than 1 s longer than the slowest with no shadow (%.3f s, against %.3f)" % (label, here, worst), here <= worst + 1.0)


# 0. no shadow
p, port, ldir, err, stub, out, base, _ = session("no shadow")
finish(p, stub)
check("no shadow: the workload ran", base is not None)
check("no shadow: the proxy says nothing of a tee", not tags(err), tags(err))

# 1. a stub that reads: the records checked against the clients and the log; a second comparator is refused
p, port, ldir, err, stub, out, cl, sport = session("reads", "read")
same_bytes("reads", cl, base)
try:
    s2 = socket.create_connection(("127.0.0.1", sport), timeout=5)
    s2.settimeout(5)
    try:
        d2 = s2.recv(100)
    except (socket.timeout, OSError):
        d2 = b"<open>"
    s2.close()
except OSError as e:
    d2 = repr(e)
check("reads: a second comparator is closed with no byte (tee-busy)", d2 == b"" and wait_for(lambda: b"tee-busy" in tags(err), 5), (d2, tags(err)))
if cl is not None:
    n_x = len(cl)
    wait_for(lambda: sum(1 for r in parse(stream(out))[0] if r[0] == "X") >= n_x, 30)
finish(p, stub)
check("reads: the stub's stream ends when the proxy does", ended(out) == "eof", ended(out))
check("reads: the proxy said tee-connected and tee-busy, and nothing else of the tee", sorted(set(tags(err))) == [b"tee-busy", b"tee-connected"], tags(err))
if cl is not None:
    check_records("reads", stream(out), cl, ldir)

# 2. never reads, stopped, slow: the queue closes, the clients do not wait
for label, mode, stop in (("never reads", "pause", False), ("stopped", "read", True), ("reads slowly", "slow", False)):
    p, port, ldir, err, stub, out, cl, sport = session(label, mode, stop=stop)
    same_bytes(label, cl, base)
    latency(label, cl, base)
    check("%s: the proxy closes the tee (tee-overflow)" % label, wait_for(lambda: b"tee-overflow" in tags(err), 10), tags(err))
    check("%s: the stub then sees the end of its stream, with the proxy still running" % label, wait_for(lambda: ended(out) == "eof", 60) and p.poll() is None, ended(out))
    got = stream(out)
    recs, rest = parse(got)
    check("%s: what it was given is records (%d bytes), H first" % (label, len(got)), len(recs) > 0 and recs[0][0] == "H", len(got))
    # what it was given, cut where the proxy closed, is true as far as it goes: each slot's Ms and As begin a client's bytes
    segs, stray = segments(recs)
    if cl is not None:
        true_ = all(any(c.sent.startswith(s[2]) and c.got.startswith(s[3]) for c in cl.values()) for s in segs)
    else:
        true_ = False
    check("%s: ... whose every slot's Ms and As begin what a client sent and received" % label, true_ and not stray and segs, stray[:3])
    if mode == "pause":
        # the tee closes once 4 MiB of records wait beyond what the kernels hold (what the stub is then given): not before, and not long after
        at = CLOSED_AT.get(label)
        check("%s: the tee closes once its 4 MiB are full: client 0 had been sent %s bytes when it was seen closed (the stub held %d)" % (label, at, len(got)),
              at is not None and 4194304 + len(got) - 131072 <= at <= 4194304 + len(got) + 2 * 800000, at)
    finish(p, stub)

# 3. a stub that closes after 5,000 bytes, then one that sends a byte; a stub killed in the middle, then a new one given what is paired
p, port, ldir, err, stub, out, cl, sport = session("closes", "close")
same_bytes("closes", cl, base)
check("closes: the proxy says tee-gone", wait_for(lambda: b"tee-gone" in tags(err), 10), tags(err))
hosts = subprocess.run("hostname -I", shell=True, capture_output=True, text=True).stdout.split()
outside = [h for h in hosts if not h.startswith("127.") and ":" not in h]
if outside:
    try:
        s3 = socket.create_connection((outside[0], sport), timeout=3)
        s3.settimeout(3)
        try:
            d3 = s3.recv(100)
        except socket.timeout:
            d3 = b"<open>"
        except ConnectionResetError:
            d3 = b""
        s3.close()
    except OSError as e:
        d3 = repr(e).encode()
    check("closes: a comparator on a non-loopback address (%s) is closed with no byte (tee-not-loopback)" % outside[0],
          d3 == b"" and wait_for(lambda: b"tee-not-loopback" in tags(err), 5), (d3, tags(err)))
else:
    print("skip a non-loopback comparator: this host has no non-loopback IPv4 address")
out2 = WORK / "stub_send"
st2 = subprocess.Popen(STUB + [str(sport), str(out2), "send"])
PROCS.append(st2)
check("closes: a comparator that sends a byte is closed (tee-protocol)", wait_for(lambda: ended(out2) == "eof", 15) and b"tee-protocol" in tags(err), (ended(out2), tags(err)))
check("closes: ... after it was given H", parse(stream(out2))[0][:1] and parse(stream(out2))[0][0][0] == "H")
finish(p, st2)
finish(p, stub)

p, port, ldir, err, stub, out, cl, sport = session("killed", "read", kill_at="big")
same_bytes("killed", cl, base)
check("killed: the proxy says tee-gone", wait_for(lambda: b"tee-gone" in tags(err), 10), tags(err))
if p.poll() is None:
    idle = Client(port)
    idle.q("select count(*) from tbig")
    busy = Client(port)
    busy.q("begin")
    busy.q("insert into tw0 (k, v, n) values (90, 'late', 9)")
    n_before = len(log_commits(ldir))
    out3 = WORK / "stub_again"
    st3 = subprocess.Popen(STUB + [str(sport), str(out3), "read"])
    PROCS.append(st3)
    wait_for(lambda: len([r for r in parse(stream(out3))[0] if r[0] == "O"]) >= 2, 15)
    busy.q("commit")
    idle.close()
    busy.close()
    wait_for(lambda: len([r for r in parse(stream(out3))[0] if r[0] == "X"]) >= 2, 15)
    recs, rest = parse(stream(out3))
    check("killed, then a new comparator: H first with the commits the log holds (%d)" % n_before,
          len(recs) > 0 and recs[0][0] == "H" and recs[0][3] == b"CHODBTE1" + struct.pack(">Q", n_before), recs[:1])
    os_ = [r for r in recs[1:3] if r[0] == "O"]
    flags = sorted((r[3][0], r[3][1] & 1, r[3][2]) for r in os_)
    check("killed, then a new comparator: an O for each paired client, right after H, saying it was paired before; the one in a transaction inside a unit, the idle one not",
          len(os_) == 2 and flags == [(1, 0, 0), (1, 1, 0)], [r[3] for r in recs[1:3]])
    cs_ = [r for r in recs if r[0] == "C"]
    busy_slot = [r[1] for r in os_ if r[3][1] & 1]
    check("killed, then a new comparator: the commit of the transaction under way is a C of its slot, the log's next",
          len(cs_) == 1 and busy_slot and cs_[0][1] == busy_slot[0] and struct.unpack(">Q", cs_[0][3][:8])[0] == n_before, cs_)
    # a comparator that goes while no client is connected: nothing is written to it, so only its end, read, says it is gone
    gone0 = tags(err).count(b"tee-gone")
    st3.kill()
    st3.wait()
    check("killed, then a comparator killed while no client is connected: tee-gone, with nothing written to it",
          wait_for(lambda: tags(err).count(b"tee-gone") > gone0, 10), tags(err))
    out4 = WORK / "stub_third"
    st4 = subprocess.Popen(STUB + [str(sport), str(out4), "read"])
    PROCS.append(st4)
    check("killed, then a third comparator is taken (not tee-busy) and given H",
          wait_for(lambda: len(stream(out4)) >= 31, 10) and b"tee-busy" not in tags(err), (len(stream(out4)), tags(err)))
    finish(p, st4)
finish(p, stub)

# 4. refused at the start: a malformed shadow=, the listen port as the shadow port, a port that is taken
for bad in ("shadow=0", "shadow=70000", "shadow=", "shadow=12x", "shadowx=5000", "shadow=LISTEN"):
    db = fresh_db()
    port = free_port()
    ldir = WORK / ("bad%d" % RUNS[0])
    ldir.mkdir()
    word = bad.replace("LISTEN", str(port))
    try:
        r = subprocess.run([PROXY, str(port), "127.0.0.1", str(PG_PORT), "main", ROOT, "postgres", db, str(ldir), str(WORK / "key"), word],
                           capture_output=True, timeout=15)
        verdict = (r.returncode, r.stderr)
    except subprocess.TimeoutExpired:
        verdict = ("still running after 15 s", b"")
    check("refused at the start: %r is shadow-port, status 2" % bad, verdict[0] == 2 and b"shadow-port" in verdict[1], (verdict[0], verdict[1][:200]))
taken = socket.socket()
taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
taken.bind(("0.0.0.0", 0))
taken.listen(1)
db = fresh_db()
p, port, ldir, err = start_proxy(db, taken.getsockname()[1])
try:
    p.wait(timeout=30)
except subprocess.TimeoutExpired:
    p.kill()
    p.wait()
check("refused at the start: a shadow port that is taken is tee-listen, status 3", p.returncode == 3 and b"tee-listen" in stderr_of(err), (p.returncode, stderr_of(err)[-200:]))
taken.close()

# 5. nothing the proxy wrote names a value
leaks = []
for e in sorted(WORK.glob("err*")):
    text = e.read_bytes()
    for m in MARKERS:
        if m in text:
            leaks.append((e.name, m))
    # (the proxy's line about its log ends with no newline on standard error: its newline goes to standard output)
    for line in re.sub(rb"proxy: log has \d+ commits, next seq \d+(, cut \d+ bytes of torn tail)?", b"\n", text).splitlines():
        if b"tee" in line and not re.fullmatch(rb"proxy: tee tee-[a-z-]+|proxy: shadow listener: tee-listen", line):
            leaks.append((e.name, line[:80]))
check("the proxy's standard error has the tee's tags and nothing else of it, and none of the invented values", not leaks, leaks)

for name in DBS:
    pg("drop database if exists %s with (force)" % name)
print("%d failed" % len(FAILED) if FAILED else "all ok")
sys.exit(1 if FAILED else 0)
