"""psql's `\\d TABLE` as far as 6ef answers it (docs/m3-engine.md 6ef): the statement that finds the table by its name, the one that reads its row of
`pg_class`, the one that reads its columns, each run with psql 16's text (tests/clients/psql.sql) for each table of a scene, with the oid each side gave the
table in its answer to the first; more statements over `pg_attribute`; and what is refused on purpose. Run from tests/engine_pgcat.py (`ENGINE_CHECK_ONLY=pgcat`).

The engine's oids are its own (6ef 1): a statement that names a relation by its oid names it by the oid that side answered, and an oid in an answer is
compared as the place of the relation it names. PostgreSQL 16's answers are recorded below (`RECORDED`, an oid written `OID`): on 16 the live answer must be
the recorded one, on another major the engine is held to it and the server is not asked. Every table here is this repository's own invention.
"""
import os
import tempfile

import engine_pgcat

# The tables. `shelf` has a key, a unique column, defaults of each kind the engine writes as PostgreSQL does, json, a check, a range (6x, which PostgreSQL
# keeps as a check) and a column that one references;
# `bin` a reference and an index; `loose` its key alone (the engine takes no table without one); `counter_no` is a sequence.
TABLES = [
    "create table shelf (id integer primary key, code text not null unique, label text default 'x', placed timestamp default '2026-01-01 10:00:00', "
    "meta json default '{}', active boolean not null default true, qty integer default 5, made timestamptz default now(), weight bigint check (weight > 0), "
    "small smallint check (small between 0 and 9))",
    "create table bin (id integer primary key, shelf_id integer references shelf(id), note text)",
    "create index bin_note_idx on bin (note)",
    "create table loose (id integer primary key, b text)",
    "create sequence counter_no",
    "create table tally (id integer generated always as identity primary key, n integer)",
    "create table spool (id serial primary key, tag text)",
    # (a `bigserial` whose sequence's name `quote_ident` quotes, 6ej 2)
    "create table \"Spindle\" (\"Id\" bigserial primary key)",
    "create table doubled (id integer primary key, a integer, b integer generated always as (a * 2) stored)",
    # (a name of 63 bytes: PostgreSQL names its key with the name cut to 58)
    "create table a_shelf_whose_name_is_long_enough_that_its_key_name_is_cut_shor (id integer primary key)",
]

# The tables whose three statements are answered (an identity column's and a `serial`'s as declared, 6ej 1), and those whose third is refused (6ef 3:
# what the engine does not keep).
ANSWERED = ["shelf", "bin", "loose", "counter_no", "tally", "spool", "Spindle"]
COLUMNS_REFUSED = ["doubled"]

# (label, statement, tag[, PostgreSQL's code]): `{T}` is the oid of table T as that side gave it. Refused on purpose; PostgreSQL 16 answers each, or
# gives the code.
REFUSED = [
    # a generated column's expression, as a default
    ("generated", "SELECT a.attname, (SELECT pg_catalog.pg_get_expr(d.adbin, d.adrelid, true) FROM pg_catalog.pg_attrdef d WHERE d.adrelid = a.attrelid "
     "AND d.adnum = a.attnum AND a.atthasdef) FROM pg_catalog.pg_attribute a WHERE a.attrelid = '{doubled}' AND a.attnum > 0", "catalog-column"),
    # an index's name, which a row of `pg_class` the room does not hold has
    ("index name", "SELECT c.oid, c.relname FROM pg_catalog.pg_class c WHERE c.relname OPERATOR(pg_catalog.~) '^(shelf_pkey)$' COLLATE pg_catalog.default "
     "AND pg_catalog.pg_table_is_visible(c.oid)", "catalog-system"),
    ("index entry", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname = 'bin_note_idx' AND pg_catalog.pg_table_is_visible(c.oid)", "catalog-system"),
    ("unique", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname = 'shelf_code_key' AND pg_catalog.pg_table_is_visible(c.oid)", "catalog-system"),
    ("key cut", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname = '%s' AND pg_catalog.pg_table_is_visible(c.oid)" % (
        "a_shelf_whose_name_is_long_enough_that_its_key_name_is_cut_shor"[:58] + "_pkey"), "catalog-system"),
    # a name that one of PostgreSQL's own has (`pg_`, or one of `information_schema`'s where visibility is not asked)
    ("pg name", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname = 'pg_class' AND pg_catalog.pg_table_is_visible(c.oid)", "catalog-system"),
    # (a TOAST table's, named by its table's oid: no row of the probe has its name, 6en 3)
    ("toast name", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname = 'pg_toast_2619'", "catalog-system"),
    ("information_schema's table", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname = 'sql_parts' AND c.relkind = 'r'", "catalog-system"),
    ("a pattern", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname ~ '^(sh.*)$' AND pg_catalog.pg_table_is_visible(c.oid)", "catalog-system"),
    # an oid of PostgreSQL's own relations, or none at all
    ("own oid", "SELECT c.relkind FROM pg_catalog.pg_class c WHERE c.oid = '1259'", "catalog-system"),
    ("own columns", "select a.attname from pg_catalog.pg_attribute a where a.attrelid = '1259' and a.attnum > 0", "catalog-system"),
    ("no tie", "select count(*) from pg_catalog.pg_attribute a where a.attnum > 0", "catalog-system"),
    ("tie in an or", "select a.attname from pg_catalog.pg_attribute a where a.attrelid = '{shelf}' or a.attnum = 1", "catalog-system"),
    ("tie under an or", "select a.attname from pg_catalog.pg_attribute a where a.attnum = 1 or a.attnum = 2 and a.attrelid = '{shelf}'", "catalog-system"),
    ("tie in an on", "select c.relname, a.attname from pg_catalog.pg_class c join pg_catalog.pg_attribute a on a.attnum > 0 and a.attrelid = '{shelf}' "
     "where c.relname = 'shelf' and pg_catalog.pg_table_is_visible(c.oid)", "catalog-system"),
    # an oid read otherwise than compared
    ("oid is null", "SELECT c.oid IS NULL FROM pg_catalog.pg_class c WHERE c.oid = '{shelf}'", "catalog-oid"),
    ("oid max", "SELECT max(c.oid) FROM pg_catalog.pg_class c WHERE c.relname = 'shelf' AND pg_catalog.pg_table_is_visible(c.oid)", "catalog-oid"),
    ("oid order", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relkind = 'r' AND pg_catalog.pg_table_is_visible(c.oid) ORDER BY c.oid", "catalog-oid"),
    ("attrelid", "select min(a.attrelid) from pg_catalog.pg_attribute a where a.attrelid = '{shelf}'", "catalog-oid"),
    # a function on what it is not built for
    ("format_type", "select pg_catalog.format_type(a.atttypid, null) from pg_catalog.pg_attribute a where a.attrelid = '{shelf}'", "catalog-function"),
    ("format_type of a sum", "select pg_catalog.format_type(a.atttypid + a.atttypmod) from pg_catalog.pg_attribute a where a.attrelid = '{shelf}'",
     "catalog-function", "42883"),
    ("format_type of two", "select pg_catalog.format_type(a.atttypid, b.atttypmod) from pg_catalog.pg_attribute a, pg_catalog.pg_attribute b "
     "where a.attrelid = '{shelf}' and b.attrelid = '{bin}'", "catalog-function"),
    ("pg_get_expr", "select pg_catalog.pg_get_expr(d.adbin, d.adrelid, true) from pg_catalog.pg_attrdef d where d.adrelid = '{shelf}'", "catalog-relation"),
    # a column not built, and the relations psql's subqueries read alone
    ("attlen", "select a.attlen from pg_catalog.pg_attribute a where a.attrelid = '{shelf}'", "catalog-column"),
    ("another alias", "SELECT a.attname, (SELECT pg_catalog.pg_get_expr(d.adbin, d.adrelid, true) FROM pg_catalog.pg_attrdef d WHERE d.adrelid = a.attrelid "
     "AND d.adnum = b.attnum AND a.atthasdef) FROM pg_catalog.pg_attribute a, pg_catalog.pg_attribute b WHERE a.attrelid = '{shelf}' AND b.attrelid = '{shelf}' "
     "AND b.attnum = 3 AND a.attnum > 0", "catalog-relation"),
    ("pg_type", "select t.typname from pg_catalog.pg_type t where t.oid = 23", "catalog-relation"),
    ("collation", "SELECT a.attname, (SELECT c.collname FROM pg_catalog.pg_collation c, pg_catalog.pg_type t WHERE c.oid = a.attcollation "
     "AND t.oid = a.atttypid) FROM pg_catalog.pg_attribute a WHERE a.attrelid = '{shelf}'", "catalog-relation"),
    # psql's join of `pg_class` for a TOAST table, read: `reltoastrelid` is not built; all a statement reads of `pg_class`, left out: as 6ee refuses it
    ("toast read", "SELECT c.relkind, tc.relname FROM pg_catalog.pg_class c LEFT JOIN pg_catalog.pg_class tc ON (c.reltoastrelid = tc.oid) "
     "WHERE c.oid = '{shelf}'", "catalog-column"),
    ("join left out", "select t.id from shelf t left join pg_catalog.pg_class x on (t.id = x.oid)", "catalog-system"),
    ("room's name", "select a.\"#x\" from pg_catalog.pg_attribute a where a.attrelid = '{shelf}'", "catalog-column", "42703"),
]

# More statements over `pg_attribute`, answered: (label, statement), `{T}` as in REFUSED.
MORE = [
    ("system columns", "select a.attname, a.attnum, a.atttypid, pg_catalog.format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attcollation "
     "from pg_catalog.pg_attribute a where a.attrelid = '{shelf}' and a.attnum < 0 order by a.attnum"),
    ("types", "select a.attname, a.atttypid, a.atttypmod, a.atthasdef, a.attisdropped, a.attcollation from pg_catalog.pg_attribute a "
     "where a.attrelid = '{shelf}' and a.attnum > 0 order by 1"),
    ("two tables", "select a.attname, a.attnum from pg_catalog.pg_attribute a where a.attrelid = '{bin}' and a.attnum > 0 "
     "union all select a.attname, a.attnum from pg_catalog.pg_attribute a where a.attrelid = '{loose}' and a.attnum > 0 order by 1, 2"),
    ("joined to its class", "select c.relname, a.attname from pg_catalog.pg_class c join pg_catalog.pg_attribute a on a.attrelid = c.oid "
     "where a.attrelid = '{bin}' and a.attnum > 0 and c.relname = 'bin' and pg_catalog.pg_table_is_visible(c.oid) order by a.attnum"),
    ("the sequence", "select a.attname, a.atttypid, a.attnotnull from pg_catalog.pg_attribute a where a.attrelid = '{counter_no}' and a.attnum > 0 order by 2, 1"),
    ("count", "select count(*) from pg_catalog.pg_attribute a where a.attrelid = '{shelf}'"),
    # an identity column and a `serial`: whether each has a default, which, and `attidentity` (6ej 1)
    ("identity", "select a.attname, a.attidentity, a.atthasdef from pg_catalog.pg_attribute a where a.attrelid = '{tally}' and a.attnum > 0 order by 1"),
    ("serial", "select a.attname, a.attidentity, a.atthasdef, a.attnotnull from pg_catalog.pg_attribute a where a.attrelid = '{spool}' and a.attnum > 0 "
     "order by 1"),
    ("classes", "SELECT c.relname, c.relchecks, c.relhasindex, c.relhastriggers, c.relreplident, c.relkind FROM pg_catalog.pg_class c "
     "WHERE c.relkind IN ('r', 'S') AND c.relnamespace = 2200 ORDER BY 1"),
    ("by name", "SELECT c.relname, c.relkind FROM pg_catalog.pg_class c WHERE c.relname = 'loose' AND pg_catalog.pg_table_is_visible(c.oid)"),
    # (in any schema: no relation of PostgreSQL's own has the name, 6en)
    ("any schema", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname = 'shelf'"),
    ("no such name", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname OPERATOR(pg_catalog.~) '^(nothing_here)$' COLLATE pg_catalog.default "
     "AND pg_catalog.pg_table_is_visible(c.oid)"),
    ("no such oid", "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.oid = '999999'"),
]

# An index's name that a relation has, or another index (PostgreSQL would have named one of them otherwise): a statement that reads `pg_class` refused. Each
# a branch of its own: a table named as another's key, a sequence so named, an index named as an identity's sequence, an index named as a key.
COLLIDE = [
    ["create table crate (id integer primary key)", "create table crate_pkey (a integer primary key)"],
    ["create table vat (id integer primary key)", "create sequence vat_pkey"],
    ["create table reel (id serial primary key, n integer)", "create index reel_id_seq on reel (n)"],
    ["create table mug (id integer primary key, n integer)", "create index mug_pkey on mug (n)"],
]
# (a statement 6ee answers: each branch's first statement alone, before the name that collides, is answered)
COLLIDE_STMT = "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relkind = 'r' AND c.relnamespace = 2200 ORDER BY 1"


def psql_three():
    """psql 16's first three statements of `\\d gadget`, with the name and the oid as places to fill."""
    st = engine_pgcat.psql("\\d gadget")
    find, row, cols = st[0], st[1], st[2]
    if "'^(gadget)$'" not in find or "'16386'" not in row or "'16386'" not in cols:
        raise SystemExit("engine_check: 6ef: psql's \\d gadget is not the statements this check reads")
    return find.replace("'^(gadget)$'", "'^({name})$'"), row.replace("'16386'", "'{oid}'"), cols.replace("'16386'", "'{oid}'")


def statements(oids):
    """Every statement of the scene, as (label, text), each `{T}` the oid `oids` gives T."""
    find, row, cols = psql_three()
    out = []
    for t in ANSWERED + COLUMNS_REFUSED:
        out.append(("find " + t, find.replace("{name}", t)))
        out.append(("class " + t, row.replace("{oid}", str(oids.get(t, 0)))))
        out.append(("columns " + t, cols.replace("{oid}", str(oids.get(t, 0)))))
    for label, s in MORE + [(x[0], x[1]) for x in REFUSED]:
        for t, o in oids.items():
            s = s.replace("{%s}" % t, str(o))
        out.append((label, s))
    return out


def answer(lines):
    """The engine's answer to one statement: ("refused TAG", ...) or ("ok", names, types, rows), names and values as text, None for a null."""
    if not lines or not lines[0].startswith("ok "):
        return (lines[0] if lines else "",)
    names, types, rows = [], [], []
    for x in lines:
        if x.startswith("N "):
            names = [bytes.fromhex(h).decode() for h in x[2:].split(" ")]
        elif x.startswith("T "):
            types = [int(t) for t in x[2:].split(" ")]
        elif x.startswith("R "):
            rows.append([None if h == "-" else "" if h == "." else bytes.fromhex(h).decode() for h in x[2:].split(" ")])
    return ("ok", names, types, rows)


def theirs(pg, sql):
    err, oids, rows, _ = pg.query(sql)
    if err:
        return ("error " + err,)
    return ("ok", [n.decode() for n in pg.names], list(oids), [[None if v is None else v.decode() for v in r] for r in rows])


def placed(a, oids):
    """An answer with each oid of `oids` written `OID:T`."""
    if a[0] != "ok":
        return a
    back = {str(o): t for t, o in oids.items()}
    return (a[0], a[1], a[2], [[("OID:" + back[v]) if v in back else v for v in r] for r in a[3]])


def oids_of(answers, labels):
    """The oid each table's `find` answered."""
    out = {}
    for t in ANSWERED + COLUMNS_REFUSED:
        a = answers[labels.index("find " + t)]
        if a[0] == "ok" and len(a[3]) == 1:
            out[t] = int(a[3][0][0])
    return out


def engine_run(ec, stmts):
    with tempfile.TemporaryDirectory() as d:
        # (with a log, as the server keeps one: its head is in the catalog, among the keys `pg_class` reads its checks from)
        eng = ec.run_engine(os.path.join(d, "desc.db"), ["!log " + bytes(range(32)).hex()] + TABLES + stmts)
    return [answer(x) for x in eng[len(TABLES):]]


def pgdesc(ec):
    """The scene: both sides' answers, held to each other and to PostgreSQL 16's recorded ones. How many disagreements."""
    fails = 0
    labels = [lab for lab, _ in statements({})]
    # the engine's oids, from its answers to the statements that find each table
    first = engine_run(ec, [s for _, s in statements({})])
    mine = oids_of(first, labels)
    if sorted(mine) != sorted(ANSWERED + COLUMNS_REFUSED):
        print("FAIL 6ef: the engine finds %s of the tables %s" % (sorted(mine), ANSWERED + COLUMNS_REFUSED))
        return 1
    eng = engine_run(ec, [s for _, s in statements(mine)])
    eng = [placed(a, mine) for a in eng]
    live16 = ec.PGMAJOR[0] == 16
    if live16:
        db = ec.DB + "_pgdesc"
        pg = engine_pgcat.fresh(ec, db)
        for t in TABLES:
            r = theirs(pg, t)
            if r[0] != "ok":
                raise SystemExit("engine_check: 6ef: PostgreSQL: %s: %s" % (t, r[0]))
        found = [theirs(pg, s) for _, s in statements({})]
        pgo = oids_of(found, labels)
        live = [placed(theirs(pg, s), pgo) for _, s in statements(pgo)]
        pg.query("rollback")
        pg.s.close()
        ec.admin("drop database if exists %s with (force)" % db)
    refused_labels = {x[0]: x[2] for x in REFUSED}
    codes = {x[0]: x[3] for x in REFUSED if len(x) > 3}
    refused = answered = 0
    for i, lab in enumerate(labels):
        got = eng[i]
        want_tag = refused_labels.get(lab)
        if lab.startswith("columns ") and lab[len("columns "):] in COLUMNS_REFUSED:
            want_tag = "catalog-column"
        if want_tag:
            refused += 1
            if got[0] != "refused " + want_tag:
                fails += 1
                print("FAIL 6ef %s: the engine says %s, expected refused %s" % (lab, got[0], want_tag))
            theirs_says = "ok" if lab not in codes else "error " + codes[lab]
            if live16 and live[i][0] != theirs_says:
                fails += 1
                print("FAIL 6ef %s: PostgreSQL 16 says %s, expected %s" % (lab, live[i][0], theirs_says))
            continue
        answered += 1
        rec = RECORDED.get(lab)
        if live16 and live[i] != rec:
            fails += 1
            print("FAIL 6ef %s: PostgreSQL 16 answers %r, the answer recorded for it is %r" % (lab, live[i], rec))
        want = live[i] if live16 else rec
        if got != want:
            fails += 1
            print("FAIL 6ef %s: the engine says %r\n     PostgreSQL 16: %r" % (lab, got, want))
    # an index's name a relation or another index has
    for ddl in COLLIDE:
        with tempfile.TemporaryDirectory() as d:
            alone = ec.run_engine(os.path.join(d, "alone.db"), ddl[:1] + [COLLIDE_STMT])
            col = ec.run_engine(os.path.join(d, "collide.db"), ddl + [COLLIDE_STMT])
        if [answer(x)[0] for x in alone] != ["ok", "ok"]:
            fails += 1
            print("FAIL 6ef: %s: the engine says %s, expected the statement answered" % (ddl[:1], [answer(x)[0] for x in alone]))
        if [answer(x)[0] for x in col] != ["ok"] * len(ddl) + ["refused catalog-system"]:
            fails += 1
            print("FAIL 6ef: %s: the engine says %s, expected the statements taken and refused catalog-system" % (ddl, [answer(x)[0] for x in col]))
        refused += 1
    print("engine_check: 6ef: %d statements answered as PostgreSQL 16 answers them (%s), %d refused on purpose with their tags"
          % (answered, "live" if live16 else "recorded answers", refused))
    return fails + undeclared(ec)


# A file made before the engine kept how an identity column was declared (docs/m3-engine.md 6ej 1): tests/fixtures/pre6ej.db, written by 6ei's
# build/enginecheck (9760a42) from `create table tally (id integer generated always as identity primary key, n integer)`, `create table spool (id serial
# primary key, tag text)` and `!commit`. Both columns are marked identity alone: their `attidentity`, `atthasdef` and default are refused, the rest answered.
PRE6EJ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "pre6ej.db")
UNDECLARED = [
    ("attidentity", "select a.attname, a.attidentity from pg_catalog.pg_attribute a where a.attrelid = '{t}' and a.attnum > 0", "refused catalog-column"),
    ("atthasdef", "select a.attname, a.atthasdef from pg_catalog.pg_attribute a where a.attrelid = '{t}' and a.attnum > 0", "refused catalog-column"),
    ("default", "SELECT a.attname, (SELECT pg_catalog.pg_get_expr(d.adbin, d.adrelid, true) FROM pg_catalog.pg_attrdef d WHERE d.adrelid = a.attrelid "
     "AND d.adnum = a.attnum AND a.atthasdef) FROM pg_catalog.pg_attribute a WHERE a.attrelid = '{t}' AND a.attnum > 0", "refused catalog-column"),
    ("names", "select a.attname, a.attnotnull from pg_catalog.pg_attribute a where a.attrelid = '{t}' and a.attnum > 0 order by a.attnum", "ok"),
]


def undeclared(ec):
    """An identity column of a file made before 6ej, whose declaration the engine did not keep: refused where it would matter. How many disagreements."""
    fails = 0
    find = "SELECT c.oid, c.relname FROM pg_catalog.pg_class c WHERE c.relkind = 'r' AND c.relnamespace = 2200 ORDER BY 2"
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "pre6ej.db")
        with open(PRE6EJ, "rb") as f, open(path, "wb") as g:
            g.write(f.read())
        found = answer(ec.run_engine(path, [find])[0])
        oids = {r[1]: r[0] for r in found[3]} if found[0] == "ok" else {}
        if sorted(oids) != ["spool", "tally"]:
            print("FAIL 6ej: the file made before 6ej lists %r" % (found,))
            return 1
        stmts = [(t, lab, sql.replace("{t}", oids[t]), want) for t in ("tally", "spool") for lab, sql, want in UNDECLARED]
        got = [answer(x) for x in ec.run_engine(path, [s for _, _, s, _ in stmts])]
    for (t, lab, _, want), a in zip(stmts, got):
        if a[0] != want:
            fails += 1
            print("FAIL 6ej %s of %s, made before 6ej: the engine says %s, expected %s" % (lab, t, a[0], want))
    print("engine_check: 6ej: an identity column of a file made before 6ej: %d statements, its declaration's three refused catalog-column" % len(stmts))
    return fails


# PostgreSQL 16.15's answers (database UTF8, collation C, from template0; `OID:T` the oid of table T as that side gave it), recorded by this file's
# statements on 16 (`ENGINE_CHECK_ONLY=pgcat`, which on 16 fails where the live answer is another).
RECORDED = {'by name': ('ok', ['relname', 'relkind'], [19, 18], [['loose', 'r']]),
 'any schema': ('ok', ['relname'], [19], [['shelf']]),
 'class Spindle': ('ok',
                   ['relchecks',
                    'relkind',
                    'relhasindex',
                    'relhasrules',
                    'relhastriggers',
                    'relrowsecurity',
                    'relforcerowsecurity',
                    'relhasoids',
                    'relispartition',
                    '?column?',
                    'reltablespace',
                    'reloftype',
                    'relpersistence',
                    'relreplident',
                    'amname'],
                   [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
                   [['0', 'r', 't', 'f', 'f', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'd', 'heap']]),
 'class bin': ('ok',
               ['relchecks',
                'relkind',
                'relhasindex',
                'relhasrules',
                'relhastriggers',
                'relrowsecurity',
                'relforcerowsecurity',
                'relhasoids',
                'relispartition',
                '?column?',
                'reltablespace',
                'reloftype',
                'relpersistence',
                'relreplident',
                'amname'],
               [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
               [['0', 'r', 't', 'f', 't', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'd', 'heap']]),
 'class counter_no': ('ok',
                      ['relchecks',
                       'relkind',
                       'relhasindex',
                       'relhasrules',
                       'relhastriggers',
                       'relrowsecurity',
                       'relforcerowsecurity',
                       'relhasoids',
                       'relispartition',
                       '?column?',
                       'reltablespace',
                       'reloftype',
                       'relpersistence',
                       'relreplident',
                       'amname'],
                      [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
                      [['0', 'S', 'f', 'f', 'f', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'n', None]]),
 'class doubled': ('ok',
                   ['relchecks',
                    'relkind',
                    'relhasindex',
                    'relhasrules',
                    'relhastriggers',
                    'relrowsecurity',
                    'relforcerowsecurity',
                    'relhasoids',
                    'relispartition',
                    '?column?',
                    'reltablespace',
                    'reloftype',
                    'relpersistence',
                    'relreplident',
                    'amname'],
                   [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
                   [['0', 'r', 't', 'f', 'f', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'd', 'heap']]),
 'class loose': ('ok',
                 ['relchecks',
                  'relkind',
                  'relhasindex',
                  'relhasrules',
                  'relhastriggers',
                  'relrowsecurity',
                  'relforcerowsecurity',
                  'relhasoids',
                  'relispartition',
                  '?column?',
                  'reltablespace',
                  'reloftype',
                  'relpersistence',
                  'relreplident',
                  'amname'],
                 [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
                 [['0', 'r', 't', 'f', 'f', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'd', 'heap']]),
 'class shelf': ('ok',
                 ['relchecks',
                  'relkind',
                  'relhasindex',
                  'relhasrules',
                  'relhastriggers',
                  'relrowsecurity',
                  'relforcerowsecurity',
                  'relhasoids',
                  'relispartition',
                  '?column?',
                  'reltablespace',
                  'reloftype',
                  'relpersistence',
                  'relreplident',
                  'amname'],
                 [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
                 [['2', 'r', 't', 'f', 't', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'd', 'heap']]),
 'class spool': ('ok',
                 ['relchecks',
                  'relkind',
                  'relhasindex',
                  'relhasrules',
                  'relhastriggers',
                  'relrowsecurity',
                  'relforcerowsecurity',
                  'relhasoids',
                  'relispartition',
                  '?column?',
                  'reltablespace',
                  'reloftype',
                  'relpersistence',
                  'relreplident',
                  'amname'],
                 [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
                 [['0', 'r', 't', 'f', 'f', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'd', 'heap']]),
 'class tally': ('ok',
                 ['relchecks',
                  'relkind',
                  'relhasindex',
                  'relhasrules',
                  'relhastriggers',
                  'relrowsecurity',
                  'relforcerowsecurity',
                  'relhasoids',
                  'relispartition',
                  '?column?',
                  'reltablespace',
                  'reloftype',
                  'relpersistence',
                  'relreplident',
                  'amname'],
                 [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
                 [['0', 'r', 't', 'f', 'f', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'd', 'heap']]),
 'classes': ('ok',
             ['relname', 'relchecks', 'relhasindex', 'relhastriggers', 'relreplident', 'relkind'],
             [19, 21, 16, 16, 18, 18],
             [['Spindle', '0', 't', 'f', 'd', 'r'],
              ['Spindle_Id_seq', '0', 'f', 'f', 'n', 'S'],
              ['a_shelf_whose_name_is_long_enough_that_its_key_name_is_cut_shor', '0', 't', 'f', 'd', 'r'],
              ['bin', '0', 't', 't', 'd', 'r'],
              ['counter_no', '0', 'f', 'f', 'n', 'S'],
              ['doubled', '0', 't', 'f', 'd', 'r'],
              ['loose', '0', 't', 'f', 'd', 'r'],
              ['shelf', '2', 't', 't', 'd', 'r'],
              ['spool', '0', 't', 'f', 'd', 'r'],
              ['spool_id_seq', '0', 'f', 'f', 'n', 'S'],
              ['tally', '0', 't', 'f', 'd', 'r'],
              ['tally_id_seq', '0', 'f', 'f', 'n', 'S']]),
 'columns Spindle': ('ok',
                     ['attname', 'format_type', 'pg_get_expr', 'attnotnull', 'attcollation', 'attidentity', 'attgenerated'],
                     [19, 25, 25, 16, 19, 18, 18],
                     [['Id', 'bigint', 'nextval(\'"Spindle_Id_seq"\'::regclass)', 't', None, '', '']]),
 'columns bin': ('ok',
                 ['attname', 'format_type', 'pg_get_expr', 'attnotnull', 'attcollation', 'attidentity', 'attgenerated'],
                 [19, 25, 25, 16, 19, 18, 18],
                 [['id', 'integer', None, 't', None, '', ''],
                  ['shelf_id', 'integer', None, 'f', None, '', ''],
                  ['note', 'text', None, 'f', None, '', '']]),
 'columns counter_no': ('ok',
                        ['attname', 'format_type', 'pg_get_expr', 'attnotnull', 'attcollation', 'attidentity', 'attgenerated'],
                        [19, 25, 25, 16, 19, 18, 18],
                        [['last_value', 'bigint', None, 't', None, '', ''],
                         ['log_cnt', 'bigint', None, 't', None, '', ''],
                         ['is_called', 'boolean', None, 't', None, '', '']]),
 'columns loose': ('ok',
                   ['attname', 'format_type', 'pg_get_expr', 'attnotnull', 'attcollation', 'attidentity', 'attgenerated'],
                   [19, 25, 25, 16, 19, 18, 18],
                   [['id', 'integer', None, 't', None, '', ''], ['b', 'text', None, 'f', None, '', '']]),
 'columns shelf': ('ok',
                   ['attname', 'format_type', 'pg_get_expr', 'attnotnull', 'attcollation', 'attidentity', 'attgenerated'],
                   [19, 25, 25, 16, 19, 18, 18],
                   [['id', 'integer', None, 't', None, '', ''],
                    ['code', 'text', None, 't', None, '', ''],
                    ['label', 'text', "'x'::text", 'f', None, '', ''],
                    ['placed', 'timestamp without time zone', "'2026-01-01 10:00:00'::timestamp without time zone", 'f', None, '', ''],
                    ['meta', 'json', "'{}'::json", 'f', None, '', ''],
                    ['active', 'boolean', 'true', 't', None, '', ''],
                    ['qty', 'integer', '5', 'f', None, '', ''],
                    ['made', 'timestamp with time zone', 'now()', 'f', None, '', ''],
                    ['weight', 'bigint', None, 'f', None, '', ''],
                    ['small', 'smallint', None, 'f', None, '', '']]),
 'columns spool': ('ok',
                   ['attname', 'format_type', 'pg_get_expr', 'attnotnull', 'attcollation', 'attidentity', 'attgenerated'],
                   [19, 25, 25, 16, 19, 18, 18],
                   [['id', 'integer', "nextval('spool_id_seq'::regclass)", 't', None, '', ''], ['tag', 'text', None, 'f', None, '', '']]),
 'columns tally': ('ok',
                   ['attname', 'format_type', 'pg_get_expr', 'attnotnull', 'attcollation', 'attidentity', 'attgenerated'],
                   [19, 25, 25, 16, 19, 18, 18],
                   [['id', 'integer', None, 't', None, 'a', ''], ['n', 'integer', None, 'f', None, '', '']]),
 'count': ('ok', ['count'], [20], [['16']]),
 'find Spindle': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:Spindle', 'public', 'Spindle']]),
 'find bin': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:bin', 'public', 'bin']]),
 'find counter_no': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:counter_no', 'public', 'counter_no']]),
 'find doubled': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:doubled', 'public', 'doubled']]),
 'find loose': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:loose', 'public', 'loose']]),
 'find shelf': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:shelf', 'public', 'shelf']]),
 'find spool': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:spool', 'public', 'spool']]),
 'find tally': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:tally', 'public', 'tally']]),
 'identity': ('ok', ['attname', 'attidentity', 'atthasdef'], [19, 18, 16], [['id', 'a', 'f'], ['n', '', 'f']]),
 'joined to its class': ('ok', ['relname', 'attname'], [19, 19], [['bin', 'id'], ['bin', 'shelf_id'], ['bin', 'note']]),
 'no such name': ('ok', ['relname'], [19], []),
 'no such oid': ('ok', ['relname'], [19], []),
 'serial': ('ok', ['attname', 'attidentity', 'atthasdef', 'attnotnull'], [19, 18, 16, 16], [['id', '', 't', 't'], ['tag', '', 'f', 'f']]),
 'system columns': ('ok',
                    ['attname', 'attnum', 'atttypid', 'format_type', 'attnotnull', 'attcollation'],
                    [19, 21, 26, 25, 16, 26],
                    [['tableoid', '-6', '26', 'oid', 't', '0'],
                     ['cmax', '-5', '29', 'cid', 't', '0'],
                     ['xmax', '-4', '28', 'xid', 't', '0'],
                     ['cmin', '-3', '29', 'cid', 't', '0'],
                     ['xmin', '-2', '28', 'xid', 't', '0'],
                     ['ctid', '-1', '27', 'tid', 't', '0']]),
 'the sequence': ('ok',
                  ['attname', 'atttypid', 'attnotnull'],
                  [19, 26, 16],
                  [['is_called', '16', 't'], ['last_value', '20', 't'], ['log_cnt', '20', 't']]),
 'two tables': ('ok', ['attname', 'attnum'], [19, 21], [['b', '2'], ['id', '1'], ['id', '1'], ['note', '3'], ['shelf_id', '2']]),
 'types': ('ok',
           ['attname', 'atttypid', 'atttypmod', 'atthasdef', 'attisdropped', 'attcollation'],
           [19, 26, 23, 16, 16, 26],
           [['active', '16', '-1', 't', 'f', '0'],
            ['code', '25', '-1', 'f', 'f', '100'],
            ['id', '23', '-1', 'f', 'f', '0'],
            ['label', '25', '-1', 't', 'f', '100'],
            ['made', '1184', '-1', 't', 'f', '0'],
            ['meta', '114', '-1', 't', 'f', '0'],
            ['placed', '1114', '-1', 't', 'f', '0'],
            ['qty', '23', '-1', 't', 'f', '0'],
            ['small', '21', '-1', 'f', 'f', '0'],
            ['weight', '20', '-1', 'f', 'f', '0']])}
