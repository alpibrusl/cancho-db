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
N = int(sys.argv[3]) if len(sys.argv) > 3 else 400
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


def kinds(base):
    """The five statements, as lists of SQL per repetition; `base` keeps the keys of inserts apart between sides."""
    point = [["select n, t from slip where k = %d" % (1 + i % 1000)] for i in range(N)]
    ins = [["insert into slip values (%d, %d, 'w')" % (base + i, i % 7)] for i in range(N)]
    upd = [["update slip set n = n + 1 where k = %d" % (1 + (i * 7) % 1000)] for i in range(N)]
    txn = [["begin", "select n from slip where k = %d" % (1 + i % 1000), "update slip set n = n + 1 where k = %d" % (1 + (i * 3) % 1000),
            "insert into slip values (%d, 1, 'x')" % (base + 50000 + i), "commit"] for i in range(N)]
    scan = [["select count(*), sum(n) from slip"] for i in range(N // 4)]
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


psql("alter system set fsync = on")
psql("alter system set synchronous_commit = on")
psql("select pg_reload_conf()")
psql("drop table if exists slip")
rows = {}
try:
    with tempfile.TemporaryDirectory(dir=str(ROOT_DIR / "build")) as d, tempfile.TemporaryDirectory(dir="/dev/shm") as shm:
        os.environ["PURGE_CHECK"] = "0"
        direct = Raw(PG_PORT, db=DB)
        setup(direct)
        rows["PostgreSQL"] = {k: timed(direct, reps) for k, reps in kinds(2000000)}
        logdir = Path(d, "log")
        logdir.mkdir()
        Path(d, "key").write_bytes(bytes(range(32)))
        port = ew.free_port()
        proc = subprocess.Popen([PROXY, str(port), "127.0.0.1", str(PG_PORT), "main", mint("root"), "postgres", DB, str(logdir), str(Path(d, "key"))],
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
finally:
    psql("alter system reset fsync")
    psql("alter system reset synchronous_commit")
    psql("select pg_reload_conf()")
    psql("drop table if exists slip")
