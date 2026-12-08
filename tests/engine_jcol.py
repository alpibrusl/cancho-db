"""A `json` column (docs/m3-engine.md 6ec): the statements of `ENGINE_CHECK_ONLY=jcol` of tests/engine_check.py, kept here because that file is past 2,000
lines. Each is held to PostgreSQL 16's answer: the text stored byte for byte and read back, the row's image (`to_jsonb`, the canonical text of the json) in the
changes, every write validated (insert, a parameter, update, insert ... select, an upsert, a default, a column added), 22P02 and 42804 where PostgreSQL raises
them, 42883 for a json compared, ordered, grouped, made distinct or counted distinct (on a table with rows and on one with none), 42704 for a json key, unique
constraint or index, and the catalogue's `json`. Then what is refused on purpose, each with its tag beside PostgreSQL 16's answer.
"""

# JSON texts PostgreSQL 16 takes as `json`, each stored as written: blanks around and between tokens, a key given twice, numbers of every form `numeric` writes
# again otherwise (to_jsonb's), escapes that jsonb decodes, empty containers, scalars at the top, nesting, texts beyond ASCII
TEXTS = [
    '{"a":1, "a":2}  ',
    ' {"b" : [1, 2.50, -0, 1e2, 1E+2, 1.50e1, -1.5e-3, 1e-7, 0.1, 123456789012345678901234567890], "a" :  {} } ',
    '[1, "x\\u00e9\\"y", null, true, false, [], {}]',
    '"\\/\\b\\f\\n\\r\\t\\u001f\\ud834\\udd1e"',
    '7',
    '  -0.0  ',
    'true',
    'null',
    '"plain"',
    '{"aa": 1, "b": 2, "a": 3, "": 0, "b": 4}',
    '{"nested": {"deeper": {"deepest": [[[1]], {"x": "y"}]}}}',
    '["h\u00e9llo", "\u65e5\u672c", "\U0001f642"]',
    '{"z": 1, "y": {"b": 2, "a": 1}, "x": [3, 2, 1]}',
]
# texts PostgreSQL 16 does not take as `json` (22P02)
BAD = ["{nope", "[1,]", "{\"a\":1", "01", "1.", ".5", "", "  ", "tRue", "[1 2]", "{\"a\" 1}", "\"\\x\"", "'single'", "[1}"]
# a text past 512 bytes, which the engine keeps out of the row (docs/m3-engine.md 6dh)
LONG = "[" + ", ".join("{\"i\": %d, \"s\": \"%s\"}" % (i, "v" * (i % 7)) for i in range(120)) + "]"


def q(s):
    return "'" + s.replace("'", "''") + "'"


def lists(P):
    """(JCOLFIXED, JCOLUNSUP): `P` makes a statement with parameters (tests/engine_check.py)."""
    fixed = [
        ("create table jc1 (k bigint primary key, body json, meta json default '{\"v\": 1}', n text)", "ddl"),
        ("create table jc2 (k integer primary key, j json not null)", "ddl"),
        ("create table jc0 (k bigint primary key, body json)", "ddl"),
        ("create table jc3 (k bigint primary key, body json check (body is not null), t text)", "ddl"),
    ]
    # each text stored and read back as written; its image the canonical one
    fixed += [("insert into jc1 (k, body, n) values (%d, %s, %s)" % (i + 1, q(t), q("n%d" % i)), "write") for i, t in enumerate(TEXTS)]
    # (blanks that end a line, as a parameter: the test program reads a statement a line)
    fixed += [(P("insert into jc1 (k, body, n) values (30, $1, 'nl')", "\n[1,\r\t2]\n"), "write")]
    fixed += [
        ("insert into jc1 (k, body) values (40, %s)" % q(LONG), "write"),
        ("insert into jc1 values (41, null, null, null)", "write"),
        ("insert into jc1 (k) values (42)", "write"),
        ("select k, body, meta, n from jc1 order by k", "order"),
        ("select k, body::text, meta::text from jc1 order by k", "order"),
        ("select k, body::jsonb from jc1 where k < 40 order by k", "order"),
        ("select k, body::jsonb::text, jsonb_pretty(body::jsonb) from jc1 where k in (1, 2, 10, 14) order by k", "order"),
        ("select k, json_build_object('b', body, 'k', k) from jc1 order by k", "order"),
        ("select json_agg(body order by k) from jc1 where k < 20", "set"),
        ("select k, coalesce(body, '[]'), body is null from jc1 order by k", "order"),
        ("select count(body), count(*), count(meta) from jc1", "set"),
        ("select k from jc1 where body::text = '7'", "set"),
        ("select k, body::text || '!' from jc1 where k = 5", "set"),
        ("select k, n from jc1 where body is not null and k > 10 order by k", "order"),
        ("select body from jc1 where k = 40", "set"),
    ]
    # what is not JSON, refused as PostgreSQL refuses it: 22P02 for a literal or a parameter, 42804 for a value of another type
    fixed += [("insert into jc1 (k, body) values (%d, %s)" % (60 + i, q(t)), "write") for i, t in enumerate(BAD)]
    fixed += [
        ("insert into jc1 (k, body) values (80, 'x'::text)", "write"),
        ("insert into jc1 (k, body) values (80, 1)", "write"),
        ("insert into jc1 (k, body) values (80, true)", "write"),
        ("insert into jc1 (k, body) values (80, '[1]'::jsonb)", "write"),
        ("insert into jc1 (k, body) values (191, null::jsonb), (192, null::json), (193, null)", "write"),
        ("insert into jc1 (k, body) values (81, '{\"b\":2,\"a\":1}'::json)", "write"),
        ("insert into jc1 (k, body) values (82, json_build_object('a', 1, 'b', 'x'))", "write"),
        ("insert into jc1 (k, body) values (83, '[1]'), (84, 'bad')", "write"),
        ("insert into jc1 (k, n) values (85, 'x') returning k, body, meta, n", "write"),
        ("insert into jc1 (k, body) values (86, ' [ 1 ] ') returning body, body::text", "write"),
        (P("insert into jc1 (k, body) values ($1, $2)", "90", "{\"p\": [1, 2]}"), "write"),
        (P("insert into jc1 (k, body) values ($1, $2)", "91", "{nope"), "write"),
        (P("insert into jc1 (k, body) values ($1, $2) returning body", "92", " [true] "), "write"),
        (P("insert into jc1 (k, body) values ($1, $2)", "93", None), "write"),
        (P("select k from jc1 where body::text = $1", "7"), "set"),
        ("update jc1 set body = '{\"u\": true}' where k = 5", "write"),
        ("update jc1 set body = '{\"u\": ' where k = 5", "write"),
        ("update jc1 set body = null where k = 6", "write"),
        ("update jc1 set body = meta where k = 7", "write"),
        ("update jc1 set n = body where k = 8", "write"),
        ("update jc1 set body = n where k = 9", "write"),
        ("update jc1 set body = '[2]'::jsonb where k = 10", "write"),
        ("update jc1 set body = json_build_object('k', k, 'n', n) where k between 11 and 13", "write"),
        ("update jc1 set meta = body where k < 4", "write"),
        ("update jc1 set body = meta::jsonb where k = 4", "write"),
        ("update jc1 set body = n::json where k = 41", "write"),
        (P("update jc1 set body = $1 where k = $2", "[\"q\"]", "14"), "write"),
        (P("update jc1 set body = $1 where k = $2", "[\"q\"", "14"), "write"),
        ("select k, body, meta, n from jc1 order by k", "order"),
        ("insert into jc2 select k + 200, '{\"c\": 1}' from jc1 where k < 3", "write"),
        ("insert into jc2 select k + 300, 'bad' from jc1 where k < 3", "write"),
        ("insert into jc2 values (1, '{\"one\": 1}'), (3, '[3]'), (4, ' \"four\" ')", "write"),
        ("insert into jc2 select k, n from jc1 where k = 41", "write"),
        ("insert into jc2 (k, j) values (100, null)", "write"),
        ("insert into jc2 values (1, '{\"again\": 1}') on conflict (k) do update set j = excluded.j", "write"),
        ("insert into jc2 values (2, 'bad') on conflict (k) do nothing", "write"),
        ("insert into jc2 values (2, '[\"skip\"]') on conflict (k) do nothing", "write"),
        ("select k, j from jc2 order by k", "order"),
        ("insert into jc3 values (1, '{}', 'a'), (2, '[]', 'b')", "write"),
        ("insert into jc3 values (3, null, 'c')", "write"),
        ("delete from jc1 where k = 2", "write"),
        ("delete from jc1 where body is null", "write"),
        ("begin", "ddl"),
        ("insert into jc1 (k, body) values (95, '{\"t\": 1}')", "write"),
        ("update jc1 set body = '[]' where k = 95", "write"),
        ("select k, body from jc1 where k = 95", "set"),
        ("rollback", "ddl"),
        ("select k, body from jc1 where k = 95", "set"),
        # a json column added, with a default and without; a default that is no JSON (22P02) and one of another type (42804)
        ("alter table jc3 add column extra json", "ddl"),
        ("alter table jc3 add column d json default '[1, 2]'", "ddl"),
        ("alter table jc3 add column e json default 'x'", "ddl"),
        ("alter table jc3 add column e json default 1", "ddl"),
        ("insert into jc3 (k, body) values (5, '{\"five\": 5}')", "write"),
        ("select k, body, t, extra, d from jc3 order by k", "order"),
        # a generated json column: its value read as JSON at each write
        ("create table jc6 (k integer primary key, n text, j json generated always as (n::json) stored, c json generated always as ('[1]'::json) stored)", "ddl"),
        ("insert into jc6 (k, n) values (1, ' [1, 2] '), (2, null)", "write"),
        ("insert into jc6 (k, n) values (3, 'bad')", "write"),
        ("update jc6 set n = '{\"b\":1}' where k = 1", "write"),
        ("select k, n, j, c from jc6 order by k", "order"),
        ("drop table jc6", "ddl"),
        ("create table jc4 (k bigint primary key, j json default 'x')", "ddl"),
        ("create table jc4 (k bigint primary key, j json default 1)", "ddl"),
        # no equality and no order for json (42883), with rows and with none; a json key, unique constraint or index (42704)
        ("select k from jc1 where body = body", "set"),
        ("select k from jc1 where body = '7'", "set"),
        ("select k from jc1 where body <> '7'", "set"),
        ("select k from jc1 where body < '7'", "set"),
        ("select k from jc1 order by body", "order"),
        ("select body from jc1 order by 1", "order"),
        ("select k, body from jc1 order by body, k", "order"),
        ("select distinct body from jc1", "set"),
        ("select distinct k, body from jc1", "set"),
        ("select body from jc1 group by body", "set"),
        ("select k, count(*) from jc1 group by k, body", "set"),
        ("select count(distinct body) from jc1", "set"),
        ("select min(body) from jc1", "set"),
        ("select max(meta) from jc1", "set"),
        ("select a.k from jc1 a join jc2 b on a.body = b.j", "set"),
        ("select k from jc0 order by body", "order"),
        ("select distinct body from jc0", "set"),
        ("select body from jc0 group by body", "set"),
        ("select count(distinct body) from jc0", "set"),
        ("select k from jc0 where body = body", "set"),
        ("select k, body from jc0 order by k", "order"),
        ("select count(*) from jc0 order by json_agg(k order by k)", "order"),
        ("select count(*) from jc1 order by json_agg(k order by k)", "order"),
        ("create index jc1_body on jc1 (body)", "ddl"),
        ("create index jc1_kb on jc1 (k, body)", "ddl"),
        ("create table jc5 (k json primary key)", "ddl"),
        ("create table jc5 (k integer primary key, j json unique)", "ddl"),
        ("create table jc5 (k integer, j json, primary key (k, j))", "ddl"),
        ("create table jc5 (k integer primary key, j json, unique (j))", "ddl"),
        ("create table jc5 (k integer primary key, n integer, j json, unique (n, j))", "ddl"),
        ("create table jc5 (k integer primary key, n integer, j json, unique (n), unique (j))", "ddl"),
        ("create table jc5 (k integer primary key, j json default '5', j2 json default '\"x\"', j3 json default 'null')", "ddl"),
        ("select column_name, data_type, column_default from information_schema.columns where table_name = 'jc5' order by ordinal_position", "order"),
        ("drop table jc5", "ddl"),
        # the catalogue says json
        ("select column_name, data_type, udt_name, column_default, is_nullable, character_octet_length from information_schema.columns "
         "where table_name = 'jc1' order by ordinal_position", "order"),
        ("select column_name, data_type, udt_name, column_default from information_schema.columns where table_name = 'jc3' order by ordinal_position", "order"),
        ("select k, body, meta, n from jc1 order by k", "order"),
    ]
    unsup = [
        # jsonb is no column's type
        ("create table jx (k bigint primary key, j jsonb)", None, "engine-unsupported"),
        ("alter table jc1 add column jb jsonb", None, "engine-unsupported"),
        # what PostgreSQL 16 takes as json but whose image (to_jsonb) it could not make, or the engine's canonical text does not write
        ("insert into jc1 (k, body) values (70, '\"\\u0000\"')", None, "engine-unsupported"),
        ("insert into jc1 (k, body) values (70, '\"\\ud800\"')", None, "engine-unsupported"),
        ("insert into jc1 (k, body) values (70, '1e1001')", None, "engine-unsupported"),
        ("insert into jc1 (k, body) values (70, '%s')" % ("[" * 101 + "]" * 101), None, "engine-unsupported"),
        # the operators of json, and a json key that IF NOT EXISTS would skip
        ("select body -> 'a' from jc1", None, "unsupported-operator"),
        ("select body ->> 'a' from jc1", None, "unsupported-operator"),
        ("select body #> '{a}' from jc1", None, "unsupported-operator"),
        ("create index if not exists jc1_body on jc1 (body)", "42704", "engine-unsupported"),
        # a UNION of json, and `in`, as for any json value (6dm 1); insert ... select of a json column, which is a derived table's (6dk 1)
        ("select k from jc1 where body in ('1', '2')", "42883", "engine-unsupported"),
        ("insert into jc1 (k, body) select k + 500, body from jc1 where k < 3", None, "engine-unsupported"),
        ("select body from jc1 union select body from jc1", "42883", "engine-unsupported"),
        # a temporary table of a json column, whose columns are an answer's (6dr 1)
        ("create temp table jct as select k, body from jc1", None, "engine-unsupported"),
    ]
    return fixed, unsup


def _setup(fixed):
    return [x[0] for x in fixed[:5 + len(TEXTS)]]


def jcol_refusals(pg, ec, fixed, unsup):
    """JCOLUNSUP: each refused with the tag written beside it, and PostgreSQL 16's answer the one written; a note where another version differs."""
    import os
    import tempfile
    notes = []
    setup = _setup(fixed)
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "jcunsup.db"), ec.lines(setup) + ec.lines(x[0] for x in unsup))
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


def jcol_past(ec):
    """The past of a json column (AS OF a commit, docs/m3-engine.md 6m): the text that was there, as it was written, and the text that is there now."""
    import os
    import subprocess
    import tempfile
    old, new = ' {"a" : [1, 1e2], "a": 2} ', '[ "now" ]'
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "jpast.db")
        script = ["create table jp (k integer primary key, body json)", "insert into jp values (1, %s), (2, '{}')" % q(old), "!commit", "!txn",
                  "update jp set body = %s where k = 1" % q(new), "delete from jp where k = 2", "!commit"]
        r = subprocess.run([ec.EXE, path], input="\n".join(script) + "\n", capture_output=True, text=True)
        t = [int(l.split()[1]) for l in r.stdout.split("\n") if l.startswith("txn ")]
        if r.returncode != 0 or len(t) != 1:
            raise SystemExit("engine_check: the past of a json column: %s" % r.stdout[-300:])
        ask = "select k, body from jp order by k"
        r = subprocess.run([ec.EXE, path], input="\n".join(["!asof %d" % t[0], "!mark", ask, "!mark", "!asof -", "!mark", ask, "!mark"]) + "\n", capture_output=True, text=True)
    blocks, cur, inside = [], [], False
    for l in r.stdout.split("\n"):
        if l == "mark":
            if inside:
                blocks.append(cur)
            cur, inside = [], not inside
        elif inside and l.startswith("R "):
            cur.append(l[2:])
    want = [["31 " + old.encode().hex(), "32 " + b"{}".hex()], ["31 " + new.encode().hex()]]
    if r.returncode != 0 or blocks != want:
        raise SystemExit("engine_check: the past of a json column: %r, should be %r" % (blocks, want))
    print("engine_check: a json column AS OF a commit reads the text that was there, as written, and the present its own")


def jcol(pg, ec):
    """JCOLFIXED, none refused and each answer PostgreSQL's; then JCOLUNSUP (docs/m3-engine.md 6ec)."""
    import os
    import re
    import tempfile
    fixed, unsup = lists(ec.P)
    with tempfile.TemporaryDirectory() as d:
        jeng = ec.run_engine(os.path.join(d, "jcol.db"), ec.lines(t[0] for t in fixed))

    def table(sql):
        m = re.match(r"(?:insert into|update|delete from) (\w+)", str(sql))
        return m.group(1) if m else "jc1"
    counts, fails, _, _ = ec.compare(pg, [(sql, how, table(sql)) for sql, how in fixed], jeng, True)
    print("engine_check: %d statements on json columns (stored as written, the image to_jsonb's, every write validated, no equality, order or key), none refused: %s"
          % (len(fixed), ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    notes = jcol_refusals(pg, ec, fixed, unsup)
    print("engine_check: %d of them refused on purpose, each with its tag beside PostgreSQL's answer" % len(unsup))
    jcol_past(ec)
    for t in ("jc1", "jc2", "jc0", "jc3"):
        pg.query("drop table if exists " + t)
    return fails, notes
