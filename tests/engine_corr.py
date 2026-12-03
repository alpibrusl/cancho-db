#!/usr/bin/env python3
"""Correlated subqueries through the engine's server (docs/m3-engine.md 6do): joins against the room, by the extended protocol.

    PG_E2E_PORT=5532 python3 tests/engine_corr.py ENGINE_SERVER ENGINECHECK

  * Beside PostgreSQL (each statement run on both, the rows the same): a correlated EXISTS with a parameter among the kept conjuncts, a count by a key, a NOT
    EXISTS whose WHERE is an OR of conjunctions with a parameter used twice, `in` with nulls on both sides, the latest value of a key by ORDER BY ... LIMIT 1,
    each past the text forms (200 rows, ~130 keys).
  * Refused with their tags: a join of the room past the rows it may visit (`engine-too-big`); a token that may not read the subquery's table, 42501.
  * Long statements the pass refuses (`engine_check.corr_long`: many scalar subqueries, EXISTS, `in`s and items, long text, deep nesting), by the simple and
    the extended protocol: each answered or refused with a SQLSTATE, the connection kept and the server answering after them (found after the build: a region
    of src/corr.cho trapped at 1,044 bytes and the server's process ended).
  * The server's log, whose commits are the tables' rows, verified (the reads through the room are no commits, and leave the log as it was).
"""
import os
import sys
import tempfile

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_wire as ew  # noqa: E402  (the server, the client, the checks)

check, Server, Client, mint, ec = ew.check, ew.Server, ew.Client, ew.mint, ew.ec

SETUP = ["create table cq1 (k integer primary key, y integer, s integer)",
         "create table cq2 (k integer primary key, j integer, z integer, t text)",
         "insert into cq1 values " + ", ".join("(%d, %s, %s)" % (k, "null" if k % 31 == 0 else k % 89, k % 4) for k in range(1, 201)),
         "insert into cq2 values " + ", ".join("(%d, %s, %d, %s)" % (k, "null" if k % 43 == 0 else (k * 3) % 131, k % 4, "null" if k % 17 == 0 else "'u%d'" % (k % 7)) for k in range(1, 201))]

ASKED = [("select count(*) from cq1 o where exists (select 1 from cq2 w where w.j = o.y and w.z <> $1)", ["1"]),
         ("select o.k, (select count(*) from cq2 w where w.j = o.y) from cq1 o where o.k > $1 order by 1", ["150"]),
         ("select count(*) from cq1 o where not exists (select 1 from cq2 w where (w.j = $1 and w.z = o.s) or (w.z = $1 and w.j = o.y))", ["2"]),
         ("select o.k, o.y in (select w.j from cq2 w where w.z = o.s), o.y not in (select j from cq2) from cq1 o where o.k < $1 order by 1", ["60"]),
         ("select o.k, (select w.t from cq2 w where w.j = o.y order by w.k desc limit 1) from cq1 o order by 1", [])]
BOUND = "select count(*) from cq1 o where not exists (select 1 from cq2 w join cq2 v on v.z = w.z where w.j > o.s and v.k > o.k)"


def main():
    ec.admin("drop database if exists cdb_corr")
    ec.admin("create database cdb_corr encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0")
    pg = ec.Pg("cdb_corr")
    for s in SETUP:
        pg.query(s)
    want = []
    for sql, params in ASKED:
        err, _, rows, _ = pg.query(ec.P(sql, *params) if params else sql)
        want.append((err, rows))
    perr = pg.query(BOUND)[0]
    pmine = pg.query("select k, y from cq1 where k = 40")[2]
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "corr.db")
        srv = Server(path, login=True)
        c = Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main")
        made = [c.query(s) for s in SETUP]
        got = [c.extended(sql, params) for sql, params in ASKED]
        bound = c.extended(BOUND, [])
        reader = Client(srv.port, password=mint("password", "--effects", "r:cq1,r:cq1.*"), database="main")
        denied = reader.extended(ASKED[0][0], ASKED[0][1])
        mine = reader.extended("select k, y from cq1 where k = $1", ["40"])
        reader.close()
        c.close()
        srv.stop()
        check("correlated subqueries through the server by the extended protocol, past the text forms: EXISTS with a parameter kept, a count by a key, NOT EXISTS of an OR of "
              "conjunctions with a parameter used twice, `in` with nulls on both sides, the latest value of a key; each as PostgreSQL answers it",
              [m[0] for m in made] == [None] * len(SETUP) and all(g[0] is None and g[4] == w[1] for g, w in zip(got, want)) and all(w[0] is None for w in want),
              [(g[0], g[4][:4], w[1][:4]) for g, w in zip(got, want)])
        check("past the rows its joins may visit, a statement refused engine-too-big (PostgreSQL answers it); a token that may not read the subquery's table refused 42501, "
              "and the one table it may read answered",
              perr is None and bound[0] == "0A000" and "engine-too-big" in (bound[1] or "") and denied[0] == "42501" and mine[0] is None and mine[4] == pmine,
              (perr, bound[:2], denied[:2], mine[:1], mine[4]))
        ew.verified(d, path, SETUP, "a server that answered correlated subqueries", login=True)
        # long statements the pass refuses, on the gate's own tables, in a server of their own (6do As built, found after the build)
        srv = Server(os.path.join(d, "long.db"), login=True)
        c = Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main")
        longs = ec.corr_long()
        made_l = [c.query(s) for s in [x[0] for x in ec.CORRFIXED if str(x[0]).startswith(("create table", "insert into"))]]
        def tried(f):
            # a server whose process ended answers nothing: the connection's error stands for the answer, and fails the check
            try:
                return f()
            except OSError as x:
                return (None, type(x).__name__, None, None, [], None, None)
        simple = [tried(lambda: c.query(s)) for s in longs]
        ext = [tried(lambda: c.extended(s, [])) for s in longs]
        kept = c.status
        alive = tried(lambda: Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main"))
        after = tried(lambda: alive.query("select count(*) from cro")) if isinstance(alive, Client) else alive
        if isinstance(alive, Client):
            tried(lambda: alive.close())
        tried(lambda: c.close())
        tried(lambda: srv.stop())
        check("%d long statements the pass refuses, by the simple and the extended protocol: each answered or refused with a SQLSTATE, the connection kept, and the "
              "server answering a new connection after them" % len(longs),
              all(m[0] is None for m in made_l) and all((a[0] is not None) != (a[5] is not None) for a in simple + ext) and kept != "closed"
              and after[0] is None and after[4] == [[b"300"]],
              ([(a[0], a[5]) for a in simple + ext if (a[0] is not None) == (a[5] is not None)][:4], kept, after[:1], after[4]))
    ec.admin("drop database if exists cdb_corr")
    if ew.FAILED:
        print("FAIL engine corr: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine corr")
    return 0


if __name__ == "__main__":
    sys.exit(main())
