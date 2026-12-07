#!/usr/bin/env python3
"""What a shadow run would have to keep up with (docs/m3-engine.md 6dy): the same statements through the proxy in front of PostgreSQL, and on the engine's server.

    PG_PORT=5597 python3 scripts/measure_shadow.py build/proxy build/engine [N]

PostgreSQL must be on 127.0.0.1:$PG_PORT with trust login for `postgres` and max_prepared_transactions > 0 (scripts/pg_throwaway.sh). As in
scripts/measure_p2e.py, `fsync` and `synchronous_commit` are turned ON for the run and reset after it. A table `slip (k integer primary key, n integer,
t text)` of 1,000 rows is made on each side; then, one client, N of each statement (default 400), and the median and 95th percentile of each in
milliseconds, as a raw simple-query client sees them:

  point     select n, t from slip where k = $k
  insert    insert into slip values ($k, $k % 7, 'w')        (each its own commit)
  update    update slip set n = n + 1 where k = $k            (each its own commit)
  txn       begin; select ...; update ...; insert ...; commit (five statements, one commit; the whole transaction is timed)
  scan      select count(*), sum(n) from slip                 (1,000 to 1,400 rows)

on four sides: PostgreSQL directly; the proxy in front of it (what a client is served today, and what a shadow would sit beside); the engine's server with
no signing key (nothing recorded: what a shadow's engine would run), its page file on this disk; and the same with its page file in /dev/shm (no disk under
it). Then the rate of four clients at once through the proxy, a mix of the five, against the rate of the engine's server taking the same mix from one client
(a shadow feeds its engine one statement at a time). Nothing is asserted but that every statement answered without an error: it is the table the design reads.

Then the cost of the tee (6dy J5a, gate 6): one proxy started with `shadow=PORT`, on a new database (`$E2E_DB` and `_tee`), one client, and each
statement's TEE_N repetitions (8,000 unless set; scans too) in rounds of 100 taken in the order A B B A, a stub comparator that reads everything and
keeps nothing (tests/tee_stub.py, mode `drain`) attached for each A block and gone for each B; first a control with no comparator in either. One proxy,
one database and one connection for both halves: two proxies side by side differ by more than the 0.1 ms looked for (6dy J5a, as built). The tee
touches no disk, so the disk is taken out of this part (`fsync` and `synchronous_commit` off, the log in /dev/shm) unless TEE_DISK=1. The medians of
both halves and their difference are printed, and the exit status is 1 if any statement's median moved by 0.1 ms or more with the stub attached. With
TEE_ONLY=1 only this part runs (ENGINE is not started).
"""
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
PROXY, ENGINE = sys.argv[1], sys.argv[2]
TEE_ONLY = os.environ.get("TEE_ONLY") == "1"
# (docs/m3-engine.md 6dy J5g) TEE_PROXY=tee-only: the tee's cost measured on the proxy started `tee-only` (PostgreSQL's own login, no log); the name
# TEE_ONLY above is older and means only that this part runs alone
TEE_PROXY = os.environ.get("TEE_PROXY", "normal")
BLOCK = 100
N = int(sys.argv[3]) if len(sys.argv) > 3 else 400
TEE_N = int(os.environ.get("TEE_N", "8000"))
STUB_MODE = os.environ.get("TEE_STUB", "drain")      # "pause": a comparator attached that never reads (no reader woken; the tee's own work)
TEE_KINDS = os.environ.get("TEE_KINDS", "point,insert,update,txn,scan").split(",")
PG_PORT = int(os.environ.get("PG_PORT", "5597"))
DB = os.environ.get("E2E_DB", "cdb_e2e")
sys.path.insert(0, str(ROOT_DIR / "tools"))
from pgtee import ensure_database  # noqa: E402
ensure_database(PG_PORT, DB)
sys.argv = ["engine_wire.py", ENGINE, "build/enginecheck", "1", "1"]
sys.path.insert(0, str(ROOT_DIR / "tests"))
import engine_wire as ew  # noqa: E402


def mint(*args):
    return subprocess.run([sys.executable, str(ROOT_DIR / "tools" / "mint.py")] + list(args), capture_output=True, text=True, check=True).stdout.strip()


def psql(sql, db=None):
    subprocess.run(["psql", "-q", "-At", "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", "-d", db or DB, "-c", sql], capture_output=True, check=True)


class Raw:
    """A raw simple-query client (scripts/measure_p2e.py's): startup, a password if asked, then Query messages; an error is fatal."""

    def __init__(self, port, password=None, db="postgres"):
        import struct
        self.struct = struct
        self.s = socket.create_connection(("127.0.0.1", port), timeout=60)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        body = struct.pack(">I", 196608) + b"user\0postgres\0database\0" + db.encode() + b"\0\0"
        self.s.sendall(struct.pack(">I", len(body) + 4) + body)
        self.buf = b""
        self.sent = self.got = 0
        if password is not None:
            while self.message()[0] != b"R":
                pass
            pw = password.encode() + b"\0"
            self.s.sendall(b"p" + struct.pack(">I", len(pw) + 4) + pw)
        self.drain()

    def message(self):
        st = self.struct
        while len(self.buf) < 5 or len(self.buf) < 1 + st.unpack(">I", self.buf[1:5])[0]:
            d = self.s.recv(65536)
            if not d:
                raise EOFError("closed")
            self.got += len(d)
            self.buf += d
        n = st.unpack(">I", self.buf[1:5])[0]
        m = (self.buf[:1], self.buf[5:1 + n])
        self.buf = self.buf[1 + n:]
        return m

    def drain(self):
        err = None
        while True:
            t, body = self.message()
            if t == b"E":
                err = body
            elif t == b"Z":
                if err:
                    raise RuntimeError(err)
                return

    def query(self, sql):
        q = sql.encode() + b"\0"
        self.s.sendall(b"Q" + self.struct.pack(">I", len(q) + 4) + q)
        self.sent += len(q) + 5
        self.drain()


def setup(c):
    c.query("create table slip (k integer primary key, n integer, t text)")
    for b in range(10):
        c.query("insert into slip values " + ", ".join("(%d, %d, 'r%d')" % (k, k % 7, k) for k in range(b * 100 + 1, b * 100 + 101)))


def kinds(base, n=None):
    """The five statements, as lists of SQL per repetition (N of each and N / 4 scans, or `n` of each); `base` keeps the keys of inserts apart."""
    N = n or globals()["N"]
    scans = n or N // 4
    point = [["select n, t from slip where k = %d" % (1 + i % 1000)] for i in range(N)]
    ins = [["insert into slip values (%d, %d, 'w')" % (base + i, i % 7)] for i in range(N)]
    upd = [["update slip set n = n + 1 where k = %d" % (1 + (i * 7) % 1000)] for i in range(N)]
    txn = [["begin", "select n from slip where k = %d" % (1 + i % 1000), "update slip set n = n + 1 where k = %d" % (1 + (i * 3) % 1000),
            "insert into slip values (%d, 1, 'x')" % (base + 50000 + i), "commit"] for i in range(N)]
    scan = [["select count(*), sum(n) from slip"] for i in range(scans)]
    return [("point", point), ("insert", ins), ("update", upd), ("txn", txn), ("scan", scan)]


def timed(c, reps):
    out = []
    for sqls in reps:
        t0 = time.perf_counter()
        for s in sqls:
            c.query(s)
        out.append((time.perf_counter() - t0) * 1000)
    return out


def pct(ms, q):
    ms = sorted(ms)
    return ms[max(0, int(len(ms) * q) - 1)]


def alternated(a, b, reps_a, reps_b):
    """Each repetition on `a` and on `b`, one after the other, the order swapped every time."""
    ta, tb = [], []
    for i in range(len(reps_a)):
        for side in ((0, 1) if i % 2 == 0 else (1, 0)):
            c, sqls, out = (a, reps_a[i], ta) if side == 0 else (b, reps_b[i], tb)
            t0 = time.perf_counter()
            for s in sqls:
                c.query(s)
            out.append((time.perf_counter() - t0) * 1000)
    return ta, tb


def start_proxy(d, logs, name, db, extra=()):
    logdir = Path(logs, name)
    logdir.mkdir()
    port = ew.free_port()
    argv = [PROXY, str(port), "127.0.0.1", str(PG_PORT), "main", ROOT_KEY, "postgres", db, str(logdir), str(Path(d, "key"))] + list(extra)
    if TEE_PROXY == "tee-only":
        argv = [PROXY, str(port), "127.0.0.1", str(PG_PORT), "postgres", db] + list(extra) + ["tee-only"]
    proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    return proc, port


def attach(sport, rec):
    """Start a stub comparator that reads everything (tests/tee_stub.py) and wait for its H; None if the proxy did not take it."""
    if rec.exists():
        rec.unlink()
    how = [STUB_MODE] if STUB_MODE == "drain" else [STUB_MODE, str(rec) + ".never"]
    stub = subprocess.Popen([sys.executable, str(ROOT_DIR / "tests" / "tee_stub.py"), str(sport), str(rec)] + how)
    if STUB_MODE == "pause":
        time.sleep(0.3)
        return stub
    for _ in range(400):
        if rec.exists() and rec.stat().st_size >= 31:
            return stub
        time.sleep(0.005)
    stub.kill()
    stub.wait()
    return None


def tee_rounds(c, reps, sport, rec, with_stub):
    """`reps` on one connection in rounds of BLOCK, the rounds taken in the order A B B A (A: with a stub attached if `with_stub`; B: none), so
    that a drift in time falls on both alike. Answers the times of the A rounds, those of the B rounds, and the bytes the stubs were given."""
    ta, tb, given = [], [], 0
    for at in range(0, len(reps), BLOCK):
        is_a = (at // BLOCK) % 4 in (0, 3)
        stub = attach(sport, rec) if is_a and with_stub else None
        if is_a and with_stub and stub is None:
            raise SystemExit("measure_shadow: the proxy did not take a comparator")
        out = ta if is_a else tb
        for sqls in reps[at:at + BLOCK]:
            t0 = time.perf_counter()
            for s in sqls:
                c.query(s)
            out.append((time.perf_counter() - t0) * 1000)
        if stub is not None:
            time.sleep(0.02)
            stub.terminate()
            stub.wait()
            end = Path(str(rec) + ".end")
            if end.exists():
                given += int(end.read_text().split()[1])
                end.unlink()
            time.sleep(0.05)
    return ta, tb, given


def tee_cost(d, shm):
    """The tee's cost (gate 6 of 6dy J5a): one proxy started with `shadow=`, on a new database, one client; each statement's repetitions in
    rounds, a stub comparator attached in half of them and none in the others, and first a control with none attached in either half. The tee
    touches no disk, so unless TEE_DISK=1 the disk is taken out (PostgreSQL's `fsync` and `synchronous_commit` off, the log in /dev/shm). Answers
    True if no median moved by 0.1 ms or more with the stub attached."""
    disk = os.environ.get("TEE_DISK") == "1"
    logs = d
    if not disk:
        psql("alter system set fsync = off")
        psql("alter system set synchronous_commit = off")
        psql("select pg_reload_conf()")
        logs = shm
    tdb = DB + "_tee"
    psql("drop database if exists %s with (force)" % tdb, db="postgres")
    psql("create database %s" % tdb, db="postgres")
    setup(Raw(PG_PORT, db=tdb))
    sport = ew.free_port()
    proxy, port = start_proxy(d, logs, "log_tee", tdb, ["shadow=%d" % sport])
    if TEE_PROXY == "tee-only":
        c = Raw(port, db=tdb)
    else:
        c = Raw(port, mint("password", "--effects", "r:*,w:*,d:*,c:*,n:*"), db="main")
    rec = Path(d, "tee.records")
    print("the tee's cost: one proxy started with shadow=%s, one client, each statement's %d repetitions in rounds of %d, A B B A (ms); the disk %s"
          % (" tee-only" if TEE_PROXY == "tee-only" else "", TEE_N, BLOCK, "in (fsync on, the log on this disk)" if disk else "out (fsync and synchronous_commit off, the log in /dev/shm)"))
    worst = {}
    for title, with_stub, base in (("the control: no comparator in either half", False, 7000000),
                                   ("a stub comparator attached in the A rounds, none in the B", True, 8000000)):
        print()
        print(title)
        print("| statement | B, none: median / 95th | A: median / 95th | median moved |")
        print("|---|---|---|---|")
        moved_most, given = 0.0, 0
        for k, reps in kinds(base, TEE_N):
            if k not in TEE_KINDS:
                continue
            ta, tb, g = tee_rounds(c, reps, sport, rec, with_stub)
            given += g
            moved = statistics.median(ta) - statistics.median(tb)
            moved_most = max(moved_most, abs(moved))
            print("| %s | %.3f / %.3f | %.3f / %.3f | %+.3f |" % (k, statistics.median(tb), pct(tb, 0.95), statistics.median(ta), pct(ta, 0.95), moved))
        if with_stub:
            print("the stubs were given %d bytes of records in all" % given)
        worst[with_stub] = moved_most
    proxy.terminate()
    proxy.wait(timeout=10)
    psql("drop database if exists %s with (force)" % tdb, db="postgres")
    ok = worst[True] < 0.1
    print()
    print("largest median moved: %.3f ms in the control, %.3f ms with the stub attached; the tee %s"
          % (worst[False], worst[True], "moved no median by 0.1 ms or more" if ok else "MOVED A MEDIAN BY 0.1 ms OR MORE"))
    return ok


def mix(base, n):
    out = []
    for i in range(n):
        j = i % 5
        if j == 0:
            out.append("select n, t from slip where k = %d" % (1 + i % 1000))
        elif j == 1:
            out.append("insert into slip values (%d, 2, 'm')" % (base + i))
        elif j == 2:
            out.append("update slip set n = n + 1 where k = %d" % (1 + (i * 11) % 1000))
        elif j == 3:
            out.append("select n from slip where k = %d" % (1 + (i * 13) % 1000))
        else:
            out.append("select count(*) from slip where n = 3")
    return out


def rate(make, k, base):
    per = N
    res = [None] * k

    def one(i):
        c = make()
        c.sent = c.got = 0
        for s in mix(base + i * 100000, per):
            c.query(s)
        res[i] = (c.sent, c.got)

    th = [threading.Thread(target=one, args=(i,)) for i in range(k)]
    t0 = time.perf_counter()
    for t in th:
        t.start()
    for t in th:
        t.join()
    wall = time.perf_counter() - t0
    assert all(res), "a client failed"
    BYTES.append((sum(r[0] for r in res) / (k * per), sum(r[1] for r in res) / (k * per)))
    return k * per / wall


BYTES = []
ROOT_KEY = mint("root")
TEE_OK = True

psql("alter system set fsync = on")
psql("alter system set synchronous_commit = on")
psql("select pg_reload_conf()")
psql("drop table if exists slip")
rows = {}
try:
    with tempfile.TemporaryDirectory(dir=str(ROOT_DIR / "build")) as d, tempfile.TemporaryDirectory(dir="/dev/shm") as shm:
        os.environ["PURGE_CHECK"] = "0"
        Path(d, "key").write_bytes(bytes(range(32)))
        if TEE_ONLY:
            TEE_OK = tee_cost(d, shm)
            raise SystemExit(0 if TEE_OK else 1)
        direct = Raw(PG_PORT, db=DB)
        setup(direct)
        rows["PostgreSQL"] = {k: timed(direct, reps) for k, reps in kinds(2000000)}
        logdir = Path(d, "log")
        logdir.mkdir()
        Path(d, "key").write_bytes(bytes(range(32)))
        port = ew.free_port()
        proc = subprocess.Popen([PROXY, str(port), "127.0.0.1", str(PG_PORT), "main", ROOT_KEY, "postgres", DB, str(logdir), str(Path(d, "key"))],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(200):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        token = mint("password", "--effects", "r:*,w:*,d:*,c:*,n:*")
        via = Raw(port, token, db="main")
        rows["the proxy before PostgreSQL"] = {k: timed(via, reps) for k, reps in kinds(3000000)}
        srv = ew.Server(os.path.join(d, "disk.db"), key=False)
        e = Raw(srv.port)
        setup(e)
        rows["the engine's server, no key, page file on disk"] = {k: timed(e, reps) for k, reps in kinds(2000000)}
        srv2 = ew.Server(os.path.join(shm, "shm.db"), key=False)
        e2 = Raw(srv2.port)
        setup(e2)
        rows["the engine's server, no key, page file in /dev/shm"] = {k: timed(e2, reps) for k, reps in kinds(2000000)}
        print("%d of each (scan: %d); ms, median / 95th percentile, one client" % (N, N // 4))
        print("| side | point | insert | update | txn (5 statements) | scan |")
        print("|---|---|---|---|---|---|")
        for side, r in rows.items():
            print("| %s | %s |" % (side, " | ".join("%.3f / %.3f" % (statistics.median(r[k]), pct(r[k], 0.95)) for k in ("point", "insert", "update", "txn", "scan"))))
        p4 = rate(lambda: Raw(port, token, db="main"), 4, 5000000)
        p1 = rate(lambda: Raw(port, token, db="main"), 1, 6000000)
        e1 = rate(lambda: Raw(srv.port), 1, 5000000)
        s1 = rate(lambda: Raw(srv2.port), 1, 6000000)
        print("the mix (%d statements a client): through the proxy, 4 clients at once %.0f statements/s, 1 client %.0f; the engine's server, 1 client: %.0f on disk, %.0f in /dev/shm"
              % (N, p4, p1, e1, s1))
        print("bytes a statement of the mix through the proxy: %.0f from the client, %.0f to it" % BYTES[0])
        proc.terminate()
        proc.wait(timeout=10)
        srv.stop()
        srv2.stop()
        TEE_OK = tee_cost(d, shm)
finally:
    psql("alter system reset fsync")
    psql("alter system reset synchronous_commit")
    psql("select pg_reload_conf()")
    psql("drop table if exists slip")
sys.exit(0 if TEE_OK else 1)
