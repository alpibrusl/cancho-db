"""A joined table searched by its key (docs/m3-engine.md 6dx): the statements of `ENGINE_CHECK_ONLY=keyjoin` of tests/engine_check.py, kept here because that
file is past 2,000 lines. Inner and left joins of two and three tables whose ON (or, for an inner join, a quiet WHERE) equates a column of a later table to
a value of the tables before it: a primary key, a key of two columns, a plain index of repeated values, a column of no index; nulls, integers of three
widths, texts compared byte by byte; parameters by the extended protocol; the first table cut at 0 to 100,000 rows; the shape of 6dw beside a LEFT
JOIN. And (docs/m3-engine.md 6dz, `ENGINE_CHECK_ONLY=orkey`) a correlated EXISTS, NOT EXISTS or `in` whose WHERE is an OR of branches, each branch a room
searched by its own key. And (docs/m3-engine.md 6eb, `ENGINE_CHECK_ONLY=left`) an `in` of a UNION past the text forms, its values in one room, beside a
LEFT JOIN. Every table and value here is this repository's own invention.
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


# ---- 6dz: a correlated EXISTS, NOT EXISTS or `in` whose WHERE is an OR, a room for each branch searched by its own key (`ENGINE_CHECK_ONLY=orkey`) ----

# the sizes the outer table is cut at: none, one, a few, and past where 6do's unkeyed room passes its 1,000,000 visits (about 1,700 rows of `opal`
# against the 600 of `omute`'s room)
OR_SIZES = (0, 1, 60, 3000, 20000)

OR_SETUP = [
    # the outer table: an id, the same id null every 9th, an `integer` (for a key of two widths), a text
    ("create table opal (id bigint primary key, alt bigint, sm integer, nick text)", "ddl"),
    ("insert into opal select g, case when g % 9 = 0 then null else g end, g % 3000, 'n' || (g % 500) from generate_series(1, 20000) g", "write"),
    # pairs, keyed by a serial of their own: nulls in each column, a pair twice, a pair that both branches of the OR find for id 1, past the 48 values of the text forms
    ("create table omute (k bigint primary key, a bigint, b bigint, c integer, t text)", "ddl"),
    ("insert into omute select g, 1, g * 7, g, 'n' || g from generate_series(1, 300) g", "write"),
    ("insert into omute select 300 + g, g * 11, 1, null, null from generate_series(1, 300) g", "write"),
    ("insert into omute values (601, 1, 1, 1, 'n1'), (602, 1, 1, 1, 'n1'), (603, null, 14, 2, 'n2'), (604, 1, null, 3, null), (605, null, null, null, null), "
     "(606, 22, null, 5, 'n5'), (607, null, 1, 6, 'n6'), (608, 11, 14000, 4, 'n4')", "write"),
    # an inner table of no rows, and one of three columns for an OR of three branches
    ("create table oempty (k bigint primary key, a bigint, b bigint)", "ddl"),
    ("create table othree (k bigint primary key, a integer, b bigint, c bigint)", "ddl"),
    ("insert into othree select g, g % 5, g * 3, g * 13 + 1 from generate_series(1, 400) g", "write"),
    ("insert into othree values (401, null, 2, null), (402, 2, null, 5)", "write"),
]

OR_E = "exists (select 1 from omute m where (m.a = 1 and m.b = p.id) or (m.a = p.id and m.b = 1))"
OR_EMPTY = "exists (select 1 from oempty e where (e.a = 1 and e.b = p.id) or (e.a = p.id and e.b = 1))"


def or_lists(P):
    """(ORFIXED, ORUNSUP), as `lists` gives KEYFIXED and KEYUNSUP: 6dz's gate 1 and 2."""
    fixed = list(OR_SETUP)
    for n in OR_SIZES:
        fixed += [
            # an OR of two conjunctions, each binding a column of `omute` to the outer id: counted, listed, both ways
            ("select count(*) from opal p where p.id <= %d and %s" % (n, OR_E), "set"),
            ("select count(*) from opal p where p.id <= %d and not %s" % (n, OR_E), "set"),
            ("select p.id from opal p where p.id <= %d and %s order by p.id limit 60" % (n, OR_E), "order"),
            ("select p.id, p.nick from opal p where p.id <= %d and not %s order by p.id desc limit 30" % (n, OR_E), "order"),
            # the outer key null every 9th row
            ("select count(*) from opal p where p.id <= %d and exists (select 1 from omute m where (m.a = 1 and m.b = p.alt) or (m.a = p.alt and m.b = 1))" % n, "set"),
            ("select count(*), max(p.id) from opal p where p.id <= %d and not exists (select 1 from omute m where (m.b = p.alt and m.a = 1) or (p.alt = m.a and 1 = m.b))" % n, "set"),
            # a conjunct beside the OR, kept by every branch's room
            ("select count(*) from opal p where p.id <= %d and exists (select 1 from omute m where m.c is not null and ((m.a = 1 and m.b = p.id) or (m.a = p.id and m.b = 1)))" % n, "set"),
            ("select count(*) from opal p where p.id <= %d and not exists (select 1 from omute m where m.t <> 'n1' and ((m.a = 1 and m.b = p.id) or (m.a = p.id and m.b = 1)))" % n, "set"),
            # a branch with no key beside a keyed one: its room read whole for each row
            ("select count(*) from opal p where p.id <= %d and exists (select 1 from omute m where (m.a = 1 and m.b = p.id) or (m.a < p.id and m.b = 1 and m.a > 3200))" % n, "set"),
            # a branch that names nothing outside
            ("select count(*) from opal p where p.id <= %d and not exists (select 1 from omute m where (m.a = 1 and m.b = p.id) or m.a = 5000)" % n, "set"),
            ("select count(*) from opal p where p.id <= %d and exists (select 1 from omute m where (m.a = 1 and m.b = p.id) or m.a = 22)" % n, "set"),
            # three branches, one of them an `integer` column against a `bigint`
            ("select count(*) from opal p where p.id <= %d and exists (select 1 from othree h where h.b = p.id or h.c = p.id or h.a = p.sm)" % n, "set"),
            ("select count(*) from opal p where p.id <= %d and not exists (select 1 from othree h where h.b = p.id or p.id = h.c or (h.a = 2 and h.c = p.alt))" % n, "set"),
            # integers of two widths either side: an `integer` column against a `bigint` value, a `bigint` column against an `integer` one
            ("select count(*) from opal p where p.id <= %d and exists (select 1 from omute m where (m.c = p.id and m.a = 1) or (m.b = p.sm and m.a = 11))" % n, "set"),
            # an empty inner table, alone and beside the OR
            ("select count(*) from opal p where p.id <= %d and (%s or %s)" % (n, OR_EMPTY, OR_E), "set"),
            ("select count(*) from opal p where p.id <= %d and not %s and not %s" % (n, OR_EMPTY, OR_E), "set"),
            # among the items, and under an OR of the frame's WHERE
            ("select p.id, %s as hit, not %s as miss from opal p where p.id <= %d order by p.id limit 40" % (OR_E, OR_E, n), "order"),
            ("select count(*) from opal p where p.id <= %d and (p.nick = 'n3' or %s)" % (n, OR_E), "set"),
            # an EXISTS of a UNION whose parts are ORs
            ("select count(*) from opal p where p.id <= %d and exists (select 1 from omute m where (m.a = 1 and m.b = p.id) or (m.a = p.id and m.b = 1) "
             "union select 1 from othree h where h.b = p.id or h.c = p.id)" % n, "set"),
            # `in` and `not in` of an OR, nulls on both sides
            ("select count(*) from opal p where p.id <= %d and p.id in (select m.b from omute m where m.a = 1 or m.a = p.alt)" % n, "set"),
            ("select count(*) from opal p where p.id <= %d and p.alt not in (select m.b from omute m where (m.a = 1 and m.c = p.sm) or m.a = p.id)" % n, "set"),
            ("select count(*) from opal p where p.id <= %d and p.sm not in (select m.c from omute m where m.b = p.id or (m.a = p.id and m.b is null))" % n, "set"),
            ("select p.id, p.alt in (select m.b from omute m where m.a = p.id or m.b = p.alt) as x from opal p where p.id <= %d order by p.id limit 40" % n, "order"),
        ]
    fixed += [
        # parameters by the extended protocol: in a branch, cast and not, and null
        (P("select count(*) from opal p where exists (select 1 from omute m where (m.a = $1 and m.b = p.id) or (m.a = p.id and m.b = $1))", "1"), "set"),
        (P("select count(*) from opal p where not exists (select 1 from omute m where (m.a = $1::bigint and m.b = p.id) or (m.a = p.id and m.b = $1::bigint))", "1"), "set"),
        (P("select count(*) from opal p where not exists (select 1 from omute m where (m.a = $1::bigint and m.b = p.id) or (m.a = p.id and m.b = $1::bigint))", None), "set"),
        (P("select count(*) from opal p where p.id <= $2::bigint and exists (select 1 from omute m where (m.a = $1::bigint and m.b = p.id) or (m.a = p.id and m.b = 1))",
           None, "5000"), "set"),
        (P("select p.id from opal p where p.id <= $1::bigint and not exists (select 1 from omute m where (m.a = $2::bigint and m.b = p.id) or (m.a = p.id and m.b = $2::bigint)) "
           "order by p.id limit 50", "100", "1"), "order"),
        # 6dw's shape beside a LEFT JOIN, the NOT EXISTS an OR, at 20,000 rows and by parameters (one parameter cast to two types is refused
        # `engine-unsupported` by src/ptype.cho, before 6dz and after: `$2` is the `integer` one)
        ("select p.id, coalesce(v.a, -1) from opal p left join othree v on v.b = p.id where p.id <= 20000 and (p.id = 1 or (p.id in (select h.c - 1 from othree h "
         "where h.a = 1) and not %s)) order by p.id limit 100" % OR_E, "order"),
        (P("select p.id, coalesce(v.a, -1) from opal p left join othree v on v.b = p.id where p.id <= 20000 and (p.id = $1::bigint or (p.id in (select h.c - 1 "
           "from othree h where h.a = $2::integer) and not exists (select 1 from omute m where (m.a = $1::bigint and m.b = p.id) or (m.a = p.id and "
           "m.b = $1::bigint)))) order by p.id limit 100", "1", "1"), "order"),
        # not split: a CASE whose OR is inside it; an OR none of whose branches has a key; more than four branches
        ("select count(*) from opal p where p.id <= 1000 and exists (select 1 from omute m where case when m.a = 1 or m.a = 11 then m.b = p.id else false end)", "set"),
        ("select count(*) from opal p where p.id <= 1000 and exists (select 1 from omute m where m.c > p.sm or m.t > p.nick)", "set"),
        # no branch keyed: one room read whole, within the bound at 1,500 rows, where a room for each branch would pass it (6dz 2)
        ("select count(*) from opal p where p.id <= 1500 and exists (select 1 from omute m where m.c > p.id or m.k > p.id)", "set"),
        ("select count(*) from opal p where p.id <= 1500 and not exists (select 1 from omute m where m.c > p.sm or m.k > p.alt)", "set"),
        # a later EXISTS of a UNION of four parts: the OR before it keeps one room, so the join's 8 tables hold both
        ("select count(*) from opal p where p.id <= 60 and exists (select 1 from omute m where m.b = p.id or m.a = p.id or m.c = p.sm or m.t = p.nick) and "
         "exists (select 1 from omute m where m.b = p.id union select 1 from othree h where h.b = p.id union select 1 from othree h where h.c = p.alt union "
         "select 1 from omute m where m.k = p.id)", "set"),
        ("select count(*) from opal p where p.id <= 600 and exists (select 1 from omute m where m.b = p.id or m.a = p.id or m.c = p.sm or m.t = p.nick or "
         "m.b = p.alt)", "set"),
        # the branches' forms: a BETWEEN in one, the OR in three parentheses, an OR inside a CASE that is a key's side, four branches each keyed, an OR
        # inside a branch (that conjunct no key), an OR under a NOT (not cut)
        ("select count(*) from opal p where exists (select 1 from omute m where (m.a between 1 and 1 and m.b = p.id) or (m.a = p.id and m.b between 1 and 1))", "set"),
        ("select count(*) from opal p where not exists (select 1 from omute m where (((m.a = 1 and m.b = p.id) or ((m.a = p.id) and (m.b = 1)))))", "set"),
        ("select count(*) from opal p where exists (select 1 from omute m where p.id = case when m.a = 1 or m.a = 11 then m.b else m.a end or (m.a = p.id and m.b = 1))", "set"),
        ("select count(*) from opal p where not exists (select 1 from omute m where m.b = p.id or m.a = p.id or m.c = p.sm or m.t = p.nick)", "set"),
        ("select count(*) from opal p where exists (select 1 from omute m where p.id = m.b or p.alt = m.a)", "set"),
        # an EXISTS of a UNION of two parts, the first of four branches
        ("select count(*) from opal p where exists (select 1 from omute m where m.b = p.id or m.a = p.id or m.c = p.sm or m.t = p.nick union "
         "select 1 from othree h where h.b = p.alt)", "set"),
        ("select count(*) from opal p where p.id <= 1000 and exists (select 1 from omute m where (m.a = 1 and (m.b = p.id or m.b = p.alt)) or (m.a = p.id and m.b = 1))", "set"),
        ("select count(*) from opal p where p.id <= 60 and exists (select 1 from omute m where not ((m.a = 1 and m.b = p.id) or (m.a = p.id and m.b = 1)) and m.c = p.sm)", "set"),
        # rooms for twelve branches, then an `in` of four whose eight rooms would pass the statement's 16: that one takes a single pair, as before
        ("select count(*) from opal p where p.id <= 60 and not exists (select 1 from omute m where m.b = p.id or m.a = p.id or m.c = p.sm or m.t = p.nick) "
         "and not exists (select 1 from othree h where h.b = p.id or h.c = p.id or h.a = p.sm or h.b = p.alt) and not exists (select 1 from omute m where "
         "m.b = p.alt or m.a = p.alt or m.c = p.id or m.t = p.nick) and p.id not in (select m.b from omute m where m.a = p.id or m.c = p.sm or m.t = p.nick "
         "or m.b = p.alt)", "set"),
        # a key beside the OR: the room keyed by it, as before
        ("select count(*) from opal p where exists (select 1 from omute m where m.b = p.id and (m.a = 1 or m.a = p.alt))", "set"),
    ]
    unsup = [
        # no branch keyed, past 6do's 1,000,000 visits: engine-too-big, as before
        ("select count(*) from opal p where exists (select 1 from omute m where m.c > p.id or m.a > p.alt)", None, "engine-too-big"),
        # five branches, each keyed: past the four a split takes, the single room, past the bound as before
        ("select count(*) from opal p where exists (select 1 from omute m where m.b = p.id or m.a = p.id or m.c = p.sm or m.t = p.nick or m.b = p.alt)", None, "engine-too-big"),
    ]
    return fixed, unsup


def or_table(sql):
    import re
    m = re.match(r"(?:insert into|create table) (\w+)", str(sql))
    return m.group(1) if m else "opal"


def orkey(pg, ec):
    """ORFIXED, each answer PostgreSQL's and none refused; then ORUNSUP, each refused with its tag beside PostgreSQL's answer (docs/m3-engine.md 6dz, gate 1
    and 2)."""
    fixed, unsup = or_lists(ec.P)
    eng = _engine_run(ec, "orkey.db", [x[0] for x in fixed] + [x[0] for x in unsup])
    ec.ERRS[:] = []
    counts, fails, _, _ = ec.compare(pg, [(x[0], x[1], or_table(x[0])) for x in fixed], eng[:len(fixed)], False)
    refused = 0
    for i, x in enumerate(fixed):
        head = eng[i][0] if eng[i] else ""
        if head.startswith("refused "):
            fails += 1
            refused += 1
            print("FAIL 6dz: %s: refused (%s), and this statement is one the engine answers" % (str(x[0])[:160], head))
    print("engine_check: %d statements of 6dz (a correlated EXISTS, NOT EXISTS or `in` whose WHERE is an OR, a room for each branch: nulls in each key, "
          "parameters, an empty inner table, a pair both branches find, a branch with no key, three branches, two widths, the outer table at %s rows, "
          "6dw's shape beside a LEFT JOIN): %s; refused %d"
          % (len(fixed), "/".join(str(n) for n in OR_SIZES), ", ".join("%s=%d" % kv for kv in sorted(counts.items())), refused))
    notes = []
    for (sql, want, tag), ans in zip(unsup, eng[len(fixed):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or ans[0] != "refused " + tag:
            fails += 1
            print("FAIL 6dz: %s: the engine says %s, expected refused %s" % (str(sql)[:200], ans[:1], tag))
        if err != want:
            if ec.PGMAJOR[0] == 16:
                fails += 1
                print("FAIL 6dz: %s: PostgreSQL says %s, expected %s" % (str(sql)[:200], err, want))
            else:
                notes.append("%s: %s, where PostgreSQL 16 says %s" % (str(sql)[:200], err, want))
    print("engine_check: %d of them refused on purpose, each with its tag beside PostgreSQL's answer" % len(unsup))
    for t in ("opal", "omute", "oempty", "othree"):
        pg.query("drop table if exists " + t)
    return fails, notes


# ---- 6eb: an `in` of a UNION past the text forms, its parts computed once into one room, beside a LEFT JOIN (`ENGINE_CHECK_ONLY=left`)

# the sizes the outer table and the UNION's parts are cut at: none, one, past the 48 values of the text forms, and up to 6dz's measured 100,000
LEFT_SIZES = (0, 1, 60, 3000, 20000)
LEFT_BIG = 100000

LEFT_SETUP = [
    # the outer table: an id, the same id null every 9th, an `integer`, a text
    ("create table lpal (id bigint primary key, alt bigint, sm integer, nick text)", "ddl"),
] + [("insert into lpal select g, case when g %% 9 = 0 then null else g end, g %% 3000, 'n' || (g %% 500) from generate_series(%d, %d) g" % (a, a + 49999), "write")
     for a in (1, 50001)] + [
    # teams of ids and boxes of ids, each a self-join's part, as 6dw's shape has them
    ("create table lcrew (team text, id bigint, primary key (team, id))", "ddl"),
] + [("insert into lcrew select 't', g from generate_series(%d, %d) g" % (a, a + 49999), "write") for a in (1, 50001)] + [
    ("insert into lcrew select 'u', g from generate_series(2, 3000, 7) g", "write"),
    ("create table lseat (box bigint, id bigint, primary key (box, id))", "ddl"),
] + [("insert into lseat select 2 - g %% 2, g from generate_series(%d, %d) g" % (a, a + 49999), "write") for a in (1, 50001)] + [
    # looked up by its key beside the shape: the odd ids, a tone null every 4th
    ("create table llook (id bigint primary key, tone bigint, hue text)", "ddl"),
] + [("insert into llook select g, case when g %% 4 = 1 then null else g * 10 end, 'h' || (g %% 3) from generate_series(%d, %d, 2) g" % (a, a + 49999), "write")
     for a in (1, 50001)] + [
    # the NOT EXISTS's pairs
    ("create table lmute (a bigint, b bigint, primary key (a, b))", "ddl"),
    ("insert into lmute select 1, g * 7 from generate_series(1, 10) g", "write"),
    ("insert into lmute select g * 11, 1 from generate_series(1, 10) g", "write"),
    # values with nulls among them, values of the `integer` type, no values
    ("create table lnul (k bigint primary key, v bigint)", "ddl"),
    ("insert into lnul select g, case when g % 10 = 0 then null else g * 2 end from generate_series(1, 3000) g", "write"),
    ("create table lint (k bigint primary key, v integer)", "ddl"),
    ("insert into lint select g, g * 3 from generate_series(1, 3000) g", "write"),
    ("create table lempty (k bigint primary key, v bigint)", "ddl"),
]

L_NOTEX = "and not exists (select 1 from lmute b where (b.a = 1 and b.b = p.id) or (b.a = p.id and b.b = 1)) "


def l_union(n):
    """6dw's UNION over these tables, its parts cut at `n` rows."""
    return ("select m2.id from lcrew m1 join lcrew m2 on m1.team = m2.team where m1.id = 1 and m2.id <= %d union select a2.id from lseat a1 join lseat a2 "
            "on a1.box = a2.box where a1.id = 1 and a2.id <= %d" % (n, n))


def l_part(n):
    return "select m2.id from lcrew m1 join lcrew m2 on m1.team = m2.team where m1.id = 1 and m2.id <= %d" % n


def l_shape(n, notex):
    return ("select p.id, coalesce(v.tone, -1), coalesce(v.hue, '-') from lpal p left join llook v on v.id = p.id where p.id <= %d and (p.id = 1 or "
            "(p.id in (%s) %s)) order by p.id limit 200" % (n, l_union(n), notex))


def left_lists(P):
    """(LFIXED, LUNSUP), as `or_lists` gives ORFIXED and ORUNSUP: 6eb's gate 1 and 2."""
    fixed = list(LEFT_SETUP)
    for n in LEFT_SIZES:
        u = l_union(n)
        fixed += [
            # the shape of 6dw beside a LEFT JOIN, with its NOT EXISTS and without
            (l_shape(n, L_NOTEX), "order"),
            (l_shape(n, ""), "order"),
            # `in` and `not in` of the UNION alone, counted; the left side null every 9th row
            ("select count(*) from lpal p where p.id <= %d and p.id in (%s)" % (n, u), "set"),
            ("select count(*) from lpal p where p.id <= %d and p.id not in (%s)" % (n, u), "set"),
            ("select count(*), count(p.alt) from lpal p where p.id <= %d and p.alt in (%s)" % (n, u), "set"),
            ("select count(*) from lpal p where p.id <= %d and p.alt not in (%s)" % (n, u), "set"),
            # among the items: true, false and null, each shown
            ("select p.id, p.alt in (%s), p.alt not in (%s) from lpal p where p.id <= %d order by p.id limit 60" % (u, u, n), "order"),
            # a null among the values: a row it does not match is null, under `in` and under `not in`
            ("select count(*) from lpal p where p.id <= %d and (p.id in (select v from lnul where k <= %d union %s)) is null" % (n, n, l_part(n)), "set"),
            ("select count(*) from lpal p where p.id <= %d and p.alt not in (select v from lnul where k <= %d union all %s)" % (n, n, l_part(n)), "set"),
            ("select p.id, p.alt in (select v from lnul where k <= %d union %s) from lpal p where p.id <= %d order by p.id desc limit 40" % (n, l_part(n), n), "order"),
            # values that are only nulls, and none, beside the UNION that sends the statement to the room
            ("select p.id, p.alt in (select v from lnul where v is null union select v from lnul where v is null and k > 5) as onlynull, "
             "p.alt in (select v from lempty union select v from lempty) as novals, p.alt not in (select v from lempty union all select v from lempty where v > 0) "
             "as notvals, p.id in (%s) as x from lpal p where p.id <= %d order by p.id limit 60" % (u, n), "order"),
            ("select count(*) from lpal p where p.id <= %d and (p.id in (%s) or (p.alt in (select v from lnul where v is null union select v from lnul "
             "where v is null)) is null)" % (n, u), "set"),
            # integers of two widths: an `integer` part beside `bigint` ones, an `integer` left side
            ("select count(*) from lpal p where p.id <= %d and p.sm in (select v from lint where k <= %d union %s)" % (n, n, l_part(n)), "set"),
            ("select count(*) from lpal p where p.id <= %d and p.id not in (select v from lint where k <= %d union %s)" % (n, n, l_part(n)), "set"),
            # duplicates across the parts, by UNION ALL, three parts
            ("select count(*), max(p.id) from lpal p where p.id <= %d and p.id in (%s union all %s union all select v from lint where k <= %d)"
             % (n, l_part(n), l_part(n), n), "set"),
            # in a derived table
            ("select count(*) from (select p.id from lpal p where p.id <= %d and p.id in (%s)) d" % (n, u), "set"),
        ]
    big = LEFT_BIG
    fixed += [
        # the shape at 6dz's measured size, with its NOT EXISTS and without; the `in` alone
        (l_shape(big, L_NOTEX), "order"),
        (l_shape(big, ""), "order"),
        ("select count(*), max(p.id) from lpal p where p.id in (%s)" % l_union(big), "set"),
        ("select count(*) from lpal p where p.alt not in (%s)" % l_union(big), "set"),
        # four `in`s of a UNION in one statement: one room each fits the join's 8 tables, two each would not
        ("select count(*) from lpal p where p.id <= 3000 and p.id in (%s) and p.alt in (%s) and p.id not in (select v from lint union select v from lnul) "
         "and p.sm in (select v from lint union %s)" % (l_union(3000), l_union(2000), l_part(3000)), "set"),
        # the shape beside two more: its LEFT JOIN, its NOT EXISTS's two rooms and three `in`s
        ("select p.id, coalesce(v.tone, -1) from lpal p left join llook v on v.id = p.id where p.id <= 3000 and (p.id = 1 or (p.id in (%s) %s)) and "
         "p.alt not in (select v from lnul where v is not null union select v from lint) and p.sm in (%s) order by p.id limit 100"
         % (l_union(3000), L_NOTEX, l_union(2500)), "order"),
        # parameters by the extended protocol: in a part's WHERE, as the left side, and null there
        (P("select count(*) from lpal p where p.id <= 20000 and p.id in (select m2.id from lcrew m1 join lcrew m2 on m1.team = m2.team where m1.id = $1 "
           "union select a2.id from lseat a1 join lseat a2 on a1.box = a2.box where a1.id = $1)", "1"), "set"),
        (P("select count(*) from lpal p where p.id <= 100 and $1::bigint in (%s)" % l_union(3000), "7"), "set"),
        (P("select count(*) from lpal p where p.id <= 100 and ($1::bigint not in (%s)) is null" % l_union(3000), None), "set"),
    ]
    unsup = [
        # parts whose values together pass the room's 262,144 rows: engine-too-big, as before
        ("select count(*) from lpal p where p.id in (%s union select id + 100000 from lseat union select id + 200000 from lseat)" % l_part(big), None,
         "engine-too-big"),
    ]
    return fixed, unsup


def left_table(sql):
    import re
    m = re.match(r"(?:insert into|create table) (\w+)", str(sql))
    return m.group(1) if m else "lpal"


def left(pg, ec):
    """LFIXED, each answer PostgreSQL's and none refused; then LUNSUP, each refused with its tag beside PostgreSQL's answer (docs/m3-engine.md 6eb, gate 1
    and 2)."""
    fixed, unsup = left_lists(ec.P)
    eng = _engine_run(ec, "left.db", [x[0] for x in fixed] + [x[0] for x in unsup])
    ec.ERRS[:] = []
    counts, fails, _, _ = ec.compare(pg, [(x[0], x[1], left_table(x[0])) for x in fixed], eng[:len(fixed)], False)
    refused = 0
    for i, x in enumerate(fixed):
        head = eng[i][0] if eng[i] else ""
        if head.startswith("refused "):
            fails += 1
            refused += 1
            print("FAIL 6eb: %s: refused (%s), and this statement is one the engine answers" % (str(x[0])[:160], head))
    print("engine_check: %d statements of 6eb (an `in` of a UNION in one room beside a LEFT JOIN: `in` and `not in`, nulls among the values and on the "
          "left, values all null and none, two widths, duplicates across the parts, four in one statement, parameters, the outer table at %s and %d "
          "rows): %s; refused %d"
          % (len(fixed), "/".join(str(n) for n in LEFT_SIZES), LEFT_BIG, ", ".join("%s=%d" % kv for kv in sorted(counts.items())), refused))
    notes = []
    for (sql, want, tag), ans in zip(unsup, eng[len(fixed):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or ans[0] != "refused " + tag:
            fails += 1
            print("FAIL 6eb: %s: the engine says %s, expected refused %s" % (str(sql)[:200], ans[:1], tag))
        if err != want:
            if ec.PGMAJOR[0] == 16:
                fails += 1
                print("FAIL 6eb: %s: PostgreSQL says %s, expected %s" % (str(sql)[:200], err, want))
            else:
                notes.append("%s: %s, where PostgreSQL 16 says %s" % (str(sql)[:200], err, want))
    print("engine_check: %d of them refused on purpose, each with its tag beside PostgreSQL's answer" % len(unsup))
    for t in ("lpal", "lcrew", "lseat", "llook", "lmute", "lnul", "lint", "lempty"):
        pg.query("drop table if exists " + t)
    return fails, notes
