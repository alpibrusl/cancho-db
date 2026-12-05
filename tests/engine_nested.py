"""What the sibling's checks found after 6dr (docs/m3-engine.md 6ds): the statements of `ENGINE_CHECK_ONLY=nested` of tests/engine_check.py, kept here
because that file is past 2,000 lines. A correlated EXISTS or `in` whose correlation is no equality of columns, in a SELECT, an UPDATE and a DELETE, over an
ordinary table, an empty one and a temporary one (1); a pattern, `substr` and `repeat` in a join's conditions (2); `~*` and `!~*` (3); `repeat` (4); what is
refused on purpose, beside PostgreSQL 16's answer; and long and deep forms, which must be answered or refused with a tag (never `engine-malformed`).
Every table here is this repository's own invention.
"""

SETUP = [
    ("create table node (id bigint primary key, path text, kind integer, flag boolean)", "ddl"),
    ("insert into node values (1, 'acct_7.a', 1, true), (2, 'k1.a', 2, false), (3, 'k1.b.c', 1, null), (4, 'g1.x', 3, true), (5, null, 1, false), "
     "(6, 'k1', 2, true), (7, 'k10.z', 1, true), (8, 'zz', 4, null), (9, 'q.r', 5, false), (10, 'Q.R', 6, true), (11, 'zz.top', 7, true), (12, 'acct_7', 8, false)", "write"),
    ("create table pfx (id bigint primary key, name text, len integer)", "ddl"),
    ("insert into pfx values (1, 'k1', 2), (2, 'g1', 2), (3, null, 0), (4, 'q', 1), (5, 'acct_7', 6), (6, 'zz', null)", "write"),
    ("create table grp (id bigint primary key, name text)", "ddl"),
    ("insert into grp values (1, 'g1'), (2, 'zz')", "write"),
    ("create table emp0 (id bigint primary key, name text)", "ddl"),
    # (no column here is named x: the check's PostgreSQL side reads a written row as `to_jsonb(x)` with x the table's alias; found when the gate first ran)
    ("create table nta (id bigint primary key, m integer, t text)", "ddl"),
    ("insert into nta values (1, 1, '1 2 0 x'), (2, 2, 'ab'), (3, 3, null), (4, 4, 'AB'), (5, 5, 'a%b'), (6, 6, 'Ab')", "write"),
    ("create table ntb (id bigint primary key, m integer, u text)", "ddl"),
    ("insert into ntb values (1, 1, 'a%'), (2, 2, 'x'), (3, 3, 'y'), (4, 4, 'Ab'), (5, 5, 'b'), (7, 7, 'z')", "write"),
    ("create table pbig (id bigint primary key, name text)", "ddl"),
    ("insert into pbig select g, 'x' || g from generate_series(1, 68) g", "write"),
    ("insert into pbig values (69, null), (70, 'k1.a')", "write"),
    ("create table nd (id bigint primary key, path text, kind integer)", "ddl"),
    ("insert into nd select id, path, kind from node", "write"),
]

# the transaction the sibling's checks run (1a), over two temporary tables
TX = [
    ("begin", "ddl"),
    ("create temp table ntk on commit drop as select name as k from pfx where len = 2", "ddl"),
    ("create temp table ntg on commit drop as select name from grp", "ddl"),
    ("select count(*) from node n where exists (select 1 from ntk t where substr(n.path, 1, length(t.k) + 1) = t.k || '.')", "set"),
    ("delete from node n where substr(n.path, 1, length('acct_7.')) = 'acct_7.' or exists (select 1 from ntk t where substr(n.path, 1, length(t.k) + 1) = t.k || '.') "
     "or exists (select 1 from ntg g where substr(n.path, 1, length(g.name) + 1) = g.name || '.')", "write", None, "node"),
    ("select id, path from node order by id", "order"),
    ("commit", "ddl"),
]


def lists(P):
    """(NESTFIXED, NESTUNSUP). NESTFIXED: (statement, how) or (statement, how, None, the tables a write may change), each answered as PostgreSQL answers it.
    NESTUNSUP: (statement, PostgreSQL 16's code or None, the engine's tag)."""
    fixed = list(SETUP)
    # 1. a correlation that is no equality of columns: SELECT
    fixed += [
        ("select id from node n where exists (select 1 from pfx t where substr(n.path, 1, length(t.name) + 1) = t.name || '.') order by id", "order"),
        ("select id from node n where not exists (select 1 from pfx t where n.path like t.name || '.%') order by id", "order"),
        ("select id from node n where exists (select 1 from pfx t where n.path ilike t.name || '%' and t.len < 3) order by id", "order"),
        ("select id from node n where exists (select 1 from pfx t where n.path ~ ('^' || t.name || '[.]')) order by id", "order"),
        ("select id from node n where exists (select 1 from pfx t where n.path < t.name and n.kind > t.len) order by id", "order"),
        # (the gate first said `n.path is not distinct from t.name`: the engine reads no IS DISTINCT FROM at all, over one table either, so its spelling)
        ("select id from node n where exists (select 1 from pfx t where n.path = t.name or n.path is null and t.name is null) order by id", "order"),
        ("select id from node n where exists (select 1 from pfx t where t.name <> n.path and t.id = 4) order by id", "order"),
        ("select id from node n where exists (select 1 from emp0 t where t.name = substr(n.path, 1, 2)) order by id", "order"),
        ("select id from node n where not exists (select 1 from emp0 t where t.name = substr(n.path, 1, 2)) order by id", "order"),
        ("select id, exists (select 1 from pfx t where substr(n.path, 1, t.len) = t.name) as e from node n order by id", "order"),
        ("select id, exists (select 1 from pfx t where substr(n.path, 1, t.len) = t.name) from node n order by id", "order"),
        ("select id from node n order by exists (select 1 from grp g where n.path like g.name || '%'), id", "order"),
        (P("select id from node n where exists (select 1 from pfx t where substr(n.path, 1, t.len) = t.name and t.len >= $1::integer) order by id", "2"), "order"),
        (P("select id from node n where exists (select 1 from pfx t where n.path like t.name || $1::text) order by id", ".%"), "order"),
        ("select (select count(*) from node n where exists (select 1 from grp g where substr(n.path, 1, length(g.name)) = g.name))", "set"),
        ("select count(*) from (select id from node n where exists (select 1 from grp g where n.path like g.name || '%')) d", "set"),
        ("select id from node where exists (select 1 from grp g where node.path like g.name || '.%') order by id", "order"),
        ("select id from node n where exists (select 1 from pfx where n.path like name || '%' and len > 0) order by id", "order"),
        # a frame of a join keeps 6do's room: a quiet correlation answered as before
        ("select n.id from node n join nta a on a.id = n.id where exists (select 1 from pfx t where n.path < t.name) order by 1", "order"),
        # `in` and `not in`, nulls on each side
        ("select id from node n where n.path in (select t.name || '.a' from pfx t where t.len < length(n.path)) order by id", "order"),
        ("select id from node n where n.kind not in (select t.len from pfx t where t.name < n.path) order by id", "order"),
        ("select id, n.kind in (select t.len from pfx t where n.path like t.name || '%') from node n order by id", "order"),
        ("select id, n.kind not in (select t.len from pfx t where n.path like t.name || '%') from node n order by id", "order"),
        # found after the build: a WHERE whose OR binds looser than its ANDs (its conjuncts are not cut at an AND under the OR), and items that are no aggregate
        ("select id from node n where exists (select 1 from pfx t where t.len > 1 and n.path like t.name || '%' or t.id = 4 and n.kind > 4) order by id", "order"),
        ("select id from node n where exists (select t.name, t.len from pfx t where n.path like t.name || '.%' and t.len > 0 or n.path is null and t.name is null) order by id", "order"),
        # (and where this form leaves it, an inner table of 70 rows in a SELECT: 6do's room, which cut the WHERE at its AND and kept `t.name is null` as a
        # filter, answering 1 row of 2 at c9ef243; and an `in` over a join of two tables with such a WHERE, which agreed at c9ef243 and must still after the
        # change to `subq.conjuncts` that fixed the first)
        ("select id from node n where exists (select 1 from pbig t where n.path = t.name or n.path is null and t.name is null) order by id", "order"),
        ("select id from node where kind in (select a.len from pfx a join grp b on b.name = a.name where a.len = 2 or a.id = 1 and b.id = 2) order by id", "order"),
        ("select id from node where kind in (select a.len from pfx a join grp b on b.name = a.name where a.len = 9 or a.id = 2 and b.id = 1) order by id", "order"),
    ]
    # 1. UPDATE and DELETE
    fixed += [
        ("update node n set kind = kind + 10 where exists (select 1 from pfx t where substr(n.path, 1, t.len) = t.name)", "write", None, "node"),
        ("update node n set flag = exists (select 1 from grp g where n.path like g.name || '%')", "write", None, "node"),
        ("update node n set kind = kind + 1 where n.kind not in (select t.len from pfx t where t.name < n.path)", "write", None, "node"),
        ("delete from node n where exists (select 1 from emp0 t where substr(n.path, 1, length(t.name)) = t.name)", "write", None, "node"),
        ("delete from node where not exists (select 1 from pfx t where node.path like t.name || '%') and id > 100", "write", None, "node"),
        (P("delete from nd n where exists (select 1 from grp g where n.path = g.name || $1::text)", ".top"), "write", None, "nd"),
        # (a parameter whose type is not said: not this form, 6do's room answers the SELECT, its ON quiet by 2; found after the build, added with the mutants)
        (P("select id from node n where exists (select 1 from grp g where g.name = substr(n.path, 1, 2) || $1) order by id", ""), "order"),
        ("update nd n set kind = 0 where exists (select 1 from pfx t where t.len > 1 and n.path like t.name || '%' or t.id = 4 and n.kind > 4)", "write", None, "nd"),
        ("select id, kind, flag from node order by id", "order"),
    ]
    # 1. the transaction of 1a over two temporary tables, then over ordinary ones
    fixed += TX
    fixed += [
        ("select id from node order by id", "order"),
        ("delete from nd n where substr(n.path, 1, length('acct_7.')) = 'acct_7.' or exists (select 1 from pfx t where substr(n.path, 1, length(t.name) + 1) = t.name || '.') "
         "or exists (select 1 from grp g where substr(n.path, 1, length(g.name) + 1) = g.name || '.')", "write", None, "nd"),
        ("select id from nd order by id", "order"),
    ]
    # 2. a pattern, substr and repeat in a join's conditions
    fixed += [
        ("select count(*) from nta a join ntb b on b.m = a.m where a.t !~ '^1 [0-9]+ 0 '", "set"),
        ("select count(*) from nta a join ntb b on b.m = a.m where a.t ~ '^1 [0-9]+ 0 '", "set"),
        ("select count(*) from nta a join ntb b on b.m = a.m and a.t ~ 'b'", "set"),
        ("select a.id, b.id from nta a left join ntb b on b.m = a.m and b.u ~* '^a' order by 1, 2", "order"),
        ("select count(*) from nta a, ntb b where b.m = a.m and a.t !~* 'AB'", "set"),
        ("select count(*) from nta a left join ntb b on b.m = a.m where a.t like 'a%'", "set"),
        ("select count(*) from nta a, ntb b where b.m = a.m and a.t ilike 'A%'", "set"),
        ("select a.id from nta a join ntb b on b.m = a.m where a.t not like '%b' and b.u not ilike 'X' order by 1", "order"),
        ("select a.id from nta a join ntb b on b.m = a.m where a.t like 'a\\%%' order by 1", "order"),
        ("select count(*) from nta a join ntb b on b.m = a.m where substr(a.t, 1, 1) = 'a'", "set"),
        ("select a.id from nta a join ntb b on b.m = a.m where substr(a.t, 2) = 'b' order by 1", "order"),
        ("select a.id from nta a join ntb b on b.m = a.m where substr(a.t, -1, 3) = 'a' order by 1", "order"),
        # a start of a column is quiet as well (one past the text, or before it, is the empty text); and an end before the first character is the empty text,
        # which the engine answered with all of the text before 6ds (`substr('k1.a', -3, 2)` was 'k1.a')
        ("select n.id from node n join pfx t on t.id = n.id where substr(n.path, t.len, 2) <> '' order by n.id", "order"),
        ("select id, substr(path, -3, 2), substr(path, -3, 5), substr(path, 0, 2), substr(path, -2147483647, 2), substr(path, 2147483647, 2147483647), "
         "substr(path, -2, kind) from node order by id", "order"),
        ("select a.id from nta a join ntb b on b.m = a.m where repeat(a.t, 2) = 'abab' order by 1", "order"),
        ("select a.id, b.u from nta a join ntb b on b.m = a.m and b.u !~ '^[xyz]$' where a.t ~* 'b' order by 1", "order"),
    ]
    # 3. ~* and !~*
    fixed += [
        ("select id, t ~* 'ab', t !~* 'ab', t ~* '^[a-c]+$', t ~* '[[:lower:]]{2}', t ~* '[[:upper:]]{2}', t !~* '[^a-z]' from nta order by id", "order"),
        ("select 'É' ~* 'é', 'É' ~* 'É', 'ñ' ~* 'Ñ', 'abC' ~* 'ABC', 'x' ~* null, null ~* 'x', 'abC' !~* '[^A-Z]', 'a1' ~* '^[[:alpha:]][[:digit:]]$'", "set"),
        ("select id from nta where t ~* 'b$' order by id", "order"),
        # (as `~`, as tight as `||` and to the left: `('x' || 'AB') ~* 'xa'`; added with the mutants)
        ("select 'x' || 'AB' ~* 'xa', 'x' || 'AB' !~* 'xa'", "set"),
        ("select id from nta where t !~* '^a' order by id", "order"),
    ]
    # 4. repeat
    fixed += [
        ("select repeat('ab', 3), repeat('x', 0), repeat('x', -1), repeat(null, 2), repeat('x', null), repeat('', 5)", "set"),
        ("select id, repeat(t, m) from nta order by id", "order"),
        (P("select repeat($1::text, $2::integer)", "yz", "3"), "set"),
        ("select id from nta where repeat(t, 2) = 'abab'", "set"),
        ("select length(repeat('ab', 1000)), repeat('é', 3)", "set"),
        ("select repeat('x', 3::bigint)", "set"),
        ("select repeat(1, 2)", "set"),
        ("update nta set t = repeat(t, 2) where id = 2", "write", None, "nta"),
        ("select id, t from nta order by id", "order"),
    ]
    unsup = [
        # an inner table past 64 rows in a write
        ("delete from nu n where exists (select 1 from big65 t where substr(n.path, 1, length(t.k)) = t.k)", None, "engine-too-big"),
        # a correlation that raises for a pair PostgreSQL does not reach (no row has id 0: PostgreSQL computes the EXISTS for none)
        ("delete from nu n where n.id = 0 and exists (select 1 from neg t where substr(n.path, 1, t.l) = 'x')", None, "engine-order-dependent"),
        # a frame of two tables by a comma, which 6do's room does not take either (as before)
        ("select n.id from nu n, tq a where a.id = n.id and exists (select 1 from pfq t where n.path like t.name || '%')", None, "subquery"),
        # a frame of a join, with a correlation that is not quiet (6do's room, as before)
        ("select n.id from nu n join tq a on a.id = n.id where exists (select 1 from pfq t where substr(n.path, 1, length(t.name)) = t.name)", None, "engine-unsupported"),
        # found after the build: an EXISTS of an aggregate has a row whatever its WHERE (PostgreSQL: every row); 6ci and 6do's room answered it as if it had
        # none where no row matched (`update` 1 row of 3 at c9ef243, a count of 1 for 3): refused now
        ("update nu n set kind = 9 where exists (select count(*) from pfq t where t.name = n.path)", None, "subquery"),
        ("select count(*) from nu n where exists (select count(*) from pfq t where t.name = n.path)", None, "subquery"),
        ("select count(*) from nu n where exists (select max(t.len) from pfq t where n.path like t.name || '%')", None, "subquery"),
        # a parameter whose type is not said, in a correlation 6do's room does not take either (its ON `n.path = g.name || $1` is no key and not this form):
        # refused as at c9ef243
        (P("select id from nu n where exists (select 1 from pfq g where n.path = g.name || $1)", ".x"), None, "engine-unsupported"),
        # a correlated scalar subquery whose correlation is no key (6do 9)
        ("update nu n set kind = (select max(t.len) from pfq t where n.path like t.name || '%')", None, "subquery"),
        # a pattern that is a column, a parameter, a LIKE pattern that ends in a backslash, in a join
        ("select count(*) from tq a join tr b on b.x = a.x where a.t like b.u", None, "engine-unsupported"),
        ("select count(*) from tq a join tr b on b.x = a.x where a.t ~ b.u", None, "engine-unsupported"),
        (P("select count(*) from tq a join tr b on b.x = a.x where a.t ~ $1", "b"), None, "engine-unsupported"),
        ("select count(*) from tq a join tr b on b.x = a.x where a.t like 'a\\'", "22025", "engine-unsupported"),
        ("select count(*) from tq a join tr b on b.x = a.x where substr(a.t, 1, a.x) = 'a'", None, "engine-unsupported"),
        # repeat past the arena; ~* of a pattern outside the subset
        ("select length(repeat('x', 300000))", None, "engine-too-big"),
        ("select 'a' ~* '(a|b)'", None, "engine-unsupported"),
    ]
    return fixed, unsup


UNSUP_SETUP = [
    "create table nu (id bigint primary key, path text, kind integer)",
    "insert into nu values (1, 'k1.a', 1), (2, 'g1.b', 2), (3, null, 3)",
    "create table big65 (id bigint primary key, k text)",
    "insert into big65 values " + ", ".join("(%d, 'p%d')" % (i, i) for i in range(1, 66)),
    "create table neg (id bigint primary key, l integer)",
    "insert into neg values (1, -1)",
    "create table pfq (id bigint primary key, name text, len integer)",
    "insert into pfq values (1, 'k1', 2), (2, 'g1', 2)",
    "create table tq (id bigint primary key, x integer, t text)",
    "insert into tq values (1, 1, 'ab'), (2, 2, 'xy')",
    "create table tr (id bigint primary key, x integer, u text)",
    "insert into tr values (1, 1, 'a%'), (2, 2, 'x')",
]


def nest_long():
    """Long and deep forms (6ds gate 3): each must be answered or refused with a tag, never `engine-malformed`, and the program go on."""
    out = []
    for n in (1, 2, 32, 64, 65):
        out.append("create temp table r%d as select 'p' || g as k from generate_series(1, %d) g" % (n, n))
        out.append("select count(*) from nl n where exists (select 1 from r%d t where substr(n.path, 1, length(t.k)) = t.k)" % n)
        out.append("delete from nl n where n.id < 0 and exists (select 1 from r%d t where substr(n.path, 1, length(t.k)) = t.k)" % n)
    for n in (1, 2, 8, 16, 17):
        out.append("select count(*) from nl n where exists (select 1 from wide t where n.path = " + " || ".join("t.c%d" % i for i in range(1, n + 1)) + ")")
    for n in (1, 2, 10, 30):
        out.append("delete from nl n where n.id < 0 and (" + " or ".join("exists (select 1 from r2 t%d where substr(n.path, 1, length(t%d.k)) = t%d.k || '%d')" % (i, i, i, i)
                                                                          for i in range(n)) + ")")
    for n in (1, 2, 4, 8, 9):
        q = "select id, path from nl n where exists (select 1 from r2 t where n.path like t.k || '%')"
        for i in range(n - 1):
            q = "select id, path from (%s) d%d" % (q, i)
        out.append("select count(*) from (%s) z" % q)
    for n in (1, 1000, 200000, 262144, 300000):
        out.append("select length(repeat('x', %d))" % n)
    for n in (64, 65):
        out.append("select '%s' ~* '%s'" % ("a" * n, "A" * n))
    out.append("select count(*) from nl a join nl2 b on b.id = a.id where a.path ~* '^p' and b.path not ilike '%%z' and substr(a.path, 1, 2) = 'p1'")
    return out


LONG_SETUP = [
    "create table nl (id bigint primary key, path text)",
    "insert into nl select g, 'p' || g from generate_series(1, 200) g",
    "create table nl2 (id bigint primary key, path text)",
    "insert into nl2 select g, 'p' || g from generate_series(1, 50) g",
    "create table wide (id bigint primary key, " + ", ".join("c%d text" % i for i in range(1, 18)) + ")",
    "insert into wide values (1, " + ", ".join("'p'" if i == 1 else "''" for i in range(1, 18)) + ")",
]


def _engine_run(ec, name, stmts):
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        return ec.run_engine(os.path.join(d, name), ec.lines(stmts))


def nest_long_check(ec):
    """nest_long() through the test program (gate 3): each answered or refused with a tag that is not `engine-malformed`, none ending the run."""
    import re
    stmts = nest_long()
    eng = _engine_run(ec, "nlong.db", LONG_SETUP + stmts + ["select 1"])
    for i, s in enumerate(LONG_SETUP):
        if not eng[i] or not eng[i][0].startswith("ok "):
            raise SystemExit("engine_check: 6ds: %s: %s" % (s[:80], eng[i][:1]))
    got = [str(a[0]) if a else "" for a in eng[len(LONG_SETUP):]]
    bad = [(s[:80], g) for s, g in zip(stmts, got) if not (g.startswith(("ok ", "error ")) or re.match(r"refused [a-z0-9-]+$", g)) or g == "refused engine-malformed"]
    if len(got) != len(stmts) + 1 or got[-1] != "ok SELECT 1" or bad:
        raise SystemExit("engine_check: long and deep forms of 6ds: %d answers for %d, %s" % (len(got), len(stmts) + 1, bad[:3]))
    # an inner table of 64 rows is written in, one of 65 refused in a write
    d64 = got[stmts.index("delete from nl n where n.id < 0 and exists (select 1 from r64 t where substr(n.path, 1, length(t.k)) = t.k)")]
    d65 = got[stmts.index("delete from nl n where n.id < 0 and exists (select 1 from r65 t where substr(n.path, 1, length(t.k)) = t.k)")]
    if not d64.startswith("ok ") or d65 != "refused engine-too-big":
        raise SystemExit("engine_check: 6ds: an inner table of 64 rows %r, of 65 %r" % (d64, d65))
    tags = {}
    for g in got[:-1]:
        k = g.split(" ")[0] if not g.startswith("refused") else g
        tags[k] = tags.get(k, 0) + 1
    print("engine_check: %d long and deep forms of 6ds, each answered or refused with a tag (none engine-malformed), the program going on: %s" % (len(stmts), sorted(tags.items())))


def nest_refusals(pg, ec, unsup):
    """NESTUNSUP: each refused with the tag written beside it, and PostgreSQL 16's answer the one written; a note where another version differs."""
    notes = []
    for s in UNSUP_SETUP:
        pg.query(s)
    eng = _engine_run(ec, "nunsup.db", UNSUP_SETUP + [x[0] for x in unsup])
    for i, s in enumerate(UNSUP_SETUP):
        if not eng[i] or not eng[i][0].startswith("ok "):
            raise SystemExit("engine_check: 6ds: %s: %s" % (s[:80], eng[i][:1]))
    fails = 0
    for (sql, want, tag), ans in zip(unsup, eng[len(UNSUP_SETUP):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or ans[0] != "refused " + tag:
            fails += 1
            print("FAIL 6ds: %s: the engine says %s, expected refused %s" % (str(sql)[:200], ans[:1], tag))
        if err != want:
            if ec.PGMAJOR[0] == 16:
                fails += 1
                print("FAIL 6ds: %s: PostgreSQL says %s, expected %s" % (str(sql)[:200], err, want))
            else:
                notes.append("%s: %s, where PostgreSQL 16 says %s" % (str(sql)[:200], err, want))
    for t in ("nu", "big65", "neg", "pfq", "tq", "tr"):
        pg.query("drop table " + t)
    return fails, notes


def nested(pg, ec):
    """NESTFIXED, each answer PostgreSQL's; then NESTUNSUP, and the long and deep forms (docs/m3-engine.md 6ds, gate 1 and 3)."""
    import re
    fixed, unsup = lists(ec.P)
    eng = _engine_run(ec, "nested.db", [x[0] for x in fixed])

    def table(x):
        if len(x) > 3:
            return x[3]
        m = re.match(r"(?:insert into|update|delete from) (\w+)", str(x[0]))
        return m.group(1) if m else "node"
    ec.ERRS[:] = []
    counts, fails, _, _ = ec.compare(pg, [(x[0], x[1], table(x)) for x in fixed], eng, False)
    for i, x in enumerate(fixed):
        head = eng[i][0] if eng[i] else ""
        if head.startswith("refused "):
            fails += 1
            print("FAIL 6ds: %s: refused (%s), and this statement is one the engine answers" % (str(x[0])[:160], head))
    print("engine_check: %d statements of 6ds (a correlation that is no equality of columns in a SELECT, an UPDATE and a DELETE, a temporary table's among them; "
          "a pattern, substr and repeat in a join; ~*; repeat): %s" % (len(fixed), ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    pg.query("discard temp")
    for t in ("node", "pfx", "grp", "emp0", "nta", "ntb", "pbig", "nd"):
        pg.query("drop table if exists " + t)
    rfails, notes = nest_refusals(pg, ec, unsup)
    print("engine_check: %d of them refused on purpose, each with its tag beside PostgreSQL's answer" % len(unsup))
    nest_long_check(ec)
    return fails + rfails, notes
