#!/usr/bin/env python3
"""The gates of J5b to J5e, the shadow run's comparator (docs/m3-engine.md 6dy, "6dy J5b: the comparator, refined before its code", "6dy J5c:
the images and the clock, refined before its code", "6dy J5d: several clients, refined before its code" and "6dy J5e: the load, and a new run after
an end, refined before its code"; 6ea, a column whose default reads the clock), against a real PostgreSQL. $SHADOW_LOAD_ROWS (default 100000) sizes the table the load parts load.

    PG_E2E_PORT=5532 python3 tests/shadow_e2e.py PROXY SHADOW ENGINE ENGINECHECK [PART ...]

PARTs: agree, images, clock, crossed, failed, adversary, bytes, crash, load, sequence, unloadable, again, default, quiet, refused (all of them
without any). PostgreSQL must be on 127.0.0.1:$PG_E2E_PORT with trust login for `postgres` and max_prepared_transactions > 0 (scripts/pg_throwaway.sh). Each run of the proxy gets a database of its own of the C collation, made empty
here (`$E2E_DB` and `_shd` and a number) and dropped at the end, and a log directory of its own. The comparator (SHADOW) is started beside it, attached
to its `shadow=` port and (but where a part says not) to the proxy's PostgreSQL by `pg=`, and starts the engine's server (ENGINE) itself; ENGINECHECK is the engine's test program, the oracle of tests/engine_check.py,
used to take out of a random history the writes the engine refuses. The adversarial engines (the mutants labelled `shadow-engine:` in
tests/mutants.py) are built here, or taken from $SHADOW_ADVERSARIES if it names a directory that has them. $SHADOW_SEEDS (default "1 2 3") and
$SHADOW_N (default 1500) size the random histories. Exit status 1 if any check fails.
"""
import atexit
import fcntl
import hashlib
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
import threading
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "tools"))
sys.path.insert(0, str(ROOT_DIR / "tests"))
from pgtee import ensure_database  # noqa: E402

PROXY, SHADOW, ENGINE, HARNESS = sys.argv[1:5]
# (the parts to run: the arguments after the four programs, else $SHADOW_PARTS, else every part; tests/mutants.py passes $SHADOW_PARTS on, 6dy J5e)
PARTS = sys.argv[5:] or os.environ.get("SHADOW_PARTS", "").split() or ["refused", "agree", "images", "clock", "crossed", "failed", "adversary", "bytes", "crash", "load", "sequence", "unloadable", "again",
                         "default", "calls", "teeonly", "quiet"]
PG_PORT = int(os.environ.get("PG_E2E_PORT", "5532"))
BASE = os.environ.get("E2E_DB", "cdb_e2e")
SEEDS = [int(x) for x in os.environ.get("SHADOW_SEEDS", "1 2 3").split()]
COUNT = int(os.environ.get("SHADOW_N", "1500"))
ensure_database(PG_PORT, BASE)
sys.argv = ["engine_check.py", HARNESS, str(COUNT), "1"]
import engine_check as ec  # noqa: E402  (the generator and the test program's runner)

FAILED = []
MARKERS = (b"zq-marker-7341", b"918273645")
CANCHO = os.environ.get("CANCHO", "cancho")


# $SHADOW_FAIL_FAST=1 (tests/mutants.py sets it): the run ends at its first failed check, as a mutant needs no more than one to be killed; a check failed in a
# thread of a part ends the run once that part ends
FAIL_FAST = os.environ.get("SHADOW_FAIL_FAST") == "1"


class FailFast(BaseException):
    """Raised by check() under $SHADOW_FAIL_FAST, in the main thread: a BaseException, so that no part's `except Exception` takes it for its own."""


def check(name, ok, detail=""):
    print("%-4s %s%s" % ("ok" if ok else "FAIL", name, ("   " + str(detail)[:700]) if detail and not ok else ""), flush=True)
    if not ok:
        FAILED.append(name)
        if FAIL_FAST and threading.current_thread() is threading.main_thread():
            raise FailFast()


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
    for name in DBS:
        pg("drop database if exists %s with (force)" % name)
    for f in Path("/dev/shm").glob("shadow-*.pages"):
        if f.name in OURS:
            f.unlink()


OURS = set()


def fresh_db():
    RUNS[0] += 1
    name = "%s_shd%d" % (BASE, RUNS[0])
    pg("drop database if exists %s with (force)" % name)
    pg("create database %s template template0 lc_collate 'C' lc_ctype 'C'" % name)
    DBS.append(name)
    return name


class Proxy:
    def __init__(self, shadow=True, setup=None, db=None):
        # (6dy J5f) `db`: a database an earlier proxy used, with its log's commits in `cdb.mark`
        if db:
            RUNS[0] += 1
        self.db = db or fresh_db()
        if setup:
            # (6dy J5e) what PostgreSQL holds before the proxy starts: made in it directly, as a database that is not empty is
            setup(self.db)
        self.ldir = WORK / ("log%d" % RUNS[0])
        self.ldir.mkdir()
        self.port = free_port()
        self.sport = free_port() if shadow else None
        self.err = WORK / ("proxy%d.err" % RUNS[0])
        argv = [PROXY, str(self.port), "127.0.0.1", str(PG_PORT), "main", ROOT, "postgres", self.db, str(self.ldir), str(WORK / "key")]
        if shadow:
            argv.append("shadow=%d" % self.sport)
        self.p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=open(self.err, "wb"))
        PROCS.append(self.p)
        for _ in range(200):
            if self.p.poll() is not None:
                break
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)

    def tags(self):
        return re.findall(rb"proxy: tee (tee-[a-z-]+)", self.err.read_bytes())

    def stop(self):
        self.p.terminate()
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()

    def verified(self):
        outs = []
        # the two built verifiers beside the proxy given, so that a copy of the tests (tests/mutants.py's) finds them
        built = Path(PROXY).resolve().parent
        for v in ["%s %s" % (sys.executable, ROOT_DIR / "tools" / "verify.py"), str(built / "verify"), str(built / "verify-go")]:
            if not Path(v.split()[-1]).exists():
                outs.append("missing %s" % v)
                continue
            r = subprocess.run(v.split() + [str(self.ldir / "log"), "--root", ROOT, "--tokens", str(self.ldir / "tokens"), "--stmts", str(self.ldir / "stmts")],
                               capture_output=True, text=True)
            outs.append(r.returncode)
        return outs


class Shadow:
    """The comparator, attached to a proxy's tee; its engine on a port of its own, its report in a directory of its own."""

    def __init__(self, proxy, engine=ENGINE, argv=None, pg=True, words=()):
        RUNS[0] += 1
        self.rdir = WORK / ("report%d" % RUNS[0])
        self.rdir.mkdir()
        self.eport = free_port()
        OURS.add("shadow-%d.pages" % self.eport)
        self.pages = Path("/dev/shm") / ("shadow-%d.pages" % self.eport)
        self.err = WORK / ("shadow%d.err" % RUNS[0])
        if argv is None:
            argv = [SHADOW, str(proxy.sport), engine, str(self.eport), str(self.rdir)]
            if pg:
                # the images (6dy J5c): the comparator's own connection to the proxy's PostgreSQL
                argv.append("pg=%d/postgres/%s" % (PG_PORT, proxy.db))
            # (6dy J5e) `every=` and `resync=`
            argv += list(words)
        self.p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=open(self.err, "wb"))
        PROCS.append(self.p)

    def stderr(self):
        return self.err.read_bytes()

    def counts(self):
        f = self.rdir / "shadow.counts"
        return f.read_bytes() if f.exists() else b""

    def fields(self):
        out = {}
        for line in self.counts().decode(errors="replace").splitlines():
            if line.startswith("fp "):
                continue
            for k, v in re.findall(r"([a-z-]+)=([^\s,()]+)", line):
                out.setdefault(k, v)
        return out

    def engine_pid(self):
        r = subprocess.run(["pgrep", "-f", "shadow-%d.pages" % self.eport], capture_output=True, text=True)
        pids = [int(x) for x in r.stdout.split() if int(x) != self.p.pid]
        return pids[0] if pids else None

    def wait_started(self, secs=20):
        return wait_for(lambda: b"run 1 started" in self.stderr() or b"shadow-not-empty" in self.stderr() or self.p.poll() is not None, secs)

    def wait_run(self, n, secs=120):
        """(6dy J5e) Until the comparator says run `n` started (or ends)."""
        return wait_for(lambda: (b"run %d started" % n) in self.stderr() or self.p.poll() is not None, secs) and (b"run %d started" % n) in self.stderr()

    def wait_fields(self, cond, secs=60):
        return wait_for(lambda: cond(self.fields()), secs)

    def wait_ended(self, units, secs=180):
        """Until the report says the comparator has seen `units` units end and no client is paired."""
        def done():
            f = self.fields()
            return int(f.get("seen", "-1")) >= units and f.get("paired") == "0"
        return wait_for(done, secs)

    def finish(self, secs=60):
        try:
            self.p.wait(timeout=secs)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        pid = self.engine_pid()
        if pid:
            os.kill(pid, signal.SIGKILL)
        return self.p.returncode


def wait_for(cond, secs=30.0):
    t = time.time() + secs
    while time.time() < t:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


# ---------------------------------------------------------------------------------------------------- a raw client that keeps its bytes
def msg(t, body=b""): return t + struct.pack(">I", len(body) + 4) + body
def cs(x): return x.encode() + b"\0"
def Parse(name, sql): return msg(b"P", cs(name) + cs(sql) + struct.pack(">H", 0))


def Bind(portal, stmt, params):
    body = cs(portal) + cs(stmt) + struct.pack(">H", 0) + struct.pack(">H", len(params))
    for v in params:
        if v is None:
            body += struct.pack(">i", -1)
        else:
            b = v.encode() if isinstance(v, str) else v
            body += struct.pack(">i", len(b)) + b
    return msg(b"B", body + struct.pack(">H", 0))


def Describe(kind, name=""): return msg(b"D", kind + cs(name))
def Execute(portal=""): return msg(b"E", cs(portal) + struct.pack(">I", 0))
def Sync(): return msg(b"S")
def Query(sql): return msg(b"Q", cs(sql))


class Client:
    """`got` is every byte received after the password request; `units` how many ReadyForQuery `I` it was sent after its login."""

    def __init__(self, port, db="main"):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=120)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        body = struct.pack(">I", 196608) + b"user\0agent\0database\0" + db.encode() + b"\0\0"
        self.s.sendall(struct.pack(">I", len(body) + 4) + body)
        self.buf = b""
        while len(self.buf) < 5 or len(self.buf) < 1 + struct.unpack(">I", self.buf[1:5])[0]:
            d = self.s.recv(65536)
            if not d:
                raise EOFError("closed before the password request")
            self.buf += d
        n = 1 + struct.unpack(">I", self.buf[1:5])[0]
        self.got = self.buf[n:]
        self.buf = self.buf[n:]
        self.s.sendall(msg(b"p", cs(TOKEN)))
        self.lat = []
        self.units = 0
        self.z()
        self.units = 0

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
                if m[1] == b"I":
                    self.units += 1
                return out

    def run(self, *ms):
        t0 = time.perf_counter()
        self.s.sendall(b"".join(ms))
        out = self.z()
        self.lat.append(time.perf_counter() - t0)
        return out

    def q(self, sql):
        return self.run(Query(sql))

    def ext(self, sql, params):
        return self.run(Parse("", sql), Bind("", "", params), Describe(b"P"), Execute(), Sync())

    def close(self):
        self.s.sendall(msg(b"X"))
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
    """BackendKeyData's process and secret zeroed, and each RowDescription's table oids (a new database's tables have new ones)."""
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


def errors_of(answer):
    return [dict((f[:1], f[1:]) for f in body.split(b"\0") if f).get(b"C") for t, body in answer if t == "E"]


# ---------------------------------------------------------------------------------------------------- the histories
def shape(ans):
    """An answer's message types, as the comparator walks them (notices and parameters dropped, a run of DataRows one), and its rows, sorted."""
    out = []
    for t, _ in ans:
        if t in "NSA" or t == "D" and out and out[-1] == "D":
            continue
        out.append(t)
    return "".join(out), sorted(body for t, body in ans if t == "D")


def outcomes(stmts):
    """Each statement of `stmts` sent through a proxy with no shadow, from an empty database: (the SQLSTATE of an error PostgreSQL made, or None;
    True if the proxy answered it itself, an error with no routine field)."""
    px = Proxy(shadow=False)
    c = Client(px.port)
    out = []
    try:
        for sql in stmts:
            params = getattr(sql, "params", None)
            ans = c.q(str(sql)) if params is None else c.ext(str(sql), list(params))
            code, own = None, False
            for t, body in ans:
                if t == "E":
                    f = dict((x[:1], x[1:]) for x in body.split(b"\0") if x)
                    own = own or b"R" not in f
                    code = code or (f.get(b"C") or b"").decode()
            out.append((code, own, shape(ans)))
        c.q("rollback")
    finally:
        c.close()
        px.stop()
    return out


class EngineClient(Client):
    """A raw client of the engine's server started with no key (no password asked, any database is `main`), as the comparator logs in."""

    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=120)
        body = struct.pack(">I", 196608) + b"user\0shadow\0database\0main\0\0"
        self.s.sendall(struct.pack(">I", len(body) + 4) + body)
        self.buf, self.got, self.lat, self.units = b"", b"", [], 0
        self.z()


def engine_outcomes(stmts):
    """Each statement of `stmts` sent to an engine's server of its own, from an empty page file, as the comparator replays it: (SQLSTATE or None, refused)."""
    port = free_port()
    page = WORK / ("oracle%d.pages" % port)
    p = subprocess.Popen([ENGINE, str(page), str(port), "places=64"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    PROCS.append(p)
    out = []
    try:
        if not wait_for(lambda: _open(port), 20):
            raise SystemExit("shadow_e2e: the engine's server did not start")
        c = EngineClient(port)
        for sql in stmts:
            params = getattr(sql, "params", None)
            ans = c.q(str(sql)) if params is None else c.ext(str(sql), list(params))
            code, refused = None, False
            for t, body in ans:
                if t == "E" and code is None:
                    f = dict((x[:1], x[1:]) for x in body.split(b"\0") if x)
                    code = (f.get(b"C") or b"").decode()
                    refused = code == "0A000" and (f.get(b"M") or b"").startswith(b"cancho-db: refused ")
            out.append((code, refused, shape(ans)))
        c.close()
    finally:
        p.kill()
        p.wait()
        if page.exists():
            page.unlink()
    return out


def _open(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
        return True
    except OSError:
        return False


def history(seed):
    """The generator's history of `seed`, without what would end a run or is not the comparator's to judge: a statement the proxy answers itself (the
    history is the engine's generator's, and the proxy's guard refuses much of it; the gate's own workload has the proxy's answers), one the engine's
    server refuses (a refusal in a unit whose commit the proxy made two-phase ends the run, 5, and the proxy makes every statement that calls a function
    two-phase, reads included: measured, 6dy J5b), and one on which the engine's server and PostgreSQL behind the proxy disagree on whether it fails,
    on its SQLSTATE, on the messages of its answer or on its rows as a multiset (engine_check's to find, and a divergence the comparator reports: with
    the creates the proxy refuses taken out, the history reaches tables the generator did not shape; seed 1 has an error PostgreSQL gives at Parse and
    the engine after ParseComplete, seed 3 `left` of a two-byte character in a database of `SQL_ASCII`; measured, 6dy J5b). The oracle is the
    engine's server, as the comparator replays to it. Repeated until nothing more is taken out."""
    ec.SEED = seed
    stmts = [st[0] for st in ec.generate(random.Random(seed), COUNT)]
    for _ in range(8):
        pgo = outcomes(stmts)
        stmts = [sql for sql, o in zip(stmts, pgo) if not o[1]]
        pgo = [o for o in pgo if not o[1]]
        eng = engine_outcomes(stmts)
        keep = [sql for sql, (code, _, sa), (ecode, refused, sb) in zip(stmts, pgo, eng) if not refused and ecode == code and sa == sb]
        dropped = len(stmts) - len(keep)
        stmts = keep
        if dropped == 0:
            break
    return stmts


def send_history(c, stmts, after=None):
    for i, sql in enumerate(stmts):
        params = getattr(sql, "params", None)
        if params is None:
            c.q(str(sql))
        else:
            c.ext(str(sql), [None if v is None else v for v in params])
        if after:
            after(i + 1)
    # end whatever transaction the history left open, so that its last unit ends
    c.q("rollback")


def own_workload(c):
    """The gate's own statements (1): transactions, an error inside one, a rollback, the guard's refusals in and out of a transaction, a `begin` inside one,
    ties under ORDER BY, a LIMIT with no ORDER BY, a string_agg (ordered: the engine refuses every unordered aggregate of 6dy J5b's list, measured, and
    a refusal of a statement that calls a function ends the run), a statement prepared by name and run in a later exchange; the markers in stored rows,
    literals and parameters."""
    for sql in ("create table jt (k integer primary key, g integer, v text, n bigint)",
                "insert into jt values (1, 1, 'a', 7), (2, 1, 'b', 7), (3, 2, 'c', 8), (4, 2, 'zq-marker-7341', 918273645), (5, 3, 'e', 9)",
                "begin", "update jt set g = g + 1 where k = 1", "select k, g from jt where k = 1", "commit",
                "begin", "insert into jt values (6, 6, 'x', 1)", "insert into jt values (6, 6, 'dup', 1)", "rollback",
                "begin", "select nope from nowhere_x", "rollback",
                "select k, g from jt order by g", "select k, g, v from jt order by 2 desc, k",
                "select k from jt limit 2", "select string_agg(v, ',' order by k) from jt",
                "insert into jt select k + 10, g, v, n from jt",
                "begin", "insert into jt select k + 20, g, v, n from jt", "rollback",
                "begin", "begin", "update jt set n = n + 1 where g = 2", "commit",
                "select k, v, n from jt where v = 'zq-marker-7341' or n = 918273645",
                "update jt set v = 'w' where g = 1", "delete from jt where k = 5", "select count(*) from jt"):
        c.q(sql)
    c.ext("select k, v from jt where n = $1 or v = $2", ["918273645", "zq-marker-7341"])
    c.ext("insert into jt values ($1, 9, $2, 918273645)", ["40", "zq-marker-7341"])
    c.run(Parse("byname", "select k, g from jt where k >= $1 order by k"), Sync())
    c.run(Bind("", "byname", ["1"]), Execute(), Sync())
    c.run(Bind("", "byname", ["3"]), Describe(b"P"), Execute(), Sync())
    c.q("select k, g, v, n from jt order by k")
    # 1.2 MB of rows in one unit: past the 1 MiB the comparator holds of a unit's rows (shadow-answer-cut)
    c.q("create table jb (k integer primary key, v text)")
    # (five rows a statement: the proxy refuses one of 20 kB, `too-big`, and takes one of 10 kB, measured)
    for i in range(0, 600, 5):
        c.q("insert into jb values " + ", ".join("(%d, '%s')" % (k, "y" * 2000) for k in range(i, i + 5)))
    c.q("begin")
    c.q("select k, v from jb")
    c.q("commit")


# ---------------------------------------------------------------------------------------------------- the parts
def run_attached(label, work, engine=ENGINE, want_units=True, pg=True, keep=False):
    """A proxy and a comparator, `work(client)` through the proxy, the proxy stopped once the comparator has seen every unit end. Answers (shadow, client),
    and with `keep` the proxy too (stopped, its database still there)."""
    px = Proxy()
    sh = Shadow(px, engine, pg=pg)
    check("%s: the comparator connects and starts a run" % label, sh.wait_started() and b"run 1 started" in sh.stderr(), sh.stderr()[-300:])
    c = Client(px.port)
    try:
        work(c)
    finally:
        c.close()
    if want_units:
        check("%s: the comparator sees every unit end (%d)" % (label, c.units), sh.wait_ended(c.units), sh.fields())
    px.stop()
    code = sh.finish()
    check("%s: the comparator ends when the tee does, status 0, and its page file is gone" % label, code == 0 and not sh.pages.exists(), (code, sh.stderr()[-300:]))
    if keep:
        return sh, c, px
    return sh, c


def marks(db):
    """The commits of the proxy's log that wrote (cdb.mark has one row for each, docs/m2-branches.md D30), in the log's order: their ids in hexadecimal."""
    return [x for x in pg("select encode(commit_id, 'hex') from cdb.mark order by ord", db).stdout.split() if x]


def images_agreed(label, f, want=None):
    """6dy J5c: the images of every commit that wrote compared and agreed (`want` of them, when the test knows how many), none off or unknown."""
    n = int(f.get("images-compared", "-1"))
    check("%s: images compared (%d%s) and every one agreed, none off, too many or unknown" % (label, n, "" if want is None else " of %d" % want),
          n > 0 and f.get("images-agreed") == str(n) and f.get("images-off") == "0" and f.get("images-too-many") == "0"
          and f.get("images-unknown") == "0" and (want is None or n == want), f)


def part_agree():
    for seed in SEEDS:
        stmts = history(seed)
        label = "agree, seed %d (%d statements)" % (seed, len(stmts))
        sh, c = run_attached(label, lambda cl: send_history(cl, stmts))
        f = sh.fields()
        print("     %s: %s" % (label, sh.counts().decode(errors="replace").splitlines()[:4]))
        check("%s: divergent=0, the run not ended, every unit alone, statements compared (measure %s per mille)" % (label, f.get("measure")),
              f.get("divergent") == "0" and f.get("runs-ended") == "-" and f.get("crossed") == "0"
              and int(f.get("compared", "0")) > len(stmts) // 3 and int(f.get("units", "0")) > 0, (f, sh.stderr()[-400:]))
        check("%s: engine-refused counted, the proxy's answers counted apart" % label, int(f.get("engine-refused", "-1")) >= 0 and "proxy-answered" in f, f)
        images_agreed(label, f)
    sh, c = run_attached("agree, the gate's own workload", own_workload)
    f = sh.fields()
    print("     own workload: %s" % sh.counts().decode(errors="replace").splitlines()[:4])
    check("agree, the gate's own workload: divergent=0, the run not ended, the proxy's own answers, the unordered and the unknown counted apart",
          f.get("divergent") == "0" and f.get("runs-ended") == "-" and int(f.get("proxy-answered", "0")) >= 3 and int(f.get("proxy-own", "0")) >= 1
          and int(f.get("limit", "0")) >= 1 and int(f.get("text", "0")) >= 1 and int(f.get("cut", "0")) >= 1 and int(f.get("agreed", "0")) > 10, (f, sh.stderr()[-400:]))
    images_agreed("agree, the gate's own workload", f)


# ---------------------------------------------------------------------------------------------------- the images and the clock (6dy J5c)
IMAGE_PREFIX = b"cancho-db/shadow/images/v1\0"


def image_root(rows):
    """The root of one commit's images (6dy J5c) from its delta rows [(tbl, pk, seq, old text or None, new text or None)]: this test's own reading
    of what cdb.image_root and the engine both compute."""
    net = {}
    for tbl, pk, seq, old, new in sorted(rows, key=lambda r: r[2]):
        k = (tbl, pk)
        if k not in net:
            net[k] = [old, new]
        else:
            net[k][1] = new
    facts = []
    for (tbl, pk), (old, new) in net.items():
        if old is None and new is None or old == new:
            continue
        h = lambda x: "-" if x is None else hashlib.sha256(x).hexdigest()
        kind = 0 if old is None else 2 if new is None else 1
        facts.append((tbl, hashlib.sha256(pk).digest(), "%d:%s:%s:%s:%s" % (kind, tbl.hex(), hashlib.sha256(pk).hexdigest(), h(old), h(new))))
    facts.sort(key=lambda x: (x[0], x[1]))
    return hashlib.sha256(IMAGE_PREFIX + " ".join(x[2] for x in facts).encode()).hexdigest()


def delta_rows(db, cid):
    out = []
    q = ("select encode(convert_to(tbl, 'UTF8'), 'hex'), encode(pk, 'hex'), seq, coalesce(encode(convert_to(old_row::text, 'UTF8'), 'hex'), '-'), "
         "coalesce(encode(convert_to(new_row::text, 'UTF8'), 'hex'), '-') from cdb.delta where commit_id = '\\x%s'" % cid)
    for line in pg(q, db).stdout.split():
        tb, pk, seq, o, n = line.split("|")
        out.append((bytes.fromhex(tb), bytes.fromhex(pk), int(seq), None if o == "-" else bytes.fromhex(o), None if n == "-" else bytes.fromhex(n)))
    return out


def images_workload(c):
    """Rows out of their keys' order in one statement, an update of several, one that changes nothing, a key changed, a delete, a transaction rolled
    back after it wrote, one that commits a row it made and removed, a now(), a Query of two statements (its implicit commit), 50 rows at once, text keys."""
    for sql in ("create table iw (k integer primary key, v text, n integer, t timestamptz)",
                "insert into iw (k, v, n) values (5, 'e', 5), (3, 'c', 3), (9, 'zq-marker-7341', 918273645), (1, 'a', 1)",
                "update iw set n = n + 1 where k > 2",
                "update iw set v = v where k = 1",
                "update iw set k = 20 where k = 5",
                "delete from iw where k = 3",
                "begin", "insert into iw (k, v, n) values (30, 'x', 30)", "update iw set v = 'y' where k = 1", "rollback",
                "begin", "insert into iw (k, v, n) values (31, 'x', 31)", "delete from iw where k = 31", "update iw set v = 'z' where k = 1", "commit",
                "insert into iw (k, v, n, t) values (40, 'clock', 40, now())",
                "insert into iw (k, v, n) values (50, 'm', 1); insert into iw (k, v, n) values (51, 'm', 2)",
                "insert into iw (k, v, n) values " + ", ".join("(%d, 'r%d', %d)" % (k, k, k) for k in range(200, 150, -1)),
                "create table iw2 (a text primary key, b integer)",
                "insert into iw2 values ('b', 1), ('ab', 2), ('a', 3), ('', 4)",
                "update iw2 set b = b * 2"):
        c.q(sql)
    c.ext("insert into iw (k, v, n) values ($1, $2, 7)", ["60", "zq-marker-7341"])


def part_images():
    sh, c, px = run_attached("images", images_workload, keep=True)
    f = sh.fields()
    print("     images: %s" % sh.counts().decode(errors="replace").splitlines()[:5])
    ids = marks(px.db)
    check("images: divergent=0, the run not ended", f.get("divergent") == "0" and f.get("runs-ended") == "-", (f, sh.stderr()[-400:]))
    images_agreed("images", f, len(ids))
    # a third reading: the root of each commit, from its delta rows, against cdb.image_root's
    bad = [cid for cid in ids if pg("select cdb.image_root('\\x%s')" % cid, px.db).stdout.strip() != image_root(delta_rows(px.db, cid))]
    check("images: cdb.image_root of each of the %d commits that wrote is the root this test computes from cdb.delta" % len(ids), ids and not bad, bad[:3])
    empty = hashlib.sha256(IMAGE_PREFIX).hexdigest()
    check("images: a commit with no delta row has the root of no fact", pg("select cdb.image_root('\\x00')", px.db).stdout.strip() == empty)
    QUIET.append(sh)
    # a commit's images erased (cdb.erase, behind the proxy's back) before the comparator asks for them: not compared, counted images-gone
    px = Proxy()
    sh = Shadow(px)
    check("images, gone: the comparator starts a run", sh.wait_started() and b"run 1 started" in sh.stderr(), sh.stderr()[-300:])
    c = Client(px.port)
    c.q("create table ig (k integer primary key, v text)")
    check("images, gone: the first unit seen", wait_for(lambda: int(sh.fields().get("seen", "0")) >= 1, 30), sh.fields())
    os.kill(sh.p.pid, signal.SIGSTOP)
    c.q("insert into ig values (1, 'zq-marker-7341'), (2, 'b')")
    erased = pg("select cdb.erase('public', 'ig', '[1]')", px.db)
    os.kill(sh.p.pid, signal.SIGCONT)
    c.close()
    sh.wait_ended(c.units)
    px.stop()
    sh.finish()
    f = sh.fields()
    check("images, gone: a commit whose rows were erased is counted images-gone, nothing divergent (%s)" % erased.stdout.strip()[:40],
          f.get("images-gone") == "1" and f.get("divergent") == "0" and f.get("images-compared") == "1" and f.get("images-agreed") == "1", (f, erased.stderr))
    # with no pg= nothing of the images is compared: each commit that wrote is counted images-off
    sh, c, px = run_attached("images, no pg=", images_workload, pg=False, keep=True)
    f = sh.fields()
    check("images, no pg=: every commit that wrote counted images-off, none compared", f.get("images-off") == str(len(marks(px.db)))
          and f.get("images-compared") == "0" and f.get("divergent") == "0", f)


def clock_workload(c):
    """Units that name the clock and commit (an insert of now(), a read that compares with now(), a transaction of several), and one rolled back."""
    for sql in ("create table ck (k integer primary key, t timestamptz, v text)",
                "insert into ck values (1, now(), 'a')",
                "select k, t = now(), t <= now() from ck",
                "begin", "insert into ck values (2, now(), 'b')", "select k, t = now() from ck order by k", "update ck set t = now() where k = 1", "commit",
                "select k, t, v from ck order by k",
                "begin", "insert into ck values (3, now(), 'c')", "select k, t = now() from ck order by k", "rollback"):
        c.q(sql)


def part_clock():
    sh, c = run_attached("clock", clock_workload)
    f = sh.fields()
    print("     clock: %s" % sh.counts().decode(errors="replace").splitlines()[:5])
    check("clock: divergent=0, the clock given to the engine for each unit that committed with now() (clocks=%s), the rolled back one counted clock"
          % f.get("clocks"), f.get("divergent") == "0" and f.get("runs-ended") == "-" and int(f.get("clocks", "0")) >= 3
          and int(f.get("clock", "0")) >= 1 and int(f.get("agreed", "0")) >= 8, (f, sh.stderr()[-400:]))
    images_agreed("clock", f)
    QUIET.append(sh)
    # on an engine's server of its own: the call's units are the C's, microseconds since 1970, and the engine's text of that time is PostgreSQL's
    n = 1767323045678901      # 2026-01-02 03:04:05.678901 UTC
    want = pg("select to_timestamp(%d / 1000000.0)" % n).stdout.strip()
    port = free_port()
    page = WORK / ("clock%d.pages" % port)
    p = subprocess.Popen([ENGINE, str(page), str(port), "places=4", "shadow"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    PROCS.append(p)
    try:
        check("clock: an engine started shadow listens", wait_for(lambda: _open(port), 20))
        e = EngineClient(port)
        e.q("create table ck (k integer primary key, t timestamptz)")
        a = e.q("select cancho_shadow_clock(%d)" % n)
        check("clock: cancho_shadow_clock is answered, one row, SELECT 1", [t for t, _ in a] == ["T", "D", "C", "Z"], a)
        ins = e.q("insert into ck values (1, now())")
        got = [b for t, b in e.q("select t from ck where k = 1") if t == "D"]
        text = got[0][6:].decode() if got else None
        check("clock: the next transaction's now() is the time given, as PostgreSQL writes it (%s)" % want, text == want, (text, want))
        image = pg("select to_jsonb(x)::text from (select 1 as k, to_timestamp(%d / 1000000.0) as t) x" % n).stdout.strip().encode()
        fact = "0:%s:%s:-:%s" % (b"ck".hex(), hashlib.sha256(b"[1]").hexdigest(), hashlib.sha256(image).hexdigest())
        root = hashlib.sha256(IMAGE_PREFIX + fact.encode()).hexdigest()
        notes = [b for t, b in ins if t == "N" and b"cancho-shadow images " in b]
        check("clock: the insert's notice says the root of its image, as this test computes it from PostgreSQL's to_jsonb",
              len(notes) == 1 and (b"cancho-shadow images " + root.encode()) in notes[0], (notes, root))
        e.q("insert into ck values (2, now())")
        later = [b[6:] for t, b in e.q("select t from ck where k = 2") if t == "D"]
        check("clock: the transaction after it has the server's clock again", later and not later[0].startswith(want[:10].encode()), (later, want))
        e.close()
    finally:
        p.kill()
        p.wait()
        if page.exists():
            page.unlink()
    # without shadow the call is no call; shadow with a key is refused
    port = free_port()
    page = WORK / ("clockn%d.pages" % port)
    p = subprocess.Popen([ENGINE, str(page), str(port), "places=4"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    PROCS.append(p)
    try:
        wait_for(lambda: _open(port), 20)
        e = EngineClient(port)
        a = e.q("select cancho_shadow_clock(%d)" % n)
        notes = [b for t, b in e.q("create table nk (k integer primary key)") if t == "N"]
        e.close()
        check("clock: an engine not started shadow refuses the call engine-unsupported, and says no images",
              any(t == "E" and b"C0A000" in b and b"engine-unsupported" in b for t, b in a) and not notes, (a, notes))
    finally:
        p.kill()
        p.wait()
        if page.exists():
            page.unlink()
    keyf = WORK / "clock.key"
    keyf.write_text("ab" * 32 + "\n")
    r = subprocess.run([ENGINE, str(WORK / "clockk.pages"), str(free_port()), str(keyf), "shadow"], capture_output=True, timeout=30)
    check("clock: shadow with a key file is refused shadow-keyed, status 2", r.returncode == 2 and b"shadow-keyed" in r.stderr, (r.returncode, r.stderr[-200:]))


def adversaries(which="SHADOW_ENGINE", stem="engine_adv"):
    """The engines built from the `shadow-engine:` mutants (tests/mutants.py), each with the reason it must be caught by: [(label, reason, path)];
    (6dy J5g) `SHADOW_ENGINE_TEEONLY`'s as `engine_tadv%d`."""
    import mutants
    table = [m for m in getattr(mutants, which)]
    have = os.environ.get("SHADOW_ADVERSARIES")
    out = []
    d = Path(have) if have else WORK / "adversaries"
    d.mkdir(exist_ok=True)
    eng_src = mutants.engine_sources()
    for i, (label, rel, old, new) in enumerate(table):
        reason = label.split(":")[1].strip()
        exe = d / ("%s%d" % (stem, i))
        if not exe.exists():
            tmp = Path(tempfile.mkdtemp())
            shutil.copytree(ROOT_DIR / "src", tmp / "src")
            shutil.copytree(ROOT_DIR / "proxy", tmp / "proxy")
            f = tmp / rel
            text = f.read_text()
            check("adversary %s: its original text is once in %s" % (label, rel), text.count(old) == 1, text.count(old))
            f.write_text(text.replace(old, new))
            b = subprocess.run([CANCHO, "build", "--std"] + [str(tmp / s) for s in eng_src] + mutants.tls_package(CANCHO) + mutants.token_package() + ["-o", str(exe)], capture_output=True, text=True)
            shutil.rmtree(tmp)
            if b.returncode != 0:
                check("adversary %s builds" % label, False, b.stderr[-300:])
                continue
        out.append((label, reason, str(exe)))
    return out


def part_adversary():
    # the history of seed 1 and then the gate's own workload: after the proxy's refusals are taken out the history is short (about a tenth of its
    # 1,500 statements, measured), and the workload has what each adversary changes (a 7, a duplicate key, an UPDATE of several rows, answers of
    # more than ten rows, text columns, an error inside a transaction)
    stmts = history(SEEDS[0])

    def both(cl):
        send_history(cl, stmts)
        own_workload(cl)
    for label, reason, exe in adversaries():
        sh, c = run_attached("adversary %s" % label, both, engine=exe)
        f = sh.fields()
        lines = [l for l in sh.stderr().split(b"\n") if l.startswith(b"engine-divergence ")]
        check("adversary %s: engine-divergence reason=%s, and the run ended by it" % (label, reason),
              bool(lines) and (b"reason=%s " % reason.encode()) in lines[0] and f.get("runs-ended") == "engine-divergence", (lines[:2], f))
        if reason == "images":
            check("adversary %s: no answer differed (one divergence, the images')" % label, len(lines) == 1 and f.get("divergent") == "1", (lines[:3], f))
    # the engine killed once half of the history's statements are answered
    holder = {}
    half = len(stmts) // 2

    def kill_at(n):
        if n == half and holder.get("sh"):
            pid = holder["sh"].engine_pid()
            if pid:
                os.kill(pid, signal.SIGKILL)

    px = Proxy()
    sh = Shadow(px)
    holder["sh"] = sh
    check("adversary, the engine killed: the comparator starts a run", sh.wait_started() and b"run 1 started" in sh.stderr(), sh.stderr()[-300:])
    c = Client(px.port)
    send_history(c, stmts, after=kill_at)
    c.close()
    sh.wait_ended(c.units)
    px.stop()
    sh.finish()
    lines = [l for l in sh.stderr().split(b"\n") if l.startswith(b"engine-divergence ")]
    check("adversary, the engine killed at statement %d: engine-divergence reason=crash, the run ended" % half, bool(lines) and b"reason=crash " in lines[0]
          and sh.fields().get("runs-ended") == "engine-divergence", (lines[:2], sh.fields()))


# ---------------------------------------------------------------------------------------------------- several clients (6dy J5d)
def crowd_run(label, script, n):
    """A proxy and a comparator, `script(clients)` through the proxy with `n` clients scripted step by step (each waits for its answer, so that the tee's
    order is the script's), the proxy stopped once the comparator has seen every unit end. Answers (shadow, proxy)."""
    px = Proxy()
    sh = Shadow(px)
    check("%s: the comparator connects and starts a run" % label, sh.wait_started() and b"run 1 started" in sh.stderr(), sh.stderr()[-300:])
    cs = [Client(px.port) for _ in range(n)]
    try:
        script(cs)
    finally:
        for c in cs:
            c.close()
    units = sum(c.units for c in cs)
    check("%s: the comparator sees every unit end (%d)" % (label, units), sh.wait_ended(units), sh.fields())
    px.stop()
    code = sh.finish()
    check("%s: the comparator ends when the tee does, status 0, and its page file is gone" % label, code == 0 and not sh.pages.exists(), (code, sh.stderr()[-300:]))
    print("     %s: %s" % (label, sh.counts().decode(errors="replace").splitlines()[:5]))
    QUIET.append(sh)
    return sh, px


def measure_of(f):
    """6dy J5d: the measure over alone units, from the report's own counts."""
    den = int(f["agreed"]) + int(f["engine-refused"]) - int(f["crossed-refused"]) + int(f["divergent"])
    return str(int(f["agreed"]) * 1000 // den) if den > 0 else "-"


def own_rows(cs):
    """(a) Four clients, each its own rows of one table: transactions interleaved, autocommit statements between them, the extended protocol, one
    rolled back; every statement reads or writes the client's own rows only, so the serial order of the ends gives each the answers it was given."""
    a = cs[0]
    a.q("create table cr (k integer primary key, c integer, v text, n integer)")
    a.q("insert into cr values " + ", ".join("(%d, %d, '%s', %d)" % (10 * i + j, i, "zq-marker-7341" if j == 2 else "v%d" % j, 918273645 if j == 3 else j)
                                             for i in range(4) for j in range(5)))
    for i, c in enumerate(cs):
        c.q("begin")
    for i, c in enumerate(cs):
        c.q("update cr set n = n + 1 where c = %d" % i)
    for i, c in enumerate(cs):
        c.q("select k, v, n from cr where c = %d order by k" % i)
    cs[0].q("commit")
    cs[1].q("insert into cr values (%d, 1, 'x', 1)" % 15)
    cs[1].q("commit")
    cs[2].q("delete from cr where k = 21")
    cs[2].q("rollback")
    cs[0].q("insert into cr values (5, 0, 'zq-marker-7341', 918273645)")     # autocommit while 3's transaction is open: crossed
    cs[0].q("select k, 1/0 from cr where c = 0")       # PostgreSQL's 22012, the engine's refusal (measured): crossed-refused, beside the measure
    cs[0].ext("select k, n from cr where c = $1 order by k", ["0"])
    cs[2].ext("update cr set v = $1 where k = $2", ["zq-marker-7341", "22"])
    cs[3].q("delete from cr where k = 31")
    cs[3].q("select k, n from cr where c = 3 order by k")
    cs[3].q("commit")
    cs[1].q("select count(*) from cr where c = 1")                             # alone
    cs[0].q("select k, c, v, n from cr order by k")                            # alone


def read_skew(cs):
    """(b) A reads a row twice in a transaction; B updates it in autocommit between: A's first read is not what the serial order gives."""
    a, b = cs
    a.q("create table rs (k integer primary key, v integer)")
    a.q("insert into rs values (1, 10), (2, 20)")
    a.q("begin")
    a.q("select v from rs where k = 1")
    b.q("update rs set v = 11 where k = 1")
    a.q("select v from rs where k = 1")
    a.q("commit")
    a.q("select k, v from rs order by k")


def lost_update(cs):
    """(c) Two clients read one row in transactions and write back a value each computed: the second's read differs, the images do not."""
    a, b = cs
    a.q("create table lu (k integer primary key, v integer)")
    a.q("insert into lu values (1, 10)")
    a.q("begin")
    b.q("begin")
    a.q("select v from lu where k = 1")
    b.q("select v from lu where k = 1")
    a.q("update lu set v = 11 where k = 1")
    a.q("commit")
    b.q("update lu set v = 11 where k = 1")
    b.q("commit")
    a.q("select k, v from lu order by k")


def phantom(cs):
    """(d) B deletes by a condition that does not see the row A inserted and had not committed; A commits before B: the serial order deletes it."""
    a, b = cs
    a.q("create table ph (k integer primary key, v integer)")
    a.q("insert into ph values (1, 10), (2, 60)")
    b.q("begin")
    a.q("begin")
    a.q("insert into ph values (3, 20)")
    b.q("delete from ph where v < 50")
    a.q("commit")
    b.q("commit")
    a.q("select k, v from ph order by k")


def part_crossed():
    sh, px = crowd_run("crossed, own rows", own_rows, 4)
    f = sh.fields()
    check("crossed, own rows: units crossed and agreeing (crossed=%s crossed-agreed=%s), none differed, divergent=0, the run not ended"
          % (f.get("crossed"), f.get("crossed-agreed")), f.get("crossed") == "8" and f.get("alone") == "4" and int(f.get("crossed-agreed", "0")) >= 8
          and f.get("crossed-refused") == "1" and f.get("engine-refused") == "1"
          and f.get("crossed-differed") == "0" and f.get("divergent") == "0" and f.get("runs-ended") == "-", (f, sh.stderr()[-400:]))
    images_agreed("crossed, own rows", f, len(marks(px.db)))
    check("crossed, own rows: compared, agreed and the measure are over alone units (agreed=%s, measure=%s)" % (f.get("agreed"), f.get("measure")),
          "crossed-refused" in f and int(f.get("agreed", "0")) > 0 and f.get("compared") == str(int(f.get("agreed", "0")) + int(f.get("divergent", "0")))
          and f.get("measure") == measure_of(f) and int(f.get("agreed", "0")) + int(f.get("crossed-agreed", "0")) <= int(f.get("statements", "0")), f)
    for label, script, end, differed in (("crossed, a read skew", read_skew, "-", "1"), ("crossed, a lost update", lost_update, "-", "1"),
                                         ("crossed, a phantom", phantom, "shadow-crossed-images", None)):
        sh, px = crowd_run(label, script, 2)
        f = sh.fields()
        said = sh.stderr()
        if end == "-":
            check("%s: shadow-crossed counted (crossed-differed=%s), divergent=0, the run not ended" % (label, f.get("crossed-differed")),
                  f.get("crossed-differed") == differed and f.get("divergent") == "0" and f.get("runs-ended") == "-" and b"engine-divergence" not in said,
                  (f, said[-400:]))
            images_agreed(label, f, len(marks(px.db)))
        else:
            check("%s: the run ends shadow-crossed-images, said by its tag, divergent=0, no engine-divergence" % label,
                  f.get("runs-ended") == end and b"run 1 ended shadow-crossed-images" in said and f.get("divergent") == "0"
                  and b"engine-divergence" not in said and int(f.get("crossed-differed", "0")) >= 1, (f, said[-400:]))


def failed_work(c):
    """A commit the proxy failed (`transaction-too-large`: a statement of 4,200 rows' facts, past 4,096), in autocommit and in an exchange of the extended
    protocol that prepares a statement by name, and in a transaction; part of an exchange refused by the guard; a statement prepared in a transaction
    rolled back; and the proxy refusing each statement that would make a column draw from a sequence."""
    c.q("create table fb (k integer primary key, v text, n integer)")
    for i in range(0, 4200, 100):
        c.q("insert into fb values " + ", ".join("(%d, '%s', %d)" % (k, "zq-marker-7341" if k == 7 else "r", 918273645 if k == 8 else k) for k in range(i, i + 100)))
    out = {}
    out["autocommit"] = c.q("update fb set v = 's'")
    out["extended"] = c.run(Parse("keep", "select count(*) from fb where k < $1"), Parse("", "update fb set v = 't'"), Bind("", "", []), Execute(), Sync())
    c.run(Bind("", "keep", ["100"]), Describe(b"P"), Execute(), Sync())
    c.q("select v, count(*) from fb group by v order by v")
    c.q("begin")
    c.q("update fb set v = 'u'")
    out["transaction"] = c.q("commit")
    c.q("select v, count(*) from fb group by v order by v")
    # part of an exchange refused: `keep2` was prepared by PostgreSQL, `gone` never was (the guard refused it)
    out["partial"] = c.run(Parse("keep2", "select k, v from fb where k = $1"), Parse("gone", "insert into fb select k + 10000, v, n from fb"),
                           Bind("", "keep2", ["5"]), Execute(), Sync())
    c.run(Bind("", "keep2", ["7"]), Describe(b"P"), Execute(), Sync())
    # the walk through a Describe of a statement, a Bind and an Execute before the message refused
    out["partial2"] = c.run(Parse("keep3", "select k, n from fb where k = $1"), Describe(b"S", "keep3"), Bind("", "keep3", ["3"]), Execute(),
                            Parse("", "insert into fb select k + 20000, v, n from fb"), Sync())
    c.run(Bind("", "keep3", ["4"]), Execute(), Sync())
    c.run(Parse("gone", "select k, n from fb where k = $1"), Bind("", "gone", ["8"]), Describe(b"P"), Execute(), Sync())
    # a statement prepared in a transaction rolled back outlives it, on both sides
    c.q("begin")
    c.run(Parse("rbk", "select k, v from fb where k = $1"), Sync())
    c.q("update fb set v = 'w' where k = 1")
    c.q("rollback")
    c.run(Bind("", "rbk", ["1"]), Describe(b"P"), Execute(), Sync())
    c.q("select v, count(*) from fb group by v order by v")
    # sequences (6dy J5d): the proxy makes no column that draws from one
    for sql, tag in (("create table sq1 (id serial primary key, v text)", b"unsupported-statement"),
                     ("create table sq2 (id bigserial primary key, v text)", b"unsupported-statement"),
                     ("create table sq3 (id smallserial primary key, v text)", b"unsupported-statement"),
                     ("create table sq4 (id bigint generated always as identity primary key, v text)", b"unsupported-statement"),
                     ("create table sq5 (id bigint generated by default as identity primary key, v text)", b"unsupported-statement"),
                     ("create sequence sq6", b"unsupported-statement"),
                     ("create table sq7 (id bigint default nextval('sq6') primary key, v text)", b"unknown-construct")):
        out[sql] = (tag, c.q(sql))
    return out


def part_failed():
    got = {}
    sh, px = crowd_run("failed", lambda cs: got.update(failed_work(cs[0])), 1)
    f = sh.fields()

    def message(ans):
        for t, body in ans:
            if t == "E":
                return dict((x[:1], x[1:]) for x in body.split(b"\0") if x).get(b"M", b"")
        return b""
    check("failed: the proxy fails the three commits transaction-too-large and refuses part of an exchange (measured, 6dy J5d)",
          all(message(got[k]).startswith(b"transaction-too-large: the ") and b"changed" in message(got[k]) for k in ("autocommit", "extended", "transaction"))
          and message(got["partial"]).startswith(b"insert-select") and [t for t, _ in got["partial"]][0] == "1"
          and [t for t, _ in got["partial2"]][:6] == ["1", "t", "T", "2", "D", "C"] and message(got["partial2"]).startswith(b"insert-select"),
          [(k, message(got[k])[:60]) for k in ("autocommit", "extended", "transaction", "partial")])
    check("failed: divergent=0, the run not ended, commit-failed=3, proxy-partial=2 (%s, %s)" % (f.get("commit-failed"), f.get("proxy-partial")),
          f.get("divergent") == "0" and f.get("runs-ended") == "-" and f.get("commit-failed") == "3" and f.get("proxy-partial") == "2"
          and int(f.get("agreed", "0")) >= 50, (f, sh.stderr()[-400:]))
    images_agreed("failed", f, len(marks(px.db)))
    seq = [(sql, tag, message(ans)) for sql, (tag, ans) in ((k, v) for k, v in got.items() if k.startswith("create"))]
    check("failed: the proxy refuses each statement that would make a column draw from a sequence (%d)" % len(seq),
          len(seq) == 7 and all(m.startswith(tag + b":") for _, tag, m in seq), [(s[:30], m[:40]) for s, _, m in seq])


def bytes_workload(c):
    for sql in ("create table bt (k integer primary key, v text, n integer, t timestamptz)",
                "insert into bt (k, v, n) values (1, 'zq-marker-7341', 918273645)",
                "select v, n from bt where k = 1",
                "insert into bt (k, v, n, t) values (2, 'clock', 2, now())",
                "select k, t <= now() from bt where k = 2",          # rows in a unit that names the clock: compared by their count (clock)
                "select k, v from bt where k = 1",
                "update bt set v = initcap(v) where k = 1",          # the engine refuses it, PostgreSQL commits it: engine-refused-write
                "select k, v, n from bt order by k"):
        c.q(sql)
    c.ext("insert into bt (k, v, n) values ($1, $2, 3)", ["3", "zq-marker-7341"])
    big = "'" + "y" * 2000 + "'"
    for i in range(10, 70):
        c.q("insert into bt (k, v, n) values (%d, %s, %d), (%d, %s, %d), (%d, %s, %d), (%d, %s, %d), (%d, %s, %d)"
            % tuple(x for j in range(5) for x in (i * 5 + j, big, j)))
    for _ in range(3):
        c.q("select k, v from bt")       # 300 rows of 2 kB: past 1 MiB of rows a unit? no; three units of 600 kB
    c.q("begin")
    for _ in range(3):
        c.q("select k, v from bt")       # one unit of 1.8 MB of rows: cut at 1 MiB
    c.q("commit")


def part_bytes():
    def once(label, engine=None):
        if engine is None:
            px = Proxy(shadow=False)
            c = Client(px.port)
            bytes_workload(c)
            c.close()
            px.stop()
            return c, None
        px = Proxy()
        sh = Shadow(px, engine)
        sh.wait_started()
        c = Client(px.port)
        bytes_workload(c)
        c.close()
        sh.wait_ended(c.units, 120)
        px.stop()
        sh.finish()
        return c, sh
    base, _ = once("no shadow")
    c, sh = once("shadow", ENGINE)
    check("bytes: what the client receives is the same with the shadow attached (%d bytes)" % len(base.got), blanked(c.got) == blanked(base.got),
          (len(c.got), len(base.got)))
    f = sh.fields()
    # (6dy J5c: the now() unit, whose C has now(), is given the clock and compared in full: counted `clocks`, no longer `clock`)
    check("bytes: the run ended engine-refused-write, a now() unit given the clock", f.get("runs-ended") == "engine-refused-write"
          and int(f.get("clocks", "0")) >= 1, (f, sh.stderr()[-300:]))
    check("bytes: the comparator says the run's end by its tag alone", b"run 1 ended engine-refused-write" in sh.stderr(), sh.stderr()[-300:])
    QUIET.append(sh)
    for label, reason, exe in adversaries():
        c, sh = once(label, exe)
        check("bytes, with the adversary %s: the client's bytes are the same" % label, blanked(c.got) == blanked(base.got), (len(c.got), len(base.got)))


def crash_workload(port, out, i, big, progress=None):
    c = Client(port)
    c.q("create table cw%d (k integer primary key, v text, n integer)" % i)
    for j in range(40):
        if progress is not None:
            progress[i] = j
        c.q("insert into cw%d values (%d, 'zq-marker-7341', %d)" % (i, j, 918273645 if j == 3 else j))
        c.q("update cw%d set n = n + 1 where k = %d" % (i, j // 2))
        if big and j % 4 != 3:
            c.q("select k, v from cwbig")
    c.q("select count(*) from cw%d" % i)
    c.close()
    out[i] = c


def crossed_prelude(port):
    """6dy J5d: two clients' transactions interleaved, so that the comparator has replayed crossed units before the four clients start."""
    a, b = Client(port), Client(port)
    a.q("create table cwx (k integer primary key, v text)")
    a.q("begin")
    b.q("begin")
    a.q("insert into cwx values (1, 'a')")
    b.q("insert into cwx values (2, 'zq-marker-7341')")
    a.q("commit")
    b.q("commit")
    a.close()
    b.close()
    return a.units + b.units


def crash_run(label, how):
    """Four clients writing, each its own table, and 40 answers of 770 KB from a table made first: with no shadow (`how` None), or the shadow and (a) to (d);
    for (a) and (d) `-midway` (6dy J5d), after two clients' crossed units, and once each of the four has run a third of its workload."""
    px = Proxy(shadow=how is not None)
    sh = Shadow(px) if how else None
    if sh:
        sh.wait_started()
    c = Client(px.port)
    c.q("create table cwbig (k integer primary key, v text)")
    row = "'" + "q" * 1900 + "'"
    for i in range(0, 400, 5):
        c.q("insert into cwbig values " + ", ".join("(%d, %s)" % (k, row) for k in range(i, i + 5)))
    c.close()
    if sh and not sh.wait_ended(c.units, 60):
        check("%s: the comparator keeps up with the table's load" % label, False, sh.fields())
    midway = how is not None and how.endswith("-midway")
    if midway:
        units = c.units + crossed_prelude(px.port)
        check("%s: the comparator has replayed crossed units before the four clients start" % label,
              wait_for(lambda: int(sh.fields().get("seen", "0")) >= units and int(sh.fields().get("crossed", "0")) >= 2, 60), sh.fields())
        how = how[:-len("-midway")]
    progress = {}
    stopped = None
    if how == "engine-killed" and not midway:
        pid = sh.engine_pid()
        os.kill(pid, signal.SIGKILL)
    elif how == "comparator-killed":
        sh.p.kill()
        sh.p.wait()
    elif how == "comparator-stopped":
        os.kill(sh.p.pid, signal.SIGSTOP)
        stopped = sh.p.pid
    elif how == "engine-stopped" and not midway:
        stopped = sh.engine_pid()
        os.kill(stopped, signal.SIGSTOP)
    out, errs = {}, []

    def one(i):
        try:
            crash_workload(px.port, out, i, i == 0, progress)
        except Exception as e:  # noqa: BLE001
            errs.append("client %d: %r" % (i, e))
    th = [threading.Thread(target=one, args=(i,)) for i in range(4)]
    for t in th:
        t.start()
    if midway:
        # a third of each client's workload, then the engine killed or stopped while the four clients' units are replayed
        wait_for(lambda: len(progress) == 4 and min(progress.values()) >= 13 or errs, 120)
        pid = sh.engine_pid()
        if how == "engine-killed":
            os.kill(pid, signal.SIGKILL)
        else:
            stopped = pid
            os.kill(stopped, signal.SIGSTOP)
    for t in th:
        t.join()
    check("%s: every client's workload runs to its end" % label, not errs, errs)
    if how == "comparator-stopped":
        check("%s: the proxy says tee-overflow" % label, wait_for(lambda: b"tee-overflow" in px.tags(), 30), px.tags())
        os.kill(stopped, signal.SIGCONT)
    elif how == "engine-stopped":
        # the engine answers nothing for 30 s: the comparator takes it for dead (6dy 4), and kills it
        check("%s: the comparator gives the engine up" % label, wait_for(lambda: b"reason=crash" in sh.stderr(), 60), sh.stderr()[-300:])
        try:
            os.kill(stopped, signal.SIGCONT)
        except ProcessLookupError:
            pass      # the comparator has killed it, as the end of a run does (6dy J5b)
    if sh:
        wait_for(lambda: sh.p.poll() is not None or b"run 1 ended" in sh.stderr(), 60)
    px.stop()
    if sh:
        sh.finish(60)
    verified = px.verified()
    check("%s: the proxy's log verifies with the three verifiers" % label, verified == [0, 0, 0], verified)
    return out, sh


def part_crash():
    base, _ = crash_run("crash, no shadow", None)
    slowest = max(max(c.lat) for c in base.values()) if len(base) == 4 else 0
    for how, tag in (("engine-killed", b"engine-divergence reason=crash"), ("comparator-killed", None), ("comparator-stopped", b"run 1 ended shadow-overflow"),
                     ("engine-stopped", b"engine-divergence reason=crash"), ("engine-killed-midway", b"engine-divergence reason=crash"),
                     ("engine-stopped-midway", b"engine-divergence reason=crash")):
        label = "crash, %s" % how
        out, sh = crash_run(label, how)
        same = len(out) == 4 and len(base) == 4 and all(blanked(out[i].got) == blanked(base[i].got) for i in range(4))
        check("%s: every client's bytes are those of the run with no shadow" % label, same, [len(out[i].got) for i in out])
        worst = max(max(c.lat) for c in out.values()) if out else 99
        check("%s: no statement waits more than 1 s longer than the slowest with no shadow (%.3f s against %.3f s)" % (label, worst, slowest), worst <= slowest + 1.0)
        if tag:
            check("%s: the comparator says the end it saw (%s)" % (label, tag.decode()), tag in sh.stderr(), sh.stderr()[-400:])
            QUIET.append(sh)
        if how.endswith("-midway"):
            f = sh.fields()
            check("%s: the run ended engine-divergence with crossed units replayed (crossed=%s)" % (label, f.get("crossed")),
                  f.get("runs-ended") == "engine-divergence" and int(f.get("crossed", "0")) >= 2, f)


QUIET = []


def part_quiet():
    if not QUIET:
        sh, c = run_attached("quiet", own_workload)
        QUIET.append(sh)
    for sh in QUIET:
        said = sh.stderr() + sh.counts()
        hashes = [hashlib.sha256(m).hexdigest().encode() for m in MARKERS]
        check("quiet: no marker, nor its SHA-256, in the comparator's standard error or report (%d bytes)" % len(said),
              not any(m in said for m in MARKERS) and not any(h in said or h[:16] in said for h in hashes))
        check("quiet: the comparator wrote nothing in its report directory but shadow.counts", sorted(p.name for p in sh.rdir.iterdir()) in (["shadow.counts"], []),
              list(sh.rdir.iterdir()))
        check("quiet: after the comparator, its page file is gone", not sh.pages.exists())
        lines = [l for l in sh.stderr().split(b"\n") if l]
        check("quiet: every line the comparator says is a tag, a run's start or end, a divergence or the report",
              all(re.match(rb"^(shadow: (run \d+ (started|ended [a-z-]+|not started shadow-unloadable [a-z0-9-]+)|tee ended|shadow-[a-z-]+)|engine-divergence reason=[a-z]+ run=\d+ unit=[-0-9]+ slot=\d+ at=\d+ fp=[0-9a-f]{16} msg=. .*|shadow run=\d+ .*)$", l)
                  for l in lines), [l for l in lines][:6])


def part_refused():
    def refused(label, argv, code, tag, secs=30):
        RUNS[0] += 1
        err = WORK / ("refused%d.err" % RUNS[0])
        p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=open(err, "wb"))
        try:
            p.wait(timeout=secs)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        said = err.read_bytes()
        check("%s: status %s, said by its tag (%s)" % (label, code, tag), p.returncode == code and tag.encode() in said, (p.returncode, said[-300:]))
    d = WORK / "refdir"
    d.mkdir()
    refused("refused: no arguments", [SHADOW], 2, "shadow-usage")
    refused("refused: a port that is no port", [SHADOW, "70000", ENGINE, "5000", str(d)], 2, "shadow-usage")
    refused("refused: an unknown word", [SHADOW, "5000", ENGINE, "5001", str(d), "pagez=/tmp"], 2, "shadow-usage")
    refused("refused: a report directory that is not there", [SHADOW, str(free_port()), ENGINE, str(free_port()), str(d / "nope")], 3, "shadow-report")
    refused("refused: an engine that does not start", [SHADOW, str(free_port()), str(d / "no-engine"), str(free_port()), str(d)], 3, "shadow-engine-start")
    refused("refused: no tee to connect to", [SHADOW, str(free_port()), ENGINE, str(free_port()), str(d)], 3, "shadow-tee")
    refused("refused: a pg= that is not PORT/ROLE/DATABASE", [SHADOW, "5000", ENGINE, "5001", str(d), "pg=5432/postgres"], 2, "shadow-usage")
    refused("refused: two pg= words", [SHADOW, "5000", ENGINE, "5001", str(d), "pg=5432/a/b", "pg=5432/a/b"], 2, "shadow-usage")
    # (6dy J5e) every= and resync=
    refused("refused: an every= that is no number of seconds", [SHADOW, "5000", ENGINE, "5001", str(d), "every=x"], 2, "shadow-usage")
    refused("refused: an every= past a day", [SHADOW, "5000", ENGINE, "5001", str(d), "every=86401"], 2, "shadow-usage")
    refused("refused: two every= words", [SHADOW, "5000", ENGINE, "5001", str(d), "every=1", "every=2"], 2, "shadow-usage")
    refused("refused: a resync= that is none of none, ends, all", [SHADOW, "5000", ENGINE, "5001", str(d), "resync=maybe"], 2, "shadow-usage")
    refused("refused: two resync= words", [SHADOW, "5000", ENGINE, "5001", str(d), "resync=all", "resync=none"], 2, "shadow-usage")
    refused("refused: no PostgreSQL at pg=", [SHADOW, str(free_port()), ENGINE, str(free_port()), str(d), "pg=%d/postgres/postgres" % free_port()], 3, "shadow-pg", secs=60)
    # a stream that is not a tee: a listener that sends something else
    ls = socket.socket()
    ls.bind(("127.0.0.1", 0))
    ls.listen(1)

    def serve():
        c, _ = ls.accept()
        c.sendall(b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 64)
        time.sleep(3)
        c.close()
    threading.Thread(target=serve, daemon=True).start()
    refused("refused: a stream that is not a tee", [SHADOW, str(ls.getsockname()[1]), ENGINE, str(free_port()), str(d)], 4, "shadow-protocol")
    # a proxy that has already run a statement: no run
    px = Proxy()
    c = Client(px.port)
    c.q("create table nt (k integer primary key)")
    c.close()
    sh = Shadow(px, pg=False)
    check("refused: with no pg=, a tee whose log is not empty starts no run (shadow-not-empty)", sh.wait_started() and b"shadow-not-empty" in sh.stderr()
          and b"run 1 started" not in sh.stderr(), sh.stderr()[-300:])
    px.stop()
    sh.finish()
    check("refused: ... and the comparator ends with the tee, status 0", sh.p.returncode == 0, sh.p.returncode)


# ---------------------------------------------------------------------------------------------------- the load, and a new run after an end (6dy J5e)
LOAD_ROWS = int(os.environ.get("SHADOW_LOAD_ROWS", "100000"))


def load_setup(db):
    """What PostgreSQL holds before the proxy starts, made in it directly (6dy J5e gate 1): a table of LOAD_ROWS rows and a unique index on it (a row
    that repeats its value is refused on both sides), a table of each type the engine stores with defaults, a check, a unique column and a generated
    column, a table that references it, a serial column and an identity column whose sequences have been drawn past their rows (a row deleted, a draw
    rolled back), a `generated by default` identity column holding a value given past its counter (6es), a serial column of a table with no row whose sequence was drawn by a transaction rolled back, the markers in stored rows."""
    sql = """
create table ld_big (k integer primary key, v text, n bigint);
insert into ld_big select g, 'v' || g, g * 7 from generate_series(1, %d) g;
update ld_big set v = 'zq-marker-7341', n = 918273645 where k = 4;
create unique index ld_big_n on ld_big (n);
create table ld_typed (k integer primary key, b boolean not null default false, t timestamptz, ts timestamp, s text default 'none',
                       sm smallint, big bigint, u integer unique, c integer check (c > 0), g integer generated always as (k * 2) stored);
insert into ld_typed (k, b, t, ts, s, sm, big, u, c) values
    (1, true, '2026-01-02 03:04:05.678901+00', '2026-01-02 03:04:05', 'a', 1, 9000000000, 10, 1),
    (2, false, '2025-12-31 23:59:59+00', null, null, -2, -9000000000, 20, 2),
    (3, true, null, '1999-01-01 00:00:00', 'zq-marker-7341', 3, 918273645, null, 3);
insert into ld_typed (k, u, c) values (4, 40, 4);
create table ld_ref (k integer primary key, p integer references ld_typed(k) on delete cascade, note text);
insert into ld_ref values (1, 1, 'one'), (2, 2, 'two'), (3, 2, 'also two'), (4, null, 'none');
create table ld_ticket (id serial primary key, note text);
insert into ld_ticket (note) select 'n' || g from generate_series(1, 30) g;
delete from ld_ticket where id in (7, 30);
create table ld_ident (id bigint generated always as identity primary key, v text);
insert into ld_ident (v) values ('i1'), ('i2'), ('zq-marker-7341');
create table ld_bydef (id bigint generated by default as identity primary key, v text);
insert into ld_bydef (v) values ('d1'), ('d2');
insert into ld_bydef (id, v) values (50, 'd50');
create table ld_empty (id serial primary key, note text);
""" % LOAD_ROWS
    r = pg(sql, db)
    check("load: the database made in PostgreSQL directly", r.returncode == 0 and "ERROR" not in r.stderr, r.stderr[-300:])
    # a draw rolled back: the sequence moves past the rows
    pg("begin; insert into ld_ticket (note) values ('rolled back'); rollback;", db)
    # and a table with no row whose sequence has moved: its counter is given by the load's fill insert alone
    pg("begin; insert into ld_empty (note) values ('rolled back'); rollback;", db)


def bind_named(c, stmt, params):
    return c.run(Bind("", stmt, params), Execute(), Sync())


def part_load():
    px = Proxy(setup=load_setup)
    # through the proxy before the comparator: the log is not empty; three clients stay paired, one idle, one that prepared a statement by name, one
    # inside a transaction
    c0 = Client(px.port)
    c0.q("create table ld_pre (k integer primary key, v text)")
    c0.q("insert into ld_pre values (1, 'a')")
    c0.close()
    idle = Client(px.port)
    named = Client(px.port)
    named.run(Parse("pre_named", "select k, v from ld_pre where k = $1"), Sync())
    inside = Client(px.port)
    inside.q("begin")
    inside.q("insert into ld_pre values (2, 'b')")
    t0 = time.time()
    sh = Shadow(px, words=["every=0"])
    started = sh.wait_run(1, 300)
    took = time.time() - t0
    f = {}
    sh.wait_fields(lambda x: x.get("loads") == "1", 30)
    f = sh.fields()
    print("     load: run 1 started %.1f s after the comparator (%d rows in ld_big): %s" % (took, LOAD_ROWS, sh.counts().decode(errors="replace").splitlines()[-2:]))
    check("load: the comparator loads a database that is not empty and starts run 1 (loads=1, load-tables=8, load-ms=%s)" % f.get("load-ms"),
          started and f.get("loads") == "1" and f.get("load-tables") == "8" and f.get("in-load") == "0" and b"shadow-not-empty" not in sh.stderr(),
          (f, sh.stderr()[-400:]))
    check("load: a client paired inside a unit does not make the comparator end (no shadow-protocol)", b"shadow-protocol" not in sh.stderr(), sh.stderr()[-300:])
    # gate 1 from there: the loaded tables read and written, the history of seed 1, the gate's own workload, on the idle client (followed)
    for sql in ("select k, v, n from ld_big where k in (1, 4, %d) order by k" % (LOAD_ROWS // 2),
                "select count(*) from ld_big",
                "select k, v, n from ld_big where n = 918273645",
                "update ld_big set n = n + 1 where k <= 10",
                "select k, n from ld_big where k <= 12 order by k",
                "insert into ld_big (k, v, n) values (0, 'zq-dup', 77)",
                "select k, b, t, ts, s, sm, big, u, c, g from ld_typed order by k",
                "insert into ld_ticket (note) values ('after-1')",
                "insert into ld_ticket (note) values ('after-2')",
                "select id, note from ld_ticket order by id",
                "insert into ld_ident (v) values ('i-after')",
                "select id, v from ld_ident order by id",
                "insert into ld_bydef (v) values ('d-after')",
                "insert into ld_bydef (id, v) values (60, 'd60')",
                "select id, v from ld_bydef order by id",
                "insert into ld_empty (note) values ('first')",
                "select id, note from ld_empty order by id",
                "insert into ld_typed (k, u, c) values (5, 50, 5)",
                "select k, b, s, g from ld_typed where k = 5",
                "delete from ld_typed where k = 2",
                "select k, p, note from ld_ref order by k",
                "select k, v from ld_pre order by k"):
        idle.q(sql)
    # (the history and the gate's own workload on a client of their own, paired after the comparator: the workload prepares a statement by name, and
    # a client that did is unseen in the runs after, 6dy J5e)
    wk = Client(px.port)
    send_history(wk, history(SEEDS[0]))
    own_workload(wk)
    wk.close()
    check("load: the comparator sees the followed clients' units end", sh.wait_fields(lambda x: int(x.get("seen", "0")) >= idle.units + wk.units, 120),
          sh.fields())
    f = sh.fields()
    print("     load, gate 1 from there: %s" % sh.counts().decode(errors="replace").splitlines()[:4])
    check("load: gate 1 from the load: divergent=0, the run not ended, every unit alone, statements agreed (%s)" % f.get("agreed"),
          f.get("divergent") == "0" and f.get("runs-ended") == "-" and f.get("crossed") == "0" and int(f.get("agreed", "0")) > 100, (f, sh.stderr()[-400:]))
    images_agreed("load", f)
    # the client that prepared by name before the comparator: unseen, its unit not compared
    a1 = int(f.get("agreed", "0"))
    bind_named(named, "pre_named", ["1"])
    check("load: a client that prepared by name before the comparator is unseen: its unit counted unseen, not compared",
          sh.wait_fields(lambda x: int(x.get("unseen", "0")) >= 1) and sh.fields().get("agreed") == str(a1) and sh.fields().get("divergent") == "0", sh.fields())
    # the client inside a transaction commits its write: the run ends shadow-unseen-write, and a new one starts by a load
    inside.q("commit")
    check("load: an unseen client's write ends the run shadow-unseen-write", wait_for(lambda: b"run 1 ended shadow-unseen-write" in sh.stderr(), 30), sh.stderr()[-300:])
    check("load: with every=0 a new run starts by a second load", sh.wait_run(2, 300) and sh.wait_fields(lambda x: x.get("loads") == "2"), (sh.fields(), sh.stderr()[-300:]))
    a2 = int(sh.fields().get("agreed", "0"))
    idle.q("select k, v from ld_pre order by k")
    idle.q("select id, note from ld_ticket order by id")
    check("load: run 2 compares the followed client's statements, and agrees",
          sh.wait_fields(lambda x: int(x.get("agreed", "0")) >= a2 + 2) and sh.fields().get("divergent") == "0", sh.fields())
    named.q("insert into ld_pre values (3, 'c')")
    check("load: the unseen client's write ends run 2 too, and run 3 starts", wait_for(lambda: b"run 2 ended shadow-unseen-write" in sh.stderr(), 30)
          and sh.wait_run(3, 300), sh.stderr()[-300:])
    # a client paired in run 3 prepares a statement by name and uses it there (compared); the next run's engine has not got it, so the client is
    # unseen in run 4
    prep = Client(px.port)
    prep.run(Parse("ld_named", "select k, v from ld_pre where k = $1"), Sync())
    bind_named(prep, "ld_named", ["1"])
    # a unit across a run's start: the idle client's transaction is open when a refused write of another client ends run 3
    late = Client(px.port)
    idle.q("begin")
    idle.q("insert into ld_pre values (10, 'x')")
    late.q("update ld_pre set v = initcap(v) where k = 1")
    check("load: a write the engine refuses ends run 3", wait_for(lambda: b"run 3 ended engine-refused-write" in sh.stderr(), 30), sh.stderr()[-300:])
    time.sleep(1.5)
    check("load: the new run waits for the unit open across its start (no run 4 before it ends)", b"run 4 started" not in sh.stderr(), sh.stderr()[-300:])
    # meanwhile a held client's unit begins and ends while the run is asked for: in the load too
    late.q("insert into ld_pre values (11, 'y')")
    idle.q("commit")
    check("load: run 4 starts once it ended, both units counted in the load (in-load=2)", sh.wait_run(4, 300)
          and sh.wait_fields(lambda x: x.get("in-load") == "2"), (sh.fields(), sh.stderr()[-300:]))
    a4 = int(sh.fields().get("agreed", "0"))
    idle.q("select k, v from ld_pre order by k")
    late.q("select k, v from ld_pre where k >= 2 order by k")
    check("load: run 4 agrees", sh.wait_fields(lambda x: int(x.get("agreed", "0")) >= a4 + 2) and sh.fields().get("divergent") == "0", sh.fields())
    f4 = sh.fields()
    bind_named(prep, "ld_named", ["1"])
    check("load: a client that prepared by name in run 3 is unseen in run 4: its unit counted unseen, not given to the engine",
          sh.wait_fields(lambda x: int(x.get("unseen", "0")) == int(f4.get("unseen", "0")) + 1) and sh.fields().get("agreed") == f4.get("agreed")
          and sh.fields().get("engine-refused") == f4.get("engine-refused") and sh.fields().get("divergent") == "0", (f4, sh.fields()))
    for c in (idle, named, inside, late, prep):
        c.close()
    sh.wait_ended(0, 60)
    px.stop()
    code = sh.finish()
    f = sh.fields()
    print("     load, the end: %s" % sh.counts().decode(errors="replace").splitlines())
    check("load: the comparator ends with the tee, status 0, its page file gone; runs=4, loads=4, nothing divergent",
          code == 0 and not sh.pages.exists() and f.get("runs") == "4" and f.get("loads") == "4" and f.get("divergent") == "0", (code, f))
    QUIET.append(sh)


SEQ_SQL = """
create table sq_ticket (id serial primary key, note text);
insert into sq_ticket (note) select 'n' || g from generate_series(1, 20) g;
delete from sq_ticket where id = 20;
"""


def seq_setup(db):
    r = pg(SEQ_SQL + "create table ld_big (k integer primary key, v text, n bigint); insert into ld_big select g, 'v' || g, g from generate_series(1, %d) g;"
           % LOAD_ROWS, db)
    check("sequence: the database made in PostgreSQL directly", r.returncode == 0 and "ERROR" not in r.stderr, r.stderr[-300:])


def comparator_query(db, like):
    """The comparator's PostgreSQL connection (its role `postgres`, its database): the text of its query if it is like `like`, and its wait."""
    out = pg("select coalesce(wait_event_type, '-') || '|' || left(query, 60) from pg_stat_activity where datname = '%s' and pid <> pg_backend_pid() "
             "and query like '%s' and state <> 'idle'" % (db, like)).stdout.split("\n")
    return [x for x in out if x]


def part_sequence():
    # (a) drawn during the load: while the comparator copies ld_big, a client draws through the proxy
    px = Proxy(setup=seq_setup)
    sh = Shadow(px)
    c = Client(px.port)
    seen = wait_for(lambda: comparator_query(px.db, "fetch%") or b"run 1 started" in sh.stderr(), 120)
    during = b"run 1 started" not in sh.stderr() and bool(comparator_query(px.db, "fetch%"))
    before_start = False
    for i in range(20):
        c.q("insert into sq_ticket (note) values ('during-%d')" % i)
        if i == 0:
            before_start = b"run 1 started" not in sh.stderr()
    check("sequence, during the load: the client drew while the comparator copied rows (the first draw before the run started)",
          seen and during and before_start, (during, before_start, sh.stderr()[-200:]))
    check("sequence, during the load: the run starts", sh.wait_run(1, 300), sh.stderr()[-300:])
    for i in range(5):
        c.q("insert into sq_ticket (note) values ('after-%d')" % i)
    c.q("select id, note from sq_ticket order by id")
    c.close()
    sh.wait_ended(c.units)
    px.stop()
    sh.finish()
    f = sh.fields()
    print("     sequence, during the load: %s" % sh.counts().decode(errors="replace").splitlines()[:4])
    check("sequence, during the load: divergent=0, the run not ended, the draws compared (agreed=%s)" % f.get("agreed"),
          f.get("divergent") == "0" and f.get("runs-ended") == "-" and int(f.get("agreed", "0")) >= 25, (f, sh.stderr()[-300:]))
    images_agreed("sequence, during the load", f)
    QUIET.append(sh)
    # (b) drawn while the snapshot is taken: the comparator waits on a lock the test holds on cdb.mark, its snapshot taken; a value is drawn in
    # PostgreSQL directly; the lock let go
    px = Proxy(setup=lambda db: pg(SEQ_SQL, db))
    lock = subprocess.Popen(["psql", "-q", "-At", "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", "-d", px.db], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    PROCS.append(lock)
    lock.stdin.write("begin; lock table cdb.mark in access exclusive mode; select 'locked';\n")
    lock.stdin.flush()
    check("sequence, while the snapshot is taken: the test holds cdb.mark", lock.stdout.readline().strip() == "locked")
    sh = Shadow(px)
    waiting = wait_for(lambda: any(x.startswith("Lock|") for x in comparator_query(px.db, "%cdb.mark%")), 60)
    drawn = pg("select nextval('sq_ticket_id_seq')", px.db).stdout.strip()
    lock.stdin.write("commit;\n")
    lock.stdin.flush()
    lock.stdin.close()
    lock.wait()
    check("sequence, while the snapshot is taken: the comparator waited on the lock, a value drawn meanwhile (%s)" % drawn, waiting and drawn == "21",
          (waiting, drawn))
    check("sequence, while the snapshot is taken: the run starts, its load tried again (load-retries=1)", sh.wait_run(1, 120)
          and sh.wait_fields(lambda x: x.get("load-retries") == "1", 30), (sh.fields(), sh.stderr()[-300:]))
    c = Client(px.port)
    c.q("insert into sq_ticket (note) values ('after-the-draw')")
    got = c.q("select id, note from sq_ticket where note = 'after-the-draw'")
    c.close()
    sh.wait_ended(c.units)
    px.stop()
    sh.finish()
    f = sh.fields()
    rows = [b for t, b in got if t == "D"]
    check("sequence, while the snapshot is taken: the insert drew one past the value drawn (22), on both sides: divergent=0, images agreed",
          rows and rows[0][6:8] == b"22" and f.get("divergent") == "0" and f.get("runs-ended") == "-", (rows, f, sh.stderr()[-300:]))
    images_agreed("sequence, while the snapshot is taken", f)
    # (c) committed before the snapshot, read after the load: the comparator waits on its first read of the sequences (S1) while the test holds a
    # sequence altered in a transaction left open; meanwhile a followed client paired before, a client paired then, and an unseen client (it
    # prepared by name before the comparator) each insert; the lock let go: their commits are in the load (their `C`s at most its `ord`), so the
    # followed ones' units are counted in-load and not replayed, and the unseen one's write does not end the run
    px = Proxy(setup=lambda db: pg(SEQ_SQL + "create sequence sq_hold;", db))
    early = Client(px.port)
    unseen = Client(px.port)
    unseen.run(Parse("sq_named", "select id, note from sq_ticket where id = $1"), Sync())
    lock = subprocess.Popen(["psql", "-q", "-At", "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", "-d", px.db], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    PROCS.append(lock)
    lock.stdin.write("begin; alter sequence sq_hold increment by 1; select 'locked';\n")
    lock.stdin.flush()
    check("sequence, committed before the snapshot: the test holds sq_hold", lock.stdout.readline().strip() == "locked")
    sh = Shadow(px)
    waiting = wait_for(lambda: any(x.startswith("Lock|") for x in comparator_query(px.db, "%pg_sequence_last_value%")), 60)
    early.q("insert into sq_ticket (note) values ('early')")
    late = Client(px.port)
    late.q("insert into sq_ticket (note) values ('late')")
    unseen.q("insert into sq_ticket (note) values ('unseen')")
    still = b"run 1 started" not in sh.stderr()
    lock.stdin.write("commit;\n")
    lock.stdin.flush()
    lock.stdin.close()
    lock.wait()
    check("sequence, committed before the snapshot: the comparator waited on S1 while three clients inserted", waiting and still, (waiting, still))
    check("sequence, committed before the snapshot: the run starts, the two followed units counted in-load (in-load=2)", sh.wait_run(1, 120)
          and sh.wait_fields(lambda x: x.get("in-load") == "2", 30), (sh.fields(), sh.stderr()[-300:]))
    a0 = int(sh.fields().get("agreed", "0"))
    early.q("insert into sq_ticket (note) values ('after')")
    early.q("select id, note from sq_ticket order by id")
    early.close()
    late.close()
    unseen.close()
    sh.wait_ended(early.units + late.units)
    px.stop()
    sh.finish()
    f = sh.fields()
    check("sequence, committed before the snapshot: not replayed, the unseen write in the load, the run not ended; then 2 statements agreed",
          f.get("divergent") == "0" and f.get("runs-ended") == "-" and f.get("agreed") == str(a0 + 2) and b"shadow-unseen-write" not in sh.stderr(),
          (f, sh.stderr()[-300:]))
    images_agreed("sequence, committed before the snapshot", f)
    QUIET.append(sh)


def part_unloadable():
    # a table the engine refuses: the run does not start; dropped in PostgreSQL directly, the next try starts it
    px = Proxy(setup=lambda db: pg("create table ul_dp (k integer primary key, d double precision); insert into ul_dp values (1, 1.5);", db))
    sh = Shadow(px, words=["every=0"])
    said = wait_for(lambda: b"run 1 not started shadow-unloadable unknown-type" in sh.stderr(), 60)
    check("unloadable: a table of a type the engine refuses: run 1 not started shadow-unloadable unknown-type", said and b"run 1 started" not in sh.stderr(),
          sh.stderr()[-300:])
    check("unloadable: counted, no run started", sh.wait_fields(lambda x: int(x.get("unloadable", "0")) >= 1 and x.get("runs") == "0", 30), sh.fields())
    pg("drop table ul_dp", px.db)
    check("unloadable: the table dropped in PostgreSQL, the next try starts run 1", sh.wait_run(1, 60), sh.stderr()[-300:])
    c = Client(px.port)
    c.q("create table ul_ok (k integer primary key, v text)")
    c.q("insert into ul_ok values (1, 'zq-marker-7341')")
    c.q("select k, v from ul_ok")
    c.close()
    sh.wait_ended(c.units)
    px.stop()
    code = sh.finish()
    f = sh.fields()
    check("unloadable: run 1 then agrees, and the comparator ends with its page file gone", code == 0 and not sh.pages.exists() and f.get("divergent") == "0"
          and int(f.get("agreed", "0")) >= 3, (code, f))
    QUIET.append(sh)
    # a table of 65 columns (past the 64 values of a Bind, and the engine's own 64 columns, measured): load-too-wide; with the default every=, no
    # second try within seconds
    cols = ", ".join("c%d integer" % i for i in range(64))
    px = Proxy(setup=lambda db: pg("create table ul_wide (k integer primary key, %s)" % cols, db))
    sh = Shadow(px)
    said = wait_for(lambda: b"run 1 not started shadow-unloadable load-too-wide" in sh.stderr(), 60)
    time.sleep(3)
    check("unloadable: a table of 65 columns: shadow-unloadable load-too-wide, tried once in the default every=", said
          and sh.stderr().count(b"not started") == 1, sh.stderr()[-300:])
    px.stop()
    sh.finish()
    QUIET.append(sh)
    # a default that reads the clock at each call: no record carries it (6ea; `default now()` is loaded since, part `default`)
    px = Proxy(setup=lambda db: pg("create table ul_now (k integer primary key, t timestamptz default clock_timestamp())", db))
    sh = Shadow(px)
    check("unloadable: a column whose default is clock_timestamp(): shadow-unloadable load-default",
          wait_for(lambda: b"run 1 not started shadow-unloadable load-default" in sh.stderr(), 60), sh.stderr()[-300:])
    px.stop()
    sh.finish()
    # the engine's call, on an engine's server of its own
    port = free_port()
    page = WORK / ("load%d.pages" % port)
    p = subprocess.Popen([ENGINE, str(page), str(port), "places=4", "shadow"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    PROCS.append(p)
    try:
        check("unloadable: an engine started shadow listens", wait_for(lambda: _open(port), 20))
        e = EngineClient(port)
        e.q("create table lt (id serial primary key, v text)")
        a = e.q("select cancho_shadow_load(42)")
        check("unloadable: cancho_shadow_load is answered, one row, SELECT 1", [t for t, _ in a] == ["T", "D", "C", "Z"], a)
        ins = e.q("insert into lt (id, v) values (7, 'a'), (3, 'b')")
        zero = e.q("insert into lt (id) select 1 where false")
        check("unloadable: in a load, values given to a serial column are stored as given", [b for t, b in ins if t == "C"] == [b"INSERT 0 2\0"]
              and [b for t, b in zero if t == "C"] == [b"INSERT 0 0\0"], (ins, zero))
        e.q("select cancho_shadow_load(0)")
        refused = e.q("insert into lt (id, v) values (8, 'c')")
        check("unloadable: after the load a value given is refused as before", any(t == "E" and b"engine-unsupported" in b for t, b in refused), refused)
        e.q("insert into lt (v) values ('d')")
        rows = [b for t, b in e.q("select id, v from lt order by id") if t == "D"]
        check("unloadable: the next insert draws the counter the load set (42)", len(rows) == 3 and rows[0].startswith(b"\0\2\0\0\0\x013")
              and rows[1].startswith(b"\0\2\0\0\0\x017") and rows[2].startswith(b"\0\2\0\0\0\x0242"), rows)
        e.close()
    finally:
        p.kill()
        p.wait()
        if page.exists():
            page.unlink()
    port = free_port()
    page = WORK / ("loadn%d.pages" % port)
    p = subprocess.Popen([ENGINE, str(page), str(port), "places=4"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    PROCS.append(p)
    try:
        wait_for(lambda: _open(port), 20)
        e = EngineClient(port)
        a = e.q("select cancho_shadow_load(1)")
        e.close()
        check("unloadable: an engine not started shadow refuses the call engine-unsupported",
              any(t == "E" and b"C0A000" in b and b"engine-unsupported" in b for t, b in a), a)
    finally:
        p.kill()
        p.wait()
        if page.exists():
            page.unlink()


def again_workload(c, c2, wait_run):
    """3 with runs that end and start again (6dy J5e gate 4): three writes the engine refuses (`initcap`), each the end of a run; a second client's
    transaction open across the first end; now(); the markers."""
    for sql in ("create table ag (k integer primary key, v text, n integer, t timestamptz)",
                "insert into ag (k, v, n) values (1, 'zq-marker-7341', 918273645)",
                "insert into ag (k, v, n, t) values (2, 'clock', 2, now())",
                "select k, t <= now() from ag where k = 2"):
        c.q(sql)
    c2.q("begin")
    c2.q("insert into ag (k, v, n) values (100, 'open', 100)")
    c.q("update ag set v = initcap(v) where k = 1")
    c.q("select k, v, n from ag order by k")
    c2.q("commit")
    wait_run(2)
    c.q("select k, v, n from ag order by k")
    c.ext("insert into ag (k, v, n) values ($1, $2, 3)", ["3", "zq-marker-7341"])
    c.q("update ag set v = initcap(v) where k = 3")
    wait_run(3)
    c.q("select k, v, n from ag order by k")
    c.q("insert into ag (k, v, n, t) values (4, 'four', 4, now())")
    c.q("update ag set v = initcap(v) where k = 4")
    wait_run(4)
    c.q("select k, v, n from ag order by k")
    c.q("insert into ag (k, v, n) values (5, 'five', 5)")
    c.q("select k, v, n from ag where k >= 4 order by k")


def part_again():
    def once(words=None, engine=ENGINE, runs=0):
        if words is None:
            px = Proxy(shadow=False)
            sh = None
        else:
            px = Proxy()
            sh = Shadow(px, engine, words=words)
            sh.wait_started()
        c, c2 = Client(px.port), Client(px.port)

        def wait_run(n):
            if sh is not None and n <= runs:
                check("again %s: run %d starts" % (" ".join(words), n), sh.wait_run(n, 120), sh.stderr()[-300:])
        again_workload(c, c2, wait_run)
        c.close()
        c2.close()
        if sh is not None:
            sh.wait_ended(c.units + c2.units, 120)
            time.sleep(1.5)
        px.stop()
        if sh is not None:
            sh.finish()
        return c, c2, sh
    b1, b2, _ = once()
    c, c2, sh = once(["every=0"], runs=4)
    check("again: what both clients receive is the same with runs that end and start again (%d, %d bytes)" % (len(b1.got), len(b2.got)),
          blanked(c.got) == blanked(b1.got) and blanked(c2.got) == blanked(b2.got), (len(c.got), len(b1.got)))
    f = sh.fields()
    print("     again: %s" % sh.counts().decode(errors="replace").splitlines())
    check("again: four runs, four loads, three ended engine-refused-write, nothing divergent, statements agreed after the ends (agreed=%s)" % f.get("agreed"),
          f.get("runs") == "4" and f.get("loads") == "4" and sh.stderr().count(b"ended engine-refused-write") == 3 and f.get("divergent") == "0"
          and int(f.get("agreed", "0")) >= 8 and int(f.get("in-load", "0")) >= 1, (f, sh.stderr()[-500:]))
    QUIET.append(sh)
    c, c2, sh = once(["every=0", "resync=none"])
    check("again, resync=none: one run, ended", sh.fields().get("runs") == "1" and b"run 2 started" not in sh.stderr(), (sh.fields(), sh.stderr()[-300:]))
    c, c2, sh = once([])
    check("again, the default every=: one run in the test's time", sh.fields().get("runs") == "1" and b"run 2 started" not in sh.stderr(),
          (sh.fields(), sh.stderr()[-300:]))
    # a divergence: no new run by default (Q1), one with resync=all
    adv = [a for a in adversaries() if a[1] == "rows"][0]

    def diverge(words):
        px = Proxy()
        sh = Shadow(px, adv[2], words=words)
        sh.wait_started()
        c = Client(px.port)
        c.q("create table av (k integer primary key, n integer)")
        c.q("insert into av values (1, 7)")
        c.q("select k, n from av")
        wait_for(lambda: b"run 1 ended engine-divergence" in sh.stderr(), 30)
        return px, sh, c
    px, sh, c = diverge(["every=0"])
    time.sleep(2)
    check("again, a divergence: the run ends and no new run starts (Q1)", b"run 1 ended engine-divergence" in sh.stderr() and b"run 2 started" not in sh.stderr(),
          sh.stderr()[-300:])
    c.close()
    px.stop()
    sh.finish()
    px, sh, c = diverge(["every=0", "resync=all"])
    check("again, a divergence with resync=all: run 2 starts", sh.wait_run(2, 60), sh.stderr()[-300:])
    c.close()
    px.stop()
    sh.finish()



# ---------------------------------------------------------------------------------------------------- 6ea: a column whose default reads the clock
DEFAULT_SQL = """
create table df_ev (k integer primary key, at timestamptz not null default now(), note text);
create table df_mix (k integer primary key, a timestamptz default current_timestamp, b timestamp default localtimestamp,
                     c timestamptz default transaction_timestamp(), d timestamp default now(), e timestamptz default localtimestamp, v integer);
insert into df_ev (k, note) values (1, 'zq-marker-7341'), (2, 'b');
insert into df_mix (k, v) values (1, 918273645);
"""


def default_workload(c):
    """Inserts that leave clock-default columns out, their rows read back in full (6ea gate 1): single statements, several rows, a transaction of
    several statements with a read inside it, a Query of two, the extended protocol. (The proxy refuses `returning`, `on conflict` and `insert ...
    select`, `returning`, `on-conflict`, `insert-select`, measured: 6ea, corrected in place.)"""
    for sql in ("insert into df_ev (k, note) values (10, 'a')",
                "insert into df_ev (k, note) values (11, 'b'), (12, 'zq-marker-7341')",
                "select k, at, note from df_ev order by k",
                "insert into df_mix (k, v) values (10, 1)",
                "select k, a, b, c, d, e, v from df_mix order by k",
                "begin", "insert into df_ev (k, note) values (14, 't1')", "insert into df_mix (k, v) values (12, 3)",
                "select k, at from df_ev where k >= 10 order by k", "select k, a, b, c, d, e from df_mix where k = 12", "commit",
                "insert into df_ev (k, note) values (15, 'q1'); insert into df_mix (k, v) values (15, 15)",
                "select k, a, b, c, d, e, v from df_mix order by k"):
        c.q(sql)
    c.ext("insert into df_ev (k, note) values ($1, $2)", ["17", "ext"])
    c.q("select k, at, note from df_ev where k >= 14 order by k")


def default_crowd(port, i):
    """One of three clients at once (6ea gate 1): its own keys, single inserts and transactions that leave the clock columns out."""
    c = Client(port)
    try:
        for j in range(4):
            k = 100 * (i + 1) + j
            c.q("insert into df_ev (k, note) values (%d, 'c%d')" % (k, i))
            c.q("begin")
            c.q("insert into df_mix (k, v) values (%d, %d)" % (k, j))
            c.q("insert into df_ev (k, note) values (%d, 't%d')" % (k + 50, i))
            c.q("commit")
    finally:
        c.close()
    return c.units


def part_default():
    # a load of tables with each clock default the engine is given as now(), then inserts that rely on them, one client and then three at once
    px = Proxy(setup=lambda db: check("default: the database made in PostgreSQL directly", pg(DEFAULT_SQL, db).returncode == 0))
    sh = Shadow(px)
    started = sh.wait_run(1, 60)
    check("default: tables whose defaults are now(), CURRENT_TIMESTAMP, transaction_timestamp() and LOCALTIMESTAMP load (run 1 started, load-tables=2)",
          started and sh.wait_fields(lambda x: x.get("load-tables") == "2", 30), (sh.fields(), sh.stderr()[-300:]))
    c = Client(px.port)
    default_workload(c)
    c.close()
    units = c.units
    out = []
    ts = [threading.Thread(target=lambda i=i: out.append(default_crowd(px.port, i))) for i in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    units += sum(out)
    r = Client(px.port)
    for sql in ("select k, at, note from df_ev order by k", "select k, a, b, c, d, e, v from df_mix order by k"):
        r.q(sql)
    r.close()
    units += r.units
    check("default: the comparator sees every unit end (%d)" % units, len(out) == 3 and sh.wait_ended(units), sh.fields())
    px.stop()
    code = sh.finish()
    f = sh.fields()
    wrote = len(marks(px.db))
    print("     default: %s" % sh.counts().decode(errors="replace").splitlines()[:6])
    check("default: divergent=0, the run not ended, the clock given to every unit that wrote (clocks=%s, %d wrote), statements agreed, alone (%s) and "
          "crossed (%s), none differed" % (f.get("clocks"), wrote, f.get("agreed"), f.get("crossed-agreed")), code == 0 and f.get("divergent") == "0"
          and f.get("runs-ended") == "-" and f.get("runs") == "1" and int(f.get("clocks", "0")) >= wrote >= 30 and int(f.get("agreed", "0")) >= 10
          and int(f.get("agreed", "0")) + int(f.get("crossed-agreed", "0")) >= 70 and int(f.get("crossed-agreed", "0")) >= 1 and f.get("crossed-differed") == "0" and f.get("not-compared") == "0", (code, f, sh.stderr()[-400:]))
    images_agreed("default", f, wrote)
    bad = pg("select (select count(*) from df_ev where at < now() - interval '1 hour' or at > now()) + (select count(*) from df_mix where a is null "
             "or b is null or c is null or d is null or e is null or a < now() - interval '1 hour' or a > now())", px.db)
    check("default: PostgreSQL's stored defaults are of the run's time", bad.stdout.strip() == "0", (bad.stdout, bad.stderr[-200:]))
    QUIET.append(sh)
    # the defaults that cannot agree: each alone in the database a comparator is attached to, in turn: shadow-unloadable load-default
    px = Proxy()
    for i, (ty, dx) in enumerate([("timestamptz", "statement_timestamp()"), ("timestamptz", "clock_timestamp()"), ("text", "gen_random_uuid()::text"),
                                  ("integer", "(random() * 10)::integer"), ("date", "current_date"), ("date", "now()"),
                                  ("timestamptz", "current_timestamp(3)"), ("timestamptz", "now() + interval '1 day'"), ("text", "lower('AB')"),
                                  ("integer", "(1 + 2)")]):
        r = pg("create table df_no%d (k integer primary key, x %s default %s)" % (i, ty, dx), px.db)
        sh = Shadow(px)
        said = wait_for(lambda: b"run 1 not started shadow-unloadable load-default" in sh.stderr() or b"run 1 started" in sh.stderr(), 60)
        check("default: a %s column whose default is %s: shadow-unloadable load-default" % (ty, dx), r.returncode == 0 and said
              and b"run 1 not started shadow-unloadable load-default" in sh.stderr(), (r.stderr[-200:], sh.stderr()[-300:]))
        sh.p.kill()
        sh.finish()
        pg("drop table df_no%d" % i, px.db)
        QUIET.append(sh)
    sh = Shadow(px)
    check("default: with those tables dropped, run 1 starts", sh.wait_run(1, 60), sh.stderr()[-300:])
    px.stop()
    sh.finish()



def part_calls():
    """6dy J5f: what the suites showed the comparator did not do. The proxy's own calls (an erase given, a fork counted, a merge ending the run); a
    load that gives way to a session waiting on its lock; a snapshot's place that is this log's when `cdb.mark` holds another's; the unnamed
    statement a unit parsed before the run started."""
    # the calls
    px = Proxy()
    sh = Shadow(px, words=["every=0", "resync=all"])
    sh.wait_started()
    c = Client(px.port)
    for sql in ("create table ce (k text primary key, v integer)", "insert into ce values ('a', 1), ('b', 2)", "select cancho_erase('ce', '[\"a\"]')",
                "select k, v from ce order by k", "select cancho_fork('ce_side')", "insert into ce values ('c', 3)", "select k, v from ce order by k"):
        c.q(sql)
    side = Client(px.port, "ce_side")
    side.q("insert into ce values ('d', 4)")
    side.close()
    merged = c.q("select cancho_merge('ce_side')")
    check("calls: the merge is answered through the proxy", any(m[0] == "C" for m in merged), merged)
    ran2 = sh.wait_run(2, 60)
    c.q("select k, v from ce order by k")
    c.close()
    sh.wait_ended(c.units, 60)
    time.sleep(1.5)
    px.stop()
    sh.finish()
    f = sh.fields()
    print("     calls: %s" % sh.counts().decode(errors="replace").splitlines()[:2])
    check("calls: the erase, the fork and the merge counted `call`, none compared, nothing divergent", f.get("call") == "3" and f.get("divergent") == "0", (f, sh.stderr()[-400:]))
    check("calls: the erase given to the engine (the rows read after it agreed), the merge's commit ends run 1 `shadow-merge`, and run 2's load agrees",
          int(f.get("agreed", "0")) >= 5 and b"run 1 ended shadow-merge" in sh.stderr() and ran2, (f, sh.stderr()[-400:]))
    # a load that gives way: a table of 200,000 rows, a session that takes its lock while the comparator reads it
    def big(db):
        pg("create table lk (k integer primary key, v text); insert into lk select g, 'v' || g from generate_series(1, 200000) g", db)
    px = Proxy(setup=big)
    sh = Shadow(px, words=["every=1"])
    reading = wait_for(lambda: "fetch 100 from cdb_shadow_load" in pg("select query from pg_stat_activity where datname = '%s'" % px.db).stdout, 60)
    t0 = time.time()
    r = subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", "-d", px.db, "-v", "ON_ERROR_STOP=1", "-c", "set lock_timeout = '3s'",
                        "-c", "begin", "-c", "lock table lk in access exclusive mode", "-c", "commit"], capture_output=True, text=True)
    took = time.time() - t0
    check("load-lock: a session that waits on the load's lock has it in under 3 s (%.2f s)" % took, reading and r.returncode == 0, (reading, r.stderr[-300:]))
    ran = sh.wait_run(1, 120)
    check("load-lock: the run is not started, `load-lock`, and run 1 starts at the next try", b"not started shadow-unloadable load-lock" in sh.stderr() and ran,
          sh.stderr()[-400:])
    px.stop()
    sh.finish()
    # another log's commits in cdb.mark: a proxy with a log of its own made six, then a proxy with a fresh log on the same database
    first = Proxy(shadow=False)
    c = Client(first.port)
    c.q("create table cm (k integer primary key, v text)")
    for k in range(6):
        c.q("insert into cm values (%d, 'first')" % k)
    c.close()
    first.stop()
    px = Proxy(db=first.db)
    sh = Shadow(px, words=["every=0"])
    sh.wait_started()
    c = Client(px.port)
    for sql in ("insert into cm values (10, 'second')", "insert into cm values (11, 'second')", "select k, v from cm order by k"):
        c.q(sql)
    c.close()
    sh.wait_ended(c.units, 60)
    time.sleep(1.5)
    px.stop()
    sh.finish()
    f = sh.fields()
    check("marks: on a database another log wrote to, a fresh log's first commits are replayed and the rows after them agree (agreed=%s)" % f.get("agreed"),
          f.get("divergent") == "0" and f.get("in-load") == "0" and int(f.get("agreed", "0")) >= 3, (f, sh.stderr()[-400:]))
    # the unnamed statement a unit parsed before the run started, bound in the next run's first unit
    px = Proxy()
    sh = Shadow(px, words=["every=0", "resync=all"])
    sh.wait_started()
    c, c2 = Client(px.port), Client(px.port)
    c.q("create table cu (k integer primary key, v text)")
    c.q("insert into cu values (1, 'one')")
    c.run(Parse("", "select v from cu where k = $1::integer"), Describe(b"S"), Sync())
    c2.q("update cu set v = initcap(v) where k = 1")
    ran2 = sh.wait_run(2, 60)
    bound = c.run(Bind("", "", ["1"]), Execute(), Sync())
    # a unit that parses one, and then one that binds it again: given, as the run's engine has it
    c.ext("select v from cu where k = $1::integer", ["1"])
    c.run(Bind("", "", ["1"]), Describe(b"P"), Execute(), Sync())
    went_on = b"run 2 ended" not in sh.stderr()
    # an insert parsed before a run and bound in it: a write the engine was not given ends the run
    c.run(Parse("", "insert into cu values ($1::integer, 'two')"), Describe(b"S"), Sync())
    c2.q("update cu set v = initcap(v) where k = 1")
    ran3 = sh.wait_run(3, 60)
    c.run(Bind("", "", ["2"]), Execute(), Sync())
    c.close()
    c2.close()
    sh.wait_ended(c.units + c2.units, 60)
    time.sleep(1.5)
    px.stop()
    sh.finish()
    f = sh.fields()
    check("unnamed: a unit that binds a statement parsed before the run is not given (unseen=%s), nothing divergent, the units after it agreed" % f.get("unseen"),
          ran2 and any(m[0] == "D" for m in bound) and went_on and f.get("divergent") == "0" and f.get("unseen") == "2" and int(f.get("agreed", "0")) >= 2,
          (f, sh.stderr()[-400:]))
    check("unnamed: an insert so bound ends the run, `shadow-unseen-write`", ran3 and b"run 3 ended shadow-unseen-write" in sh.stderr(), sh.stderr()[-400:])


SUITES = (("proxy", "build/verify build/verify-go"), ("ext", "build/verify"), ("erase", "build/verify build/verify-go"), ("fork", "build/verify build/verify-go"),
          ("merge", "build/verify build/verify-go"), ("asof", "build/verify build/verify-go"), ("l3a", None), ("drivers", "build/verify"))
SUMMED = ("units", "crossed", "statements", "compared", "agreed", "divergent", "engine-refused", "proxy-answered", "not-compared", "call", "images-compared",
          "images-agreed", "images-gone", "runs", "loads", "unloadable", "in-load", "unseen")


def part_suites():
    """6dy J5f, gate 5's first run: the eight end-to-end suites, each with a comparator on every proxy it starts ($SHADOW_SUITE, tools/pgtee.py) and a
    database of its own. Each suite passes as without one; every comparator ends 0, or 3 having said `shadow-tee` alone (a proxy the suite starts
    to see it refused, which never opens its tee); no divergence but the description of a parameter with no type (the engine's, open, 6da). Not
    among the default parts: it takes minutes."""
    built = Path(PROXY).resolve().parent
    for suite, verifiers in SUITES:
        where = WORK / ("suite-" + suite)
        where.mkdir()
        db = "%s_sui_%s" % (BASE, suite)
        pg("drop database if exists %s with (force)" % db)
        DBS.append(db)
        env = dict(os.environ, SHADOW_SUITE=str(where), E2E_DB=db, PG_E2E_PORT=str(PG_PORT), SHADOW_BIN=str(Path(SHADOW).resolve()), SHADOW_ENGINE=str(Path(ENGINE).resolve()))
        if verifiers:
            env["E2E_VERIFIERS"] = " ".join(str(built / Path(v).name) for v in verifiers.split())
        argv = [sys.executable, str(ROOT_DIR / "tests" / ("%s_e2e.py" % suite)), str(Path(PROXY).resolve())]
        if suite == "l3a":
            argv += ["%s %s" % (sys.executable, ROOT_DIR / "tools" / "l3a.py"), str(built / "l3averify")]
        t0 = time.time()
        r = subprocess.run(argv, capture_output=True, text=True, cwd=ROOT_DIR, env=env, timeout=1800)
        secs = time.time() - t0
        said = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
        check("suites, %s: passes with a comparator on each of its proxies" % suite, r.returncode == 0, "\n".join(said[:5] + [(r.stdout + r.stderr)[-600:]]))
        sums = dict((k, 0) for k in SUMMED)
        tags, ends, divergences, bad = {}, {}, [], []
        subs = sorted(where.iterdir())
        for sub in subs:
            err = (sub / "shadow.err").read_bytes().decode(errors="replace")
            status = (sub / "status").read_text().strip() if (sub / "status").exists() else "-"
            if not (status == "0" or status == "3" and err.strip() == "shadow: shadow-tee"):
                bad.append((sub.name, status, err[-200:]))
            for line in err.splitlines():
                m = re.match(r"shadow: run \d+ (ended [a-z-]+|not started [a-z-]+ [a-z0-9-]+)$", line)
                if m:
                    ends[m.group(1)] = ends.get(m.group(1), 0) + 1
                if line.startswith("engine-divergence "):
                    divergences.append(line)
            counts = (sub / "report" / "shadow.counts").read_text() if (sub / "report" / "shadow.counts").exists() else ""
            body = " ".join(l for l in counts.splitlines() if not l.startswith("fp "))
            for k in SUMMED:
                m = re.search(r"(?:^|[\s(])%s=(\d+)" % re.escape(k), body)
                if m:
                    sums[k] += int(m.group(1))
            m = re.search(r"engine-refused=\d+ \(([^)]*)\)", body)
            for tag, n in re.findall(r"([a-z0-9-]+):(\d+)", m.group(1) if m else ""):
                tags[tag] = tags.get(tag, 0) + int(n)
        print("     suites, %s: %.1f s, %d comparators; %s; refused by the engine %s; ends %s" % (suite, secs, len(subs), " ".join("%s=%d" % kv for kv in sums.items()),
              dict((k, v) for k, v in tags.items() if v), ends))
        check("suites, %s: every comparator ended 0, or 3 having said `shadow-tee` alone" % suite, subs and not bad, bad[:3])
        other = [d for d in divergences if " reason=description " not in d]
        check("suites, %s: no divergence but the open one (a parameter's description, 6da; %d of those)" % (suite, len(divergences) - len(other)), not other, other[:3])


# ---------------------------------------------------------------------------------------------------- the tee-only proxy (6dy J5g)
class TeeOnlyProxy:
    """The proxy started `tee-only` (6dy J5g 1): no root key, log or signing key; PostgreSQL's own login, passed through."""

    def __init__(self, shadow=True, db=None):
        self.db = db or fresh_db()
        self.port = free_port()
        self.sport = free_port()
        RUNS[0] += 1
        self.err = WORK / ("teeonly%d.err" % RUNS[0])
        self.out = WORK / ("teeonly%d.out" % RUNS[0])
        argv = [PROXY, str(self.port), "127.0.0.1", str(PG_PORT), "postgres", self.db, "shadow=%d" % self.sport, "tee-only"]
        self.p = subprocess.Popen(argv, stdout=open(self.out, "wb"), stderr=open(self.err, "wb"))
        PROCS.append(self.p)
        wait_for(lambda: self.p.poll() is not None or self.out.read_bytes().endswith(b"\n"), 30)

    def stop(self):
        Proxy.stop(self)


class PgClient(Client):
    """A raw client that logs in as PostgreSQL's own role (trust), through the tee-only proxy: `got` is every byte after its startup message."""

    def __init__(self, port, db, user="postgres"):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=120)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        body = struct.pack(">I", 196608) + cs("user") + cs(user) + cs("database") + cs(db) + b"\0"
        self.s.sendall(struct.pack(">I", len(body) + 4) + body)
        self.buf = b""
        self.got = b""
        self.lat = []
        self.units = 0
        self.login = self.z()
        self.units = 0


# The tables are made through the proxy (the normal proxy refuses each definition: `serial`, `default now()`); `mute` takes a COPY.
TEEONLY_DDL = ["create table crew (id serial primary key, name text not null unique, made timestamptz default now())",
               "create table seat (k integer primary key, crew_id integer, note text)",
               "create table pal (k integer primary key, at timestamptz not null default now(), v integer)",
               "create table mute (k integer primary key, note text)"]
# The shapes the guard refuses (6dy J5g, measured: the engine and PostgreSQL agree on each), with the tag the normal proxy refuses each with.
TEEONLY_SHAPES = [
    ("insert into crew (name) values ('ana'), ('bo'), ('cy')", None),
    ("insert into seat values (1, 1, 'a'), (2, 1, 'b'), (3, 2, 'c'), (4, null, 'd')", None),
    ("select c.id, c.name from crew c where exists (select 1 from seat s where s.crew_id = c.id) order by c.id", "subquery"),
    ("select c.id, c.name from crew c where not exists (select 1 from seat s where s.crew_id = c.id) order by c.id", "subquery"),
    ("select c.id, (select count(*) from seat s where s.crew_id = c.id) as n from crew c order by c.id", "subquery"),
    ("select k from seat where crew_id in (select id from crew where name <> 'bo') order by k", "subquery"),
    ("select name from crew union select note from seat order by 1", "set-operation"),
    ("select id from crew union all select k from seat order by 1", "set-operation"),
    ("with w as (select crew_id, count(*) as n from seat group by crew_id) select crew_id, n from w where crew_id is not null order by crew_id", "unsupported-statement"),
    ("insert into crew (name) values ('dee') returning id, name", "returning"),
    ("update seat set note = 'z' where k = 1 returning k, note", "returning"),
    ("delete from seat where k = 4 returning k", "returning"),
    ("insert into seat values (1, 1, 'q') on conflict do nothing", "on-conflict"),
    ("insert into seat values (1, 2, 'q') on conflict (k) do update set note = excluded.note", "on-conflict"),
    ("insert into seat values (9, 2, 'n') on conflict (k) do update set note = excluded.note", "on-conflict"),
    ("insert into seat (k, crew_id, note) select k + 100, crew_id, note from seat where k < 3", "insert-select"),
    ("insert into crew (name) values ('ana') on conflict (name) do nothing", "on-conflict"),
    ("insert into crew (name) values ('eve') returning id", "returning"),
    ("insert into pal (k, v) values (1, 1), (2, 2) returning k, v", "returning"),
    ("select id, name from crew order by id", None),
    ("select k, crew_id, note from seat order by k", None),
    ("select k, at, v from pal order by k", None),
]
# The same shapes again by the extended protocol, each one exchange (Parse, Bind, Describe, Execute, Sync), on keys of their own.
TEEONLY_EXT = [
    ("insert into crew (name) values ($1) returning id, name", ["fay"]),
    ("select c.id, c.name from crew c where exists (select 1 from seat s where s.crew_id = c.id and s.k > $1) order by c.id", ["0"]),
    ("select c.id, (select count(*) from seat s where s.crew_id = c.id) as n from crew c where c.id > $1 order by c.id", ["0"]),
    ("select k from seat where crew_id in (select id from crew where name <> $1) order by k", ["ana"]),
    ("select name from crew where id > $1 union select note from seat order by 1", ["1"]),
    ("with w as (select crew_id, count(*) as n from seat group by crew_id) select crew_id, n from w where n >= $1 order by crew_id", ["1"]),
    ("update seat set note = $1 where k = 2 returning k, note", ["y"]),
    ("insert into seat values ($1, 1, 'e') on conflict (k) do update set note = excluded.note returning k, note", ["2"]),
    ("insert into seat values ($1, 1, 'e') on conflict do nothing", ["20"]),
    ("insert into seat (k, crew_id, note) select k + 200, crew_id, note from seat where k < $1", ["3"]),
    ("insert into pal (k, v) values ($1, 3) returning k, v", ["3"]),
    ("delete from seat where k = $1 returning k, note", ["20"]),
    ("select k, at, v from pal order by k", []),
]


def teeonly_workload(c, clock=True):
    """One client: the definitions, every shape by the simple protocol, then by the extended one. Answers the statements it sent. Without
    `clock`, the reads of `pal` leave out its clock column (what the client is sent is then the same from one run to the next)."""
    n = 0
    c.errs = []
    for sql in TEEONLY_DDL:
        c.errs += errors_of(c.q(sql))
        n += 1
    for sql, _ in TEEONLY_SHAPES:
        c.errs += errors_of(c.q(sql if clock else sql.replace("k, at, v", "k, v")))
        n += 1
    for sql, params in TEEONLY_EXT:
        c.errs += errors_of(c.ext(sql if clock else sql.replace("k, at, v", "k, v"), params))
        n += 1
    return n


def teeonly_crowd(port, db, i, out):
    """One of three clients at once, on keys of its own: returning, upserts, an insert ... select, subqueries and a with, in transactions too."""
    c = PgClient(port, db)
    n = 0
    try:
        base = 1000 * (i + 1)
        for j in range(4):
            k = base + j
            for sql in ("insert into pal (k, v) values (%d, %d) returning k, v" % (k, j),
                        "update pal set v = v + 1 where k = %d returning k, v" % k,
                        "insert into pal (k, v) values (%d, 7) on conflict (k) do update set v = excluded.v returning k, v" % k,
                        "begin",
                        "insert into pal (k, v) select k + 500, v from pal where k = %d" % k,
                        "select k, v from pal where k in (select k from pal where k >= %d and k < %d) order by k" % (base, base + 1000),
                        "commit",
                        "with w as (select k, v from pal where k >= %d and k < %d) select count(*), sum(v) from w" % (base, base + 1000)):
                c.q(sql)
                n += 1
    finally:
        c.close()
    out.append((n, c.units))


def teeonly_run(label, engine=ENGINE, crowd=True):
    """A tee-only proxy and a comparator: the workload, three clients at once and a reader. Answers (shadow, proxy, statements, units, the client)."""
    px = TeeOnlyProxy()
    # a client paired before the comparator, between units: its table and row are in the load, and what it writes after is followed (J5g 4: L)
    c0 = PgClient(px.port, px.db)
    c0.q("create table look (k integer primary key, note text)")
    c0.q("insert into look values (1, 'before')")
    sh = Shadow(px, engine)
    check("%s: the comparator connects and starts a run" % label, sh.wait_run(1, 60), sh.stderr()[-300:])
    c0.units = 0
    c0.q("insert into look values (2, 'after') returning k, note")
    c0.q("update look set note = 'again' where k = 1 returning k, note")
    c = PgClient(px.port, px.db)
    n = teeonly_workload(c) + 2
    # thirty Queries sent at once, each its own transaction: each waits for the ReadyForQuery before it (J5g 5), so the C made at each end
    # holds its own transaction and no later one
    c.s.sendall(b"".join(Query("insert into look values (%d, 'piped')" % k) for k in range(3, 33)))
    for _ in range(30):
        c.z()
    n += 30
    c.close()
    c0.close()
    units = c.units + c0.units
    if crowd:
        out = []
        ts = [threading.Thread(target=teeonly_crowd, args=(px.port, px.db, i, out)) for i in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        n += sum(x for x, _ in out)
        units += sum(u for _, u in out)
        r = PgClient(px.port, px.db)
        r.q("select k, at, v from pal order by k")
        r.close()
        n += 1
        units += r.units
    sh.wait_ended(units)
    px.stop()
    sh.finish()
    return sh, px, n, units, c


def part_teeonly():
    # 1. the start: refused without shadow=, refused appended to a normal command line, said on its first line
    r = subprocess.run([PROXY, str(free_port()), "127.0.0.1", str(PG_PORT), "postgres", "postgres", "tee-only"], capture_output=True, timeout=30)
    check("teeonly: tee-only without shadow= is refused tee-only-needs-shadow, status 2", r.returncode == 2 and b"tee-only-needs-shadow" in r.stderr, (r.returncode, r.stderr[-200:]))
    r = subprocess.run([PROXY, str(free_port()), "127.0.0.1", str(PG_PORT), "main", ROOT, "postgres", "postgres", str(WORK / "nolog"), str(WORK / "key"),
                        "shadow=%d" % free_port(), "tee-only"], capture_output=True, timeout=30)
    check("teeonly: tee-only appended to a normal command line is refused tee-only-usage, status 2", r.returncode == 2 and b"tee-only-usage" in r.stderr, (r.returncode, r.stderr[-200:]))
    r = subprocess.run([PROXY, str(free_port()), "127.0.0.1", str(PG_PORT), "postgres", "postgres", "tee-only", "shadow=%d" % free_port()], capture_output=True, timeout=30)
    check("teeonly: tee-only not the last word is refused tee-only-usage, status 2", r.returncode == 2 and b"tee-only-usage" in r.stderr, (r.returncode, r.stderr[-200:]))
    # 2. the shapes through the tee-only proxy, one client then three at once then a reader: every statement compared, all agreed
    sh, px, n, units, c = teeonly_run("teeonly")
    f = sh.fields()
    print("     teeonly: %s" % sh.counts().decode(errors="replace").splitlines()[:8])
    check("teeonly: the proxy's first line says the mode (listening tee-only)", px.out.read_bytes().split(b"\n")[0] == b"listening tee-only", px.out.read_bytes()[:80])
    check("teeonly: the proxy says once on standard error that it has no guard, capability or log", px.err.read_bytes().count(b"tee-only: no guard, no capability, no log") == 1,
          px.err.read_bytes()[-300:])
    check("teeonly: the client logged in with PostgreSQL's own login (AuthenticationOk first), every statement answered without an error",
          c.login[0] == ("R", b"\0\0\0\0") and not errors_of(c.login) and not c.errs, (c.login[:1], c.errs))
    agreed = int(f.get("agreed", "0")) + int(f.get("crossed-agreed", "0"))
    check("teeonly: divergent=0, the run not ended, every statement compared and agreed (%d of %d, %s alone), none refused by the proxy or the engine, "
          "none not compared, none unfollowed" % (agreed, n, f.get("agreed")), f.get("divergent") == "0" and f.get("runs-ended") == "-" and agreed == n
          and f.get("proxy-answered") == "0" and f.get("engine-refused") == "0" and f.get("not-compared") == "0" and f.get("crossed-differed") == "0"
          and f.get("unfollowed") == "0" and int(f.get("crossed-agreed", "0")) >= 1, (f, sh.stderr()[-400:]))
    # the transactions that wrote rows after the load, and the definitions of the workload: each one C, its images compared, its clock given
    wrote = int(pg("select count(distinct xid) from cdb.delta where tbl <> 'look' or new_row->>'note' <> 'before'", px.db).stdout.strip() or "0") + len(TEEONLY_DDL)
    check("teeonly: the images of every transaction that wrote compared and agreed (%s of %d), and the clock given to each" % (f.get("images-compared"), wrote),
          wrote >= 30 and int(f.get("images-compared", "0")) == wrote and f.get("images-agreed") == f.get("images-compared") and f.get("images-unknown") == "0"
          and f.get("images-off") == "0" and int(f.get("clocks", "0")) >= wrote, (f, wrote))
    QUIET.append(sh)
    # 3. the client's bytes: the same with and without a comparator attached
    def alone(attach):
        p = TeeOnlyProxy()
        s = Shadow(p) if attach else None
        if s:
            s.wait_run(1, 60)
        cl = PgClient(p.port, p.db)
        teeonly_workload(cl, clock=False)
        cl.close()
        if s:
            s.wait_ended(cl.units)
        p.stop()
        if s:
            s.finish()
        return cl
    a, b = alone(False), alone(True)
    check("teeonly: what the client receives is the same with the comparator attached (%d bytes)" % len(a.got), len(a.got) > 1000 and blanked(a.got) == blanked(b.got),
          (len(a.got), len(b.got)))
    # 4. an engine that answers a shape the guard refuses wrongly: said, by its reason
    for label, reason, exe in adversaries("SHADOW_ENGINE_TEEONLY", "engine_tadv"):
        sh, px, n, units, c = teeonly_run("teeonly adversary %s" % label, engine=exe, crowd=False)
        lines = [l for l in sh.stderr().split(b"\n") if l.startswith(b"engine-divergence ")]
        check("teeonly adversary %s: engine-divergence reason=%s, and the run ended by it" % (label, reason),
              bool(lines) and (b"reason=%s " % reason.encode()) in lines[0] and sh.fields().get("runs-ended") == "engine-divergence", (lines[:2], sh.fields()))
    # 5. the normal proxy still refuses each shape the guard refused, by its tag
    def made(db):
        check("teeonly: the tables made in PostgreSQL directly for the normal proxy", pg(";".join(TEEONLY_DDL), db).returncode == 0)
    px = Proxy(shadow=False, setup=made)
    nc = Client(px.port)
    for sql in TEEONLY_DDL[:1]:
        said = b"".join(body for t, body in nc.q(sql.replace("crew", "crew2")) if t == "E")
        check("teeonly: the normal proxy still refuses a definition with serial and default now() (unsupported-statement)", b"unsupported-statement" in said, said[:200])
    for sql, tag in [(s, t) for s, t in TEEONLY_SHAPES if t]:
        ans = nc.q(sql)
        said = b"".join(body for t, body in ans if t == "E")
        check("teeonly: the normal proxy still refuses %r (%s)" % (sql[:60], tag), tag.encode() in said, said[:200])
    nc.close()
    px.stop()
    # 6. PostgreSQL's own login: a role with a password (SCRAM-SHA-256 by pg_hba.conf) through the proxy, a wrong one refused by PostgreSQL; a wrong database
    px = TeeOnlyProxy()
    hba = pg("show hba_file").stdout.strip()
    # one runner at a time edits pg_hba.conf (tests/mutants.py runs several copies of this test on one server)
    lock = open(Path(tempfile.gettempdir()) / ("cdb_hba_%d.lock" % PG_PORT), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    saved = Path(hba).read_text() if hba and Path(hba).exists() else None
    try:
        pg("drop role if exists tq_app")
        pg("create role tq_app login password 'zq-pass-61'")
        pg("grant all on all tables in schema public to tq_app", px.db)
        if saved is not None:
            Path(hba).write_text("host all tq_app 127.0.0.1/32 scram-sha-256\n" + saved)
            pg("select pg_reload_conf()")
        pg("create table look (k integer primary key, note text); grant all on look to tq_app", px.db)

        def as_app(pw, sql):
            return subprocess.run(["psql", "-X", "-q", "-At", "-h", "127.0.0.1", "-p", str(px.port), "-U", "tq_app", "-d", px.db, "-c", sql], capture_output=True, text=True,
                                  env=dict(os.environ, PGPASSWORD=pw, PGSSLMODE="prefer"), timeout=30)
        ok = as_app("zq-pass-61", "insert into look values (1, 'app') returning k, note")
        bad = as_app("not-it", "select 1")
        tls = subprocess.run(["psql", "-X", "-q", "-At", "-h", "127.0.0.1", "-p", str(px.port), "-U", "tq_app", "-d", px.db, "-c", "select 1"], capture_output=True,
                             text=True, env=dict(os.environ, PGPASSWORD="zq-pass-61", PGSSLMODE="require"), timeout=30)
        check("teeonly: TLS asked for is answered N (sslmode=require: the server does not support SSL)", tls.returncode != 0 and "does not support SSL" in tls.stderr,
              tls.stderr[-200:])
        check("teeonly: a role with a password (scram-sha-256) logs in through the proxy with psql and writes through the capture", saved is not None and ok.returncode == 0
              and ok.stdout.strip() == "1|app", (ok.returncode, ok.stdout[-100:], ok.stderr[-200:]))
        check("teeonly: a wrong password is refused by PostgreSQL through the proxy", bad.returncode != 0 and "password authentication failed" in bad.stderr, bad.stderr[-200:])
        rows = pg("select count(*) from cdb.delta where tbl = 'look' and pid is not null and xat is not null", px.db).stdout.strip()
        check("teeonly: the role's write has its delta row, with its backend and its time", rows == "1", rows)
    finally:
        if saved is not None:
            Path(hba).write_text(saved)
            pg("select pg_reload_conf()")
        pg("drop owned by tq_app", px.db)
        pg("drop role if exists tq_app")
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    wrong = subprocess.run(["psql", "-X", "-At", "-h", "127.0.0.1", "-p", str(px.port), "-U", "postgres", "-d", "postgres", "-c", "select 1"], capture_output=True, text=True, timeout=30)
    check("teeonly: a database other than the configured one is refused tee-only-database", wrong.returncode != 0 and "tee-only-database" in wrong.stderr, wrong.stderr[-200:])
    px.stop()
    said = px.err.read_bytes()
    check("teeonly: no password in the proxy's standard error", b"zq-pass-61" not in said and b"not-it" not in said, said[-200:])
    # 7. a client inside a transaction when the comparator connects: unseen, its commit (in progress at the load's snapshot) ends the run; then
    # the observer lost: the tee closed, said tee-observer, and the clients served on
    px = TeeOnlyProxy()
    c = PgClient(px.port, px.db)
    c.q("create table seat (k integer primary key, note text)")
    c.q("begin")
    c.q("insert into seat values (1, 'open')")
    # another transaction that commits after this one's xid was given: the load's snapshot then has it in progress below its xmax (xip)
    pg("insert into seat values (100, 'other')", px.db)
    sh = Shadow(px)
    sh.wait_run(1, 60)
    c.q("commit")
    sh.wait_fields(lambda x: x.get("runs-ended") != "-", 30)
    f = sh.fields()
    check("teeonly: a client inside a transaction when the comparator connects is unseen, and its commit past the load ends the run shadow-unseen-write",
          f.get("runs-ended") == "shadow-unseen-write", (f, sh.stderr()[-300:]))
    killed = pg("select pg_terminate_backend(pid) from pg_stat_activity where application_name = 'cancho-db-tee-only' and datname = '%s'" % px.db).stdout.strip()
    ans = c.q("insert into seat values (2, 'lost') returning k")
    c.close()
    wait_for(lambda: b"tee-observer" in px.err.read_bytes(), 10)
    check("teeonly: the observer lost, the tee is closed (tee-observer) and the client is served on", killed == "t" and b"proxy: tee tee-observer" in px.err.read_bytes()
          and [b for t, b in ans if t == "C"] == [b"INSERT 0 1\0"], (killed, px.err.read_bytes()[-200:], ans[-2:]))
    px.stop()
    sh.finish()
    QUIET.append(sh)
    # 8. COPY: passed through, the client unfollowed; its write past the load ends the run as an unseen client's does. Before it, a Query of two
    # transactions: its images not one commit's (images-unknown)
    px = TeeOnlyProxy()
    sh = Shadow(px)
    sh.wait_run(1, 60)
    c = PgClient(px.port, px.db)
    c.q(TEEONLY_DDL[3])
    c.q("begin; insert into mute values (7, 'a'); commit; begin; insert into mute values (8, 'b'); commit")
    sh.wait_fields(lambda x: x.get("images-unknown") == "1", 20)
    unknown = sh.fields().get("images-unknown")
    c.s.sendall(Query("copy mute (k, note) from stdin"))
    first = c.one()
    c.s.sendall(msg(b"d", b"1\tzq-marker-7341\n") + msg(b"c"))
    ans = c.z()
    c.close()
    # a message longer than the proxy's buffer for a client (256 KiB): passed on as it comes, the client unfollowed
    c3 = PgClient(px.port, px.db)
    big = c3.q("insert into mute values (9, '%s')" % ("x" * 300000))
    c3.close()
    sh.wait_fields(lambda x: x.get("unfollowed") == "2" and x.get("paired") == "0", 30)
    px.stop()
    sh.finish()
    f = sh.fields()
    tags = [body for t, body in ans if t == "C"]
    check("teeonly: COPY from stdin works through the proxy (CopyInResponse, COPY 1)", first[0] == "G" and tags == [b"COPY 1\0"], (first, tags))
    check("teeonly: a Query of two transactions: images-unknown=1, nothing divergent", unknown == "1" and f.get("divergent") == "0", (unknown, f))
    check("teeonly: a message of 300,000 bytes passes through the proxy (INSERT 0 1)", [b for t, b in big if t == "C"] == [b"INSERT 0 1\0"], big[-2:])
    check("teeonly: the comparator counts both clients unfollowed (COPY, the long message) and the run ended shadow-unseen-write", f.get("unfollowed") == "2"
          and f.get("runs-ended") == "shadow-unseen-write", (f, sh.stderr()[-300:]))
    QUIET.append(sh)


for part in PARTS:
    try:
        {"agree": part_agree, "images": part_images, "clock": part_clock, "crossed": part_crossed, "failed": part_failed, "adversary": part_adversary, "bytes": part_bytes,
         "crash": part_crash, "quiet": part_quiet, "refused": part_refused, "load": part_load, "sequence": part_sequence, "unloadable": part_unloadable,
         "again": part_again, "default": part_default, "calls": part_calls, "suites": part_suites, "teeonly": part_teeonly}[part]()
    except FailFast:
        break
    except Exception as e:  # noqa: BLE001
        try:
            check("%s: runs to its end" % part, False, repr(e))
        except FailFast:
            break
    if FAIL_FAST and FAILED:
        break

print("%d checks failed" % len(FAILED) if FAILED else "all checks passed")
sys.exit(1 if FAILED else 0)
