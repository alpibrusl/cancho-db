#!/usr/bin/env python3
"""What an `in` of a UNION past 48 values costs (docs/m3-engine.md 6dw), the engine beside PostgreSQL.

    PG_E2E_PORT=5594 python3 scripts/measure_insub.py build/enginecheck [SIZES]

For each size N (default 50, 500, 5000, 20000) a page file of its own and a PostgreSQL database of its own are given the same tables: `pal` of ids 1 to N,
`crew` of `('t', 1..N)`, `seat` of the odd ids up to N in box 1 and the even ones in box 2, `mute` of 20 pairs. Each statement below is run by the test
program in a process of its own over the committed page file, best of three, less the time of the process alone; and by PostgreSQL 16 over one connection,
best of three. The rows of both are compared. Nothing else is asserted: it is the table the design note reads.

  shape   the client's shape: an `in` of a UNION of two self-joins under an OR, beside a correlated NOT EXISTS, ORDER BY and LIMIT 200
  count   the same `in` under `count(*)`, no OR and no NOT EXISTS
  plain   `count(*)` over an `in` of one SELECT of one table (6do's room, as before)
  join    the self-join alone, counted: a join's first table filtered by its own condition first (6dw 2)
  left    the shape beside a LEFT JOIN of `look` (the odd ids, half of N) by its key, its columns under coalesce (6dw 4): the nested loop reads `look` whole
          for each row of `pal`, so it is quadratic, and past 6dt's 2^28 of a join's work it is refused `engine-too-big`

The NOT EXISTS's correlation is an OR, so its room is read unkeyed (6do 6): every row of `pal` that matches none visits every pair of `mute`, and past
1,000,000 visits the statement is refused `engine-too-big` (at 20,000 rows, 50 pairs are past it). That bound is 6do's, not the `in`'s.
"""
import os
import subprocess
import sys
import tempfile
import time

EC = sys.argv[1]
SIZES = [int(x) for x in sys.argv[2:]] or [50, 500, 5000, 20000]
sys.argv = [sys.argv[0], EC]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tests"))
import engine_check as ec  # noqa: E402  (PostgreSQL's client and the database's making)

NOTEX = "and not exists (select 1 from mute b where (b.a = 1 and b.b = p.id) or (b.a = p.id and b.b = 1)) "
UNION = ("select m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = 1 "
         "union select a2.id from seat a1 join seat a2 on a1.box = a2.box where a1.id = 1")
STMTS = [
    ("shape", "select p.id from pal p where (p.id = 1 or p.id in (" + UNION + ")) " + NOTEX + "order by p.id limit 200"),
    ("count", "select count(*) from pal p where p.id in (" + UNION + ")"),
    ("plain", "select count(*) from pal p where p.id in (select id from crew)"),
    ("join", "select count(*) from crew m1 join crew m2 on m1.team = m2.team where m1.id = 1"),
    ("left", "select p.id, coalesce(v.tone, -1), coalesce(v.hue, '-') from pal p left join look v on v.id = p.id where (p.id = 1 or (p.id in (" + UNION + ") "
     + NOTEX + ")) order by p.id limit 200"),
]


def setup(n):
    out = ["create table pal (id bigint primary key, nick text)",
           "create table crew (team text, id bigint, primary key (team, id))",
           "create table seat (box bigint, id bigint, primary key (box, id))",
           "create table mute (a bigint, b bigint, primary key (a, b))",
           "create table look (id bigint primary key, tone bigint, hue text)",
           "insert into mute select 1, g * 7 from generate_series(1, 10) g",
           "insert into mute select g * 11, 1 from generate_series(1, 10) g"]
    for a in range(1, n + 1, 50000):
        z = min(n, a + 49999)
        out += ["insert into pal select g, 'n' || g from generate_series(%d, %d) g" % (a, z),
                "insert into crew select 't', g from generate_series(%d, %d) g" % (a, z),
                "insert into seat select 2 - g %% 2, g from generate_series(%d, %d) g" % (a, z),
                "insert into look select g, g * 10, 'h' from generate_series(%d, %d, 2) g" % (a if a % 2 else a + 1, z)]
    return out


def engine_rows(out):
    lines = out.split("\n")
    head = lines[0] if lines else ""
    return head, [x for x in lines if x.startswith("R ")]


def main():
    db = "cdb_measure_insub"
    print("| N | statement | engine (ms) | PostgreSQL 16 (ms) | rows |")
    print("|---|---|---|---|---|")
    for n in SIZES:
        ec.admin("drop database if exists %s" % db)
        ec.admin("create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" % db)
        pg = ec.Pg(db)
        for s in setup(n):
            if pg.query(s)[0]:
                raise SystemExit("measure_insub: PostgreSQL: " + s)
        pg.query("analyze")
        with tempfile.TemporaryDirectory() as d:
            pf = os.path.join(d, "m.db")
            r = subprocess.run([EC, pf], input="\n".join(setup(n) + ["!commit"]) + "\n", capture_output=True, text=True)
            if "committed" not in r.stdout:
                raise SystemExit("measure_insub: the engine's tables were not made")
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
                print("| %d | %s | %s | %.1f | %s |" % (n, name, "refused" if head.startswith("refused") else "%.1f" % (1000 * (best - base)), 1000 * pbest, what))
        pg.s.close()
        ec.admin("drop database if exists %s" % db)


if __name__ == "__main__":
    main()
