"""Hardening (docs/m3-engine.md 6dq): the statements of `ENGINE_CHECK_ONLY=hard` of tests/engine_check.py, kept here because that file is past 2,000 lines.
A table's name of 61 to 63 bytes (2a), `exists` refused for its SELECT (2b), a parameter that is a whole item and `min`/`max` of a literal (3a, 3b), 19 digits
(3c), 6cy's two steps of an `in` (4), an expression past 1,024 nodes (5), OFFSET before LIMIT (6), a statement that begins with a parenthesis (7), a minus over
a constant in a join's WHERE (9); what is refused on purpose, beside PostgreSQL 16's answer; and long and deep forms, which must be answered or refused with a tag
(never `engine-malformed`).
"""

LONG61 = "a" + "x" * 60


def lists(P):
    """(HARDFIXED, HARDUNSUP): `P` makes a statement with parameters (tests/engine_check.py)."""
    fixed = []
    # 2a. a name of 61, 62 and 63 bytes, each the only table: made, written, changed, read, dropped
    for n in (61, 62, 63):
        t = "a" + "x" * (n - 1)
        fixed += [
            ("create table %s (k integer primary key, v text)" % t, "ddl"),
            ("insert into %s values (1, 'p'), (2, 'q')" % t, "write"),
            ("update %s set v = 'r' where k = 2" % t, "write"),
            ("select k, v from %s order by k" % t, "order"),
            ("drop table %s" % t, "ddl"),
        ]
    fixed += [
        ("create table hta (id bigint primary key, g integer, nm text)", "ddl"),
        ("insert into hta values (1, 1, 'x'), (2, 1, 'ab'), (3, 2, null), (4, null, 'cd.e'), (5, 3, 'x'), (6, 2, 'q')", "write"),
        ("create table htb (id bigint primary key, g integer, nm text)", "ddl"),
        ("insert into htb values (1, 2, 'x.y'), (2, 1, 'ab'), (3, 3, 'pq.r'), (5, null, 'z'), (6, 2, null), (9, 1, 'ab.c')", "write"),
        ("create table htn (id bigint primary key, s text)", "ddl"),
        ("insert into htn values (1, '1'), (2, '2'), (3, '5')", "write"),
        ("create table hja (k bigint primary key, g integer, w integer)", "ddl"),
        ("insert into hja values (1, 1, 10), (2, 2, 20), (3, 3, 30), (4, null, 40)", "write"),
        ("create table hjb (k bigint primary key, h integer, z integer)", "ddl"),
        ("insert into hjb values (1, 1, 5), (2, 1, 6), (3, 3, 7), (4, null, 5)", "write"),
        ("create table hjc (k bigint primary key, v integer)", "ddl"),
        ("insert into hjc values (1, 1), (2, 2), (3, 3), (4, 4), (5, 10), (6, 20), (7, 30)", "write"),
        # 3a. a parameter that is a whole item, an ORDER BY key, a GROUP BY key: text
        (P("select $1, id from hta order by id", "x"), "order"),
        (P("select id, $1 as w from hta where g = 1 order by id", "y"), "order"),
        (P("select id from hta order by $1, id", "z"), "order"),
        (P("select $1, count(*) from hta group by 1", "g"), "set"),
        (P("select distinct $1 from hta", "d"), "set"),
        (P("select $1, nm from hta where nm = $1", "x"), "set"),
        (P("select $1, nm from hta where nm = $1 and id in (select id from htb)", "x"), "set"),
        # (a DISTINCT in a part of a UNION, which the Parse's typing does not follow: no cast is written, the item is text here and alone below)
        (P("select $1, nm from hta where nm = $1 and id in (select id from htb union select distinct id from htb)", "x"), "set"),
        (P("select id, $1 from hta where id in (select id from htb union select distinct id from htb) order by id", "x"), "order"),
        (P("select id, $1 from hta where id in (select id from htb) order by id", "x"), "order"),
        # 3b. min and max of a literal alone
        ("select max('a'), min('b') from hta", "set"),
        ("select g, max('q'), min('p') from hta group by g order by g", "order"),
        ("select max('a') from hta where false", "set"),
        # 3c. 19 digits
        ("select 9223372036854775807", "set"),
        ("select 1000000000000000000 + 1, 999999999999999999 * 1", "set"),
        ("select id from hta where id < 9223372036854775807 order by id", "order"),
        ("insert into hta values (9223372036854775807, 9, 'big')", "write"),
        ("select id, nm from hta where id = 9223372036854775807", "set"),
        ("delete from hta where id = 9223372036854775807", "write"),
        # 4. 6cy's two steps: a join in an `in` whose WHERE is not quiet
        ("select v from hjc where v in (select a.k from hja a join hjb b on a.g = b.h where b.z + 0 = 5) order by v", "order"),
        ("select v from hjc where v in (select a.k from hja a join hjb b on a.g = b.h where b.z + 0 = 99) order by v", "order"),
        ("select v from hjc where v in (select a.w from hja a join hjb b on a.g = b.h where a.k + 0 > 1) order by v", "order"),
        ("select v from hjc where v in (select b.k from hja a join hjb b on a.g = b.h where a.w + 0 = 30) order by v", "order"),
        ("select v from hjc where v in (select a.k from hja a join hjb b on b.h = a.g where b.z + 0 = 7) order by v", "order"),
        ("select v from hjc where v not in (select a.k from hja a join hjb b on a.g = b.h where b.z + 0 = 5) order by v", "order"),
        ("select v from hjc where v in (select b.z from hja a join hjb b on a.g = b.h where a.w - 0 >= 10 and b.k * 1 < 4) order by v", "order"),
        # 6. OFFSET before LIMIT
        ("select id from hta order by id offset 1 limit 2", "order"),
        (P("select id from hta order by id offset $1 limit $2", "2", "3"), "order"),
        ("select * from (select id from hta order by id offset 2 limit 2) d order by 1", "order"),
        ("select (select id from hta order by id offset 1 limit 1)", "set"),
        ("select id from hta union all select id from htb order by 1 offset 1 limit 3", "order"),
        ("select id from hta where id in (select id from htb order by id offset 1 limit 2) order by id", "order"),
        # 7. a statement that begins with a parenthesis
        ("(select 1)", "set"),
        ("((select 1 as x))", "set"),
        ("(select id from hta order by id limit 2)", "order"),
        ("(select id from hta limit 2) order by id", "order"),
        ("(select id from hta order by id desc) limit 2", "order"),
        ("((select id from hta order by id) limit 3) offset 1", "order"),
        ("(select id, nm from hta) order by 2 desc, 1 limit 1", "order"),
        ("(select id from hta) order by nm, id", "order"),
        ("(select count(*) from hta)", "set"),
        ("(select id from hta where g > 1) union (select id from htb) order by 1", "order"),
        ("(select id from hta order by id limit 1) union all (select id from htb order by id desc limit 1) order by 1", "order"),
        ("(select id from hta order by id limit 1) union all select 7 order by 1", "order"),
        ("select id from hta union (select 9) order by 1 limit 2", "order"),
        ("(select id from hta) union all (select id from htb)", "set"),
        (P("(select id from hta where g = $1) order by id", "1"), "order"),
        (P("(select id from hta order by id limit $1) union all (select id from htb order by id offset $2) order by 1", "2", "4"), "order"),
        # 9. a minus over an integer constant is quiet: left and right of a negative count, a comparison with one
        ("select a.id, b.id from hta a join htb b on b.g = a.g where left(b.nm, -1) = 'a' order by 1, 2", "order"),
        ("select a.id, b.id from hta a join htb b on b.g = a.g where right(b.nm, -2) = 'c' or right(a.nm, -1) = 'b' order by 1, 2", "order"),
        ("select a.id from hta a left join htb b on b.id = a.id and left(b.nm, -3) = '' where a.g > -3 order by 1", "order"),
        ("select a.id, b.id from hta a join htb b on b.g = a.g where b.id > -1 and (a.id < - 3 or a.id > 2) order by 1, 2", "order"),
        # 3a. a bare parameter where PostgreSQL's type is not text: refused until 6ey, which types it `boolean` as PostgreSQL does
        (P("select id from hta where $1", "true"), "set"),
    ]
    unsup = [
        # 2b. `exists` over a SELECT the engine refuses: the tag of `in (select` and `(select`
        ("select id from hta where exists (select 1 from nosuch)", "42P01", "subquery"),
        ("select id from hta where exists (select row_number() over () from htb)", None, "subquery"),
        # 3c. past a bigint
        ("select 99999999999999999999", None, "engine-unsupported"),
        ("select -9223372036854775808", None, "engine-unsupported"),
        # 4. a UNION in an `in` of an integer and a text of digits (PostgreSQL's 42804; 6cy's 'parts of two types' would answer it)
        ("select id from hta where id in (select id from htb union select s from htn) order by id", "42804", "subquery"),
        # 5. past the evaluator's 1,024 nodes
        ("select id from hta where " + " or ".join("strpos(lower(nm), 'x%d') > 0" % i for i in range(200)), None, "engine-too-big"),
        # a constant SELECT is lowered into 4,096 bytes and a walk 256 deep, which no expression of 1,024 nodes reaches first: past either, too big (6dq 5)
        ("select " + " + ".join("length('a%d')" % i for i in range(200)), None, "engine-too-big"),
        ("select " + " + ".join("length('a')" for i in range(300)), None, "engine-too-big"),
        ("select 1 where " + " + ".join("length('a')" for i in range(300)) + " > 0", None, "engine-too-big"),
        # 6. a clause twice
        ("select id from hta limit 1 limit 2", "42601", "syntax"),
        ("select id from hta offset 1 limit 1 offset 2", "42601", "syntax"),
        # 7. a clause in and after the parentheses; INTERSECT; a UNION in parentheses as a part
        ("(select id from hta order by id limit 2) order by id desc", "42601", "syntax"),
        ("(select id from hta order by id limit 2) limit 1", "42601", "syntax"),
        ("(select id from hta) intersect (select id from htb)", None, "unsupported-statement"),
        ("(select id from hta union select id from htb) union select 1", None, "unsupported-statement"),
        ("(with w as (select 1 as x) select x from w)", None, "unsupported-statement"),
        # only a SELECT is written out of its parentheses: a statement that changes rows inside them is PostgreSQL's syntax error, refused here
        ("(insert into hta values (9, 'z'))", "42601", "unsupported-statement"),
        ("(delete from hta)", "42601", "unsupported-statement"),
        # 9. a field of split_part below 1; a minus over a column
        ("select a.id from hta a join htb b on b.g = a.g where split_part(b.nm, '.', -1) = 'y'", None, "engine-unsupported"),
        ("select a.id from hta a join htb b on b.g = a.g where - b.g < 0", None, "engine-unsupported"),
    ]
    return fixed, unsup


def hard_long():
    """Long and deep forms (6dq gate 2): each must be answered or refused with a tag, never `engine-malformed`, and the program or the server go on."""
    out = []
    for n in (1, 2, 30, 63, 64, 65, 200):
        # parentheses deep, with and without clauses after them
        out.append("(" * n + "select id from hta" + ")" * n)
        out.append("(" * n + "select id from hta order by id" + ")" * n + " limit 2")
        out.append("(" * n + "select id from hta limit 3" + ") offset 1" * n)
    for n in (2, 3, 30, 100, 200):
        # a UNION of parenthesised parts, with and without their own clauses
        out.append(" union all ".join("(select id from hta where g = %d)" % (i % 4) for i in range(n)) + " order by 1")
        out.append(" union ".join("(select id from htb order by id limit %d)" % (i % 5 + 1) for i in range(n)) + " order by 1 desc offset 1 limit 3")
    for n in (1, 2, 10, 30):
        # OFFSET before LIMIT in derived tables nested deep
        q = "select id from hta order by id offset 1 limit 5"
        for i in range(n):
            q = "select * from (%s) d%d order by 1 offset 0 limit %d" % (q, i, 5 - i % 3)
        out.append(q)
    for n in (100, 300, 1000, 2000, 5000):
        # expressions of many nodes: a disjunction, a sum, a concatenation
        out.append("select id from hta where " + " or ".join("strpos(lower(nm), 'x%d') > 0" % i for i in range(n // 5)))
        out.append("select id from hta where id in (" + ", ".join(str(i) for i in range(n)) + ")")
        out.append("select " + " || ".join("'%d'" % i for i in range(n // 2)))
    return out


def _setup(fixed):
    return [x[0] for x in fixed if str(x[0]).startswith(("create table hta", "create table htb", "create table htn", "create table hj", "insert into hta", "insert into htb", "insert into htn", "insert into hj")) and "9223372036854775807" not in str(x[0])]


def hard_long_check(ec, fixed):
    """hard_long() through the test program (gate 2): each answered or refused with a tag that is not `engine-malformed`, none ending the run."""
    import os
    import re
    import tempfile
    setup = _setup(fixed)
    stmts = hard_long()
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "hlong.db"), ec.lines(setup) + stmts + ["select 1"])
    got = [str(a[0]) if a else "" for a in eng[len(setup):]]
    bad = [(s[:80], g) for s, g in zip(stmts, got) if not (g.startswith(("ok ", "error ")) or re.match(r"refused [a-z0-9-]+$", g)) or g == "refused engine-malformed"]
    if len(got) != len(stmts) + 1 or got[-1] != "ok SELECT 1" or bad:
        raise SystemExit("engine_check: long and deep forms of 6dq: %d answers for %d, %s" % (len(got), len(stmts) + 1, bad[:3]))
    tags = {}
    for g in got[:-1]:
        k = g.split(" ")[0] if not g.startswith("refused") else g
        tags[k] = tags.get(k, 0) + 1
    print("engine_check: %d long and deep forms of 6dq, each answered or refused with a tag (none engine-malformed), the program going on: %s" % (len(stmts), sorted(tags.items())))


def hard_refusals(pg, ec, fixed, unsup):
    """HARDUNSUP: each refused with the tag written beside it, and PostgreSQL 16's answer the one written; a note where another version differs."""
    import os
    import tempfile
    notes = []
    setup = _setup(fixed)
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "hunsup.db"), ec.lines(setup) + ec.lines(x[0] for x in unsup))
    for (sql, want, tag), ans in zip(unsup, eng[len(setup):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or ans[0] != "refused " + tag:
            raise SystemExit("engine_check: %s: the engine says %s, expected refused %s" % (str(sql)[:200], ans[:1], tag))
        if err != want:
            if ec.PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (str(sql)[:200], err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (str(sql)[:200], err, want))
    return notes


def empty_field(pg, ec, fixed):
    """6dq 8: an empty value written as nothing between two spaces of `!params` (not as `.`, which `lines` writes) is an empty value, the answer PostgreSQL's."""
    import os
    import tempfile
    sql = "select id from hta where nm <> $1 and id > $2 order by id"
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "hempty.db"), ec.lines(_setup(fixed)) + ["!params  31", sql])
    err, _, rows, _ = pg.query(ec.P(sql, "", "1"))
    got = [l[2:] for l in eng[-1] if l.startswith("R ")]
    want = [" ".join(c.hex() for c in r) for r in rows]
    if err is not None or got != want or not eng[-1][0].startswith("ok SELECT"):
        raise SystemExit("engine_check: an empty field of !params: the engine says %s, PostgreSQL %s %s" % (eng[-1][:3], err, want))
    print("engine_check: an empty field of !params is an empty value, the answer PostgreSQL's (%d rows)" % len(want))


def hard(pg, ec):
    """HARDFIXED, none refused and each answer PostgreSQL's; then HARDUNSUP, and the long and deep forms (docs/m3-engine.md 6dq, gate 1 and 2)."""
    import os
    import re
    import tempfile
    fixed, unsup = lists(ec.P)
    with tempfile.TemporaryDirectory() as d:
        heng = ec.run_engine(os.path.join(d, "hard.db"), ec.lines(t[0] for t in fixed))

    def table(sql):
        m = re.match(r"(?:insert into|update|delete from) (\w+)", str(sql))
        return m.group(1) if m else "hta"
    counts, fails, _, _ = ec.compare(pg, [(sql, how, table(sql)) for sql, how in fixed], heng, True)
    print("engine_check: %d statements of 6dq (a long name, a bare parameter, min and max of a literal, 19 digits, the two steps of an `in`, OFFSET first, "
          "parentheses first, a negative constant quiet), none refused: %s" % (len(fixed), ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    notes = hard_refusals(pg, ec, fixed, unsup)
    print("engine_check: %d of them refused on purpose, each with its tag beside PostgreSQL's answer" % len(unsup))
    hard_long_check(ec, fixed)
    empty_field(pg, ec, fixed)
    for t in ("hta", "htb", "htn", "hja", "hjb", "hjc"):
        pg.query("drop table " + t)
    return fails, notes
