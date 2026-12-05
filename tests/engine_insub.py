"""An `in` subquery of more than a few dozen rows (docs/m3-engine.md 6dw): the statements of `ENGINE_CHECK_ONLY=insub` of tests/engine_check.py, kept here
because that file is past 2,000 lines. An uncorrelated `x [not] in (S1 union [all] S2 ...)` past the text's 48 values, joined as two rooms (1); a join's first
table filtered by its own conditions before the tables after it (2); past the bounds, `engine-too-big` (3). Every table here is this repository's own invention.
"""

# the sizes the parts are cut at: the text's bound (48) and either side of it, and far past it
SIZES = (0, 1, 48, 49, 50, 70, 130, 500, 3000)

SETUP = [
    ("create table pal (id bigint primary key, nick text)", "ddl"),
    ("insert into pal select g, case when g % 11 = 0 then null else 'n' || g end from generate_series(1, 3000) g", "write"),
    ("insert into pal values (-1, 'neg'), (0, 'zero')", "write"),
    ("create table crew (team text, id bigint, primary key (team, id))", "ddl"),
    ("insert into crew select 't', g from generate_series(1, 3000) g", "write"),
    ("insert into crew select 'u', g from generate_series(2, 3000, 7) g", "write"),
    ("insert into crew values ('v', 5), ('v', 2999)", "write"),
    ("create table seat (box bigint, id bigint, primary key (box, id))", "ddl"),
    ("insert into seat select 1, g from generate_series(1, 1200, 2) g", "write"),
    ("insert into seat select 2, g from generate_series(2, 1200, 2) g", "write"),
    ("insert into seat values (3, 2500), (3, 2600)", "write"),
    ("create table mute (a bigint, b bigint, primary key (a, b))", "ddl"),
    ("insert into mute values (1, 10), (1, 400), (20, 1), (2600, 1), (1, 2999), (5, 6)", "write"),
    ("create table nul (id bigint primary key, v bigint, w integer)", "ddl"),
    ("insert into nul select g, case when g % 9 = 0 then null else g * 3 end, case when g % 13 = 0 then null else g * 5 end from generate_series(1, 400) g", "write"),
    ("create table dup (id bigint primary key, v bigint, s text)", "ddl"),
    ("insert into dup select g, g % 60, 's' || (g % 60) from generate_series(1, 900) g", "write"),
    ("create table none0 (id bigint primary key, v bigint)", "ddl"),
    ("create table gone (id bigint primary key, v bigint, note text)", "ddl"),
    ("insert into gone select g, g * 2, 'g' || g from generate_series(1, 3000) g", "write"),
    # a table left joined by its key (6dw 4): every third id, some tones null, ids past `pal`'s that match no row
    ("create table look (id bigint primary key, tone bigint, hue text)", "ddl"),
    ("insert into look select g, case when g % 4 = 0 then null else g * 10 end, 'h' || (g % 3) from generate_series(1, 3200, 3) g", "write"),
]

SHAPE = ("select p.id from pal p where (p.id = 1 or p.id in (select m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = 1 and m2.id <= %d "
         "union select a2.id from seat a1 join seat a2 on a1.box = a2.box where a1.id = 1 and a2.id <= %d)) %sorder by p.id limit 200")
NOTEX = "and not exists (select 1 from mute b where (b.a = 1 and b.b = p.id) or (b.a = p.id and b.b = 1)) "
# the shape over a frame with a LEFT JOIN, several columns of the joined table under coalesce (6dw 4)
LSHAPE = ("select p.id, coalesce(v.tone, -1), coalesce(v.hue, '-'), p.nick from pal p left join look v on v.id = p.id where (p.id = 1 or (p.id in (select m2.id "
          "from crew m1 join crew m2 on m1.team = m2.team where m1.id = 1 and m2.id <= %d union select a2.id from seat a1 join seat a2 on a1.box = a2.box "
          "where a1.id = 1 and a2.id <= %d) %s)) order by p.id limit 200")


def lists(P):
    """(INSUBFIXED, INSUBUNSUP). INSUBFIXED: (statement, how) or (statement, how, None, the tables a write may change), each answered as PostgreSQL answers
    it. INSUBUNSUP: (statement, PostgreSQL 16's code or None, the engine's tag)."""
    fixed = list(SETUP)
    # 1. the shape, and its neighbours, at each size (the second part's rows are odd ids below its bound: the two overlap)
    for n in SIZES:
        fixed += [
            (SHAPE % (n, n // 2, ""), "order"),
            (SHAPE % (n, n // 2, NOTEX), "order"),
            ("select count(*) from pal p where p.id in (select id from crew where team = 't' and id <= %d union select id from seat where box = 1 and id <= %d)" % (n, n), "set"),
            ("select count(*) from pal p where p.id in (select id from crew where team = 't' and id <= %d union all select id from seat where box = 1 and id <= %d)" % (n, n), "set"),
            ("select count(*) from pal p where p.id not in (select id from crew where team = 'u' and id <= %d union select id from seat where box = 2 and id <= %d)" % (n, n), "set"),
            # a null in a part: `not in` is null for every row it does not meet, `in` null where it is false
            ("select count(*) from pal p where p.id not in (select v from nul where id <= %d union select id from seat where box = 1 and id <= %d)" % (n, n), "set"),
            ("select p.id, p.id in (select v from nul where id <= %d union all select id from crew where team = 'u' and id <= %d) as m from pal p where p.id <= 60 order by p.id" % (n, n), "order"),
            ("select p.id, p.id not in (select v from nul where id <= %d union select id from crew where team = 'v' and id <= %d) from pal p where p.id between -1 and 40 order by p.id" % (n, n), "order"),
            # duplicates within a part and across parts, three parts, integers of two widths
            ("select count(*) from pal p where p.id in (select v from dup where id <= %d union all select v from dup where id <= %d union all select id from crew where team = 'u' and id <= %d)" % (n, n, n), "set"),
            ("select count(*) from pal p where p.id in (select w from nul where id <= %d union select id from crew where team = 't' and id <= %d)" % (n, n), "set"),
            ("select count(*) from pal p where p.id in (select id from none0 union select id from crew where team = 't' and id <= %d)" % n, "set"),
            # 4. the same beside a LEFT JOIN: matched and unmatched rows, a null tone, coalesce
            (LSHAPE % (n, n // 2, ""), "order"),
            (LSHAPE % (n, n // 2, NOTEX), "order"),
            ("select count(*), count(v.id), count(v.tone), max(coalesce(v.tone, 0)) from pal p left join look v on v.id = p.id where p.id not in (select id from crew where team = 'u' and id <= %d "
             "union select v from nul where id <= %d)" % (n, n), "set"),
        ]
    fixed += [
        # every part empty; the left side null; an empty table on the left
        ("select count(*) from pal p where p.id in (select id from none0 union select v from none0)", "set"),
        ("select count(*) from pal p where p.id not in (select id from none0 union all select v from none0)", "set"),
        ("select count(*) from pal p where p.id not in (select id from none0 union select id from crew where id > 99999)", "set"),
        ("select count(*) from nul n where n.v in (select id from crew where team = 't' union select id from seat)", "set"),
        ("select count(*) from nul n where n.v not in (select id from crew where team = 't' union select id from seat)", "set"),
        ("select n.id, n.w not in (select id from crew where team = 'u' union select id from seat where box = 1) from nul n where n.id <= 30 order by n.id", "order"),
        ("select count(*) from none0 z where z.v in (select id from crew union select id from seat)", "set"),
        # under an OR, a NOT, in a derived table, among the items, with an ORDER BY of it
        ("select count(*) from pal p where p.nick is null or p.id in (select id from crew where team = 'u' union select id from seat where box = 2)", "set"),
        ("select count(*) from pal p where not (p.id in (select id from crew where team = 'u' union select id from seat where box = 2))", "set"),
        ("select count(*) from (select p.id from pal p where p.id in (select id from crew where team = 'u' union select id from seat where box = 3)) d", "set"),
        ("select p.id from pal p where p.id <= 80 order by p.id in (select id from crew where team = 'u' union select id from seat where box = 1), p.id", "order"),
        ("select p.nick, p.id from pal p where p.id in (select id from crew where team = 'u' and id < 300 union select id from seat where box = 1 and id < 300) and p.nick like 'n1%' order by p.id", "order"),
        # a join inside each part, of each kind
        ("select count(*) from pal p where p.id in (select m2.id from crew m1 join crew m2 on m1.id = m2.id where m1.team = 'u' union select a.id from seat a left join crew c on c.id = a.id and c.team = 'u' where c.id is null)", "set"),
        ("select count(*) from pal p where p.id in (select distinct m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = 5 union all select a2.id from seat a1 join seat a2 on a1.box = a2.box where a1.id = 2600)", "set"),
        ("select count(*) from pal p where p.id in (select g.v from gone g join dup d on d.id = g.id where d.v < 30 union select id from seat where box = 3)", "set"),
        # the left side a parameter; parameters in a part's WHERE (the extended protocol)
        (P("select count(*) from pal p where p.id in (select id from crew where team = 'u' and id <= $1::bigint union select id from seat where box = 1 and id <= $1::bigint)", "1000"), "set"),
        (P("select p.id from pal p where (p.id = $2::bigint or p.id in (select m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = $2::bigint and m2.id <= $1::bigint "
           "union select a2.id from seat a1 join seat a2 on a1.box = a2.box where a1.id = $2::bigint)) " + NOTEX + "order by p.id limit 200", "70", "1"), "order"),
        (P("select p.id from pal p where (p.id = $2::bigint or p.id in (select m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = $2::bigint and m2.id <= $1::bigint "
           "union select a2.id from seat a1 join seat a2 on a1.box = a2.box where a1.id = $2::bigint)) " + NOTEX + "order by p.id limit 200", "3000", "1"), "order"),
        (P("select count(*) from pal p where p.id not in (select v from nul where id <= $1::bigint union select id from seat where box = $2::bigint)", "300", "2"), "set"),
        (P("select count(*) from crew c where $1::bigint in (select id from seat union select id from crew where team = 'u')", "2500"), "set"),
        (P("select count(*) from crew c where $1::bigint not in (select id from seat union select id from crew where team = 'u')", "2501"), "set"),
        (P("select count(*) from crew c where $1::bigint in (select id from none0 union select v from none0)", "3"), "set"),
        # 4. a LEFT JOIN beside the rooms by the extended protocol, the literals of the shape as parameters; a left join of no row; two left joins; a CASE in a
        # join's WHERE (quiet: it raises nothing of its own)
        (P(LSHAPE.replace("m1.id = 1", "m1.id = $1::bigint").replace("a1.id = 1", "a1.id = $1::bigint").replace("p.id = 1 or", "p.id = $1::bigint or")
           % (3000, 1500, NOTEX.replace("b.a = 1", "b.a = $1::bigint").replace("b.b = 1", "b.b = $1::bigint")), "1"), "order"),
        (P(LSHAPE.replace("m1.id = 1", "m1.id = $1::bigint").replace("a1.id = 1", "a1.id = $1::bigint").replace("p.id = 1 or", "p.id = $1::bigint or")
           % (500, 250, NOTEX.replace("b.a = 1", "b.a = $1::bigint").replace("b.b = 1", "b.b = $1::bigint")), "5"), "order"),
        (P("select p.id, coalesce(v.tone, $2::bigint), v.hue from pal p left join look v on v.id = p.id where p.id in (select id from crew where team = 'u' and id <= $1::bigint "
           "union select id from seat where box = 3) order by p.id limit 120", "900", "-7"), "order"),
        ("select count(*) from pal p left join none0 z on z.id = p.id where p.id in (select id from crew where team = 't' and id <= 700 union select id from seat)", "set"),
        ("select p.id, v.tone, d.s from pal p left join look v on v.id = p.id left join dup d on d.id = p.id where p.id in (select id from crew where team = 'u' "
         "union select id from seat where box = 3) order by p.id limit 90", "order"),
        ("select count(*) from crew a join seat b on b.id = a.id where case when a.id > 5 then b.box = 1 else false end", "set"),
        ("select a.id, case when b.box = 1 then 'one' else 'two' end from crew a left join seat b on b.id = a.id where a.team = 'u' and a.id < 60 order by 1", "order"),
        # 2. a join's first table filtered by its own conditions: of the first, of the second, of both, an OR, a left join, a parameter, nulls, three tables
        ("select count(*) from crew m1 join crew m2 on m1.team = m2.team where m1.id = 1", "set"),
        ("select m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = 5 and m2.id < 40 order by 1", "order"),
        ("select m1.team, m2.id from crew m1 join crew m2 on m1.team = m2.team where m2.id = 5 and m1.id < 10 order by 1, 2", "order"),
        ("select count(*) from seat m1 join seat m2 on m1.box = m2.box where m1.id = 3 or m2.id = 4", "set"),
        ("select count(*) from crew m1 join crew m2 on m1.team = m2.team where (m1.id = 3 or m1.id = 9) and m1.team <> 'v'", "set"),
        ("select m1.id, m2.id from crew m1 left join seat m2 on m2.id = m1.id where m1.id <= 6 and m1.team = 't' order by 1, 2", "order"),
        ("select m1.id from crew m1 left join seat m2 on m2.id = m1.id and m2.box = 2 where m2.id is null and m1.id < 12 and m1.team = 't' order by 1", "order"),
        ("select count(*) from nul a join dup b on b.id = a.id where a.v is null", "set"),
        ("select count(*) from nul a join dup b on b.id = a.id where a.v is not null and a.w is null", "set"),
        ("select a.id, b.v from nul a join dup b on b.v = a.id where a.id < 4 and true order by 1, 2", "order"),
        ("select count(*) from crew m1 join crew m2 on m1.team = m2.team join seat s on s.id = m2.id where m1.id = 7 and s.box = 1", "set"),
        ("select m1.team, count(*) from crew m1 join crew m2 on m1.team = m2.team where m1.id <= 3 group by m1.team order by 1", "order"),
        ("select m1.id, m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id >= 1 and m1.id <= 9 and m1.id <> 4 and m1.id <> 5 and m1.team = 'u' and m1.id <> 6 "
         "and m1.id <> 7 and m2.id < 20 order by 1, 2", "order"),
        ("select distinct m1.team from crew m1 join crew m2 on m1.team = m2.team where m1.id = 5 order by 1", "order"),
        (P("select count(*) from crew m1 join crew m2 on m1.team = m2.team where m1.id = $1::bigint", "2999"), "set"),
        (P("select count(*) from crew m1 join crew m2 on m1.team = m2.team where m1.id = $1::bigint and m2.id > $2::bigint", "2", "2990"), "set"),
        # 3. writes by an `in` of a UNION: at 48 and at 63 values, answered
        ("update pal set nick = 'w48' where id in (select id from crew where team = 'u' and id <= 100 union select id from seat where box = 1 and id <= 70)", "write"),
        ("update pal set nick = 'w63' where id in (select id from crew where team = 't' and id between 101 and 150 union all select id from seat where box = 2 and id between 100 and 125)", "write"),
        ("delete from gone where id in (select id from crew where team = 'u' and id <= 300 union select v from nul where id <= 20)", "write"),
        ("delete from gone where id not in (select id from crew where team = 'v' union select id from seat where box = 3) and id > 2980", "write"),
        (P("delete from dup where v in (select id from seat where box = 1 and id <= $1::bigint union select id from crew where team = 'v')", "40"), "write"),
        # after the writes, the shape again over what they left
        (SHAPE % (3000, 1500, NOTEX), "order"),
        ("select count(*) from gone g where g.id in (select id from crew where team = 't' union select v from nul)", "set"),
    ]
    unsup = [
        # past the text's 63 values, a write (6dw 3: it has no room): engine-too-big, where it said nested-too-deep and subquery
        ("update pal set nick = 'x' where id in (select id from crew where team = 'u' and id <= 600 union select id from seat where box = 1)", None, "engine-too-big"),
        ("delete from gone where id in (select id from crew where team = 't' and id <= 64)", None, "engine-too-big"),
        ("delete from gone where id not in (select id from crew where team = 't' union select id from seat)", None, "engine-too-big"),
        # past the 16 KiB of the list's text (300 values of 81 to 83 bytes), a write: engine-too-big, where it said subquery
        ("delete from longs where t in (select t from longs where t > 'x')", None, "engine-too-big"),
        # a part past 48 values of a form the room does not take (GROUP BY, an aggregate): engine-too-big, not subquery
        ("select count(*) from pal p where p.id in (select id from crew where team = 't' group by id union select id from seat)", None, "engine-too-big"),
        ("select count(*) from pal p where p.id in (select max(id) from crew group by id union select id from seat)", None, "engine-too-big"),
        # a HAVING that is no GROUP BY's, a UNION ordered and cut as a whole (6dp: its parts alone would not be), an aggregate: not taken as a part
        ("select count(*) from pal p where p.id in (select id from gone group by id having id < 10 union select id from seat)", None, "engine-too-big"),
        ("select count(*) from pal p where p.id in (select id from crew where team = 'u' union select id from seat order by 1 limit 60)", None, "subquery"),
        ("select count(*) from pal p where p.id in (select max(id) from crew union select id from seat)", None, "engine-too-big"),
        # an error of a part's row, which PostgreSQL raises too: refused as an `in` of one SELECT that raises is (the pass computes the parts first)
        ("select count(*) from pal p where p.id in (select 10 / (id - 5) from crew union select id from seat)", "22012", "subquery"),
        # a frame joined to the room whose WHERE is not quiet: its first table's conditions are not computed first (a row a false one drops would hide the
        # error of the other, which the engine refuses as order-dependent where PostgreSQL's order computes the first)
        ("select count(*) from pal p where p.id > 2 and 10 / (p.id - 1) > 0 and exists (select 1 from gone g where g.id = p.id)", None, "engine-order-dependent"),
        # a join's WHERE that is not quiet: refused as before
        ("select count(*) from pal p left join look v on v.id = p.id where 10 / (p.id - 1) > 0 and p.id in (select id from crew union select id from seat)", "22012", "engine-unsupported"),
        ("select count(*) from crew a join seat b on b.id = a.id where case when a.id > 5 then 10 / (a.id - 6) > 0 else false end", "22012", "engine-unsupported"),
        ("select count(*) from crew a join seat b on b.id = a.id where 10 / a.id > 1", None, "engine-unsupported"),
        # a correlated part (open): as before
        ("select count(*) from pal p where p.id in (select id from crew c where c.id = p.id and c.team = 'u' union select id from seat)", None, "subquery"),
        # a column cast on the left: its ON is not quiet (6k: a cast but to text)
        ("select count(*) from pal p where p.id::bigint in (select id from crew where team = 'u' union select id from seat where box = 1)", None, "engine-unsupported"),
        ("select count(*) from pal p where id::bigint not in (select id from crew where team = 'u' union select id from seat)", None, "engine-unsupported"),
        # parts of an integer and a text: PostgreSQL's error, refused as before
        ("select count(*) from pal p where p.id in (select id from crew union select team from crew)", "42804", "subquery"),
    ]
    return fixed, unsup


UNSUP_SETUP = [
    "create table pal (id bigint primary key, nick text)",
    "insert into pal select g, 'n' || g from generate_series(1, 700) g",
    "create table crew (team text, id bigint, primary key (team, id))",
    "insert into crew select 't', g from generate_series(1, 700) g",
    "insert into crew select 'u', g from generate_series(2, 700, 7) g",
    "create table seat (box bigint, id bigint, primary key (box, id))",
    "insert into seat select 1, g from generate_series(1, 700, 2) g",
    "create table gone (id bigint primary key, v bigint)",
    "insert into gone select g, g from generate_series(1, 700) g",
    "create table longs (t text primary key)",
    "insert into longs select repeat('x', 80) || g from generate_series(1, 300) g",
    "create table look (id bigint primary key, tone bigint, hue text)",
    "insert into look select g, g * 10, 'h' from generate_series(1, 700, 3) g",
]

# past the room (6dw 3): a part of more than 262,144 rows, refused engine-too-big where PostgreSQL answers
ROOM_SETUP = [
    "create table wide1 (id bigint primary key)",
] + ["insert into wide1 select g from generate_series(%d, %d) g" % (k * 45000 + 1, k * 45000 + 45000) for k in range(6)] + [
    "create table few (id bigint primary key)",
    "insert into few values (1), (5), (269999)",
]
# (the statement, PostgreSQL's count, the engine's: a count, or its refusal)
ROOM = [
    ("select count(*) from few f where f.id in (select id from wide1 union select id from few)", "3", "refused engine-too-big"),
    ("select count(*) from few f where f.id not in (select id from wide1 union all select id from wide1 where id <= 5)", "0", "refused engine-too-big"),
    ("select count(*) from few f where f.id in (select id from wide1 where id <= 200000 union all select id from few)", "3", "3"),
    ("select count(*) from few f where f.id in (select id from wide1 where id <= 70 union select id from few)", "3", "3"),
    # a write whose part is too big to run (6dw 3)
    ("delete from few where id in (select id from wide1 union select id from few)", None, "refused engine-too-big"),
]


def _engine_run(ec, name, stmts):
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        return ec.run_engine(os.path.join(d, name), ec.lines(stmts))


def insub_refusals(pg, ec, unsup):
    """INSUBUNSUP: each refused with the tag written beside it, and PostgreSQL 16's answer the one written; a note where another version differs."""
    notes = []
    for s in UNSUP_SETUP:
        pg.query(s)
    eng = _engine_run(ec, "iunsup.db", UNSUP_SETUP + [x[0] for x in unsup])
    for i, s in enumerate(UNSUP_SETUP):
        if not eng[i] or not eng[i][0].startswith("ok "):
            raise SystemExit("engine_check: 6dw: %s: %s" % (s[:80], eng[i][:1]))
    fails = 0
    for (sql, want, tag), ans in zip(unsup, eng[len(UNSUP_SETUP):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or ans[0] != "refused " + tag:
            fails += 1
            print("FAIL 6dw: %s: the engine says %s, expected refused %s" % (str(sql)[:200], ans[:1], tag))
        if err != want:
            if ec.PGMAJOR[0] == 16:
                fails += 1
                print("FAIL 6dw: %s: PostgreSQL says %s, expected %s" % (str(sql)[:200], err, want))
            else:
                notes.append("%s: %s, where PostgreSQL 16 says %s" % (str(sql)[:200], err, want))
    for t in ("pal", "crew", "seat", "gone"):
        pg.query("drop table " + t)
    return fails, notes


def insub_room(pg, ec):
    """ROOM: a part of 200,000 rows answered; past the room's 262,144 rows refused engine-too-big where PostgreSQL answers; the program going on."""
    for s in ROOM_SETUP:
        pg.query(s)
    eng = _engine_run(ec, "iroom.db", ROOM_SETUP + [x[0] for x in ROOM])
    fails = 0
    for i, s in enumerate(ROOM_SETUP):
        if not eng[i] or not eng[i][0].startswith("ok "):
            raise SystemExit("engine_check: 6dw: %s: %s" % (s[:80], eng[i][:1]))
    for (sql, want, mine), ans in zip(ROOM, eng[len(ROOM_SETUP):]):
        pg.query("begin")
        err, _, rows, _ = pg.query(sql)
        pg.query("rollback")
        if err or want is not None and rows[0][0].decode() != want:
            fails += 1
            print("FAIL 6dw: %s: PostgreSQL says %s %s, expected %s" % (sql[:120], err, rows[:1], want))
        got = ans[0] if ans[:1] and ans[0].startswith("refused ") else ([x[2:] for x in ans if x.startswith("R ")] + [""])[0]
        if got != (mine if mine.startswith("refused ") else mine.encode().hex()):
            fails += 1
            print("FAIL 6dw: %s: the engine says %s, expected %s" % (sql[:120], ans[:2], mine))
    for t in ("wide1", "few"):
        pg.query("drop table " + t)
    return fails


def insub(pg, ec):
    """INSUBFIXED, each answer PostgreSQL's; then INSUBUNSUP and the room's bound (docs/m3-engine.md 6dw, gate 1 and 2)."""
    import re
    fixed, unsup = lists(ec.P)
    eng = _engine_run(ec, "insub.db", [x[0] for x in fixed])

    def table(x):
        if len(x) > 3:
            return x[3]
        m = re.match(r"(?:insert into|update|delete from) (\w+)", str(x[0]))
        return m.group(1) if m else "pal"
    ec.ERRS[:] = []
    counts, fails, _, _ = ec.compare(pg, [(x[0], x[1], table(x)) for x in fixed], eng, False)
    for i, x in enumerate(fixed):
        head = eng[i][0] if eng[i] else ""
        if head.startswith("refused "):
            fails += 1
            print("FAIL 6dw: %s: refused (%s), and this statement is one the engine answers" % (str(x[0])[:160], head))
    print("engine_check: %d statements of 6dw (an `in` of a UNION past 48 values at %s rows, `not in` and nulls, duplicates, empty parts, joins in the parts, "
          "under an OR and beside a correlated NOT EXISTS, a join's first table filtered first, UPDATE and DELETE, parameters): %s"
          % (len(fixed), "/".join(str(n) for n in SIZES), ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    for t in ("pal", "crew", "seat", "mute", "nul", "dup", "none0", "gone"):
        pg.query("drop table if exists " + t)
    rfails, notes = insub_refusals(pg, ec, unsup)
    print("engine_check: %d of them refused on purpose, each with its tag beside PostgreSQL's answer" % len(unsup))
    mfails = insub_room(pg, ec)
    print("engine_check: a part of 200,000 rows answered, past the room's 262,144 rows refused engine-too-big, the program going on (%d forms)" % len(ROOM))
    return fails + rfails + mfails, notes
