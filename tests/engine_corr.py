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
  * 6dp's shapes (`engine_shapes`) by the extended protocol with parameters, their rows, types and names as PostgreSQL gives them; their long and deep forms
    (`engine_shapes.shapes_long`) by both protocols, each answered or refused with a SQLSTATE and the server going on. Found after the build: a UNION ordered as a
    whole whose items share a name, `strpos` with a parameter used twice (one use beside `''`), and an ambiguous name refused by its tag (PostgreSQL's 42702).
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
# 6dp's shapes by the extended protocol, with parameters (gate 4): a UNION ordered and cut by $2, a two-level count, a multi-key json_agg, a cast of a scalar
# subquery and one in parentheses, all of them inside jsonb_pretty; each with the names PostgreSQL gives its columns (RowDescription), measured with psql
SHAPED = [("select id, nm from sha where g = $1 union all select id, nm from shb where w = $1 order by 2, 1 limit $2", ["1", "4"], [b"id", b"nm"]),
          ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g and q.id <> $1)) as n from sha a order by 1", ["5"], [b"id", b"n"]),
          ("select g, json_agg(nm order by p desc nulls last, id) from sha where id > $1 group by g order by 1", ["2"], [b"g", b"json_agg"]),
          ("select (select count(*) from sha where g = $1)::text, ((select max(nm) from shb where w = $2))", ["1", "2"], [b"count", b"max"]),
          ("select jsonb_pretty(json_build_object('n', (select count(*) from shb f where f.p in (select id from sha q where q.g = $1))::text, 'j', "
           "(select json_agg(nm order by g, id) from sha where id < $2))::jsonb)", ["2", "6"], [b"jsonb_pretty"]),
          ("select o.id from sha o where exists (select 1 from shb l where l.nm = o.nm || $1) union select id from shc where g = $2 order by 1 desc", [".x", "2"], [b"id"]),
          # found after the build (6dp 7, 8): a UNION ordered as a whole whose items share a name; strpos with a parameter used twice, empty and not
          ("select id, nm, nm from sha where g = $1 union all select id, 'y', 'z' from shb order by 1, 2 limit $2", ["1", "6"], [b"id", b"nm", b"nm"]),
          ("select id from shb where ($1 = '' or strpos(lower(nm), lower($1)) > 0) and w = $2 order by id", ["", "1"], [b"id"]),
          ("select id, strpos(nm, $2) from shb where ($1 = '' or strpos(lower(nm), lower($1)) > 0) order by id", ["X", "."], [b"id", b"strpos"]),
          # (6dp 9: quiet calls in a left join's WHERE, in a derived table of DISTINCT ON under correlated counts, ordered by the items' aliases)
          ("select x.id as k, x.nm as n, (select count(*) from shb f where f.p = x.id) as c1, (select count(*) from shc c where c.g = x.g) as c2 from (select distinct on (a.id) a.id, a.nm, a.g, b.nm as bn"
           " from sha a left join shb b on b.id = a.p where ($1 = '' or strpos(lower(a.nm), lower($1)) > 0 or b.nm = upper($1)) and a.id between $2 and $3 order by a.id, b.nm) x order by n, k",
           ["", "2", "7"], [b"k", b"n", b"c1", b"c2"]),
          ("select x.id as k, x.nm as n, (select count(*) from shb f where f.p = x.id) as c1 from (select distinct on (a.id) a.id, a.nm, a.g from sha a left join shb b on b.id = a.p"
           " where ($1 = '' or strpos(lower(a.nm), lower($1)) > 0 or b.nm = upper($1)) and a.id between $2 and $3 order by a.id, b.nm) x order by c1 desc, k", ["X", "1", "8"], [b"k", b"n", b"c1"])]
# (6dp 7: a name two output columns have is PostgreSQL's 42702, and refused by its name, as any ambiguous name is by the engine's server)
AMBIG = "select id, nm, nm from sha union all select id, nm, nm from shb order by nm"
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
    shsetup = [x[0] for x in ec.engine_shapes.lists(ec.P)[0] if str(x[0]).startswith(("create table", "insert into"))]
    for s in shsetup:
        pg.query(s)
    swant = [pg.query(ec.P(sql, *params)) for sql, params, _ in SHAPED]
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
        # 6dp: the shapes by the extended protocol, and their long and deep forms by both protocols, in a server of their own
        srv = Server(os.path.join(d, "shapes.db"), login=True)
        c = Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main")
        made_s = [c.query(s) for s in shsetup]
        sgot = [c.extended(sql, params) for sql, params, _ in SHAPED]
        sambig = c.extended(AMBIG, [])
        slongs = ec.engine_shapes.shapes_long()
        ssimple = [tried(lambda: c.query(s)) for s in slongs]
        sext = [tried(lambda: c.extended(s, [])) for s in slongs]
        skept = c.status
        salive = tried(lambda: Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main"))
        safter = tried(lambda: salive.query("select count(*) from shw")) if isinstance(salive, Client) else salive
        if isinstance(salive, Client):
            tried(lambda: salive.close())
        tried(lambda: c.close())
        tried(lambda: srv.stop())
        check("6dp's shapes by the extended protocol with parameters (a UNION ordered and cut by a parameter, a two-level count, a json_agg of two keys, a cast of a "
              "scalar subquery and one in parentheses, inside jsonb_pretty, an EXISTS keyed by `||`; a UNION ordered whose items share a name, strpos with a parameter used twice, quiet calls in a left join's WHERE under DISTINCT ON and correlated counts): the rows, the types and the names PostgreSQL gives",
              all(m[0] is None for m in made_s) and all(g[0] is None and w[0] is None and g[4] == w[2] and g[3] == w[1] and g[2] == names for g, w, (_, _, names) in zip(sgot, swant, SHAPED)),
              [(g[0], g[1], g[2], g[3], w[1], g[4][:3], w[2][:3]) for g, w in zip(sgot, swant)])
        check("a UNION ordered as a whole by a name two of its columns have: refused `ambiguous-column`, where PostgreSQL says 42702",
              sambig[0] == "0A000" and sambig[1] == "cancho-db: refused ambiguous-column" and pg.query(AMBIG)[0] == "42702", (sambig[:2], pg.query(AMBIG)[0]))
        check("%d long and deep forms of 6dp's shapes, by the simple and the extended protocol: each answered or refused with a SQLSTATE, the connection kept, and the "
              "server answering a new connection after them" % len(slongs),
              all((a[0] is not None) != (a[5] is not None) for a in ssimple + sext) and skept != "closed" and safter[0] is None and safter[4] == [[b"300"]],
              ([(a[0], a[5]) for a in ssimple + sext if (a[0] is not None) == (a[5] is not None)][:4], skept, safter[:1], safter[4]))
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
