"""The rest of psql's `\\d TABLE` (docs/m3-engine.md 6eg): the ten statements psql 16 sends after a table's columns (its indexes, checks, references
both ways, policies, statistics, publications, triggers and inheritance), each run with psql's text for each table of a scene, with the oid each side
gave the table; and what is refused on purpose. Run from tests/engine_pgcat.py (`ENGINE_CHECK_ONLY=pgcat`).

psql's text is the recording's (tests/clients/psql.sql, `\\d gadget`), and for the statement of checks, which `gadget` does not send, `psql -E`'s of a
table with one (`CHECKS`). PostgreSQL 16's answers are recorded below (`RECORDED`): on 16 the live answer must be the recorded one, on another major the
engine is held to it and the server is not asked. Every table here is this repository's own invention.
"""
import os
import tempfile

import engine_pgcat
import engine_pgdesc

# The tables. `depot` has a key, a unique column, defaults, a check and a column `crate` references; `node` a partial index, a unique index of two
# columns, an index whose name is quoted, columns whose names are quoted or a keyword and a reference that sets null; `leaf` a range (6x, which
# PostgreSQL keeps as a check) and two references, one that cascades, in an order of its columns that is not their names'; `bolt` a reference to `node`
# made after `leaf`'s; `ck` to `ck4` checks of every form the engine prints (docs/m3-engine.md 6eg 3); the rest are refused on purpose.
TABLES = [
    "create table depot (id integer primary key, code text not null unique, label text default 'x', qty integer default 5 check (qty >= 0))",
    "create index depot_label_idx on depot (label)",
    "create table crate (id integer primary key, depot_id integer references depot(id), note text)",
    "create index crate_note_idx on crate (note)",
    "create table hub (id integer primary key)",
    "create table node (id integer primary key, up integer references hub(id) on delete set null, \"Odd\" text, flag boolean, n integer, \"select\" integer)",
    "create index node_flag_part on node (n) where flag",
    "create unique index node_n_uq on node (n, id)",
    "create index \"NodeIdx\" on node (\"Odd\")",
    "create index node_select_idx on node (\"select\")",
    "create table leaf (id integer primary key, other integer references node(id), node_id integer references node(id) on delete cascade, "
    "w smallint check (w between -1 and 9))",
    "create table bolt (id integer primary key, node_id integer references node(id))",
    "create table ck (id integer primary key, a integer check (not a > 0) check (a > -3) check (a = 2147483647) check (a is not null) check (a <> 1) "
    "check (a between -1 and 1) check (a in (1, 2)) check (a + 1 > 2), b bigint check (b > 3000000000) check (b > -3000000000), "
    "s smallint check (s between -1 and 9), t text check (t <> '') check (t ~ '^a.*$') check (t !~ 'x') check (length(t) > 2) check (t ~* 'Q') "
    "check (t like 'a%') check (t = 'it''s'), u text, f boolean check (f) check (f = true) check (not f), check (a > 0 and b > 0), "
    "check (a > 0 or b > 0), check (a > 0 and (b > 0 or s > 0)), check (a > 0 and b > 0 or s > 0), check (a > 0 and b > 0 and s > 0), "
    "check (a > 0 or b > 0 or s > 0), check (not (a > 0 and b > 0)), check (t is null or a > 1), check (a < b), check (t = u))",
    "create table ck2 (id integer primary key, a integer check (a in (-1, 2)) check (a not in (3, 4)) check (a % 2 = 0) check (a / 2 >= 1), "
    "b bigint check (b * 2 > 10), s smallint check (s - 1 < 5) check (s in (1, 2)), t text check (t in ('x', 'y')) check (t not like 'z%') "
    "check (t ilike 'q%') check (not t ilike 'q%') check (length(t) between 1 and 5), f boolean check (f = false), check (a > 0 and not b > 0), "
    "check (a > 0 or not b > 0), check (f is not null and a > 0), check (b > 0 and s < 3 and a <> 4 or t = 'k'), check (a >= s))",
    "create table ck3 (id integer primary key, a integer check (not (a is null)) check (a + -3 > 0) check (5 < a) check (a = 2147483648) "
    "check (a > 0 and not (a is not null)) check (-1 < a) check (a - 1 <> a * 2), t text check (not (t is not null)) check (t < 'm') check ('m' > t) "
    "check (t not in ('p', 'q''r')), f boolean check (not (not f)) check (not f or f), s smallint check (s in (-5, 3)) check (s <> -2), "
    "b bigint check (b = 5))",
    "create table ck4 (id integer primary key, f boolean check (f <> true) check (f < true) check (f >= false), g boolean check (f = g) "
    "check (f <> g), t text check (t not ilike 'z%'))",
    # refused on purpose: an IN of a bigint column (PostgreSQL writes each constant cast), functions the engine does not print (beside a constant, a
    # column), a range and a check of one column (which of the two PostgreSQL named first is the order they were written in), a reference whose name
    # PostgreSQL cuts
    "create table big_in (id integer primary key, b bigint check (b in (1, 3000000000)))",
    "create table lowered (id integer primary key, t text check (lower(t) <> ''))",
    "create table octets (id integer primary key, t text check (octet_length(t) > 0))",
    "create table cased (id integer primary key, t text check (lower(t) = t))",
    "create table rg (id integer primary key, s smallint check (s between 0 and 9) check (s <> 5))",
    "create table far (id integer primary key)",
    "create table a_crate_whose_name_is_long_enough_that_a_reference_name_is_cut (id integer primary key, far_ref integer references far(id))",
]

# The tables whose ten statements are answered.
ANSWERED = ["depot", "crate", "hub", "node", "leaf", "bolt", "ck", "ck2", "ck3", "ck4"]

# psql 16's statement of a table's checks (`psql -E`, `\\d` of a table with one): `{oid}` the table's.
CHECKS = ("SELECT r.conname, pg_catalog.pg_get_constraintdef(r.oid, true) FROM pg_catalog.pg_constraint r WHERE r.conrelid = '{oid}' AND r.contype = 'c' "
          "ORDER BY 1")

# What each of the ten reads, in the order psql sends them.
KINDS = ["indexes", "checks", "references", "referenced by", "policies", "statistics", "publications", "triggers", "parents", "children"]

# (label, table, kind, tag): refused on purpose, PostgreSQL 16 answering each. `table` is a table of the scene, or an oid.
REFUSED = [
    ("own oid", "1259", "indexes", "catalog-system"),
    ("own oid's checks", "2606", "checks", "catalog-system"),
    ("own oid's references", "1259", "referenced by", "catalog-system"),
    ("bigint in", "big_in", "checks", "catalog-function"),
    ("lower", "lowered", "checks", "catalog-function"),
    ("octet_length", "octets", "checks", "catalog-function"),
    ("lower beside a column", "cased", "checks", "catalog-function"),
    ("a range and a check", "rg", "checks", "catalog-system"),
    ("a reference's name cut", "a_crate_whose_name_is_long_enough_that_a_reference_name_is_cut", "references", "catalog-system"),
    ("a reference's name cut, from its table", "far", "referenced by", "catalog-system"),
]

# (label, kind, how psql's text is changed, tag): psql's statement for `depot` otherwise, as no psql sends it, refused on purpose as the statement it then
# is; PostgreSQL 16 answering each.
ODD = [
    ("two oids", "referenced by", lambda s, oids: s.replace("VALUES ('%d'" % oids.get("depot", 0), "VALUES ('%d'" % oids.get("crate", 1)), "catalog-relation"),
    ("more after", "indexes", lambda s, oids: s + " LIMIT 1", "catalog-relation"),
]

# A name PostgreSQL would have given otherwise, a branch of its own each: two tables' checks named alike (PostgreSQL numbers the second), two tables'
# constraints named alike by hand, an index named as a key, and a check named by hand as PostgreSQL names a reference, a unique constraint, a key and a
# range. Each refuses the statements of every table of the branch.
COLLIDE = [
    ["create table ab (id integer primary key, c_d integer check (c_d > 0))", "create table ab_c (id integer primary key, d integer check (d > 0))"],
    ["create table p1 (id integer primary key, a integer, constraint positive check (a > 0))",
     "create table p2 (id integer primary key, a integer, constraint positive check (a > 0))"],
    ["create table mug (id integer primary key, n integer)", "create index mug_pkey on mug (n)"],
    ["create table hub2 (id integer primary key)", "create table e1 (id integer primary key, f integer references hub2(id))",
     "create table e2 (id integer primary key, a integer, constraint e1_f_fkey check (a > 0))"],
    ["create table u1 (id integer primary key, code text unique)", "create table u2 (id integer primary key, a integer, constraint u1_code_key check (a > 0))"],
    ["create table k1 (id integer primary key)", "create table k2 (id integer primary key, a integer, constraint k1_pkey check (a > 0))"],
    ["create table r1 (id integer primary key, s smallint check (s between 0 and 9))",
     "create table r2 (id integer primary key, a integer, constraint r1_s_check check (a > 0))"],
]


def footer():
    """psql's ten statements after a table's columns, `{oid}` where the table's oid is."""
    st = engine_pgcat.psql("\\d gadget")[3:]
    if len(st) != 9 or any("'16386'" not in s for s in st):
        raise SystemExit("engine_check: 6eg: psql's \\d gadget is not the statements this check reads")
    st = [s.replace("'16386'", "'{oid}'") for s in st]
    return st[:1] + [CHECKS] + st[1:]


def statements(oids):
    """Every statement of the scene, as (label, text): the tables' finds, then their ten each, then those refused."""
    find = engine_pgdesc.psql_three()[0]
    ten = footer()
    out = [("find " + t, find.replace("{name}", t)) for t in ANSWERED + [x[1] for x in REFUSED if not x[1].isdigit()]]
    for t in ANSWERED:
        out += [("%s %s" % (k, t), s.replace("{oid}", str(oids.get(t, 0)))) for k, s in zip(KINDS, ten)]
    for label, t, k, _ in REFUSED:
        out.append((label, ten[KINDS.index(k)].replace("{oid}", t if t.isdigit() else str(oids.get(t, 0)))))
    for label, k, how, _ in ODD:
        out.append((label, how(ten[KINDS.index(k)].replace("{oid}", str(oids.get("depot", 0))), oids)))
    # an oid no relation has: nothing in each
    out += [("%s of none" % k, s.replace("{oid}", "999999")) for k, s in zip(KINDS, ten)]
    return out


def oids_of(answers, labels):
    out = {}
    for lab, a in zip(labels, answers):
        if lab.startswith("find ") and a[0] == "ok" and len(a[3]) == 1:
            out[lab[len("find "):]] = int(a[3][0][0])
    return out


def engine_run(ec, tables, stmts, name):
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, name + ".db"), ["!log " + bytes(range(32)).hex()] + tables + stmts)
    return [engine_pgdesc.answer(x) for x in eng[len(tables):]]


def live16(ec, stmts_of):
    """PostgreSQL 16's answers to the statements `stmts_of(oids)` gives with the oids its finds answered."""
    db = ec.DB + "_pgfoot"
    pg = engine_pgcat.fresh(ec, db)
    for t in TABLES:
        r = engine_pgdesc.theirs(pg, t)
        if r[0] != "ok":
            raise SystemExit("engine_check: 6eg: PostgreSQL: %s: %s" % (t, r[0]))
    labels = [lab for lab, _ in stmts_of({})]
    found = [engine_pgdesc.theirs(pg, s) for _, s in stmts_of({})]
    out = [engine_pgdesc.theirs(pg, s) for _, s in stmts_of(oids_of(found, labels))]
    pg.query("rollback")
    pg.s.close()
    ec.admin("drop database if exists %s with (force)" % db)
    return out


def pgfoot(ec):
    """The scene: both sides' answers, held to each other and to PostgreSQL 16's recorded ones. How many disagreements."""
    fails = 0
    labels = [lab for lab, _ in statements({})]
    first = engine_run(ec, TABLES, [s for _, s in statements({})], "foot")
    mine = oids_of(first, labels)
    want = sorted(ANSWERED + [x[1] for x in REFUSED if not x[1].isdigit()])
    if sorted(mine) != sorted(set(want)):
        print("FAIL 6eg: the engine finds %s of the tables %s" % (sorted(mine), want))
        return 1
    eng = engine_run(ec, TABLES, [s for _, s in statements(mine)], "foot")
    on16 = ec.PGMAJOR[0] == 16
    live = live16(ec, statements) if on16 else None
    tags = {x[0]: x[3] for x in REFUSED + ODD}
    answered = refused = 0
    for i, lab in enumerate(labels):
        if lab.startswith("find "):
            continue
        got = eng[i]
        if lab in tags:
            refused += 1
            if got[0] != "refused " + tags[lab]:
                fails += 1
                print("FAIL 6eg %s: the engine says %s, expected refused %s" % (lab, got[0], tags[lab]))
            if on16 and live[i][0] != "ok":
                fails += 1
                print("FAIL 6eg %s: PostgreSQL 16 says %s, expected an answer" % (lab, live[i][0]))
            continue
        answered += 1
        rec = recorded(lab)
        if on16 and live[i] != rec:
            fails += 1
            print("FAIL 6eg %s: PostgreSQL 16 answers %r, the answer recorded for it is %r" % (lab, live[i], rec))
        theirs = live[i] if on16 else rec
        if got != theirs:
            fails += 1
            print("FAIL 6eg %s: the engine says %r\n     PostgreSQL 16: %r" % (lab, got, theirs))
    # a name PostgreSQL would have given otherwise: each statement refused, the branch's first table alone answered
    ten = footer()
    find = engine_pgdesc.psql_three()[0]
    for ddl in COLLIDE:
        # (the oid of the branch's first table, as the engine gives it before the second statement: which does not change it)
        f = engine_run(ec, ddl[:1], [find.replace("{name}", ddl[0].split()[2])], "collide")
        if f[0][0] != "ok" or len(f[0][3]) != 1:
            fails += 1
            print("FAIL 6eg: %s: the engine finds %r" % (ddl[:1], f))
            continue
        for tables, tag in ((ddl[:1], "ok"), (ddl, "refused catalog-system")):
            got = [a[0] for a in engine_run(ec, tables, [s.replace("{oid}", f[0][3][0][0]) for s in ten[:4]], "collide")]
            if got != [tag] * 4:
                fails += 1
                print("FAIL 6eg: %s: the engine says %s, expected %s" % (tables, got, tag))
        refused += 4
    print("engine_check: 6eg: %d statements of psql's \\d TABLE after its columns answered as PostgreSQL 16 answers them (%s), %d refused on purpose "
          "with their tags" % (answered, "live" if on16 else "recorded answers", refused))
    return fails


# The names and types of the answer to each of the ten, PostgreSQL 16's (`regclass` 2205, `"char"` 18, `name` 19).
HEADS = {
    "indexes": (["relname", "indisprimary", "indisunique", "indisclustered", "indisvalid", "pg_get_indexdef", "pg_get_constraintdef", "contype",
                 "condeferrable", "condeferred", "indisreplident", "reltablespace"], [19, 16, 16, 16, 16, 25, 25, 18, 16, 16, 16, 26]),
    "checks": (["conname", "pg_get_constraintdef"], [19, 25]),
    "references": (["sametable", "conname", "condef", "ontable"], [16, 19, 25, 2205]),
    "referenced by": (["conname", "ontable", "condef"], [19, 2205, 25]),
    "policies": (["polname", "polpermissive", "array_to_string", "pg_get_expr", "pg_get_expr", "cmd"], [19, 16, 25, 25, 25, 25]),
    "statistics": (["oid", "stxrelid", "nsp", "stxname", "columns", "ndist_enabled", "deps_enabled", "mcv_enabled", "stxstattarget"],
                   [26, 2205, 25, 19, 25, 16, 16, 16, 23]),
    "publications": (["pubname", "?column?", "?column?"], [19, 25, 25]),
    "triggers": (["tgname", "pg_get_triggerdef", "tgenabled", "tgisinternal", "parent"], [19, 25, 18, 16, 2205]),
    "parents": (["oid"], [2205]),
    "children": (["oid", "relkind", "inhdetachpending", "pg_get_expr"], [2205, 18, 16, 25]),
}


def recorded(label):
    """PostgreSQL 16's recorded answer to the statement `label`: its kind's names and types, and its rows (none unless `ROWS` has them)."""
    kind = next(k for k in sorted(KINDS, key=len, reverse=True) if label.startswith(k + " "))
    names, types = HEADS[kind]
    return ("ok", names, types, ROWS.get(label, []))


# PostgreSQL 16.15's rows (database UTF8, collation C, from template0), recorded by this file's statements on 16 (`ENGINE_CHECK_ONLY=pgcat`, which on 16
# fails where the live answer is another); every statement not here has none.
ROWS = {'checks ck': [['ck_a_check', 'CHECK (NOT a > 0)'],
               ['ck_a_check1', "CHECK (a > '-3'::integer)"],
               ['ck_a_check2', 'CHECK (a = 2147483647)'],
               ['ck_a_check3', 'CHECK (a IS NOT NULL)'],
               ['ck_a_check4', 'CHECK (a <> 1)'],
               ['ck_a_check5', "CHECK (a >= '-1'::integer AND a <= 1)"],
               ['ck_a_check6', 'CHECK (a = ANY (ARRAY[1, 2]))'],
               ['ck_a_check7', 'CHECK ((a + 1) > 2)'],
               ['ck_b_check', "CHECK (b > '3000000000'::bigint)"],
               ['ck_b_check1', "CHECK (b > '-3000000000'::bigint)"],
               ['ck_check', 'CHECK (a > 0 AND b > 0)'],
               ['ck_check1', 'CHECK (a > 0 OR b > 0)'],
               ['ck_check2', 'CHECK (a > 0 AND (b > 0 OR s > 0))'],
               ['ck_check3', 'CHECK (a > 0 AND b > 0 OR s > 0)'],
               ['ck_check4', 'CHECK (a > 0 AND b > 0 AND s > 0)'],
               ['ck_check5', 'CHECK (a > 0 OR b > 0 OR s > 0)'],
               ['ck_check6', 'CHECK (NOT (a > 0 AND b > 0))'],
               ['ck_check7', 'CHECK (t IS NULL OR a > 1)'],
               ['ck_check8', 'CHECK (a < b)'],
               ['ck_check9', 'CHECK (t = u)'],
               ['ck_f_check', 'CHECK (f)'],
               ['ck_f_check1', 'CHECK (f = true)'],
               ['ck_f_check2', 'CHECK (NOT f)'],
               ['ck_s_check', "CHECK (s >= '-1'::integer AND s <= 9)"],
               ['ck_t_check', "CHECK (t <> ''::text)"],
               ['ck_t_check1', "CHECK (t ~ '^a.*$'::text)"],
               ['ck_t_check2', "CHECK (t !~ 'x'::text)"],
               ['ck_t_check3', 'CHECK (length(t) > 2)'],
               ['ck_t_check4', "CHECK (t ~* 'Q'::text)"],
               ['ck_t_check5', "CHECK (t ~~ 'a%'::text)"],
               ['ck_t_check6', "CHECK (t = 'it''s'::text)"]],
 'checks ck2': [['ck2_a_check', "CHECK (a = ANY (ARRAY['-1'::integer, 2]))"],
                ['ck2_a_check1', 'CHECK (a <> ALL (ARRAY[3, 4]))'],
                ['ck2_a_check2', 'CHECK ((a % 2) = 0)'],
                ['ck2_a_check3', 'CHECK ((a / 2) >= 1)'],
                ['ck2_b_check', 'CHECK ((b * 2) > 10)'],
                ['ck2_check', 'CHECK (a > 0 AND NOT b > 0)'],
                ['ck2_check1', 'CHECK (a > 0 OR NOT b > 0)'],
                ['ck2_check2', 'CHECK (f IS NOT NULL AND a > 0)'],
                ['ck2_check3', "CHECK (b > 0 AND s < 3 AND a <> 4 OR t = 'k'::text)"],
                ['ck2_check4', 'CHECK (a >= s)'],
                ['ck2_f_check', 'CHECK (f = false)'],
                ['ck2_s_check', 'CHECK ((s - 1) < 5)'],
                ['ck2_s_check1', 'CHECK (s = ANY (ARRAY[1, 2]))'],
                ['ck2_t_check', "CHECK (t = ANY (ARRAY['x'::text, 'y'::text]))"],
                ['ck2_t_check1', "CHECK (t !~~ 'z%'::text)"],
                ['ck2_t_check2', "CHECK (t ~~* 'q%'::text)"],
                ['ck2_t_check3', "CHECK (NOT t ~~* 'q%'::text)"],
                ['ck2_t_check4', 'CHECK (length(t) >= 1 AND length(t) <= 5)']],
 'checks ck3': [['ck3_a_check', 'CHECK (NOT a IS NULL)'],
                ['ck3_a_check1', "CHECK ((a + '-3'::integer) > 0)"],
                ['ck3_a_check2', 'CHECK (5 < a)'],
                ['ck3_a_check3', "CHECK (a = '2147483648'::bigint)"],
                ['ck3_a_check4', 'CHECK (a > 0 AND NOT a IS NOT NULL)'],
                ['ck3_a_check5', "CHECK ('-1'::integer < a)"],
                ['ck3_a_check6', 'CHECK ((a - 1) <> (a * 2))'],
                ['ck3_b_check', 'CHECK (b = 5)'],
                ['ck3_f_check', 'CHECK (NOT (NOT f))'],
                ['ck3_f_check1', 'CHECK (NOT f OR f)'],
                ['ck3_s_check', "CHECK (s = ANY (ARRAY['-5'::integer, 3]))"],
                ['ck3_s_check1', "CHECK (s <> '-2'::integer)"],
                ['ck3_t_check', 'CHECK (NOT t IS NOT NULL)'],
                ['ck3_t_check1', "CHECK (t < 'm'::text)"],
                ['ck3_t_check2', "CHECK ('m'::text > t)"],
                ['ck3_t_check3', "CHECK (t <> ALL (ARRAY['p'::text, 'q''r'::text]))"]],
 'checks ck4': [['ck4_check', 'CHECK (f = g)'],
                ['ck4_check1', 'CHECK (f <> g)'],
                ['ck4_f_check', 'CHECK (f <> true)'],
                ['ck4_f_check1', 'CHECK (f < true)'],
                ['ck4_f_check2', 'CHECK (f >= false)'],
                ['ck4_t_check', "CHECK (t !~~* 'z%'::text)"]],
 'checks depot': [['depot_qty_check', 'CHECK (qty >= 0)']],
 'checks leaf': [['leaf_w_check', "CHECK (w >= '-1'::integer AND w <= 9)"]],
 'indexes bolt': [['bolt_pkey',
                   't',
                   't',
                   'f',
                   't',
                   'CREATE UNIQUE INDEX bolt_pkey ON bolt USING btree (id)',
                   'PRIMARY KEY (id)',
                   'p',
                   'f',
                   'f',
                   'f',
                   '0']],
 'indexes ck': [['ck_pkey', 't', 't', 'f', 't', 'CREATE UNIQUE INDEX ck_pkey ON ck USING btree (id)', 'PRIMARY KEY (id)', 'p', 'f', 'f', 'f', '0']],
 'indexes ck2': [['ck2_pkey',
                  't',
                  't',
                  'f',
                  't',
                  'CREATE UNIQUE INDEX ck2_pkey ON ck2 USING btree (id)',
                  'PRIMARY KEY (id)',
                  'p',
                  'f',
                  'f',
                  'f',
                  '0']],
 'indexes ck3': [['ck3_pkey',
                  't',
                  't',
                  'f',
                  't',
                  'CREATE UNIQUE INDEX ck3_pkey ON ck3 USING btree (id)',
                  'PRIMARY KEY (id)',
                  'p',
                  'f',
                  'f',
                  'f',
                  '0']],
 'indexes ck4': [['ck4_pkey',
                  't',
                  't',
                  'f',
                  't',
                  'CREATE UNIQUE INDEX ck4_pkey ON ck4 USING btree (id)',
                  'PRIMARY KEY (id)',
                  'p',
                  'f',
                  'f',
                  'f',
                  '0']],
 'indexes crate': [['crate_pkey',
                    't',
                    't',
                    'f',
                    't',
                    'CREATE UNIQUE INDEX crate_pkey ON crate USING btree (id)',
                    'PRIMARY KEY (id)',
                    'p',
                    'f',
                    'f',
                    'f',
                    '0'],
                   ['crate_note_idx',
                    'f',
                    'f',
                    'f',
                    't',
                    'CREATE INDEX crate_note_idx ON crate USING btree (note)',
                    None,
                    None,
                    None,
                    None,
                    'f',
                    '0']],
 'indexes depot': [['depot_pkey',
                    't',
                    't',
                    'f',
                    't',
                    'CREATE UNIQUE INDEX depot_pkey ON depot USING btree (id)',
                    'PRIMARY KEY (id)',
                    'p',
                    'f',
                    'f',
                    'f',
                    '0'],
                   ['depot_code_key',
                    'f',
                    't',
                    'f',
                    't',
                    'CREATE UNIQUE INDEX depot_code_key ON depot USING btree (code)',
                    'UNIQUE (code)',
                    'u',
                    'f',
                    'f',
                    'f',
                    '0'],
                   ['depot_label_idx',
                    'f',
                    'f',
                    'f',
                    't',
                    'CREATE INDEX depot_label_idx ON depot USING btree (label)',
                    None,
                    None,
                    None,
                    None,
                    'f',
                    '0']],
 'indexes hub': [['hub_pkey',
                  't',
                  't',
                  'f',
                  't',
                  'CREATE UNIQUE INDEX hub_pkey ON hub USING btree (id)',
                  'PRIMARY KEY (id)',
                  'p',
                  'f',
                  'f',
                  'f',
                  '0']],
 'indexes leaf': [['leaf_pkey',
                   't',
                   't',
                   'f',
                   't',
                   'CREATE UNIQUE INDEX leaf_pkey ON leaf USING btree (id)',
                   'PRIMARY KEY (id)',
                   'p',
                   'f',
                   'f',
                   'f',
                   '0']],
 'indexes node': [['node_pkey',
                   't',
                   't',
                   'f',
                   't',
                   'CREATE UNIQUE INDEX node_pkey ON node USING btree (id)',
                   'PRIMARY KEY (id)',
                   'p',
                   'f',
                   'f',
                   'f',
                   '0'],
                  ['NodeIdx', 'f', 'f', 'f', 't', 'CREATE INDEX "NodeIdx" ON node USING btree ("Odd")', None, None, None, None, 'f', '0'],
                  ['node_flag_part',
                   'f',
                   'f',
                   'f',
                   't',
                   'CREATE INDEX node_flag_part ON node USING btree (n) WHERE flag',
                   None,
                   None,
                   None,
                   None,
                   'f',
                   '0'],
                  ['node_n_uq', 'f', 't', 'f', 't', 'CREATE UNIQUE INDEX node_n_uq ON node USING btree (n, id)', None, None, None, None, 'f', '0'],
                  ['node_select_idx',
                   'f',
                   'f',
                   'f',
                   't',
                   'CREATE INDEX node_select_idx ON node USING btree ("select")',
                   None,
                   None,
                   None,
                   None,
                   'f',
                   '0']],
 'referenced by depot': [['crate_depot_id_fkey', 'crate', 'FOREIGN KEY (depot_id) REFERENCES depot(id)']],
 'referenced by hub': [['node_up_fkey', 'node', 'FOREIGN KEY (up) REFERENCES hub(id) ON DELETE SET NULL']],
 'referenced by node': [['bolt_node_id_fkey', 'bolt', 'FOREIGN KEY (node_id) REFERENCES node(id)'],
                        ['leaf_node_id_fkey', 'leaf', 'FOREIGN KEY (node_id) REFERENCES node(id) ON DELETE CASCADE'],
                        ['leaf_other_fkey', 'leaf', 'FOREIGN KEY (other) REFERENCES node(id)']],
 'references bolt': [['t', 'bolt_node_id_fkey', 'FOREIGN KEY (node_id) REFERENCES node(id)', 'bolt']],
 'references crate': [['t', 'crate_depot_id_fkey', 'FOREIGN KEY (depot_id) REFERENCES depot(id)', 'crate']],
 'references leaf': [['t', 'leaf_node_id_fkey', 'FOREIGN KEY (node_id) REFERENCES node(id) ON DELETE CASCADE', 'leaf'],
                     ['t', 'leaf_other_fkey', 'FOREIGN KEY (other) REFERENCES node(id)', 'leaf']],
 'references node': [['t', 'node_up_fkey', 'FOREIGN KEY (up) REFERENCES hub(id) ON DELETE SET NULL', 'node']]}
