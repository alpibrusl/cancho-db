#!/usr/bin/env python3
"""What a join of a table by its key costs (docs/m3-engine.md 6dx), the engine beside PostgreSQL.

    PG_E2E_PORT=5595 python3 scripts/measure_keyjoin.py build/enginecheck [SIZES]

For each size N (default 50, 500, 5000, 7000, 10000, 20000, 100000) a page file of its own and a PostgreSQL database of its own are given the same tables:
`pal` of ids 1 to N, `look` of the odd ids (half of N, keyed by `id`, a `tone` of ten times the id), `crew` of `('t', 1..N)` (a key of two columns) and
`seat` of `(id % 1000, id)` with a plain index on its first column (`box`, a value a thousand rows share at most). Each statement below is run by the test program in a process of its
own over the committed page file, best of three, less the time of the process alone; and by PostgreSQL 16 over one connection, best of three. The rows of
both are compared. Nothing else is asserted: it is the table the design note reads.

  left    6dw's `left` of scripts/measure_insub.py: the shape beside a LEFT JOIN of `look` by its key, its columns under coalesce
  lplain  `pal left join look on look.id = pal.id`, no subquery, counted
  inner   `pal join look on look.id = pal.id`, counted
  comma   `from pal, look where look.id = pal.id`: the WHERE's equality, not an ON's
  three   three tables: `pal`, `look` by its key, `crew` by both columns of its key
  plainix `pal join seat on seat.box = pal.id`: a column of a plain index, a thousand rows a value
  noindex `pal join look on look.tone = pal.id`: a column of no index
  orex    6dz: `exists` of `mute2` (100 pairs, past the 48 values of the text forms, so a room) whose WHERE is an OR of two conjunctions, each
          binding a column of `mute2` to `pal.id`, counted
  ornotex 6dz: the same `not exists` alone, counted
  leftnx  6eb: `left` without its NOT EXISTS: the `in` of a UNION beside the LEFT JOIN
  inunion 6eb: the `in` of a UNION alone, `pal` with no LEFT JOIN and no NOT EXISTS, counted
  upart   6eb: the UNION's first part alone, counted (the self-join of `crew`)
  union   6eb: the UNION alone, counted
  uload   6eb: `crew` read as a join's second table and no row of the first kept: what reading it costs
  uscan   6eb: `crew` read whole, counted

MEASURE_ONLY=left,orex (names joined by commas) runs those statements only.
"""
import os
import subprocess
import sys
import tempfile
import time

EC = sys.argv[1]
SIZES = [int(x) for x in sys.argv[2:]] or [50, 500, 5000, 7000, 10000, 20000, 100000]
sys.argv = [sys.argv[0], EC]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tests"))
import engine_check as ec  # noqa: E402  (PostgreSQL's client and the database's making)

NOTEX = "and not exists (select 1 from mute b where (b.a = 1 and b.b = p.id) or (b.a = p.id and b.b = 1)) "
UNION = ("select m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = 1 "
         "union select a2.id from seat2 a1 join seat2 a2 on a1.box = a2.box where a1.id = 1")
STMTS = [
    ("left", "select p.id, coalesce(v.tone, -1), coalesce(v.hue, '-') from pal p left join look v on v.id = p.id where (p.id = 1 or (p.id in (" + UNION + ") "
     + NOTEX + ")) order by p.id limit 200"),
    ("leftnx", "select p.id, coalesce(v.tone, -1), coalesce(v.hue, '-') from pal p left join look v on v.id = p.id where (p.id = 1 or (p.id in ("
     + UNION + "))) order by p.id limit 200"),
    ("inunion", "select count(*) from pal p where p.id in (" + UNION + ")"),
    ("upart", "select count(*) from crew m1 join crew m2 on m1.team = m2.team where m1.id = 1"),
    ("union", "select count(*) from (" + UNION + ") u"),
    ("uload", "select count(*) from pal m1 join crew m2 on true where m1.id = 0"),
    ("uscan", "select count(*) from crew"),
    ("lplain", "select count(*), count(v.id), max(coalesce(v.tone, 0)) from pal p left join look v on v.id = p.id"),
    ("inner", "select count(*), max(v.tone) from pal p join look v on v.id = p.id"),
    ("comma", "select count(*) from pal p, look v where v.id = p.id"),
    ("three", "select count(*), count(c.id) from pal p join look v on v.id = p.id left join crew c on c.team = 't' and c.id = v.id"),
    ("plainix", "select count(*) from pal p join seat s on s.box = p.id"),
    ("noindex", "select count(*) from pal p join look v on v.tone = p.id"),
    ("orex", "select count(*) from pal p where " + NOTEX[8:].replace("mute", "mute2")),
    ("ornotex", "select count(*) from pal p where " + NOTEX[4:].replace("mute", "mute2")),
]
if os.environ.get("MEASURE_ONLY"):
    STMTS = [s for s in STMTS if s[0] in os.environ["MEASURE_ONLY"].split(",")]


def setup(n):
    out = ["create table pal (id bigint primary key, nick text)",
           "create table crew (team text, id bigint, primary key (team, id))",
           "create table seat2 (box bigint, id bigint, primary key (box, id))",
           "create table seat (id bigint primary key, box bigint)",
           "create index seat_box on seat (box)",
           "create table mute (a bigint, b bigint, primary key (a, b))",
           "create table look (id bigint primary key, tone bigint, hue text)",
           "insert into mute select 1, g * 7 from generate_series(1, 10) g",
           "insert into mute select g * 11, 1 from generate_series(1, 10) g",
           "create table mute2 (a bigint, b bigint, primary key (a, b))",
           "insert into mute2 select 1, g * 7 from generate_series(1, 50) g",
           "insert into mute2 select g * 11, 1 from generate_series(1, 50) g"]
    for a in range(1, n + 1, 50000):
        z = min(n, a + 49999)
        out += ["insert into pal select g, 'n' || g from generate_series(%d, %d) g" % (a, z),
                "insert into crew select 't', g from generate_series(%d, %d) g" % (a, z),
                "insert into seat2 select 2 - g %% 2, g from generate_series(%d, %d) g" % (a, z),
                "insert into seat select g, g %% 1000 from generate_series(%d, %d) g" % (a, z),
                "insert into look select g, g * 10, 'h' from generate_series(%d, %d, 2) g" % (a if a % 2 else a + 1, z)]
    return out


def engine_rows(out):
    lines = out.split("\n")
    head = lines[0] if lines else ""
    return head, [x for x in lines if x.startswith("R ")]


def main():
    db = "cdb_measure_keyjoin"
    print("| N | statement | engine (ms) | PostgreSQL 16 (ms) | rows |")
    print("|---|---|---|---|---|")
    for n in SIZES:
        ec.admin("drop database if exists %s" % db)
        ec.admin("create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" % db)
        pg = ec.Pg(db)
        for s in setup(n):
            if pg.query(s)[0]:
                raise SystemExit("measure_keyjoin: PostgreSQL: " + s)
        pg.query("analyze")
        with tempfile.TemporaryDirectory() as d:
            pf = os.path.join(d, "m.db")
            r = subprocess.run([EC, pf], input="\n".join(setup(n) + ["!commit"]) + "\n", capture_output=True, text=True)
            if "committed" not in r.stdout:
                raise SystemExit("measure_keyjoin: the engine's tables were not made")
            base = None
            for _ in range(3):
                t = time.perf_counter()
                subprocess.run([EC, pf], input="!mark\n", capture_output=True, text=True)
                dt = time.perf_counter() - t
                base = dt if base is None else min(base, dt)
            for name, sql in STMTS:
                best = None
                for _ in range(3):
                    t = time.perf_counter()
                    r = subprocess.run([EC, pf], input=sql + "\n", capture_output=True, text=True)
                    dt = time.perf_counter() - t
                    best = dt if best is None else min(best, dt)
                head, rows = engine_rows(r.stdout)
                pbest = None
                for _ in range(3):
                    t = time.perf_counter()
                    err, _, prows, _ = pg.query(sql)
                    dt = time.perf_counter() - t
                    pbest = dt if pbest is None else min(pbest, dt)
                same = not head.startswith("refused") and err is None and rows == ["R " + (" ".join(v.hex() for v in pr)) for pr in prows]
                what = "%d, the same" % len(prows) if same else "%s; PostgreSQL %s %d" % (head, err, len(prows or []))
                print("| %d | %s | %s | %.1f | %s |" % (n, name, head if head.startswith("refused") else "%.1f" % (1000 * (best - base)), 1000 * pbest, what), flush=True)
        pg.s.close()
        ec.admin("drop database if exists %s" % db)


if __name__ == "__main__":
    main()
