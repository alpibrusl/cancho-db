#!/usr/bin/env python3
"""The gate of J5b, the shadow run's comparator (docs/m3-engine.md 6dy, "6dy J5b: the comparator, refined before its code"), against a real PostgreSQL.

    PG_E2E_PORT=5532 python3 tests/shadow_e2e.py PROXY SHADOW ENGINE ENGINECHECK [PART ...]

PARTs: agree, adversary, bytes, crash, quiet, refused (all of them without any). PostgreSQL must be on 127.0.0.1:$PG_E2E_PORT with trust login for
`postgres` and max_prepared_transactions > 0 (scripts/pg_throwaway.sh). Each run of the proxy gets a database of its own of the C collation, made empty
here (`$E2E_DB` and `_shd` and a number) and dropped at the end, and a log directory of its own. The comparator (SHADOW) is started beside it, attached
to its `shadow=` port, and starts the engine's server (ENGINE) itself; ENGINECHECK is the engine's test program, the oracle of tests/engine_check.py,
used to take out of a random history the writes the engine refuses. The adversarial engines (the mutants labelled `shadow-engine:` in
tests/mutants.py) are built here, or taken from $SHADOW_ADVERSARIES if it names a directory that has them. $SHADOW_SEEDS (default "1 2 3") and
$SHADOW_N (default 1500) size the random histories. Exit status 1 if any check fails.
"""
import atexit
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
PARTS = sys.argv[5:] or ["refused", "agree", "adversary", "bytes", "crash", "quiet"]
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


def check(name, ok, detail=""):
    print("%-4s %s%s" % ("ok" if ok else "FAIL", name, ("   " + str(detail)[:700]) if detail and not ok else ""), flush=True)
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
    def __init__(self, shadow=True):
        self.db = fresh_db()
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

    def __init__(self, proxy, engine=ENGINE, argv=None):
        RUNS[0] += 1
        self.rdir = WORK / ("report%d" % RUNS[0])
        self.rdir.mkdir()
        self.eport = free_port()
        OURS.add("shadow-%d.pages" % self.eport)
        self.pages = Path("/dev/shm") / ("shadow-%d.pages" % self.eport)
        self.err = WORK / ("shadow%d.err" % RUNS[0])
        if argv is None:
            argv = [SHADOW, str(proxy.sport), engine, str(self.eport), str(self.rdir)]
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

    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=120)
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
def run_attached(label, work, engine=ENGINE, want_units=True):
    """A proxy and a comparator, `work(client)` through the proxy, the proxy stopped once the comparator has seen every unit end. Answers (shadow, client)."""
    px = Proxy()
    sh = Shadow(px, engine)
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
    return sh, c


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
    sh, c = run_attached("agree, the gate's own workload", own_workload)
    f = sh.fields()
    print("     own workload: %s" % sh.counts().decode(errors="replace").splitlines()[:4])
    check("agree, the gate's own workload: divergent=0, the run not ended, the proxy's own answers, the unordered and the unknown counted apart",
          f.get("divergent") == "0" and f.get("runs-ended") == "-" and int(f.get("proxy-answered", "0")) >= 3 and int(f.get("proxy-own", "0")) >= 1
          and int(f.get("limit", "0")) >= 1 and int(f.get("text", "0")) >= 1 and int(f.get("cut", "0")) >= 1 and int(f.get("agreed", "0")) > 10, (f, sh.stderr()[-400:]))


def adversaries():
    """The engines built from the `shadow-engine:` mutants (tests/mutants.py), each with the reason it must be caught by: [(label, reason, path)]."""
    import mutants
    table = [m for m in mutants.SHADOW_ENGINE]
    have = os.environ.get("SHADOW_ADVERSARIES")
    out = []
    d = Path(have) if have else WORK / "adversaries"
    d.mkdir(exist_ok=True)
    eng_src = mutants.engine_sources()
    for i, (label, rel, old, new) in enumerate(table):
        reason = label.split(":")[1].strip()
        exe = d / ("engine_adv%d" % i)
        if not exe.exists():
            tmp = Path(tempfile.mkdtemp())
            shutil.copytree(ROOT_DIR / "src", tmp / "src")
            shutil.copytree(ROOT_DIR / "proxy", tmp / "proxy")
            f = tmp / rel
            text = f.read_text()
            check("adversary %s: its original text is once in %s" % (label, rel), text.count(old) == 1, text.count(old))
            f.write_text(text.replace(old, new))
            b = subprocess.run([CANCHO, "build", "--std"] + [str(tmp / s) for s in eng_src] + mutants.tls_package(CANCHO) + ["-o", str(exe)], capture_output=True, text=True)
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
    check("bytes: the run ended engine-refused-write, a now() unit counted clock", f.get("runs-ended") == "engine-refused-write"
          and int(f.get("clock", "0")) >= 1, (f, sh.stderr()[-300:]))
    check("bytes: the comparator says the run's end by its tag alone", b"run 1 ended engine-refused-write" in sh.stderr(), sh.stderr()[-300:])
    QUIET.append(sh)
    for label, reason, exe in adversaries():
        c, sh = once(label, exe)
        check("bytes, with the adversary %s: the client's bytes are the same" % label, blanked(c.got) == blanked(base.got), (len(c.got), len(base.got)))


def crash_workload(port, out, i, big):
    c = Client(port)
    c.q("create table cw%d (k integer primary key, v text, n integer)" % i)
    for j in range(40):
        c.q("insert into cw%d values (%d, 'zq-marker-7341', %d)" % (i, j, 918273645 if j == 3 else j))
        c.q("update cw%d set n = n + 1 where k = %d" % (i, j // 2))
        if big and j % 4 != 3:
            c.q("select k, v from cwbig")
    c.q("select count(*) from cw%d" % i)
    c.close()
    out[i] = c


def crash_run(label, how):
    """Four clients writing, each its own table, and 40 answers of 770 KB from a table made first: with no shadow (`how` None), or the shadow and (a) to (d)."""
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
    stopped = None
    if how == "engine-killed":
        pid = sh.engine_pid()
        os.kill(pid, signal.SIGKILL)
    elif how == "comparator-killed":
        sh.p.kill()
        sh.p.wait()
    elif how == "comparator-stopped":
        os.kill(sh.p.pid, signal.SIGSTOP)
        stopped = sh.p.pid
    elif how == "engine-stopped":
        stopped = sh.engine_pid()
        os.kill(stopped, signal.SIGSTOP)
    out, errs = {}, []

    def one(i):
        try:
            crash_workload(px.port, out, i, i == 0)
        except Exception as e:  # noqa: BLE001
            errs.append("client %d: %r" % (i, e))
    th = [threading.Thread(target=one, args=(i,)) for i in range(4)]
    for t in th:
        t.start()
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
                     ("engine-stopped", b"engine-divergence reason=crash")):
        label = "crash, %s" % how
        out, sh = crash_run(label, how)
        same = len(out) == 4 and len(base) == 4 and all(blanked(out[i].got) == blanked(base[i].got) for i in range(4))
        check("%s: every client's bytes are those of the run with no shadow" % label, same, [len(out[i].got) for i in out])
        worst = max(max(c.lat) for c in out.values()) if out else 99
        check("%s: no statement waits more than 1 s longer than the slowest with no shadow (%.3f s against %.3f s)" % (label, worst, slowest), worst <= slowest + 1.0)
        if tag:
            check("%s: the comparator says the end it saw (%s)" % (label, tag.decode()), tag in sh.stderr(), sh.stderr()[-400:])
            QUIET.append(sh)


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
              all(re.match(rb"^(shadow: (run 1 (started|ended [a-z-]+)|tee ended|shadow-[a-z-]+)|engine-divergence reason=[a-z]+ run=1 unit=[-0-9]+ slot=\d+ at=\d+ fp=[0-9a-f]{16} msg=. .*|shadow run=1 .*)$", l)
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
    sh = Shadow(px)
    check("refused: a tee whose log is not empty starts no run (shadow-not-empty)", sh.wait_started() and b"shadow-not-empty" in sh.stderr()
          and b"run 1 started" not in sh.stderr(), sh.stderr()[-300:])
    px.stop()
    sh.finish()
    check("refused: ... and the comparator ends with the tee, status 0", sh.p.returncode == 0, sh.p.returncode)


for part in PARTS:
    try:
        {"agree": part_agree, "adversary": part_adversary, "bytes": part_bytes, "crash": part_crash, "quiet": part_quiet, "refused": part_refused}[part]()
    except Exception as e:  # noqa: BLE001
        check("%s: runs to its end" % part, False, repr(e))

print("%d checks failed" % len(FAILED) if FAILED else "all checks passed")
sys.exit(1 if FAILED else 0)
