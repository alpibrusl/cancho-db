"""A joined table searched by its key (docs/m3-engine.md 6dx): the statements of `ENGINE_CHECK_ONLY=keyjoin` of tests/engine_check.py, kept here because that
file is past 2,000 lines. Inner and left joins of two and three tables whose ON (or, for an inner join, a quiet WHERE) equates a column of a later table to
a value of the tables before it: a primary key, a key of two columns, a plain index of repeated values, a column of no index; nulls, integers of three
widths, texts compared byte by byte; parameters by the extended protocol; the first table cut at 0 to 100,000 rows; the shape of 6dw beside a LEFT
JOIN. Every table and value here is this repository's own invention.
"""

# the sizes the first table is cut at: none, one, a few, and past where the nested loop was refused (between 7,000 and 10,000 rows, 6dw 4)
SIZES = (0, 1, 2, 50, 1000, 12000, 100000)

SETUP = [
    # the first table: an id, a group (null every 13th), a text tag (null every 17th; some that no row of `kt` has; one not ASCII), a smallint
    ("create table kp (id bigint primary key, grp integer, tag text, sm smallint)", "ddl"),
] + [("insert into kp select g, case when g %% 13 = 0 then null else g %% 1500 end, case when g %% 17 = 0 then null when g %% 1000 = 999 then 'ñ1' "
       "else 'n' || (g %% 600) end, (g %% 30000)::smallint from generate_series(%d, %d) g" % (a, a + 49999), "write") for a in (1, 50001)] + [
    # looked up by its primary key: the odd ids, past the first table's too, a tone null every 4th
    ("create table kl (id bigint primary key, tone bigint, hue text)", "ddl"),
] + [("insert into kl select g, case when g %% 4 = 1 then null else g * 10 end, 'h' || (g %% 3) from generate_series(%d, %d, 2) g" % (a, a + 50199), "write")
       for a in (1, 50201)] + [
    # a key of two columns, a text and an integer
    ("create table kc (team text, id bigint, w integer, primary key (team, id))", "ddl"),
    ("insert into kc select 'n' || (g % 600), g, g % 7 from generate_series(1, 49999, 3) g", "write"),
    ("insert into kc select 'n' || (g % 600), g, g % 7 from generate_series(50002, 100000, 3) g", "write"),
    ("insert into kc values ('n1', 1, 70), ('n1', 2, 71), ('n2', 2, 72)", "write"),
    # a plain index of repeated values (three rows a value), and one on a text
    ("create table kd (id bigint primary key, v integer, s text)", "ddl"),
    ("insert into kd select g, g % 1000, 's' || (g % 40) from generate_series(1, 3000) g", "write"),
    ("insert into kd values (3001, null, null), (3002, null, 's1')", "write"),
    ("create index kd_v on kd (v)", "ddl"),
    ("create index kd_s on kd (s)", "ddl"),
    # no index: nulls among the values, a smallint
    ("create table kn (id bigint primary key, v bigint, w smallint)", "ddl"),
    ("insert into kn select g, case when g % 9 = 0 then null else g end, case when g % 5 = 0 then null else (g % 1400)::smallint end from generate_series(1, 2000) g", "write"),
    # text keys: neighbours that a collation other than C would call equal, or order otherwise
    ("create table kt (name text primary key, n bigint)", "ddl"),
    ("insert into kt select 'n' || g, g from generate_series(0, 499) g", "write"),
    ("insert into kt values ('N1', -1), ('n1 ', -2), ('ñ1', -3), ('', -4), ('n01', -5)", "write"),
    # a table with no rows
    ("create table ke (id bigint primary key, v bigint)", "ddl"),
    # for the shape of 6dw: teams of ids, boxes of ids, pairs
    ("create table kr (team text, id bigint, primary key (team, id))", "ddl"),
    ("insert into kr select 't', g from generate_series(1, 3000) g", "write"),
    ("insert into kr select 'u', g from generate_series(2, 3000, 7) g", "write"),
    ("create table ks (box bigint, id bigint, primary key (box, id))", "ddl"),
    ("insert into ks select 1, g from generate_series(1, 1200, 2) g", "write"),
    ("insert into ks select 2, g from generate_series(2, 1200, 2) g", "write"),
    ("create table km (a bigint, b bigint, primary key (a, b))", "ddl"),
    ("insert into km values (1, 10), (1, 400), (20, 1), (2600, 1), (1, 2999), (5, 6)", "write"),
    # texts past 512 bytes, which a row holds as a reference to them (6dh): a key of such a column is read whole
    ("create table kx (n integer primary key, t text)", "ddl"),
    ("insert into kx select g, repeat('x', 600) || g from generate_series(1, 30) g", "write"),
    ("create table ky (n integer primary key, t text)", "ddl"),
    ("insert into ky select g, repeat('x', 600) || (31 - g) from generate_series(1, 40) g", "write"),
]

# the shape of 6dw over these tables, beside a LEFT JOIN by the key
LSHAPE = ("select p.id, coalesce(v.tone, -1), coalesce(v.hue, '-'), p.tag from kp p left join kl v on v.id = p.id where p.id <= %d and (p.id = 1 or (p.id in (select m2.id "
          "from kr m1 join kr m2 on m1.team = m2.team where m1.id = 1 and m2.id <= %d union select a2.id from ks a1 join ks a2 on a1.box = a2.box "
          "where a1.id = 1 and a2.id <= %d) %s)) order by p.id limit 200")
NOTEX = "and not exists (select 1 from km b where (b.a = 1 and b.b = p.id) or (b.a = p.id and b.b = 1)) "


def lists(P):
    """(KEYFIXED, KEYUNSUP). KEYFIXED: (statement, how), each answered as PostgreSQL answers it. KEYUNSUP: (statement, PostgreSQL 16's code or None, the
    engine's tag)."""
    fixed = list(SETUP)
    for n in SIZES:
        fixed += [
            # a primary key: inner, left, either side of the `=`, a comma and the WHERE's equality, more conditions beside the key
            ("select count(*), max(v.tone), min(v.hue) from kp p join kl v on v.id = p.id where p.id <= %d" % n, "set"),
            ("select count(*), count(v.id), count(v.tone), max(v.hue) from kp p left join kl v on v.id = p.id where p.id <= %d" % n, "set"),
            ("select p.id, v.tone, v.hue from kp p left join kl v on p.id = v.id where p.id <= %d order by p.id desc limit 30" % n, "order"),
            ("select count(*), max(v.id) from kp p, kl v where v.id = p.id and p.id <= %d" % n, "set"),
            ("select count(*) from kp p join kl v on v.id = p.id and v.tone > 300 and v.hue <> 'h2' where p.id <= %d" % n, "set"),
            ("select count(*), count(v.id) from kp p left join kl v on v.id = p.id and v.tone is null where p.id <= %d" % n, "set"),
            # three tables: a key of two columns from two tables before it, left joined
            ("select count(*), count(c.w), max(c.w) from kp p join kl v on v.id = p.id left join kc c on c.team = p.tag and c.id = v.id where p.id <= %d" % n, "set"),
            ("select count(*), count(c.id) from kp p left join kc c on c.id = p.id and c.team = p.tag left join kl v on v.id = c.id where p.id <= %d" % n, "set"),
            # a plain index of repeated values; a column of no index; nulls on both sides; integers of three widths
            ("select count(*), max(d.id), min(d.s) from kp p join kd d on d.v = p.grp where p.id <= %d" % n, "set"),
            ("select count(*), count(d.id) from kp p left join kd d on d.v = p.grp where p.id <= %d" % n, "set"),
            ("select count(*), count(k.id), max(k.w) from kp p left join kn k on k.v = p.grp where p.id <= %d" % n, "set"),
            ("select count(*), max(k.id) from kp p join kn k on k.w = p.grp where p.id <= %d" % n, "set"),
            ("select count(*), max(v.tone) from kp p join kl v on v.id = p.sm where p.id <= %d" % n, "set"),
            ("select count(*) from kp p join kn k on p.sm = k.w where p.id <= %d" % n, "set"),
            # text keys, compared byte by byte (C)
            ("select count(*), min(t.n), max(t.n) from kp p join kt t on t.name = p.tag where p.id <= %d" % n, "set"),
            ("select count(*), count(t.n) from kp p left join kt t on t.name = p.tag || ' ' where p.id <= %d" % n, "set"),
            # GROUP BY over the joined rows, and the order the rows come in under an ORDER BY of the first table's key
            ("select v.hue, count(*), max(p.id) from kp p join kl v on v.id = p.id where p.id <= %d group by v.hue order by 1" % n, "order"),
            ("select p.id, t.n, k.w from kp p left join kt t on t.name = p.tag left join kn k on k.v = p.grp where p.id <= %d order by p.id limit 40" % n, "order"),
            # the shape of 6dw beside a LEFT JOIN by the key
            (LSHAPE % (min(n, 20000), min(n, 3000), min(n, 3000) // 2, NOTEX), "order"),
        ]
    fixed += [
        # the key a constant, a parameter, an untyped literal; the key's own table on the other side is no key
        ("select p.id, v.id from kp p join kl v on v.id = 7 where p.id <= 3 order by 1, 2", "order"),
        ("select count(*) from kp p join kl v on v.hue = 'h1' where p.id <= 10", "set"),
        ("select count(*) from kp p join kl v on v.id = v.tone where p.id <= 10", "set"),
        ("select count(*), max(v.hue) from kp p join kl v on v.hue = v.hue where p.id <= 3", "set"),
        ("select count(*), max(b.n), min(a.n) from ky a join kx b on b.t = a.t", "set"),
        # two types `=` does not compare: PostgreSQL's 42883 when it plans, the engine's too, before any row
        ("select count(*) from kp p join kl v on v.hue = p.id", "set"),
        ("select count(*), count(b.n) from ky a left join kx b on b.t = a.t || '' where a.n > 5", "set"),
        # a key of two columns, of which the first alone would leave 3,000 rows a row
        ("select count(*), count(r.id) from kp p left join kr r on r.team = 't' and r.id = p.id", "set"),
        ("select count(*) from kp p join kl v on v.id = null where p.id <= 10", "set"),
        ("select count(*), count(v.id) from kp p left join kl v on v.id = null where p.id <= 10", "set"),
        (P("select count(*), max(v.tone) from kp p join kl v on v.id = p.id where p.id <= $1::bigint", "60000"), "set"),
        (P("select p.id, v.tone from kp p join kl v on v.id = $1 where p.id <= 3 order by 1", "9"), "order"),
        (P("select p.id, v.tone from kp p left join kl v on v.id = $1::integer where p.id <= 3 order by 1", "10"), "order"),
        (P("select count(*), count(t.n) from kp p left join kt t on t.name = $1 where p.id <= 4", "n1 "), "set"),
        (P("select count(*) from kp p join kl v on v.id = p.id and v.hue = $2 where p.id <= $1::bigint", "90000", "h1"), "set"),
        (P("select count(*) from kp p left join kl v on v.id = $1::bigint where p.id <= 4", None), "set"),
        (P(LSHAPE.replace("m1.id = 1", "m1.id = $1::bigint").replace("a1.id = 1", "a1.id = $1::bigint").replace("p.id = 1 or", "p.id = $1::bigint or")
           % (20000, 3000, 1500, NOTEX.replace("b.a = 1", "b.a = $1::bigint").replace("b.b = 1", "b.b = $1::bigint")), "1"), "order"),
        # equalities that are no key: an OR, the same column twice, a key of a later table, the WHERE beside a left join
        ("select count(*) from kp p join kl v on v.id = p.id or v.tone = p.id where p.id <= 40", "set"),
        ("select count(*) from kp p join kl v on v.id = p.id and v.id = p.grp where p.id <= 3000", "set"),
        ("select count(*), count(v.id) from kp p left join kl v on v.tone = p.id where v.id = p.grp or p.id <= 50", "set"),
        ("select count(*), count(v.id) from kp p left join kl v on v.tone = p.id where p.id <= 2000 and (v.id = 7 or v.id is null)", "set"),
        ("select count(*) from kp p join kl v on true join kd d on d.id = v.id where p.id <= 3 and v.id = p.id", "set"),
        # an empty table joined, either way; a left join into a left join
        ("select count(*), count(z.id) from kp p left join ke z on z.id = p.id where p.id <= 1000", "set"),
        ("select count(*) from kp p join ke z on z.id = p.id", "set"),
        ("select count(*) from ke z join kp p on p.id = z.id", "set"),
        ("select count(*), count(v.id), count(d.id) from kp p left join kl v on v.id = p.id left join kd d on d.v = v.id where p.id <= 4000", "set"),
        # the WHERE's equality across three tables, by commas
        ("select count(*), max(t.n) from kp p, kl v, kt t where v.id = p.id and t.name = v.hue || '' and p.id <= 20000", "set"),
        ("select count(*) from kl v, kp p where p.id = v.id and v.id <= 100000", "set"),
    ]
    unsup = [
        # an ON or a WHERE that can raise is refused as before (6k), whatever key it has
        ("select count(*) from kp p join kl v on v.id = p.id and 10 / (p.id - 5) > 0", "22012", "engine-unsupported"),
        ("select count(*) from kp p join kl v on v.id = p.id where 10 / (p.id - 5) > 0", "22012", "engine-unsupported"),
        ("select count(*) from kp p join kl v on v.id = p.id + 0", None, "engine-unsupported"),
        # two types `=` does not compare: PostgreSQL's 42883 when it plans; the engine's refusal as before
        # no key: the nested loop's work past 2^28 at 100,000 rows, engine-too-big as before
        ("select count(*) from kp p join kl v on v.id = p.id or v.tone = p.id", None, "engine-too-big"),
        ("select count(*) from kp p join kl v on v.tone > p.id where p.id <= 100000", None, "engine-too-big"),
    ]
    return fixed, unsup


def _engine_run(ec, name, stmts):
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        return ec.run_engine(os.path.join(d, name), ec.lines(stmts))


def table(sql):
    import re
    m = re.match(r"(?:insert into|create table|create index \w+ on) (\w+)", str(sql))
    return m.group(1) if m else "kp"


def keyjoin(pg, ec):
    """KEYFIXED, each answer PostgreSQL's and none refused; then KEYUNSUP, each refused with its tag beside PostgreSQL's answer (docs/m3-engine.md 6dx, gate 1
    and 2)."""
    fixed, unsup = lists(ec.P)
    eng = _engine_run(ec, "keyjoin.db", [x[0] for x in fixed] + [x[0] for x in unsup])
    ec.ERRS[:] = []
    counts, fails, _, _ = ec.compare(pg, [(x[0], x[1], table(x[0])) for x in fixed], eng[:len(fixed)], False)
    for i, x in enumerate(fixed):
        head = eng[i][0] if eng[i] else ""
        if head.startswith("refused "):
            fails += 1
            print("FAIL 6dx: %s: refused (%s), and this statement is one the engine answers" % (str(x[0])[:160], head))
    print("engine_check: %d statements of 6dx (joins by a key: inner and left, two and three tables, a key of two columns, a plain index, no index, nulls, "
          "three widths of integers, texts, parameters, the first table at %s rows, the shape of 6dw beside a LEFT JOIN): %s"
          % (len(fixed), "/".join(str(n) for n in SIZES), ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    notes = []
    for (sql, want, tag), ans in zip(unsup, eng[len(fixed):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or ans[0] != "refused " + tag:
            fails += 1
            print("FAIL 6dx: %s: the engine says %s, expected refused %s" % (str(sql)[:200], ans[:1], tag))
        if err != want:
            if ec.PGMAJOR[0] == 16:
                fails += 1
                print("FAIL 6dx: %s: PostgreSQL says %s, expected %s" % (str(sql)[:200], err, want))
            else:
                notes.append("%s: %s, where PostgreSQL 16 says %s" % (str(sql)[:200], err, want))
    print("engine_check: %d of them refused on purpose, each with its tag beside PostgreSQL's answer" % len(unsup))
    for t in ("kp", "kl", "kc", "kd", "kn", "kt", "ke", "kr", "ks", "km", "kx", "ky"):
        pg.query("drop table if exists " + t)
    return fails, notes
