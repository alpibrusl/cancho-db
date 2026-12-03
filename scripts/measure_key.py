#!/usr/bin/env python3
"""A read by the first column of a key of several (docs/m3-engine.md 6cu): the time of a statement over the engine's server, against a key of one column.

    python3 scripts/measure_key.py build/engine

A server on a page file of its own is given a table `kg` of 20,000 rows whose key is two columns (a text of 200 values, then an integer), and one `kk` of
20,000 whose key is one integer; each statement is run 20 times by the simple protocol and the mean is printed in milliseconds. Nothing is asserted: it is the
table the design note reads.

    python3 scripts/measure_key.py build/engine times

The same, for docs/m3-engine.md 6di: a table `kt` of 10,000 rows with a `timestamptz`, and a select of all of them with `to_char`, with a time plus an interval,
with `at time zone`, and a count by a window back from now(), each beside the same select without it.

    python3 scripts/measure_key.py build/engine derived

The same, for docs/m3-engine.md 6dj: tables `kd` of 10,000 rows and `ke` of 20,000, and SELECTs of a derived table over each (whole, counted with a condition,
grouped, sorted with a LIMIT, nested two deep, DISTINCT ON), each beside the same select on the table: what the room for derived tables costs, and whether it grows
with the rows as the table's own reading does.

    python3 scripts/measure_key.py build/engine statements

The same, for docs/m3-engine.md 6dk: a table `si` of 10,000 rows copied into an empty table by one `insert ... select`, against the same rows inserted one
statement each in one transaction (a round trip a statement, as a client that reads and writes would), three times each, the table emptied between.

    python3 scripts/measure_key.py build/engine functions

The same, for docs/m3-engine.md 6dl: tables `kf` and `kh` of the same 10,000 rows, a self-join of `kf` beside the same join of `kf` with `kh`; `md5`, `left` and
`right` over 10,000 rows beside the plain SELECT; `count(distinct ...)` beside `count(...)`; `string_agg` in groups, and the composition of them a client writes.

    python3 scripts/measure_key.py build/engine json

The same, for docs/m3-engine.md 6dm: a table `kj` of 10,000 rows; `json_build_object` of each row beside the plain SELECT, `lower` and `upper`, a cast to `jsonb`
and `jsonb_pretty` of each row's object, `json_agg(... order by ...)` in groups and over 2,000 rows beside `string_agg`, the composition a client writes (an
object of scalar subqueries around an ordered `json_agg`), the statement's time when it is refused as too big (the answer past 65,535 bytes), `jsonb_pretty`
of an array of 500 objects, and an ORDER BY of `lower(coalesce(...))` beside one of the column.

    python3 scripts/measure_key.py build/engine nextval

The same, for docs/m3-engine.md 6dn: 2,000 draws `select nextval(...)` from a sequence `kq`, by the simple protocol and by the extended (Parse, Bind,
Execute, Sync), each outside a transaction (a commit to the log a draw) and inside one (one commit at the end), beside 2,000 `select 1`; three times each, the
draws a second printed.

    python3 scripts/measure_key.py build/engine correlated

The same, for docs/m3-engine.md 6do: tables `kc` and `kw` of 10,000 rows each; a correlated EXISTS, NOT EXISTS, count and `in` of each row of `kc` over `kw`,
keyed (the room's rows found by halving) and unkeyed (every row of the room visited, under the bound), beside a count of `kc`; and the time of the statement the
bound refuses (`engine-too-big`). Three times each, the mean printed with the first line of the answer.

    python3 scripts/measure_key.py build/engine shapes

The same, for docs/m3-engine.md 6dp: tables `ku` and `kv` of 10,000 rows, a UNION ALL of the two ordered and cut as a whole (by the key and by a text) and
a UNION of them, beside the plain SELECT and the UNION ALL uncut; a count two levels down over each of the 1,000 rows of `kp` (`km` of 10,000 rows within),
and an EXISTS two levels down lifted, unkeyed (past the bound) and keyed; a json_agg of one, two and three keys over 10,000 rows of integers, and over 2,000
rows of text beside a string_agg, and the time of the one refused as too big (10,000 texts).
"""
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time


def message(t, body):
    return t + struct.pack(">I", len(body) + 4) + body


def main():
    server = sys.argv[1]
    with tempfile.TemporaryDirectory() as d:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        p = subprocess.Popen([server, os.path.join(d, "key.db"), str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            if p.stderr.readline() != b"listening\n":
                raise SystemExit("measure_key: the server did not start")
            c = socket.create_connection(("127.0.0.1", port))
            buf = [b""]

            def ready():
                while True:
                    while len(buf[0]) < 5 or len(buf[0]) < 1 + struct.unpack(">I", buf[0][1:5])[0]:
                        buf[0] += c.recv(65536)
                    n = struct.unpack(">I", buf[0][1:5])[0]
                    t, buf[0] = buf[0][0:1], buf[0][1 + n:]
                    if t == b"Z":
                        return

            def q(sql):
                c.sendall(message(b"Q", sql.encode() + b"\0"))
                ready()

            body = struct.pack(">I", 196608) + b"user\0x\0database\0x\0\0"
            c.sendall(struct.pack(">I", len(body) + 4) + body)
            ready()
            if sys.argv[2:] == ["derived"]:
                for name, n in (("kd", 10000), ("ke", 20000)):
                    q("create table %s (k integer primary key, g integer, s text)" % name)
                    for b in range(n // 200):
                        q("insert into %s values " % name + ",".join("(%d, %d, 's%d')" % (b * 200 + i, (b * 200 + i) % 97, i) for i in range(200)))
                for name in ("kd", "ke"):
                    for plain, derived in [("select k, g, s from %s", "select * from (select k, g, s from %s) d"),
                                           ("select count(*) from %s where g = 3", "select count(*) from (select k, g from %s) d where g = 3"),
                                           ("select g, count(*) from %s group by g", "select g, count(*) from (select g from %s) d group by g"),
                                           ("select k from %s order by k desc limit 10", "select k from (select k from %s) d order by k desc limit 10"),
                                           ("select count(*) from %s", "select count(*) from (select * from (select k from %s) a) b"),
                                           ("select g, min(k) from %s group by g", "select distinct on (g) g, k from %s order by g, k")]:
                        for sql in (plain % name, derived % name):
                            t = time.time()
                            for _ in range(20):
                                q(sql)
                            print("%7.2f ms  %s" % ((time.time() - t) / 20 * 1000, sql))
                return
            if sys.argv[2:] == ["functions"]:
                for name in ("kf", "kh"):
                    q("create table %s (k integer primary key, g integer, s text)" % name)
                    for b in range(50):
                        q("insert into %s values " % name + ",".join("(%d, %d, 's%d')" % (b * 200 + i, (b * 200 + i) % 97, (b * 200 + i) % 1000) for i in range(200)))
                for sql, reps in [("select count(*) from kf a join kh b on a.k = b.k", 5), ("select count(*) from kf a join kf b on a.k = b.k", 5),
                                  ("select b.k from kf a join kh b on a.g = b.g where a.k = 5", 3), ("select b.k from kf a join kf b on a.g = b.g where a.k = 5", 3),
                                  ("select k, s from kf", 20), ("select k, md5(s) from kf", 20), ("select k, left(s, 3), right(s, -1) from kf", 20),
                                  ("select count(g), count(s) from kf", 20), ("select count(distinct g), count(distinct s) from kf", 20),
                                  ("select g, count(s) from kf group by g", 20), ("select g, count(distinct s) from kf group by g", 20),
                                  ("select g, string_agg(s, ',' order by k) from kf group by g", 20),
                                  ("select g, coalesce(left(md5(string_agg(k::text || ':' || s, ',' order by k)), 14), '') from kf group by g", 20)]:
                    t = time.time()
                    for _ in range(reps):
                        q(sql)
                    print("%8.2f ms  %s" % ((time.time() - t) / reps * 1000, sql))
                return
            if sys.argv[2:] == ["json"]:
                q("create table kj (k integer primary key, g integer, s text, t timestamptz)")
                for b in range(50):
                    q("insert into kj values " + ",".join("(%d, %d, 'S%d', '2026-%02d-%02d 10:00:00+00')" % (b * 200 + i, (b * 200 + i) % 97, (b * 200 + i) % 1000, 1 + i % 12, 1 + i % 28)
                                                          for i in range(200)))
                for sql, reps in [("select k, s from kj", 20), ("select json_build_object('k', k, 's', s, 't', t) from kj", 20), ("select k, lower(s), upper(s) from kj", 20),
                                  ("select json_build_object('k', k, 's', s)::jsonb from kj", 20), ("select jsonb_pretty(json_build_object('k', k, 's', s)::jsonb) from kj", 20),
                                  ("select g, string_agg(s, ',' order by k) from kj group by g", 20), ("select g, json_agg(s order by k) from kj group by g", 20),
                                  ("select string_agg(s, ',' order by k desc) from kj where k < 2000", 20), ("select json_agg(s order by k desc) from kj where k < 2000", 20),
                                  ("select json_agg(json_build_object('k', k, 's', s) order by k) from kj where k < 2000", 20),
                                  ("select json_build_object('n', (select count(*) from kj), 'm', (select max(k) from kj) - (select min(k) from kj), 'items', "
                                   "coalesce((select json_agg(json_build_object('k', k, 's', lower(s)) order by k) from kj where g = 5), '[]'::json))", 20),
                                  ("select json_agg(json_build_object('k', k, 's', s) order by k) from kj", 5),
                                  ("select jsonb_pretty(json_agg(json_build_object('k', k, 's', s, 't', t) order by k)::jsonb) from kj where k < 500", 20),
                                  ("select k from kj order by s, k", 20), ("select k from kj order by lower(coalesce(s, '')), k", 20)]:
                    t = time.time()
                    for _ in range(reps):
                        q(sql)
                    print("%8.2f ms  %s" % ((time.time() - t) / reps * 1000, sql))
                return
            if sys.argv[2:] == ["statements"]:
                q("create table si (k integer primary key, g integer, s text)")
                for b in range(50):
                    q("insert into si values " + ",".join("(%d, %d, 's%d')" % (b * 200 + i, (b * 200 + i) % 97, i) for i in range(200)))
                q("create table so (k integer primary key, g integer, s text)")
                for _ in range(3):
                    for label, sqls in (("one insert ... select", ["insert into so select k, g, s from si"]),
                                        ("10,000 inserts in a transaction", ["begin"] + ["insert into so values (%d, %d, 's%d')" % (k, k % 97, k % 200) for k in range(10000)] + ["commit"])):
                        t = time.time()
                        for sql in sqls:
                            q(sql)
                        print("%9.1f ms  %s" % ((time.time() - t) * 1000, label))
                        q("delete from so")
                return
            if sys.argv[2:] == ["nextval"]:
                def x(sql):
                    c.sendall(message(b"P", b"\0" + sql.encode() + b"\0\0\0") + message(b"B", b"\0\0\0\0\0\0\0\0") + message(b"E", b"\0\0\0\0\0")
                              + message(b"S", b""))
                    ready()
                q("create sequence kq")
                n = 2000
                for _ in range(3):
                    for label, run, sql, inside in (("select 1, simple", q, "select 1", False), ("nextval, simple, outside", q, "select nextval('kq')", False),
                                                    ("nextval, simple, inside", q, "select nextval('kq')", True), ("select 1, extended", x, "select 1", False),
                                                    ("nextval, extended, outside", x, "select nextval('kq')", False),
                                                    ("nextval, extended, inside", x, "select nextval('kq')", True)):
                        t = time.time()
                        if inside:
                            q("begin")
                        for _ in range(n):
                            run(sql)
                        if inside:
                            q("commit")
                        print("%9.0f a second  %s" % (n / (time.time() - t), label))
                return
            def first(sql):
                # the first row's or the error's text, as the answer begins
                c.sendall(message(b"Q", sql.encode() + b"\0"))
                out = None
                while True:
                    while len(buf[0]) < 5 or len(buf[0]) < 1 + struct.unpack(">I", buf[0][1:5])[0]:
                        buf[0] += c.recv(65536)
                    n = struct.unpack(">I", buf[0][1:5])[0]
                    t, body, buf[0] = buf[0][0:1], buf[0][5:1 + n], buf[0][1 + n:]
                    if out is None and t in (b"D", b"E"):
                        out = body[6:40] if t == b"D" else body.split(b"\0M")[1].split(b"\0")[0] if b"\0M" in body else body[:40]
                    if t == b"Z":
                        return out

            if sys.argv[2:] == ["shapes"]:
                q("create table ku (k integer primary key, g integer, s text)")
                q("create table kv (k integer primary key, g integer, s text)")
                q("create table kp (k integer primary key, y integer)")
                q("create table km (k integer primary key, p integer, j integer)")
                for b in range(50):
                    q("insert into ku values " + ",".join("(%d, %d, 'u%d')" % (b * 200 + i, (b * 200 + i) % 97, (b * 200 + i) * 31 % 10007) for i in range(200)))
                    q("insert into kv values " + ",".join("(%d, %d, 'v%d')" % (b * 200 + i, (b * 200 + i) % 89, (b * 200 + i) * 17 % 10009) for i in range(200)))
                    q("insert into km values " + ",".join("(%d, %d, %d)" % (b * 200 + i, (b * 200 + i) % 1000, (b * 200 + i) * 7 % 2000) for i in range(200)))
                for b in range(5):
                    q("insert into kp values " + ",".join("(%d, %d)" % (b * 200 + i, (b * 200 + i) * 3 % 1000) for i in range(200)))
                for sql in ["select k, s from ku",
                            "select k, s from ku union all select k, s from kv",
                            "select k, s from ku union all select k, s from kv order by 1 desc limit 10",
                            "select k, s from ku union all select k, s from kv order by s limit 10 offset 5",
                            "select g from ku union select g from kv order by 1 limit 10",
                            "select count(*) from kp",
                            "select max(n) from (select p.k, (select count(*) from km m where m.p in (select k from kp q where q.y = p.y)) as n from kp p) d",
                            "select count(*) from kp p where exists (select 1 from ku u where exists (select 1 from km m where m.j = p.k))",
                            "select count(*) from kp p where exists (select 1 from kv u where u.k = p.y and exists (select 1 from km m where m.p = u.g and m.j = p.k))",
                            "select length(json_agg(g order by k)::text) from ku",
                            "select length(json_agg(g order by g, k)::text) from ku",
                            "select length(json_agg(g order by g desc, s, k)::text) from ku",
                            "select length(json_agg(s order by k)::text) from ku where k < 2000",
                            "select length(json_agg(s order by g, k)::text) from ku where k < 2000",
                            "select length(string_agg(s, ',' order by g, k desc)) from ku where k < 2000",
                            "select json_agg(s order by g, k) from ku"]:
                    t = time.time()
                    for _ in range(3):
                        got = first(sql)
                    print("%9.1f ms  %s  -> %s" % ((time.time() - t) / 3 * 1000, sql, got))
                return
            if sys.argv[2:] == ["correlated"]:
                q("create table kc (k integer primary key, y integer, s integer)")
                q("create table kw (k integer primary key, j integer, z integer)")
                for b in range(50):
                    q("insert into kc values " + ",".join("(%d, %d, %d)" % (b * 200 + i, (b * 200 + i) % 5000, i % 7) for i in range(200)))
                    q("insert into kw values " + ",".join("(%d, %d, %d)" % (b * 200 + i, (b * 200 + i) * 7 % 5000, i % 5) for i in range(200)))
                for sql in ["select count(*) from kc",
                            "select count(*) from kc o where exists (select 1 from kw w where w.j = o.y)",
                            "select count(*) from kc o where not exists (select 1 from kw w where w.j = o.y and w.z = 3)",
                            "select max(n) from (select (select count(*) from kw w where w.j = o.y) as n from kc o) d",
                            "select count(*) from kc o where o.y in (select j from kw where z <> 2)",
                            "select count(*) from kc o where exists (select 1 from kw w where w.j < o.y and w.z = 3 and w.k < 50)",
                            "select count(*) from kc o where exists (select 1 from kw w where w.j < o.y and w.z = 3)"]:
                    t = time.time()
                    for _ in range(3):
                        got = first(sql)
                    print("%9.1f ms  %s  -> %s" % ((time.time() - t) / 3 * 1000, sql, got))
                return
            if sys.argv[2:] == ["times"]:
                q("create table kt (k integer primary key, t timestamptz not null)")
                for b in range(50):
                    q("insert into kt values " + ",".join("(%d, '2026-%02d-%02d %02d:%02d:%02d.%03d+00')" % (b * 200 + i, 1 + i % 12, 1 + i % 28, i % 24, b % 60, i % 60, b * 7 % 1000)
                                                          for i in range(200)))
                for sql in ["select k, t from kt", "select k, to_char(t, 'YYYY-MM-DD HH24:MI:SS.MS Dy') from kt", "select k, t + interval '1 month 2 days 03:00' from kt",
                            "select k, t at time zone 'utc' from kt", "select count(*) from kt where t > '2026-06-01'", "select count(*) from kt where t > now() - interval '30 days'",
                            "select count(*) from kt where t - interval '1 mon' > '2026-05-01'"]:
                    t = time.time()
                    for _ in range(20):
                        q(sql)
                    print("%7.2f ms  %s" % ((time.time() - t) / 20 * 1000, sql))
                return
            q("create table kg (g text not null, n integer not null, v text, primary key (g, n))")
            q("create table kk (k integer primary key, v text)")
            for b in range(100):
                q("insert into kg values " + ",".join("('g%d', %d, 'v')" % ((b * 200 + i) % 200, b * 200 + i) for i in range(200)))
                q("insert into kk values " + ",".join("(%d, 'v')" % (b * 200 + i) for i in range(200)))
            for sql in ["select v from kg where g = 'g5' order by n", "select v from kg where g = 'g5' and n = 205",
                        "select v from kg where g > 'g98'", "select v from kk where k = 77", "select count(*) from kg"]:
                t = time.time()
                for _ in range(20):
                    q(sql)
                print("%7.2f ms  %s" % ((time.time() - t) / 20 * 1000, sql))
        finally:
            p.kill()
            p.wait()


if __name__ == "__main__":
    main()
