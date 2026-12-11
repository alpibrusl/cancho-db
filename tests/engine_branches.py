#!/usr/bin/env python3
"""Branches on the engine's server (docs/m3-engine.md 6dc, stage A): a fork, a branch served by its name, its chain in the log.

    python3 tests/engine_branches.py ENGINE_SERVER ENGINECHECK

  * A fork from `main` and from a branch; writes on each and the others unchanged; a login to each, to a name that is no branch (3D000), with a token whose
    branch pattern does not allow it; `AS OF` on a branch at a commit before the fork and at one after; refused: a fork in a transaction, without the
    call in the token, of a name taken, malformed, and the sixteenth branch; an erase while there are two branches.
  * A restart: the branches are there, with their names and rows; a server killed right after a fork: the branch is there.
  * The log read out of the page file, every branch's chain in it, verified by the three verifiers at L1 and L2 (`branches=N`).
"""
import os
import signal
import subprocess
import sys
import tempfile
import time

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_wire as ew  # noqa: E402

check, Server, Client, mint = ew.check, ew.Server, ew.Client, ew.mint
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALL = ew.ALL
FORK = "r:*,w:*,d:*,c:*,n:*"


def client(srv, branch, effects=FORK, extra=()):
    return Client(srv.port, password=mint("password", "--effects", effects, *extra), database=branch)


def rows(c, sql):
    a = c.query(sql)
    return a[4] if a[0] is None else (a[0], a[1])


def verify_all(path, what):
    """The log, its tokens and statements out of the page file, through the three verifiers: their first lines."""
    d = os.path.dirname(path)
    for k in ("log", "tokens", "stmts"):
        with open(os.path.join(d, k), "wb") as f:
            f.write(subprocess.run([os.environ.get("LOGEXPORT", os.path.join(ROOT, "build/logexport")), path, k], capture_output=True, check=True).stdout)
    root = mint("root")
    out = []
    for cmd in (["python3", os.path.join(ROOT, "tools/verify.py")], [os.path.join(ROOT, "build/verify")], [os.path.join(ROOT, "build/verify-go")]):
        if not os.path.exists(cmd[-1]):
            out.append("missing " + cmd[-1])
            continue
        r = subprocess.run(cmd + [os.path.join(d, "log"), "--root", root, "--tokens", os.path.join(d, "tokens"), "--stmts", os.path.join(d, "stmts")], capture_output=True, text=True)
        out.append((r.stdout + r.stderr).strip().splitlines()[0] if (r.stdout + r.stderr).strip() else "")
    return out


def main_cases(d):
    path = os.path.join(d, "branches.db")
    srv = Server(path, login=True)
    m = client(srv, "main")
    m.query("create table t (k integer primary key, v text)")
    m.query("insert into t values (1, 'a'), (2, 'b')")
    m.query("create sequence bq")
    before = m.query("select cancho_last_commit()")[4][0][1].decode()
    fork = m.query("select cancho_fork('feat')")
    check("a fork of main answers its name, one row", fork[0] is None and fork[2] == [b"cancho_fork"] and fork[4] == [[b"feat"]] and fork[5] == "SELECT 1", fork[:6])
    # refused forks
    again = m.query("select cancho_fork('feat')")
    m.query("begin")
    intx = m.query("select cancho_fork('other')")
    m.query("rollback")
    bad = m.query("select cancho_fork('Bad-Name')")
    empty = m.query("select cancho_fork('')")
    long = m.query("select cancho_fork('%s')" % ("n" * 64))
    noc = client(srv, "main", "r:*,w:*,d:*").query("select cancho_fork('nocall')")
    check("refused: a name taken (42P04), in a transaction (25001), a malformed name, an empty one, one of 64 bytes, a token without the call (42501)",
          (again[0], again[1], intx[0], bad[1], empty[1], long[1], noc[0]) == ("42P04", "cancho-db: refused branch-exists", "25001", "cancho-db: refused fork-malformed",
                                                                             "cancho-db: refused fork-malformed", "cancho-db: refused fork-malformed", "42501"),
          (again[:2], intx[:2], bad[:2], empty[:2], long[:2], noc[:2]))
    # the branch, served
    f = client(srv, "feat")
    seen = rows(f, "select k, v from t order by k")
    f.query("insert into t values (3, 'c')")
    f.query("update t set v = 'B' where k = 2")
    m.query("insert into t values (9, 'z')")
    check("a branch has main's rows as they were at the fork; its writes are its own, and main's are main's",
          seen == [[b"1", b"a"], [b"2", b"b"]] and rows(f, "select k, v from t order by k") == [[b"1", b"a"], [b"2", b"B"], [b"3", b"c"]]
          and rows(m, "select k, v from t order by k") == [[b"1", b"a"], [b"2", b"b"], [b"9", b"z"]], (seen, rows(f, "select * from t order by k"), rows(m, "select * from t order by k")))
    after = f.query("select cancho_last_commit()")[4][0]
    check("a branch's chain starts at the fork: its commits are its own, counted from one", after[0] == b"2", after)
    past = rows(f, "select k, v from t as of '%s' order by k" % before)
    own = rows(f, "select k, v from t as of '%s' order by k" % after[1].decode())
    check("AS OF on a branch, at a commit before the fork and at its own", past == [[b"1", b"a"], [b"2", b"b"]] and own == [[b"1", b"a"], [b"2", b"B"], [b"3", b"c"]], (past, own))
    # a sequence made before the fork: a SELECT draws from its branch's own counter (docs/m3-engine.md 6dn 8; 6y's limit of a fork: the two give the same numbers)
    drawn = [rows(f, "select nextval('bq')"), rows(m, "select nextval('bq')"), rows(f, "select nextval('bq')")]
    check("a sequence made before the fork: each branch's SELECT draws from its own counter", drawn == [[[b"1"]], [[b"1"]], [[b"2"]]], drawn)
    # a branch of a branch
    sub = f.query("select cancho_fork('sub')")
    # (a token used on this branch only: what it is kept with is this branch's tree)
    s = client(srv, "sub", "r:*,r:only_on_sub,w:*,d:*,c:*,n:*")
    s.query("delete from t where k = 1")
    check("a branch forked from a branch: its rows, and its source's untouched", sub[4] == [[b"sub"]] and rows(s, "select k from t order by k") == [[b"2"], [b"3"]]
          and rows(f, "select k from t order by k") == [[b"1"], [b"2"], [b"3"]], (sub[:5], rows(s, "select k from t order by k")))
    # a branch forked from one that has no commit of its own yet, then written to
    m.query("select cancho_fork('bare')")
    client(srv, "bare").query("select cancho_fork('bare2')")
    b2 = client(srv, "bare2")
    b2.query("insert into t values (20, 'deep')")
    check("a branch forked from a branch with no commit of its own: its rows, and its chain from main's commit", rows(b2, "select k from t order by k") == [[b"1"], [b"2"], [b"9"], [b"20"]]
          and b2.query("select cancho_last_commit()")[4][0][0] == b"1", rows(b2, "select k from t order by k"))
    b2.close()
    # `pg_database`: a row for each branch, the name a client logs in to (docs/m3-engine.md 6ee 4), from any of them
    dbs = [rows(c, "select datname, datallowconn, datistemplate from pg_database order by 1") for c in (m, f)]
    want = [[n, b"t", b"f"] for n in (b"bare", b"bare2", b"feat", b"main", b"sub")]
    check("pg_database lists the five branches, from main and from a branch", dbs == [want, want], dbs)
    # logins
    unknown = Client(srv.port, password=mint("password", "--effects", FORK), database="nope")
    denied = Client(srv.port, password=mint("password", "--effects", FORK, "--branch", "main"), database="feat")
    check("a login to a name that is no branch is 3D000 login-branch-unknown; to a branch the token does not allow, login-branch-denied",
          unknown.first and unknown.answer(unknown.first)[:2] == ("3D000", "cancho-db: refused login-branch-unknown")
          and denied.answer(denied.first)[:2] == ("3D000", "cancho-db: refused login-branch-denied"), (unknown.answer(unknown.first)[:2], denied.answer(denied.first)[:2]))
    # an erase while there are branches
    erase = m.query("select cancho_erase('t', '[1]')")
    check("an erase while there are other branches is refused erase-branches", erase[:2] == ("55000", "cancho-db: refused erase-branches"), erase[:2])
    # the log
    for c in (m, f, s):
        c.close()
    out = verify_all(path, "branches")
    check("the log of four branches (main, feat, sub, bare2; bare has no commit) verifies at L1 and L2 for the three verifiers", all(o.startswith("ok commits=") and "branches=4" in o and "level=2" in o for o in out), out)
    # a restart
    srv.stop()
    srv = Server(path, login=True)
    again_f, again_s, again_m = (rows(client(srv, b), "select k, v from t order by k") for b in ("feat", "sub", "main"))
    check("after a restart the branches are there by their names, with their rows",
          again_f == [[b"1", b"a"], [b"2", b"B"], [b"3", b"c"]] and again_s == [[b"2", b"B"], [b"3", b"c"]] and again_m == [[b"1", b"a"], [b"2", b"b"], [b"9", b"z"]],
          (again_f, again_s, again_m))
    # killed right after a fork: the fork was durable before its answer
    k = client(srv, "main").query("select cancho_fork('killed')")
    srv.stop(signal.SIGKILL)
    srv = Server(path, login=True)
    there = rows(client(srv, "killed"), "select k from t order by k")
    check("a server killed right after a fork's answer has the branch when it starts again", k[4] == [[b"killed"]] and there == [[b"1"], [b"2"], [b"9"]], (k[:5], there))
    w = client(srv, "killed")
    w.query("insert into t values (10, 'after')")
    w.close()
    srv.stop()
    out = verify_all(path, "after")
    check("and the log, with its first commit after the restart, verifies (five branches)", all(o.startswith("ok") and "branches=5" in o for o in out), out)


def limit(d):
    srv = Server(os.path.join(d, "limit.db"), login=True)
    m = client(srv, "main")
    m.query("create table t (k integer primary key)")
    m.query("insert into t values (1)")
    got = [m.query("select cancho_fork('b%02d')" % i) for i in range(16)]
    check("fifteen branches beside main, and the sixteenth is refused branch-limit (53400)",
          all(g[0] is None for g in got[:15]) and got[15][:2] == ("53400", "cancho-db: refused branch-limit"), [g[:2] for g in got[13:]])
    nocommit = Server(os.path.join(d, "empty.db"), login=True)
    e = client(nocommit, "main").query("select cancho_fork('x')")
    check("a fork of a branch with no commit yet is refused fork-no-commit", e[:2] == ("55000", "cancho-db: refused fork-no-commit"), e[:2])
    srv.stop()
    nocommit.stop()


def main():
    with tempfile.TemporaryDirectory() as d:
        main_cases(d)
        limit(d)
    if ew.FAILED:
        print("FAIL engine branches: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine branches")
    return 0


if __name__ == "__main__":
    sys.exit(main())
