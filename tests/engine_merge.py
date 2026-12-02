#!/usr/bin/env python3
"""Merge on the engine's server (docs/m3-engine.md 6dd): `select cancho_merge('<source>')`, against a reference of the rule.

    python3 tests/engine_merge.py ENGINE_SERVER ENGINECHECK [TRIALS] [SEED]

  * The oracle: random inserts, updates and deletes on `main` and on a fork, on three tables (one with a unique column, one with a reference), then a merge.
    A reference of D34 over the rows read from the three (the base read `AS OF` the fork point), applying in the order the engine does, decides: a conflict
    (and which keys it names), a unique value taken, a reference broken, or the result. The engine must refuse exactly where it does, with the target and
    its last commit as they were, and else hold its result, row for row, with one commit more.
  * Fixed: the commit's two parents and its effect; a second merge of the same branch; a merge the other way; two branches forked from `main` at different
    commits; `merge-no-base`; nothing to take; each refusal; a restart, then a merge that finds its base in the note of the one before; the log of forks
    and merges verified by the three verifiers at L1 and L2.
"""
import os
import random
import struct
import sys
import tempfile

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
TRIALS = int(sys.argv[3]) if len(sys.argv) > 3 else 40
SEED = int(sys.argv[4]) if len(sys.argv) > 4 else 1
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import engine_wire as ew  # noqa: E402
import engine_branches as eb  # noqa: E402
import verify as vpy  # noqa: E402
import state as sref  # noqa: E402

check, Server, Client, mint = ew.check, ew.Server, ew.Client, ew.mint
ALL = "r:*,w:*,d:*,c:*,n:*"
TABLES = ("a", "r", "u")
SCHEMA = ("create table a (k integer primary key, v integer)",
          "create table u (k integer primary key, e integer unique)",
          "create table r (k integer primary key, ak integer references a)")


def client(srv, branch, effects=ALL):
    return Client(srv.port, password=mint("password", "--effects", effects), database=branch)


def rows(c, sql):
    a = c.query(sql)
    if a[0] is not None:
        raise RuntimeError((sql, a[:2]))
    return a[4]


def state(c, asof=None):
    """Each table's rows, by key: a tuple of the row's values (None for null)."""
    out = {}
    for t in TABLES:
        q = "select * from %s%s order by k" % (t, " as of '%s'" % asof if asof else "")
        out[t] = {int(r[0]): tuple(None if v is None else int(v) for v in r) for r in rows(c, q)}
    return out


def last(c):
    return rows(c, "select cancho_last_commit()")[0]


def reference(base, target, source):
    """D34, in the engine's order (tables by name, keys ascending): ('conflict', count, names) | ('unique',) | ('reference',) | ('ok', result, applied)."""
    conflicts, todo = [], []
    for t in TABLES:
        for k in sorted(set(base[t]) | set(target[t]) | set(source[t])):
            b, tt, s = base[t].get(k), target[t].get(k), source[t].get(k)
            if s == b:
                continue
            if tt == b:
                todo.append((t, k, s))
            elif tt != s:
                conflicts.append("%s [%d]" % (t, k))
    if conflicts:
        return ("conflict", len(conflicts), ", ".join(conflicts[:10]))
    res = {t: dict(target[t]) for t in TABLES}
    for t, k, s in todo:
        if s is None:
            res[t].pop(k, None)
            continue
        if t == "u" and s[1] is not None and any(kk != k and v[1] == s[1] for kk, v in res[t].items()):
            return ("unique",)
        res[t][k] = s
    if any(v[1] is not None and v[1] not in res["a"] for v in res["r"].values()):
        return ("reference",)
    return ("ok", res, len(todo))


def random_ops(c, rnd, n):
    for _ in range(n):
        t = rnd.choice(TABLES)
        k = rnd.randrange(5)
        x = rnd.choice([None] + list(range(6)))
        val = "null" if x is None else str(x)
        op = rnd.randrange(3)
        if op == 0:
            c.query("insert into %s values (%d, %s)" % (t, k, val))
        elif op == 1:
            c.query("update %s set %s = %s where k = %d" % (t, {"a": "v", "u": "e", "r": "ak"}[t], val, k))
        else:
            c.query("delete from %s where k = %d" % (t, k))


def oracle(d):
    rnd = random.Random(SEED)
    seen = {"conflict": 0, "unique": 0, "reference": 0, "ok": 0, "nothing": 0}
    wrong = []
    for trial in range(TRIALS):
        path = os.path.join(d, "o%d.db" % trial)
        srv = Server(path, login=True)
        m = client(srv, "main")
        for s in SCHEMA:
            m.query(s)
        random_ops(m, rnd, 12)
        fork_at = last(m)
        m.query("select cancho_fork('side')")
        f = client(srv, "side")
        random_ops(m, rnd, rnd.randrange(12))
        random_ops(f, rnd, rnd.randrange(16))
        base, target, source = state(m, fork_at[1].decode()), state(m), state(f)
        before = last(m)
        took = last(f) != fork_at
        want = reference(base, target, source) if took else ("nothing",)
        got = m.query("select cancho_merge('side')")
        after, now = last(m), state(m)
        kind = want[0]
        seen[kind] += 1
        if kind == "conflict":
            msg = "cancho-db: refused merge-conflict: %d key(s) changed differently on both branches: %s" % (want[1], want[2])
            ok = got[:2] == ("40001", msg) and after == before and now == target
        elif kind == "unique":
            ok = got[:2] == ("23505", "cancho-db: refused merge-constraint") and after == before and now == target
        elif kind == "reference":
            ok = got[:2] == ("23503", "cancho-db: refused merge-constraint") and after == before and now == target
        elif kind == "nothing":
            ok = got[0] is None and got[4] == [[b"0"]] and after == before and now == target
        else:
            ok = got[0] is None and got[4] == [[str(want[2]).encode()]] and now == want[1] and int(after[0]) == int(before[0]) + 1
        if not ok:
            wrong.append((trial, kind, got[:5], want[:2] if kind != "ok" else want[2]))
        m.close()
        f.close()
        srv.stop()
    check("the oracle: %d merges, the engine refuses exactly where the reference does and else holds its result (%s)" % (TRIALS, seen), not wrong, wrong[:3])
    return seen


def full(enc):
    """A record's encoding as tools/verify.py reads it, and its `changes` and `state` besides."""
    r = vpy.Reader(enc)
    r.u16()
    parents = [r.take(32) for _ in range(r.count())]
    r.b16()
    r.u64()
    r.take(32)
    for _ in range(r.count()):
        r.take(32)
    for _ in range(r.count()):
        r.u8()
        r.b16()
    r.take(32)
    r.take(32)
    for _ in range(r.count()):
        r.take(32)
    for _ in range(r.count()):
        tag = r.u8()
        r.take(8) if tag == 1 else r.take(r.u32()) if tag == 2 else None
    return r.take(32), r.take(32)


def commits(path):
    """The log out of the page file: (id, branch, seq, parents, effects, changes, state) of each commit."""
    d = os.path.dirname(path)
    eb.verify_all(path, "merge")
    data = open(os.path.join(d, "log"), "rb").read()
    out, at = [], 40
    while at < len(data):
        (n,) = struct.unpack(">I", data[at:at + 4])
        enc = data[at + 4:at + 4 + n]
        branch, seq, parents, info = vpy.decode(enc)
        out.append((vpy.hashlib.sha256(vpy.DOMAIN + enc).digest(), branch.decode(), seq, parents, info[3]) + full(enc))
        at += 4 + n + 64
    return out


def fixed(d):
    path = os.path.join(d, "fixed.db")
    srv = Server(path, login=True)
    m = client(srv, "main")
    for s in SCHEMA:
        m.query(s)
    m.query("insert into a values (1, 1), (2, 2), (3, 3), (4, 4)")
    m.query("insert into u values (1, 10), (2, 20)")
    m.query("insert into r values (1, 1), (2, 2)")
    fork_at = last(m)
    m.query("select cancho_fork('feat')")
    f = client(srv, "feat")
    nothing = m.query("select cancho_merge('feat')")
    check("a source with no commit since the base: nothing to take, 0, no commit", nothing[4] == [[b"0"]] and last(m) == fork_at, (nothing[:5], last(m)))
    f.query("update a set v = 20 where k = 2")
    f.query("insert into a values (5, 5)")
    f.query("delete from r where k = 2")
    m.query("update a set v = 30 where k = 3")
    tip_m, tip_f = last(m), last(f)
    base, t0, s0 = state(m, fork_at[1].decode()), state(m), state(f)
    r1 = m.query("select cancho_merge('feat')")
    want = reference(base, t0, s0)
    check("a merge into main: the reference's result, and how many keys it took", r1[4] == [[b"3"]] and state(m) == want[1] and state(f) == s0, (r1[:5], want[2]))
    log = commits(path)
    mc = log[-1] if log[-1][1] == "main" else [c for c in log if c[1] == "main"][-1]
    # (`cancho_last_commit()` counts the branch's commits: the last one's seq is one less)
    check("its commit: on main, the next seq, two parents (main's tip, the source's), the effect `call cancho_merge`",
          mc[2] == int(tip_m[0]) and [p.hex() for p in mc[3]] == [tip_m[1].decode(), tip_f[1].decode()] and mc[4] == [(3, b"cancho_merge")],
          (mc[1:3], [p.hex() for p in mc[3]], tip_m, tip_f, mc[4]))
    byid = {c[0]: c for c in log}
    exported = __import__("subprocess").run([os.environ.get("LOGEXPORT", os.path.join(eb.ROOT, "build/logexport")), path, "facts"], capture_output=True, text=True).stdout
    nfacts = sum(1 for line in exported.splitlines()[1:] if line.split("\t")[1] == mc[0].hex())
    check("its facts are the rows it took: one for each of the three keys", nfacts == 3, nfacts)
    check("its `state` is the chain over both parents' states and its `changes`, which are not those of nothing",
          mc[6] == sref.state([byid[mc[3][0]][6], byid[mc[3][1]][6]], mc[5]) and mc[5] != sref.changes([])[1], mc[5:7])
    # a second merge: the row the first one took, changed on main since, is main's (the base is the source's tip the first merge took)
    m.query("update a set v = 200 where k = 2")
    f.query("update a set v = 44 where k = 4")
    r2 = m.query("select cancho_merge('feat')")
    a2 = state(m)["a"]
    check("a second merge of the same branch: its base is the tip the first took, so a row it took and main changed since is main's",
          r2[4] == [[b"1"]] and a2[2] == (2, 200) and a2[4] == (4, 44), (r2[:5], a2))
    # the other way: main into feat
    m.query("insert into a values (6, 6)")
    r3 = f.query("select cancho_merge('main')")
    fa = state(f)["a"]
    check("a merge the other way, main into feat: feat holds main's rows and its own", r3[0] is None and fa[6] == (6, 6) and fa[2] == (2, 200) and fa[3] == (3, 30) and fa[4] == (4, 44),
          (r3[:5], fa))
    # both notes there (main's of feat, feat's of main), main's the later: it is the base, and a row feat changed before it, which main took and changed
    # since, is main's
    f.query("update a set v = 45 where k = 4")
    m.query("select cancho_merge('feat')")
    m.query("update a set v = 46 where k = 4")
    f.query("insert into r values (3, 1)")
    r3c = m.query("select cancho_merge('feat')")
    s3c = state(m)
    check("of the two notes, the later is the base: a row the source changed before it and the target changed since is the target's",
          r3c[4] == [[b"1"]] and s3c["a"][4] == (4, 46) and s3c["r"][3] == (3, 1), (r3c[:5], s3c["a"]))
    # siblings: forked from main at different commits; the earlier fork point is the base
    m.query("select cancho_fork('one')")
    m.query("update a set v = 7 where k = 1")
    m.query("select cancho_fork('two')")
    one, two = client(srv, "one"), client(srv, "two")
    one.query("update u set e = 11 where k = 1")
    two.query("update u set e = 22 where k = 2")
    r4 = one.query("select cancho_merge('two')")
    s4 = state(one)
    check("two branches forked from main at different commits: merged on the earlier fork point (two's change to a, made on main before it forked, is taken)",
          r4[0] is None and s4["u"][1] == (1, 11) and s4["u"][2] == (2, 22) and s4["a"][1] == (1, 7), (r4[:5], s4))
    # no base: a branch of a branch with commits of its own, merged into main, which has neither fork point
    m.query("select cancho_fork('deep')")
    dp = client(srv, "deep")
    dp.query("insert into a values (8, 8)")
    dp.query("select cancho_fork('deeper')")
    dr = client(srv, "deeper")
    dr.query("insert into a values (9, 9)")
    # two fork points both have (deep's from main, deeper's from deep): the later, deeper's, is the base
    dp.query("update a set v = 80 where k = 8")
    r7 = dp.query("select cancho_merge('deeper')")
    check("of two fork points both branches have, the later is the base: a row the target changed after it and the source never did is the target's",
          r7[4] == [[b"1"]] and state(dp)["a"][8] == (8, 80) and state(dp)["a"][9] == (9, 9), (r7[:5], state(dp)["a"]))
    nb = m.query("select cancho_merge('deeper')")
    check("a branch whose fork point is no commit of the target's, and no note: merge-no-base", nb[:2] == ("55000", "cancho-db: refused merge-no-base"), nb[:2])
    # refusals
    m.query("begin")
    intx = m.query("select cancho_merge('feat')")
    m.query("rollback")
    refused = [m.query(q)[:2] for q in ("select cancho_merge('nope')", "select cancho_merge('main')", "select cancho_merge('Feat')",
                                         "select cancho_merge('feat', 'main')", "select cancho_merge('fe' || 'at')")]
    nocall = client(srv, "main", "r:*,w:*,d:*").query("select cancho_merge('feat')")
    nowrite = client(srv, "main", "r:*,w:a,w:r,d:*,c:*,n:*").query("select cancho_merge('feat')")
    check("refused: in a transaction, no such branch, the connection's own, malformed (a capital, two arguments, computed), the call not granted, a table it may not write",
          [intx[:2]] + refused + [nocall[:2], nowrite[:2]] == [
              ("25001", "cancho-db: refused merge-in-transaction"), ("3D000", "cancho-db: refused merge-unknown-branch"),
              ("55000", "cancho-db: refused merge-same-branch")] + [("0A000", "cancho-db: refused merge-malformed")] * 3 + [
              ("42501", "cancho-db: refused effect-denied"), ("42501", "cancho-db: refused merge-denied")],
          [intx[:2]] + refused + [nocall[:2], nowrite[:2]])
    # a unique value the source gave a row that the target gave another since; a row the source took out that the target references since
    m.query("select cancho_fork('uq')")
    uq = client(srv, "uq")
    uq.query("insert into u values (6, 99)")
    m.query("insert into u values (7, 99)")
    un = m.query("select cancho_merge('uq')")
    m.query("delete from u where k = 7")
    uq.query("delete from a where k = 6")
    m.query("insert into r values (7, 6)")
    rb = m.query("select cancho_merge('uq')")
    check("a unique value taken on the target since (23505), a row the target references since taken out by the source (23503): merge-constraint",
          un[:2] == ("23505", "cancho-db: refused merge-constraint") and rb[:2] == ("23503", "cancho-db: refused merge-constraint"), (un[:2], rb[:2]))
    uq.close()
    f.query("create table extra (k integer primary key)")
    sd = m.query("select cancho_merge('feat')")
    check("a schema that differs: merge-schema-differs", sd[:2] == ("55000", "cancho-db: refused merge-schema-differs"), sd[:2])
    for c in (m, f, one, two, dp, dr):
        c.close()
    out = eb.verify_all(path, "merge")
    check("the log of forks and merges verifies at L1 and L2 for the three verifiers", all(o.startswith("ok commits=") and "level=2" in o for o in out), out)
    # a restart: the notes are in the trees
    srv.stop()
    srv = Server(path, login=True)
    m, one = client(srv, "main"), client(srv, "one")
    one.query("update a set v = 40 where k = 4")
    m.query("update a set v = 71 where k = 3")
    r5 = m.query("select cancho_merge('one')")
    s5 = state(m)
    check("after a restart, a merge of a branch forked from main: its rows, and what it merged from another", r5[0] is None and s5["a"][4] == (4, 40) and s5["a"][3] == (3, 71)
          and s5["u"][2] == (2, 22), (r5[:5], s5))
    # a row changed on both since that merge: a conflict, named
    one.query("update a set v = 50 where k = 5")
    m.query("update a set v = 55 where k = 5")
    r6 = m.query("select cancho_merge('one')")
    check("a row changed on both since the last merge (its note is the base): merge-conflict naming it",
          r6[:2] == ("40001", "cancho-db: refused merge-conflict: 1 key(s) changed differently on both branches: a [5]"), (r6[:5], state(m)["a"], state(one)["a"]))
    m.close()
    one.close()
    srv.stop()
    out = eb.verify_all(path, "merge")
    check("and the log verifies again (three verifiers, L2)", all(o.startswith("ok commits=") and "level=2" in o for o in out), out)


def big(i, n):
    """A text of `n` bytes, the `i`th of its kind."""
    return "".join("merged value %d, %d; " % (i, j) for j in range(n // 10 + 1))[:n]


def large(d):
    """Large values through a fork and a merge (docs/m3-engine.md 6dh). The two branches share the tree they forked from, parts and the counter of ids with it:
    each then gives the next id to a value of its own, so a merge that took the source's references as they are would read the target's values under them. A
    merge writes what it takes under ids of the target's; a row both sides set to one large value, each under an id of its own, is no conflict."""
    path = os.path.join(d, "large.db")
    srv = Server(path, login=True)
    m = client(srv, "main")
    m.query("create table big (k integer primary key, v text, n integer)")
    for k, n in ((1, 3000), (2, 900), (3, 20000)):
        m.query("insert into big values (%d, '%s', 0)" % (k, big(k, n)))
    fork_at = last(m)
    m.query("select cancho_fork('lside')")
    f = client(srv, "lside")
    m.query("update big set v = '%s' where k = 2" % big(20, 5000))
    f.query("update big set v = '%s' where k = 1" % big(10, 6000))
    f.query("insert into big values (4, '%s', 4)" % big(40, 40000))
    f.query("update big set n = 9 where k = 3")
    m.query("insert into big values (5, '%s', 5)" % big(50, 2000))
    f.query("insert into big values (5, '%s', 5)" % big(50, 2000))
    before = last(m)
    side = rows(f, "select k, v, n from big order by k")
    r = m.query("select cancho_merge('lside')")
    want = [[b"1", big(10, 6000).encode(), b"0"], [b"2", big(20, 5000).encode(), b"0"], [b"3", big(3, 20000).encode(), b"9"], [b"4", big(40, 40000).encode(), b"4"],
            [b"5", big(50, 2000).encode(), b"5"]]
    got = rows(m, "select k, v, n from big order by k")
    check("a merge of large values: the source's taken whole under ids of the target's, the target's own kept, one value set alike on both sides no conflict",
          r[0] is None and r[4] == [[b"3"]] and got == want and rows(f, "select k, v, n from big order by k") == side, (r[:5], [[x[:20] for x in g] for g in got]))
    old = rows(m, "select k, v from big as of '%s' order by k" % before[1].decode())
    base = rows(m, "select k, v from big as of '%s' order by k" % fork_at[1].decode())
    check("AS OF before the merge and at the fork, main reads the values it had then",
          old == [[b"1", big(1, 3000).encode()], [b"2", big(20, 5000).encode()], [b"3", big(3, 20000).encode()], [b"5", big(50, 2000).encode()]]
          and base == [[b"1", big(1, 3000).encode()], [b"2", big(2, 900).encode()], [b"3", big(3, 20000).encode()]], ([x[0] for x in old], [x[0] for x in base]))
    # both sides change one row to two large values: a conflict, and nothing taken
    m.query("update big set v = '%s' where k = 4" % big(41, 7000))
    f.query("update big set v = '%s' where k = 4" % big(42, 7000))
    r = m.query("select cancho_merge('lside')")
    check("both sides set a row to two large values: a conflict, the target as it was", r[0] is not None and rows(m, "select v from big where k = 4") == [[big(41, 7000).encode()]], r[:3])
    srv.stop()
    srv = Server(path, login=True)
    m, f = client(srv, "main"), client(srv, "lside")
    check("after a restart both branches read their values whole",
          rows(m, "select k, v, n from big order by k")[:4] == want[:3] + [[b"4", big(41, 7000).encode(), b"4"]] and rows(f, "select v from big where k = 4") == [[big(42, 7000).encode()]],
          "")
    srv.stop()


def main():
    with tempfile.TemporaryDirectory() as d:
        large(d)
        fixed(d)
        oracle(d)
    if ew.FAILED:
        print("FAIL engine merge: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine merge")
    return 0


if __name__ == "__main__":
    sys.exit(main())
