"""What the private sibling's own checks found (docs/m3-engine.md 6dr): the statements of `ENGINE_CHECK_ONLY=sibling` of tests/engine_check.py, kept here
because that file is past 2,000 lines. Temporary tables made by a SELECT (1), a correlated subquery whose item is an aggregate of texts or JSON, inside an
aggregate (2), PostgreSQL's message for a broken constraint (3), `||` with an operand that is no text, FILTER, and `generate_series` in a FROM (4); what is
refused on purpose, beside PostgreSQL 16's answer; and long and deep forms, which must be answered or refused with a tag (never `engine-malformed`).
Every table here is this repository's own invention.
"""

DOCS = 120
NOTES = 300


def _doc_rows(n, owner_of=lambda k: 11 if k % 3 else 12):
    return ", ".join("(%d, %d, 't%d')" % (k, owner_of(k), k) for k in range(1, n + 1))


def _note_rows():
    # docs 1 to 100 have notes (some two of one seq, some a null body); 101 to 120 have none
    return ", ".join("(%d, %d, %d, %s)" % (k, (k * 7) % 100 + 1, k % 5, "null" if k % 37 == 0 else "'b%d'" % (k % 23)) for k in range(1, NOTES + 1))


SETUP = [
    ("create table own (id bigint primary key, region integer, nm text)", "ddl"),
    ("insert into own values (1, 7, 'a'), (2, 7, 'b'), (3, 8, 'c'), (4, 9, 'd'), (5, 9, 'e')", "write"),
    ("create table itm (id bigint primary key, own_id bigint, v text)", "ddl"),
    ("insert into itm values (1, 3, 'x'), (2, 4, 'y'), (3, 1, 'z'), (4, 3, 'w'), (5, 2, null)", "write"),
    ("create table tg (id bigint primary key, own_id bigint, label text)", "ddl"),
    ("insert into tg values (1, 3, 'p'), (2, 4, 'q'), (3, 1, 'r')", "write"),
    ("create table doc (id bigint primary key, owner integer, title text)", "ddl"),
    ("insert into doc values " + _doc_rows(DOCS), "write"),
    ("create table note (id bigint primary key, doc bigint, seq integer, body text)", "ddl"),
    ("insert into note values " + _note_rows(), "write"),
    ("create table doc3 (id bigint primary key, owner integer, title text)", "ddl"),
    ("insert into doc3 values (1, 11, 't1'), (2, 11, 't2'), (3, 12, 't3')", "write"),
    ("create table note0 (id bigint primary key, doc bigint, seq integer, body text)", "ddl"),
]

GONE = ("create temp table gone on commit drop as select o.id from own o where o.region <> 7 and not exists "
        "(select 1 from own p where p.region = o.region and p.id <> o.id)")


def lists(P):
    """(SIBFIXED, SIBUNSUP). SIBFIXED: (statement, how) or (statement, how, tag), the tag of a refusal it must have (PostgreSQL's 42P01, a temporary table
    that is gone); every other one is answered as PostgreSQL answers it. SIBUNSUP: (statement, PostgreSQL 16's code or None, the engine's tag)."""
    fixed = list(SETUP)
    # 1. temporary tables: the transaction of 1a/1b, committed
    fixed += [
        ("begin", "ddl"),
        (GONE, "ddl"),
        ("select * from gone order by id", "order"),
        ("select g.id, o.nm from gone g join own o on o.id = g.id order by 1", "order"),
        ("select count(*) from itm where own_id in (select id from gone)", "set"),
        ("select id from tg t where exists (select 1 from gone g where g.id = t.own_id) order by id", "order"),
        ("select max(id), count(*) from gone", "set"),
        ("select id from gone union all select id from own where region = 7 order by 1", "order"),
        ("delete from itm where own_id in (select id from gone)", "write", None, "itm"),
        ("delete from tg t where exists (select 1 from gone g where g.id = t.own_id)", "write", None, "tg"),
        ("commit", "ddl"),
        ("select * from gone", "set", "unknown-table"),
        ("select count(*) from itm", "set"),
        # the same rolled back
        ("begin", "ddl"),
        (GONE, "ddl"),
        ("delete from own where id in (select id from gone)", "write", None, "own+itm+tg"),
        ("rollback", "ddl"),
        ("select * from gone", "set", "unknown-table"),
        ("select count(*) from own", "set"),
        # a table of the session, read in two transactions; one made in a transaction rolled back
        ("create temp table kept as select id, nm from own where id < 4", "ddl"),
        ("begin", "ddl"),
        ("select * from kept order by id", "order"),
        ("commit", "ddl"),
        ("begin", "ddl"),
        ("select k.nm from kept k where k.id = 2", "set"),
        ("create temp table brief as select 1 as a", "ddl"),
        ("select a from brief", "set"),
        ("rollback", "ddl"),
        ("select a from brief", "set", "unknown-table"),
        ("select count(*) from kept", "set"),
        # a second of one name; one of a permanent table's name, and public.<name>
        ("create temp table kept as select 1 as a", "ddl"),
        ("create table hid (id bigint primary key, w text)", "ddl"),
        ("insert into hid values (1, 'perm'), (2, 'perm2')", "write"),
        ("create temp table hid as select id, 'temp' as w from own where id > 3", "ddl"),
        ("select * from hid order by id", "order"),
        ("select * from public.hid order by id", "order"),
        ("insert into public.hid values (7, 'perm7')", "write"),
        ("update public.hid set w = 'perm1' where id = 1", "write"),
        ("update public.hid set w = 'perm2b' where public.hid.id = 2", "write"),
        ("select w from public.hid where id in (select id from hid) order by 1", "order"),
        ("select hid.w from hid where hid.id > 4 order by hid.id", "order"),
        # two made in one transaction, the first gone at its commit: the second's rows read after it
        ("begin", "ddl"),
        ("create temp table dd1 on commit drop as select id from own", "ddl"),
        ("create temp table dd2 as select id, nm from own where id > 2", "ddl"),
        ("commit", "ddl"),
        ("select * from dd2 order by id", "order"),
        ("select count(*), max(nm), min(id) from dd2", "set"),
        # insert ... select from one; a UNION of two; an aggregate over one; a scalar subquery
        ("create temp table pick as select id, nm from own where region = 9", "ddl"),
        ("insert into tg select id + 10, id, nm from pick", "write", None, "tg"),
        ("select id from pick union select id from kept order by 1", "order"),
        ("select count(*), max(nm) from pick", "set"),
        ("select o.id, (select count(*) from pick p where p.id = o.id) from own o order by 1", "order"),
        ("update own set nm = 'u' where id in (select id from pick)", "write", None, "own"),
        # out of a transaction, ON COMMIT DROP gone at the statement's end, ON COMMIT PRESERVE ROWS kept
        ("create temp table once on commit drop as select 1 as a", "ddl"),
        ("select * from once", "set", "unknown-table"),
        ("create temporary table stays on commit preserve rows as select id from own where id = 1", "ddl"),
        ("select * from stays", "set"),
        # columns named as the answer's: a literal is `?column?`, a cast keeps the column's name
        ("create temp table named as select 1, id::text, nm as n2, region > 7 as c from own where id = 1", "ddl"),
        ("select * from named", "set"),
        ("create temp table twice as select 1 as a, 2 as a", "ddl"),
    ]
    # 2. a correlated aggregate inside an aggregate, over 120 docs and over 3
    for d in ("doc", "doc3"):
        fixed += [
            ("select d.id, (select coalesce(json_agg(n.body order by n.seq, n.id), '[]'::json) from note n where n.doc = d.id) from %s d order by d.id" % d, "order"),
            ("select d.id, (select string_agg(n.body, ',' order by n.id) from note n where n.doc = d.id) from %s d order by d.id" % d, "order"),
            ("select (select json_agg(json_build_object('id', d.id, 'notes', (select coalesce(json_agg(n.body order by n.seq, n.id), '[]'::json) from note n "
             "where n.doc = d.id)) order by d.id) from %s d where d.owner = 11)" % d, "set"),
            ("select json_agg(json_build_object('id', d.id, 'n', (select count(*) from note n where n.doc = d.id)) order by d.id) from %s d" % d, "set"),
            ("select count((select string_agg(n.body, ',' order by n.id) from note n where n.doc = d.id)) from %s d" % d, "set"),
            ("select min((select string_agg(n.body, ',' order by n.id) from note n where n.doc = d.id)), max((select max(n.seq) from note n where n.doc = d.id)) from %s d" % d, "set"),
            ("select string_agg((select string_agg(n.body, '' order by n.id) from note n where n.doc = d.id), ';' order by d.id) from %s d" % d, "set"),
            ("select sum((select coalesce(max(n.seq), 0) from note n where n.doc = d.id)) from %s d" % d, "set"),
            ("select d.owner, count((select string_agg(n.body, ',' order by n.id) from note n where n.doc = d.id)) from %s d group by d.owner order by 1" % d, "order"),
            ("select d.owner, json_agg(json_build_object('id', d.id, 'b', (select coalesce(json_agg(n.body order by n.id), '[]'::json) from note n where n.doc = d.id)) "
             "order by d.id) from %s d group by d.owner order by 1" % d, "order"),
            ("select d.owner, max((select count(*) from note n where n.doc = d.id)) from %s d group by d.owner having count(*) > 0 order by 1" % d, "order"),
            # (over a table with no row: `max` is answered; `string_agg` and `json_agg` over none are refused, below)
            ("select d.id, (select max(n.seq) from note0 n where n.doc = d.id) from %s d order by d.id" % d, "order"),
            ("select count((select max(n.body) from note0 n where n.doc = d.id)) from %s d" % d, "set"),
        ]
    # 3. PostgreSQL's message for a broken constraint: single-row and multi-row, INSERT and UPDATE, default and named, a long name, a unique index,
    # a key of two columns, a DELETE of a referenced row
    LONGT = "t" * 40 + "_" + "u" * 20
    fixed += [
        ("!messages", "-"),
        ("create table ck (id bigint primary key, code text check (length(code) < 3), n integer not null, u integer unique, r bigint references own(id))", "ddl"),
        ("insert into ck values (1, 'ab', 1, 1, 1), (2, 'cd', 2, 2, 2)", "write", None, "ck"),
        ("insert into ck values (3, 'abcd', 1, 3, 1)", "write", None, "ck"),
        ("insert into ck values (3, 'ab', null, 3, 1)", "write", None, "ck"),
        ("insert into ck values (3, 'ab', 1, 3, 99)", "write", None, "ck"),
        ("insert into ck values (1, 'ab', 1, 3, 1)", "write", None, "ck"),
        ("insert into ck values (3, 'ab', 1, 1, 1)", "write", None, "ck"),
        ("insert into ck values (3, 'ab', 1, 3, 1), (4, 'abcd', 1, 4, 1)", "write", None, "ck"),
        ("insert into ck values (3, 'ab', 1, 3, 1), (4, 'ab', null, 4, 1)", "write", None, "ck"),
        ("insert into ck values (3, 'ab', 1, 3, 1), (4, 'ab', 1, 4, 98)", "write", None, "ck"),
        ("insert into ck values (3, 'ab', 1, 3, 1), (3, 'ab', 1, 4, 1)", "write", None, "ck"),
        ("insert into ck values (3, 'ab', 1, 5, 1), (4, 'ab', 1, 5, 1)", "write", None, "ck"),
        ("update ck set code = 'abcdef' where id = 1", "write", None, "ck"),
        ("update ck set code = code || 'xyz'", "write", None, "ck"),
        ("update ck set n = null", "write", None, "ck"),
        ("update ck set r = 77 where id = 2", "write", None, "ck"),
        ("update ck set u = 1 where id = 2", "write", None, "ck"),
        ("update ck set id = 1 where id = 2", "write", None, "ck"),
        ("delete from own where id = 1", "write", None, "own+ck+itm+tg"),
        ("update own set id = 50 where id = 2", "write", None, "own+ck+itm+tg"),
        ("create table ckn (id bigint primary key, x integer constraint pos_x check (x > 0), y integer, check (x < y), constraint y_small check (y < 100))", "ddl"),
        ("insert into ckn values (1, 0, 5)", "write", None, "ckn"),
        ("insert into ckn values (1, 5, 3)", "write", None, "ckn"),
        ("insert into ckn values (1, 5, 300)", "write", None, "ckn"),
        ("insert into ckn values (1, 1, 2), (2, 9, 2)", "write", None, "ckn"),
        ("create table %s (id bigint primary key, w integer not null)" % LONGT, "ddl"),
        ("insert into %s values (1, 1)" % LONGT, "write", None, LONGT),
        ("insert into %s values (1, 2)" % LONGT, "write", None, LONGT),
        ("insert into %s values (2, null)" % LONGT, "write", None, LONGT),
        ("create table ui (id bigint primary key, w integer, s text)", "ddl"),
        ("create unique index ui_by_w on ui (w)", "ddl"),
        # (a second, before the first in the catalog's order of names: the one broken is named)
        ("create unique index ui_by_s on ui (s)", "ddl"),
        ("insert into ui values (1, 1, 'a'), (2, 2, 'b')", "write", None, "ui"),
        ("insert into ui values (3, 1, 'c')", "write", None, "ui"),
        ("update ui set w = 2 where id = 1", "write", None, "ui"),
        ("create table pk2 (a integer, b integer, c text not null, primary key (a, b))", "ddl"),
        ("insert into pk2 values (1, 1, 'x'), (1, 2, 'y')", "write", None, "pk2"),
        ("insert into pk2 values (1, 1, 'z')", "write", None, "pk2"),
        ("insert into pk2 values (2, 1, null)", "write", None, "pk2"),
        ("create table fkr (id bigint primary key, p bigint references ck(id), q bigint references own(id))", "ddl"),
        ("insert into fkr values (1, 1, 1)", "write", None, "fkr"),
        ("insert into fkr values (2, 9, 1)", "write", None, "fkr"),
        ("insert into fkr values (2, 1, 9)", "write", None, "fkr"),
        ("delete from ck where id = 1", "write", None, "ck+fkr"),
    ]
    # 4a. `||` with an operand that is no text
    fixed += [
        ("select 'club:' || false, true || 'x', 'n' || null::boolean, null || true", "set"),
        # (a json and a text: refused before 6dr, tests/engine_check.py's JSONUNSUP)
        ("select json_build_object('a', 1) || 'x'", "set"),
        ("select id, nm || (region > 7), (region = 7) || nm from own order by id", "order"),
        ("select 'a' || '2026-01-02 03:04:05'::timestamp, '2026-01-02 03:04:05.5'::timestamp || 'b'", "set"),
        ("select 'c' || '2026-01-02 03:04:05+00'::timestamptz, 'd' || '1 day 02:00:00'::interval, '3 hours'::interval || 'e', null::interval || 'f'", "set"),
        ("select 'f' || '{\"a\": 1}'::json, '[1, 2]'::json || 'g', nm::text || (id > 2) from own where id = 3", "set"),
        (P("select $1 || true, $2::text || (1 > 2)", "p", "q"), "set"),
        ("select string_agg(nm || (region = 9), ',' order by id) from own", "set"),
    ]
    # 4b. FILTER
    fixed += [
        ("select count(*) filter (where region = 7), sum(region) filter (where region > 7) from own", "set"),
        ("select min(nm) filter (where id > 1), max(id) filter (where null), sum(region) filter (where true), count(nm) filter (where false) from own", "set"),
        ("select region, count(*) filter (where id > 1), string_agg(nm, ',' order by nm desc) filter (where id <> 2) from own group by region order by 1", "order"),
        ("select count(distinct region) filter (where id > 1), count(distinct nm) filter (where null) from own", "set"),
        ("select count(*) filter (where id) from own", "set"),
        ("select (select count(*) filter (where v > 'w') from itm), (select max(id) filter (where own_id = 3) from itm)", "set"),
        ("select o.id, (select count(*) filter (where i.v is not null) from itm i where i.own_id = o.id) from own o order by 1", "order"),
        ("select region from own group by region having count(*) filter (where id > 2) > 1 order by 1", "order"),
        (P("select count(*) filter (where region = $1::integer) from own", "9"), "set"),
    ]
    # 4c. generate_series in a FROM
    fixed += [
        ("select * from generate_series(1, 3)", "order"),
        ("select g from generate_series(1, 3) g", "order"),
        ("select g.g from generate_series(1, 3) as g", "order"),
        ("select x from generate_series(5, 1, -2) as h(x)", "order"),
        ("select * from generate_series(5, 1)", "order"),
        ("select g from generate_series(1, 3000000000, 1000000000) g", "order"),
        ("select g from generate_series(-3, 3, 2) g", "order"),
        ("select count(*), sum(g) from generate_series(1, 1000) g", "set"),
        ("select o.id, g from own o join generate_series(7, 8) g on g = o.region order by 1, 2", "order"),
        ("select id from own where id in (select g from generate_series(2, 3) g) order by 1", "order"),
        ("select * from generate_series(1, 3, 0)", "set"),
        (P("select g from generate_series($1::integer, $2::integer) g", "2", "4"), "order"),
        (P("select g from generate_series($1::bigint, $2::bigint, $3::bigint) g", "10", "1", "-3"), "order"),
        (P("select g from generate_series(1, $1::integer) g", None), "order"),
        ("create table gs (id integer primary key, v text)", "ddl"),
        ("insert into gs select g, 'v' || g from generate_series(1, 4) g", "write", None, "gs"),
        ("select * from gs order by id", "order"),
        ("create temp table series as select g from generate_series(1, 5) g", "ddl"),
        ("select sum(g) from series", "set"),
    ]
    unsup = [
        # a string_agg or a json_agg over a table with no row (`derived` refuses the room: 6dr 2, as built)
        ("select count((select string_agg(n.body, ',') from e0 n where n.doc = d.id)) from own d", None, "subquery"),
        ("select d.id, (select coalesce(json_agg(n.body), '[]'::json) from e0 n where n.doc = d.id) from own d order by d.id", None, "subquery"),
        ("create temp table tc (a integer)", None, "temp-table"),
        ("create temp table td on commit delete rows as select 1 as a", None, "temp-table"),
        ("create temp table te (a, b) as select 1, 2", None, "temp-table"),
        ("create global temp table tf as select 1 as a", None, "temp-table"),
        ("create local temp table tf as select 1 as a", None, "temp-table"),
        ("create unlogged table tf as select 1 as a", None, "temp-table"),
        ("insert into tt values (9, 'x')", None, "temp-table"),
        ("update tt set nm = 'y'", None, "temp-table"),
        ("delete from tt", None, "temp-table"),
        ("truncate tt", None, "temp-table"),
        ("alter table tt add column z integer", None, "temp-table"),
        ("drop table tt", None, "temp-table"),
        ("select nm as tt from own", None, "temp-table"),
        ("select * from pg_temp.tt", None, "temp-table"),
        ("with tt as (select 1 as a) select * from tt", None, "temp-table"),
        ("select a.id from tt a join tt b on a.id = b.id", None, "engine-unsupported"),
        ("select json_agg(nm) filter (where id > 1) from own", None, "engine-unsupported"),
        ("select bool_and(id > 0) filter (where region = 7) from own", None, "engine-unsupported"),
        ("select g from own o, generate_series(1, o.region) g", None, "engine-unsupported"),
        (P("select * from generate_series($1, $2)", "1", "2"), "42725", "engine-unsupported"),
        ("select * from generate_series(1::smallint, 3::smallint)", "42725", "engine-unsupported"),
        ("select * from generate_series(1, 262145)", None, "engine-too-big"),
        ("select 'a' || '\\x01'::bytea", None, "unknown-type"),
        ("select 'j' || '{}'::jsonb", "22P02", "engine-unsupported"),
        ("select true || false", "42883", "engine-unsupported"),
        ("update c2 set a = case when id = 1 then 50 else a end, b = case when id = 2 then 50 else b end", "23514", "engine-order-dependent"),
    ]
    return fixed, unsup


UNSUP_SETUP = [
    "create table own (id bigint primary key, region integer, nm text)",
    "insert into own values (1, 7, 'a'), (2, 7, 'b'), (3, 8, 'c'), (4, 9, 'd'), (5, 9, 'e')",
    "create table c2 (id bigint primary key, a integer check (a < 10), b integer check (b < 10))",
    "insert into c2 values (1, 1, 1), (2, 1, 1)",
    "create table e0 (id bigint primary key, doc bigint, body text)",
    "create temp table tt as select id, nm from own",
]


def sib_long():
    """Long and deep forms (6dr gate 2): each must be answered or refused with a tag, never `engine-malformed`, and the program or the server go on."""
    out = ["create temp table big as select g as id from generate_series(1, 10000) g",
           "select count(*) from own where id in (select id from big)",
           "select count(*) from own o where exists (select 1 from big b where b.id = o.id)",
           "delete from tg where own_id in (select id + 100 from big)"]
    for i in range(1, 10):
        # with `big`, the connection's eighth is l7, its last: l8, the ninth, is past the bound
        out.append("create temp table l%d as select id, nm from own" % i)
    out.append("select count(*) from l1 join l2 on l2.id = l1.id")
    for n in (1, 2, 30, 100, 200):
        q = "select count(*) filter (where id > 0) from own"
        for _ in range(n - 1):
            q = "select count(*) filter (where id > (%s) - 10) from own" % q
        out.append(q)
    for n in (1, 2, 30, 300):
        out.append("select " + ", ".join("count(*) filter (where id > %d)" % (i % 6) for i in range(n)) + " from own")
    for n in (2, 30, 300, 2000):
        out.append("select 'x' || " + " || ".join("true" if i % 2 else "false" for i in range(n)))
    for n in (0, 1, 262144, 262145):
        out.append("select count(*) from generate_series(1, %d) g" % n)
    for n in (1, 2, 8, 16, 17):
        out.append("select count(*) from " + ", ".join("generate_series(1, 2) a%d" % i for i in range(n)))
    for n in (1, 2, 10, 30):
        q = "select count((select string_agg(n.body, ',') from note0 n where n.doc = d.id)) from own d"
        for i in range(n - 1):
            q = "select max((%s)) from own d%d" % (q, i)
        out.append(q)
    return out


def _engine_run(ec, name, stmts):
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        return ec.run_engine(os.path.join(d, name), ec.lines(stmts))


def sib_long_check(ec):
    """sib_long() through the test program (gate 2): each answered or refused with a tag that is not `engine-malformed`, none ending the run."""
    import re
    setup = [x[0] for x in SETUP if x[0].startswith(("create table own", "insert into own", "create table tg", "insert into tg", "create table note0"))]
    stmts = sib_long()
    eng = _engine_run(ec, "slong.db", setup + stmts + ["select 1"])
    got = [str(a[0]) if a else "" for a in eng[len(setup):]]
    bad = [(s[:80], g) for s, g in zip(stmts, got) if not (g.startswith(("ok ", "error ")) or re.match(r"refused [a-z0-9-]+$", g)) or g == "refused engine-malformed"]
    if len(got) != len(stmts) + 1 or got[-1] != "ok SELECT 1" or bad:
        raise SystemExit("engine_check: long and deep forms of 6dr: %d answers for %d, %s" % (len(got), len(stmts) + 1, bad[:3]))
    # the ninth temporary table of the connection (l8, after `big`) is past its bound; the eighth is not
    nine = got[stmts.index("create temp table l8 as select id, nm from own")]
    eight = got[stmts.index("create temp table l7 as select id, nm from own")]
    if nine != "refused engine-too-big" or not eight.startswith("ok "):
        raise SystemExit("engine_check: 6dr: the eighth temporary table %r, the ninth %r" % (eight, nine))
    tags = {}
    for g in got[:-1]:
        k = g.split(" ")[0] if not g.startswith("refused") else g
        tags[k] = tags.get(k, 0) + 1
    print("engine_check: %d long and deep forms of 6dr, each answered or refused with a tag (none engine-malformed), the program going on: %s" % (len(stmts), sorted(tags.items())))


def sib_refusals(pg, ec, unsup):
    """SIBUNSUP: each refused with the tag written beside it, and PostgreSQL 16's answer the one written; a note where another version differs."""
    notes = []
    for s in UNSUP_SETUP:
        pg.query(s)
    eng = _engine_run(ec, "sunsup.db", UNSUP_SETUP + [x[0] for x in unsup])
    for i, s in enumerate(UNSUP_SETUP):
        if not eng[i] or not eng[i][0].startswith("ok "):
            raise SystemExit("engine_check: 6dr: %s: %s" % (s, eng[i][:1]))
    for (sql, want, tag), ans in zip(unsup, eng[len(UNSUP_SETUP):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or ans[0] != "refused " + tag:
            raise SystemExit("engine_check: %s: the engine says %s, expected refused %s" % (str(sql)[:200], ans[:1], tag))
        if err != want:
            if ec.PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (str(sql)[:200], err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (str(sql)[:200], err, want))
    pg.query("discard temp")
    for t in ("own", "c2", "e0"):
        pg.query("drop table " + t)
    return notes


CONSTRAINT_CODES = ("23502", "23503", "23505", "23514")

# Errors of the four codes for which no message is written (docs/m3-engine.md 6dr 3, as built): PostgreSQL's code, and `cancho-db: error <code>` as before
NOMSG_SETUP = [
    "create table rgx (k integer primary key, n integer check (n between 1 and 5), m integer check (m > 0))",
    "insert into rgx values (1, 1, 1), (2, 1, 1)",
    "create table u2 (k integer primary key, a integer unique, b integer unique)",
    "insert into u2 values (1, 1, 1), (3, 3, 3)",
    "create table rp (id bigint primary key)",
    "insert into rp values (1)",
    "create table rf (id bigint primary key, p bigint references rp(id), q bigint references rp(id))",
]
NOMSG = [
    # a range (6x) keeps no name
    "insert into rgx values (3, 9, 1)",
    # a range broken by one row, a check by another
    "update rgx set n = case when k = 1 then 9 else n end, m = case when k = 2 then 0 else m end",
    # an `insert ... select` of several rows: met in the engine's order
    "insert into rgx select k + 10, 1, 0 from rgx",
    # two unique indexes of one row: PostgreSQL's order of them is the order they were made in
    "insert into u2 values (2, 1, 1)",
    "update u2 set a = 1, b = 1 where k = 3",
    # two rows, two references that find nothing
    "insert into rf values (1, 9, 1), (2, 1, 9)",
]


def sib_nomsg(pg, ec):
    """NOMSG: each PostgreSQL's code, and no message beside it (`M`) from the engine."""
    for s in NOMSG_SETUP:
        pg.query(s)
    eng = _engine_run(ec, "snomsg.db", ["!messages"] + NOMSG_SETUP + NOMSG)
    for i, s in enumerate(NOMSG_SETUP):
        if not eng[i] or not eng[i][0].startswith("ok "):
            raise SystemExit("engine_check: 6dr: %s: %s" % (s, eng[i][:1]))
    for sql, ans in zip(NOMSG, eng[len(NOMSG_SETUP):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or ans[0] != "error %s" % err or any(l.startswith("M ") for l in ans):
            raise SystemExit("engine_check: 6dr: %s: the engine says %s, PostgreSQL %s; expected its code and no message" % (sql, ans[:2], err))
    for t in ("rf", "rp", "u2", "rgx"):
        pg.query("drop table " + t)
    if len(eng) != len(NOMSG_SETUP) + len(NOMSG):
        raise SystemExit("engine_check: 6dr: %d answers for %d statements" % (len(eng), len(NOMSG_SETUP) + len(NOMSG)))
    print("engine_check: %d errors of the four codes with no message written (a range, two rows or two indexes the engine cannot order), each PostgreSQL's code" % len(NOMSG))


def sibling(pg, ec):
    """SIBFIXED, each answer PostgreSQL's and each refusal the one written; the four codes' messages PostgreSQL's; then SIBUNSUP, and the long and deep forms
    (docs/m3-engine.md 6dr, gate 1 and 2)."""
    import re
    fixed, unsup = lists(ec.P)
    stmts = [x for x in fixed if x[1] != "-"]
    raw = []
    for x in fixed:
        raw.append(x[0])
    eng = _engine_run(ec, "sibling.db", raw)

    def table(x):
        if len(x) > 3:
            return x[3]
        m = re.match(r"(?:insert into|update|delete from) (\w+)", str(x[0]))
        return m.group(1) if m else "own"
    ec.ERRS[:] = []
    counts, fails, _, _ = ec.compare(pg, [(x[0], x[1], table(x)) for x in stmts], eng, False)
    for i, x in enumerate(stmts):
        tag = x[2] if len(x) > 2 else None
        head = eng[i][0] if eng[i] else ""
        if tag is not None:
            if head != "refused " + tag or ec.ERRS[i] != "42P01":
                fails += 1
                print("FAIL 6dr: %s: the engine says %r, PostgreSQL %s; expected refused %s beside 42P01" % (str(x[0])[:120], head, ec.ERRS[i], tag))
        elif head.startswith("refused "):
            fails += 1
            print("FAIL 6dr: %s: refused (%s), and this statement is one the engine answers" % (str(x[0])[:160], head))
        if head.split(" ")[1:2] and head.startswith("error ") and head.split(" ")[1] in CONSTRAINT_CODES:
            if not any(l.startswith("M ") for l in eng[i]):
                fails += 1
                print("FAIL 6dr: %s: %s without its message" % (str(x[0])[:120], head))
            else:
                counts["agree-constraint-message"] = counts.get("agree-constraint-message", 0) + 1
    print("engine_check: %d statements of 6dr (temporary tables, a correlated aggregate inside an aggregate, the constraints' messages, ||, FILTER, "
          "generate_series): %s" % (len(stmts), ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    pg.query("discard temp")
    for t in ("fkr", "ck", "ckn", "t" * 40 + "_" + "u" * 20, "ui", "pk2", "gs", "hid", "itm", "tg", "own", "doc", "note", "doc3", "note0"):
        pg.query("drop table if exists " + t)
    notes = sib_refusals(pg, ec, unsup)
    sib_nomsg(pg, ec)
    print("engine_check: %d of them refused on purpose, each with its tag beside PostgreSQL's answer" % len(unsup))
    sib_long_check(ec)
    return fails, notes
