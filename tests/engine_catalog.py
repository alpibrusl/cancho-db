"""A read-only catalogue (docs/m3-engine.md 6dt): the statements of `ENGINE_CHECK_ONLY=catalog` of tests/engine_check.py, kept here because that file is
past 2,000 lines. `information_schema.tables` and `information_schema.columns` as a client's tests read them, each answer PostgreSQL 16's with its column
types; what is refused on purpose, beside PostgreSQL's answer; the file of PostgreSQL's own names held to PostgreSQL's catalogue; and long and deep forms,
which must be answered or refused with a tag (never `engine-malformed`).

PostgreSQL's side runs in a database of its own for each scene, so that its schema `public` holds the tables the engine's holds and nothing else. Every
table and column here is this repository's own invention.
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
NAMES = os.path.join(HERE, "..", "src", "pgnames.cho")

# (statement, how) is answered as PostgreSQL answers it; (statement, how, (tag, PostgreSQL's code or None)) is refused with that tag.
MAIN = [
    ("create table gadget (id bigint primary key, name text not null, size integer default 5, weight integer default -3, flag boolean default true, "
     "made timestamp default now(), at timestamptz, note text default 'it''s', label text default 'a\\b', t2 timestamp default '2020-01-02 03:04:05', "
     "t3 timestamptz default '2020-01-02 03:04:05+00', small smallint, gone boolean default false)", "ddl"),
    # (a row given no `made` is refused, `now()` of no transaction's clock in the test program: each given one)
    ("insert into gadget (id, name, small, made) values (1, 'one', 1, '2021-01-01 00:00:00'), (2, 'two', null, '2021-01-02 00:00:00'), (3, 'three', 3, '2021-01-03 00:00:00')", "write"),
    ("create table widget_part (k1 integer, k2 text, qty integer not null default 0, primary key (k1, k2))", "ddl"),
    ("create table widgetry (id integer primary key, v text unique, ok boolean not null default false, check (id > 0))", "ddl"),
    ("create table old_name (id integer primary key, w text)", "ddl"),
    ("create table dropped (id integer primary key)", "ddl"),
    # the uses a client's tests make
    ("select count(*) from information_schema.tables where table_schema = 'public' and table_name like '%widget%'", "set"),
    ("select count(*) from information_schema.columns where column_name like '%widget%'", "set"),
    ("select count(*) from information_schema.columns where table_name = 'gadget' and column_name ~ 'size|weight|count'", "set"),
    ("select column_name, data_type, is_nullable from information_schema.columns where table_name = 'gadget' order by ordinal_position", "order"),
    ("select table_name from information_schema.tables where table_schema = 'public' order by 1", "order"),
    ("select exists (select 1 from information_schema.tables where table_name = 'gadget')", "set"),
    ("select exists (select 1 from information_schema.columns where table_name = 'gadget' and column_name = 'nope')", "set"),
    ("select table_name from information_schema.tables where table_schema = 'public'", "set"),
    # every column built, of each view
    ("select table_schema, table_name, table_type, is_insertable_into, is_typed, commit_action, self_referencing_column_name, reference_generation, "
     "user_defined_type_schema, user_defined_type_name from information_schema.tables where table_schema = 'public' order by table_name", "order"),
    ("select table_schema, table_name, column_name, ordinal_position, column_default, is_nullable, data_type, character_maximum_length, character_octet_length, "
     "numeric_precision, numeric_precision_radix, numeric_scale, datetime_precision, interval_type, interval_precision from information_schema.columns "
     "where table_schema = 'public' order by table_name, ordinal_position", "order"),
    ("select table_name, column_name, character_set_schema, character_set_name, collation_schema, collation_name, domain_schema, domain_name, udt_schema, "
     "udt_name, scope_schema, scope_name, maximum_cardinality, dtd_identifier, is_self_referencing from information_schema.columns where table_schema = 'public' "
     "order by table_name, ordinal_position", "order"),
    ("select table_name, column_name, is_identity, identity_generation, identity_start, identity_increment, identity_maximum, identity_minimum, identity_cycle, "
     "is_generated, generation_expression, is_updatable from information_schema.columns where table_schema = 'public' order by table_name, ordinal_position", "order"),
    # the conditions a probe answers: a name of no relation of PostgreSQL's, an `in`, an OR of two, a pattern, capitals, quotes
    ("select table_name from information_schema.tables where table_name in ('gadget', 'widgetry', 'nope') order by 1", "order"),
    ("select table_name from information_schema.tables where table_schema = 'public' and (table_name = 'gadget' or table_name = 'widgetry') order by 1", "order"),
    ("select count(*) from information_schema.columns where table_name like 'widget%'", "set"),
    ("select count(*) from information_schema.columns where column_name ilike '%WIDGET%' or column_name ilike 'K_'", "set"),
    ("select table_name from information_schema.tables where table_name between 'gadget' and 'widgetz' and table_schema = 'public' order by 1", "order"),
    ("select count(*) from information_schema.columns where column_name ~ 'size|weight|^k[12]$' and table_schema = 'public'", "set"),
    ("select table_name from information_schema.tables where table_name not like 'pg%' and table_schema = 'public' order by 1", "order"),
    ("select COUNT(*) from INFORMATION_SCHEMA.COLUMNS where TABLE_NAME = 'gadget'", "set"),
    ("select count(*) from \"information_schema\".\"columns\" where \"table_name\" = 'gadget'", "set"),
    ("select count(*) from information_schema.columns c where c.table_schema = 'public' and c.data_type = 'text'", "set"),
    ("select column_name from information_schema.columns where table_name = 'gadget' order by ordinal_position desc limit 2", "order"),
    ("select column_name from information_schema.columns where table_name = 'gadget' and is_nullable = 'NO' order by 1", "order"),
    ("select table_name, column_name from information_schema.columns where table_schema = 'public' and column_default is not null order by 1, 2", "order"),
    # joined with each other and with a table
    ("select count(*) from information_schema.columns c join information_schema.tables t on t.table_name = c.table_name and t.table_schema = c.table_schema "
     "where c.table_schema = 'public' and t.table_schema = 'public'", "set"),
    ("select t.table_name, count(c.column_name) from information_schema.tables t join information_schema.columns c on c.table_name = t.table_name "
     "where t.table_schema = 'public' and c.table_schema = 'public' group by t.table_name order by 1", "order"),
    ("select g.id, c.column_name from gadget g join information_schema.columns c on c.ordinal_position = g.id where c.table_name = 'gadget' order by 1", "order"),
    ("select g.name from gadget g, information_schema.tables t where t.table_schema = 'public' and t.table_name = 'gadget' order by 1", "order"),
    # in a derived table, an `in`, EXISTS, a scalar subquery of a count, a CTE, a UNION's part
    ("select count(*) from (select column_name from information_schema.columns where table_name = 'gadget') d", "set"),
    ("select d.column_name from (select column_name from information_schema.columns where table_name = 'gadget') d order by 1", "order"),
    ("select id from gadget where 'size' in (select column_name::text from information_schema.columns where table_name = 'gadget') order by id", "order"),
    # (an `in`'s list of a view's column, its values compared as texts: answered, 6dt 3 as built)
    ("select count(*) from gadget where name in (select table_name from information_schema.tables where table_schema = 'public')", "set"),
    ("insert into widgetry values (1, 'gadget', true)", "write"),
    ("select id from widgetry where v in (select table_name from information_schema.tables where table_schema = 'public') order by id", "order"),
    ("select id from gadget g where exists (select 1 from information_schema.columns c where c.table_name = 'gadget' and c.column_name = 'size') order by id", "order"),
    ("select (select count(*) from information_schema.columns where table_name = 'gadget'), (select count(*) from information_schema.tables where table_schema = 'public')", "set"),
    ("with c as (select column_name, ordinal_position from information_schema.columns where table_name = 'widget_part') select column_name from c order by ordinal_position", "order"),
    ("select column_name from information_schema.columns where table_name = 'gadget' and ordinal_position < 3 union all "
     "select table_name from information_schema.tables where table_schema = 'public' and table_name = 'gadget'", "set"),
    # GROUP BY, HAVING, ORDER BY; functions of a column of the views
    ("select table_name, count(*) from information_schema.columns where table_schema = 'public' group by table_name order by 1", "order"),
    ("select data_type, count(*) from information_schema.columns where table_schema = 'public' group by 1 having count(*) > 1 order by 1", "order"),
    ("select upper(table_name), table_name || '!', length(column_name), column_name::text from information_schema.columns where table_name = 'widget_part' order by 3, 4", "order"),
    ("select min(column_name), max(column_name), string_agg(column_name, ',' order by ordinal_position), max(ordinal_position), count(distinct data_type) "
     "from information_schema.columns where table_name = 'gadget'", "set"),
    ("select ordinal_position + 1, ordinal_position * 2 from information_schema.columns where table_name = 'widgetry' order by 1", "order"),
    # parameters
    (("P", "select column_name from information_schema.columns where table_name = $1 order by ordinal_position", "gadget"), "order"),
    (("P", "select count(*) from information_schema.tables where table_schema = $1 and table_name = $2", "public", "gadget"), "set"),
    # what the schema's changes do to the views
    ("alter table old_name rename to new_name", "ddl"),
    ("drop table dropped", "ddl"),
    ("alter table gadget add column extra text default 'zz'", "ddl"),
    ("select table_name from information_schema.tables where table_schema = 'public' order by 1", "order"),
    ("select column_name, ordinal_position, column_default from information_schema.columns where table_name = 'gadget' and ordinal_position > 12 order by 2", "order"),
    ("begin", "ddl"),
    ("create table in_tx (id integer primary key)", "ddl"),
    ("select table_name from information_schema.tables where table_schema = 'public' order by 1", "order"),
    ("rollback", "ddl"),
    ("select table_name from information_schema.tables where table_schema = 'public' order by 1", "order"),
    # refused on purpose. PostgreSQL's own rows could reach the answer
    ("select count(*) from information_schema.tables", "set", ("catalog-system", None)),
    ("select count(*) from information_schema.columns where table_schema <> 'public'", "set", ("catalog-system", None)),
    ("select table_name from information_schema.tables where table_name like 'pg_%'", "set", ("catalog-system", None)),
    ("select count(*) from information_schema.columns where column_name = 'oid'", "set", ("catalog-system", None)),
    ("select count(*) from information_schema.columns where column_name like '%widget%' or table_schema = 'pg_catalog'", "set", ("catalog-system", None)),
    ("select count(*) from information_schema.tables where table_name = 'tables'", "set", ("catalog-system", None)),
    # (an OR beside the ANDs: the WHERE is one condition, which PostgreSQL's rows pass)
    ("select count(*) from information_schema.tables where table_schema = 'pg_catalog' or table_name = 'gadget' and table_schema = 'public'", "set", ("catalog-system", None)),
    ("select count(*) from gadget g left join information_schema.columns c on c.column_name = g.name where c.table_schema = 'public'", "set", ("catalog-system", None)),
    ("select count(*) from information_schema.columns c join information_schema.tables t on t.table_name = c.table_name where c.table_schema = 'public'", "set", ("catalog-system", None)),
    # (a column of PostgreSQL's that is not the first of its relation; the second view of a statement probed as its own kind, not the first's)
    ("select table_name from information_schema.columns where column_name = 'relname'", "set", ("catalog-system", None)),
    ("select t.table_name, c.column_name from information_schema.tables t join information_schema.columns c on c.table_name = t.table_name "
     "where t.table_schema = 'public' and c.column_name = 'qty' order by 1", "order"),
    # (`tables` has no `column_name`: PostgreSQL's 42703, the engine's refusal of any column a table has not)
    ("select count(*) from information_schema.tables where table_schema = 'public' and column_name = 'x'", "set", ("unknown-column", "42703")),
    # a column not built, or all of them
    ("select * from information_schema.tables where table_schema = 'public'", "set", ("catalog-column", None)),
    ("select t.* from information_schema.tables t where table_schema = 'public'", "set", ("catalog-column", None)),
    ("select table_catalog from information_schema.tables where table_schema = 'public'", "set", ("catalog-column", None)),
    ("select udt_catalog from information_schema.columns where table_schema = 'public'", "set", ("catalog-column", None)),
    ("select count(*) from information_schema.columns where table_schema = 'public' and collation_catalog is null", "set", ("catalog-column", None)),
    # an item whose type follows a column of the views
    ("select coalesce(table_name, 'x') from information_schema.tables where table_schema = 'public'", "set", ("catalog-type", None)),
    ("select case when true then table_name end from information_schema.tables where table_schema = 'public'", "set", ("catalog-type", None)),
    ("select nullif(column_name, 'id') from information_schema.columns where table_name = 'gadget'", "set", ("catalog-type", None)),
    ("select greatest(data_type, 'a') from information_schema.columns where table_name = 'gadget'", "set", ("catalog-type", None)),
    # (written as constants, which have no such type: 6ci, 6dj)
    ("select (select table_name from information_schema.tables where table_name = 'gadget')", "set", ("subquery", None)),
    ("select table_name from information_schema.tables where table_schema = 'public' union select 'b'", "set", ("cannot-lower", None)),
    # the rest of the catalogue, and writes to it
    ("select count(*) from pg_index", "set", ("catalog-relation", None)),
    ("select count(*) from pg_catalog.pg_index", "set", ("catalog-relation", None)),
    ("select count(*) from information_schema.schemata", "set", ("catalog-relation", None)),
    ("select count(*) from pg_tables where schemaname = 'public'", "set", ("catalog-relation", None)),
    ("select count(*) from gadget g join pg_attribute a on a.attnum = g.id", "set", ("catalog-relation", None)),
    # (a string `'#nl'`, which 6ee's reading of `pg_catalog` leaves to this one: docs/m3-engine.md 6ee 3)
    ("select count(*) from pg_index where '#nl' <> 'x'", "set", ("catalog-relation", None)),
    ("select count(*) from pg_catalog.pg_index where '#nl' <> 'x'", "set", ("catalog-relation", None)),
    ("insert into information_schema.tables (table_name) values ('x')", "write", ("catalog-write", "55000")),
    ("update information_schema.columns set column_name = 'x'", "write", ("catalog-write", "55000")),
    ("delete from information_schema.tables", "write", ("catalog-write", "55000")),
    ("truncate information_schema.tables", "write", ("catalog-write", "42809")),
    ("drop table information_schema.columns", "ddl", ("catalog-write", "42809")),
    ("alter table information_schema.tables add column x integer", "ddl", ("catalog-write", "42809")),
    ("delete from pg_class where false", "write", ("catalog-write", None)),
    # a temporary table of the connection, made of a view's rows: read with the view's types; then a view is refused while it is held
    ("create temp table cols as select column_name, ordinal_position from information_schema.columns where table_name = 'widget_part'", "ddl"),
    ("select column_name from cols order by ordinal_position", "order"),
    ("select count(*) from information_schema.tables where table_schema = 'public'", "set", ("catalog-temporary", None)),
]

# a serial, an identity, a generated column, defaults whose text depends on how they were written: the columns the engine cannot know for these refused
MARKS = [
    ("create table counter (id serial primary key, hits bigint default 0, tiny smallint default 1, word text default '12', huge bigint default 3000000000)", "ddl"),
    ("create table ident (id bigint generated always as identity primary key, v text)", "ddl"),
    ("create table gen (id integer primary key, v text, w text generated always as (substr(v, 1, 2)) stored)", "ddl"),
    ("select table_name, column_name, is_nullable, data_type, is_generated, numeric_precision from information_schema.columns where table_schema = 'public' "
     "order by table_name, ordinal_position", "order"),
    ("select count(*) from information_schema.columns where table_name = 'counter'", "set"),
    ("select column_default from information_schema.columns where table_name = 'gen'", "set", ("catalog-column", None)),
    ("select column_name, column_default from information_schema.columns where table_name = 'counter'", "set", ("catalog-column", None)),
    ("select is_identity from information_schema.columns where table_name = 'ident'", "set", ("catalog-column", None)),
    ("select identity_generation from information_schema.columns where table_schema = 'public'", "set", ("catalog-column", None)),
    ("select generation_expression from information_schema.columns where table_schema = 'public'", "set", ("catalog-column", None)),
    # (a view of a statement that holds such a column refuses it, whatever view comes after it)
    ("select c.column_name, c.column_default from information_schema.columns c join information_schema.tables t on t.table_name = c.table_name "
     "where c.table_schema = 'public' and t.table_schema = 'public'", "set", ("catalog-column", None)),
]

# defaults whose text the engine knows, alone in the branch; then one whose text it does not (a `bigint`'s default in `integer`'s range; a text a bare
# number could have given), each alone in a branch of its own
KNOWN = [
    ("create table known (id integer primary key, huge bigint default 3000000000, low bigint default -3000000000, neg integer default -1, zero integer default 0, "
     "t text default 'x''y', e text default '', f boolean default false, ts timestamp default '2021-03-04 05:06:07.5', n text default null)", "ddl"),
    ("select column_name, column_default from information_schema.columns where table_name = 'known' order by ordinal_position", "order"),
]
BIGD = [
    ("create table bigd (id integer primary key, b bigint default 7)", "ddl"),
    ("select column_default from information_schema.columns where table_name = 'bigd'", "set", ("catalog-column", None)),
    ("select count(*) from information_schema.columns where table_name = 'bigd'", "set"),
]
WORDED = [
    ("create table worded (id integer primary key, word text default '12')", "ddl"),
    ("select column_default from information_schema.columns where table_name = 'worded'", "set", ("catalog-column", None)),
]

# a branch with no table
EMPTY = [
    ("select count(*) from information_schema.tables where table_schema = 'public'", "set"),
    ("select count(*) from information_schema.columns where table_schema = 'public'", "set"),
    ("select table_name from information_schema.tables where table_name = 'gadget'", "set"),
]

SCENES = [("main", MAIN), ("marks", MARKS), ("known", KNOWN), ("bigd", BIGD), ("worded", WORDED), ("empty", EMPTY)]


def as_stmt(ec, s):
    if isinstance(s, tuple):
        return ec.P(s[1], *s[2:])
    return s


def table(x):
    m = re.match(r"(?:insert into|update|delete from) (\w+)", str(x))
    return m.group(1) if m else "gadget"


def scene(ec, name, items):
    """One scene: a database of PostgreSQL's of its own and a page file of the engine's, the statements of `items` run on both."""
    db = ec.DB + "_cat"
    ec.admin("drop database if exists %s with (force)" % db)
    r = ec.admin("create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" % db)
    if r.returncode != 0:
        raise SystemExit("engine_check: 6dt: " + r.stderr)
    ec.admin("alter database %s set timezone to 'UTC'" % db)
    pg = ec.Pg(db)
    stmts = [as_stmt(ec, x[0]) for x in items]
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, name + ".db"), ec.lines(stmts))
    ec.ERRS[:] = []
    counts, fails, _, _ = ec.compare(pg, [(s, x[1], table(s)) for s, x in zip(stmts, items)], eng, False)
    errs = list(ec.ERRS)
    refused = 0
    for i, x in enumerate(items):
        head = eng[i][0] if eng[i] else ""
        if len(x) < 3:
            if head.startswith("refused "):
                fails += 1
                print("FAIL 6dt %s: %s: refused (%s), and this statement is one the engine answers" % (name, str(stmts[i])[:160], head))
            continue
        refused += 1
        tag, want = x[2]
        if head != "refused " + tag:
            fails += 1
            print("FAIL 6dt %s: %s: the engine says %s, expected refused %s" % (name, str(stmts[i])[:160], head, tag))
        if errs[i] != want:
            if ec.PGMAJOR[0] == 16:
                fails += 1
                print("FAIL 6dt %s: %s: PostgreSQL says %s, expected %s" % (name, str(stmts[i])[:160], errs[i], want))
    pg.query("rollback")
    pg.s.close()
    ec.admin("drop database if exists %s with (force)" % db)
    print("engine_check: 6dt, %s: %d statements, %d of them refused on purpose with their tags beside PostgreSQL's answer: %s"
          % (name, len(items), refused, ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    return fails


def names_file():
    """The relations and columns of PostgreSQL's own that src/pgnames.cho holds: [(schema, table, [columns])]."""
    if not os.path.exists(NAMES):
        raise SystemExit("engine_check: 6dt: %s is not there" % NAMES)
    text = open(NAMES).read()
    lits = re.findall(r'"((?:[^"\\]|\\.)*)"', text)
    if not lits:
        raise SystemExit("engine_check: 6dt: no names in %s" % NAMES)
    out = []
    for line in max(lits, key=len).split(";"):
        if line:
            f = line.split(" ")
            out.append((f[0], f[1], f[2:]))
    return out


def names_check(ec):
    """The file of names is what PostgreSQL's catalogue lists of its own schemas, as a superuser sees them: 0 failures, or 1 (on 16; a note elsewhere)."""
    pg = ec.Pg(ec.DB)
    _, _, rows, _ = pg.query("select table_schema, table_name, string_agg(column_name::text, ' ' order by ordinal_position) from information_schema.columns "
                             "where table_schema in ('pg_catalog', 'information_schema') group by 1, 2 order by 1, 2")
    _, _, trows, _ = pg.query("select table_schema, table_name from information_schema.tables where table_schema in ('pg_catalog', 'information_schema') order by 1, 2")
    pg.s.close()
    want = [(r[0].decode(), r[1].decode(), r[2].decode().split(" ")) for r in rows]
    have = names_file()
    tables_same = sorted((s, t) for s, t, _ in have) == sorted((r[0].decode(), r[1].decode()) for r in trows)
    if sorted(have) == sorted(want) and tables_same:
        print("engine_check: 6dt: src/pgnames.cho holds PostgreSQL's %d relations and %d columns of its own schemas" % (len(have), sum(len(c) for _, _, c in have)))
        return 0, []
    why = "src/pgnames.cho holds %d relations, PostgreSQL %d (%d listed as tables): %s" % (len(have), len(want), len(trows), sorted(set(map(str, want)) ^ set(map(str, have)))[:3])
    if ec.PGMAJOR[0] == 16:
        print("FAIL 6dt: " + why)
        return 1, []
    return 0, [why]


LONG_SETUP = ["create table wide (id integer primary key, " + ", ".join("c%d text" % i for i in range(1, 64)) + ")"]


def cat_long():
    """Long and deep forms (6dt gate 2): each must be answered or refused with a tag, never `engine-malformed`, and the program go on."""
    out = []
    for n in (1, 2, 4, 8, 15, 16, 17):
        out.append("select count(*) from " + ", ".join("information_schema.tables t%d" % i for i in range(n)) + " where "
                   + " and ".join("t%d.table_schema = 'public' and t%d.table_name = 'wide'" % (i, i) for i in range(n)))
    for n in (1, 10, 40):
        out.append("select count(*) from information_schema.columns where table_schema = 'public' and " + " and ".join("column_name <> 'z%d'" % i for i in range(n)))
    for n in (1, 2, 4, 8):
        q = "select column_name from information_schema.columns where table_name = 'wide'"
        for i in range(n):
            q = "select column_name from (%s) d%d" % (q, i)
        out.append("select count(*) from (%s) z" % q)
        q = "select 1 from information_schema.tables where table_schema = 'public'"
        for i in range(n):
            q = "select exists (%s)" % q
        out.append(q)
    out.append("select count(*), max(ordinal_position) from information_schema.columns where table_name = 'wide'")
    out += ["create table m%d (id integer primary key, a text, b bigint default 7)" % i for i in range(300)]
    out.append("select count(*) from information_schema.tables where table_schema = 'public'")
    out.append("select count(*) from information_schema.columns where table_schema = 'public'")
    out.append("select count(*) from information_schema.columns c join information_schema.tables t on t.table_name = c.table_name where c.table_schema = 'public' and t.table_schema = 'public'")
    out.append("select count(*) from information_schema.columns where column_name " + " and column_name ".join("<> 'x%d'" % i for i in range(200)))
    # the nested loop's work (docs/m3-engine.md 6dt 8): two views joined by a WHERE that no key reads (964 x 301 sets of rows), 24 times, each within
    # the work, which each statement begins anew; four views of 301 rows by a comma (301^4 sets of rows) and by ONs the last of which no row passes,
    # each past it; three series of 126 numbers whose WHERE has 26 conditions, past it by the WHERE's cost alone
    out += [PAIRED] * 24
    out += [ONJOINED, WHERED, JOINED]
    return out


PAIRED = ("select count(*) from information_schema.columns c, information_schema.tables t where c.table_schema = 'public' and t.table_schema = 'public' "
          "and t.table_name <> c.table_name")
ONJOINED = ("select count(*) from information_schema.tables t0 join information_schema.tables t1 on true join information_schema.tables t2 on true "
            "join information_schema.tables t3 on t3.table_name <> t3.table_name where t0.table_schema = 'public' and t1.table_schema = 'public' "
            "and t2.table_schema = 'public' and t3.table_schema = 'public'")
WHERED = ("select count(*) from generate_series(1, 126) a(x), generate_series(1, 126) b(y), generate_series(1, 126) c(z) where a.x <> b.y and b.y <> c.z and "
          + " and ".join("c.z <> %d" % (1000 + i) for i in range(24)))
JOINED = ("select count(*) from " + ", ".join("information_schema.tables t%d" % i for i in range(4)) + " where "
          + " and ".join("t%d.table_schema = 'public' and t%d.table_name = 'wide'" % (i, i) for i in range(4)))


def cat_long_check(ec):
    """cat_long() through the test program: each answered or refused with a tag that is not `engine-malformed`, none ending the run."""
    import tempfile
    stmts = cat_long()
    import signal

    def late(*_):
        raise SystemExit("engine_check: 6dt: the long and deep forms are not done in 120 seconds (a nested loop past its work, 6dt 8?)")
    old = signal.signal(signal.SIGALRM, late)
    signal.alarm(120)
    try:
        with tempfile.TemporaryDirectory() as d:
            eng = ec.run_engine(os.path.join(d, "clong.db"), LONG_SETUP + stmts + ["select 1"])
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    if not eng[0] or not eng[0][0].startswith("ok "):
        raise SystemExit("engine_check: 6dt: %s" % eng[0][:1])
    got = [str(a[0]) if a else "" for a in eng[len(LONG_SETUP):]]
    bad = [(s[:80], g) for s, g in zip(stmts, got) if not (g.startswith(("ok ", "error ")) or re.match(r"refused [a-z0-9-]+$", g)) or g == "refused engine-malformed"]
    if len(got) != len(stmts) + 1 or got[-1] != "ok SELECT 1" or bad:
        raise SystemExit("engine_check: long and deep forms of 6dt: %d answers for %d, %s" % (len(got), len(stmts) + 1, bad[:3]))
    # the wide table's 64 columns, and 300 tables' 900
    rows = {s: [l for l in b if l.startswith("R ")] for s, b in zip(stmts, eng[len(LONG_SETUP):])}
    w = rows["select count(*), max(ordinal_position) from information_schema.columns where table_name = 'wide'"]
    m = rows["select count(*) from information_schema.columns where table_schema = 'public'"]
    if w != ["R " + "64".encode().hex() + " " + "64".encode().hex()] or m != ["R " + "964".encode().hex()]:
        raise SystemExit("engine_check: 6dt: the wide table's columns %s, all the columns %s" % (w, m))
    if [r for r in rows.get(PAIRED, [])] != ["R " + "289200".encode().hex()]:
        raise SystemExit("engine_check: 6dt: two views joined by a WHERE: %s" % rows.get(PAIRED))
    if [g for s, g in zip(stmts, got) if s == PAIRED] != ["ok SELECT 1"] * 24:
        raise SystemExit("engine_check: 6dt: two views joined by a WHERE, 24 times: %s" % [g for s, g in zip(stmts, got) if s == PAIRED])
    # (the last three; the four views' form is also among the first, answered over one table)
    past = got[len(stmts) - 3:len(stmts)]
    if stmts[-3:] != [ONJOINED, WHERED, JOINED] or past != ["refused engine-too-big"] * 3:
        raise SystemExit("engine_check: 6dt: joins past the nested loop's work: %s" % past)
    tags = {}
    for g in got[:-1]:
        k = g.split(" ")[0] if not g.startswith("refused") else g
        tags[k] = tags.get(k, 0) + 1
    print("engine_check: %d long and deep forms of 6dt, each answered or refused with a tag (none engine-malformed), the program going on: %s" % (len(stmts), sorted(tags.items())))


def catalog(pg, ec):
    """6dt's scenes, the file of names, the long and deep forms (docs/m3-engine.md 6dt, gate 1 and 2)."""
    fails = 0
    for name, items in SCENES:
        fails += scene(ec, name, items)
    nf, notes = names_check(ec)
    cat_long_check(ec)
    return fails + nf, notes
