"""psql's `\\di`, `\\du` and `\\df` (docs/m3-engine.md 6ek): each run in psql's own text (tests/clients/psql.sql) on the engine and on PostgreSQL,
in scenes of their own, and what is refused on purpose beside PostgreSQL's answer. Run from tests/engine_pgcat.py (`ENGINE_CHECK_ONLY=pgcat`).

PostgreSQL 16's answers are recorded below (`RECORDED`): on 16 the live answer must be the recorded one, on another major the engine is held to it and
the server is not asked. `\\du`'s live answer is read for the role `postgres` alone: the cluster the gate runs on may hold the roles of other tests.
Every table here is this repository's own invention.
"""
import os
import tempfile

import engine_pgcat
import engine_pgdesc

LONG = "a_table_whose_name_is_sixty_three_bytes_long_so_its_key_is_cut_"

# (scene, tables, commands): each command's statement answered as PostgreSQL 16 answers it after the tables are made. `depot` has a key, a unique
# column, a partial index and a unique index of two columns; `"Mixed"` a quoted name and a quoted index; `spool` a `bigserial` (a sequence, no index of
# its own); the long table a key whose name PostgreSQL cuts; `gone` is dropped with its index.
SCENES = [
    ("tables", ["create table depot (id integer primary key, code text not null unique, n integer, flag boolean)",
                "create index depot_part on depot (n) where flag",
                "create unique index depot_n_uq on depot (n, id)",
                "create table \"Mixed\" (id integer primary key, v text)",
                "create index \"Big\" on \"Mixed\" (v)",
                "create table spool (id bigserial primary key, label text)",
                "create table %s (id integer primary key)" % LONG],
     ["\\di", "\\du", "\\df"]),
    ("none", [], ["\\di", "\\du", "\\df"]),
    ("dropped", ["create table gone (id integer primary key, n integer)", "create index gone_n on gone (n)",
                 "create table kept (id integer primary key, n integer)", "create index kept_n on kept (n)", "drop table gone"],
     ["\\di"]),
    ("one", ["create table solo (id integer primary key)"], ["\\di", "\\df"]),
    # a temporary table, which the engine makes only `as` a query and gives no key or index: none of its in PostgreSQL's `pg_temp_N` either
    ("temporary", ["create table t1 (id integer primary key)", "create temp table held as select 1 as a"], ["\\di"]),
]

# (label, tables, command, tag): refused on purpose, PostgreSQL 16 answering each. A temporary table named as an index hides it from PostgreSQL's
# `pg_table_is_visible` (its schema is first in the search path); an index
# `pg_x` may be hidden by `pg_catalog`'s; an index named as a later table's key makes PostgreSQL name the key `mug_pkey1`; two checks named alike
# (PostgreSQL numbers the second); a table `pg_t`.
REFUSED = [
    ("a temporary table named as an index", ["create table t1 (id integer primary key)", "create temp table t1_pkey as select 1 as a"], "\\di",
     "catalog-temporary"),
    ("an index pg_", ["create table t2 (id integer primary key, n integer)", "create index pg_x on t2 (n)"], "\\di", "catalog-system"),
    ("an index named as a key", ["create table cup (id integer primary key, n integer)", "create index mug_pkey on cup (n)",
                                 "create table mug (id integer primary key)"], "\\di", "catalog-system"),
    ("two checks of one name", ["create table ab (id integer primary key, c_d integer check (c_d > 0))",
                                "create table ab_c (id integer primary key, d integer check (d > 0))"], "\\di", "catalog-system"),
    ("a table pg_", ["create table pg_t (id integer primary key)"], "\\di", "catalog-system"),
]


# (label, command, how psql's text is changed, tag): psql's statement otherwise, as psql 16 does not send it, refused on purpose as the statement it
# then is; PostgreSQL 16 answering each.
ODD = [
    ("\\di and more", "\\di", lambda s: s + " LIMIT 1", "catalog-relation"),
    ("\\du otherwise", "\\du", lambda s: s.replace("ORDER BY 1", "ORDER BY 1 DESC"), "catalog-relation"),
    ("\\df otherwise", "\\df", lambda s: s.replace("ORDER BY 1, 2, 4", "ORDER BY 1, 2"), "catalog-relation"),
]


def stmt(cmd):
    (s,) = engine_pgcat.psql(cmd)
    return s


def live16(ec, tables, stmts):
    """PostgreSQL's answers to `stmts` in a database of its own holding `tables`."""
    db = ec.DB + "_pglists"
    pg = engine_pgcat.fresh(ec, db)
    for t in tables:
        r = engine_pgdesc.theirs(pg, t)
        if r[0] != "ok":
            raise SystemExit("engine_check: 6ek: PostgreSQL: %s: %s" % (t, r[0]))
    out = [engine_pgdesc.theirs(pg, s) for s in stmts]
    pg.query("rollback")
    pg.s.close()
    ec.admin("drop database if exists %s with (force)" % db)
    return out


def own(cmd, a):
    """PostgreSQL's live answer as this test reads it: `\\du`'s row of `postgres` alone."""
    if cmd != "\\du" or a[0] != "ok":
        return a
    return (a[0], a[1], a[2], [r for r in a[3] if r[0] == "postgres"])


def engine_run(ec, tables, stmts):
    """The engine's answers to `stmts` after `tables`, under a log (the server keeps one): the log's line before the first answer set aside."""
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "lists.db"), ["!log " + bytes(range(32)).hex()] + tables + stmts)
    return [engine_pgdesc.answer([x for x in a if not x.startswith("L ")]) for a in eng[len(tables):]]


def pglists(ec):
    """The scenes and the refusals: the engine's answers held to PostgreSQL 16's. How many disagreements."""
    fails = answered = refused = 0
    on16 = ec.PGMAJOR[0] == 16
    for name, tables, cmds in SCENES:
        stmts = [stmt(c) for c in cmds]
        eng = engine_run(ec, tables, stmts)
        live = live16(ec, tables, stmts) if on16 else None
        for i, c in enumerate(cmds):
            label = "%s %s" % (name, c)
            rec = ("ok",) + RECORDED[label]
            if on16 and own(c, live[i]) != rec:
                fails += 1
                print("FAIL 6ek %s: PostgreSQL 16 answers %r, the answer recorded for it is %r" % (label, live[i], rec))
            if eng[i] != rec:
                fails += 1
                print("FAIL 6ek %s: the engine says %r\n     PostgreSQL 16: %r" % (label, eng[i], rec))
            answered += 1
    for label, tables, cmd, tag in REFUSED:
        eng = engine_run(ec, tables, [stmt(cmd)])
        refused += 1
        if eng[0][0] != "refused " + tag:
            fails += 1
            print("FAIL 6ek %s: the engine says %s, expected refused %s" % (label, eng[0][0], tag))
        if on16:
            live = live16(ec, tables, [stmt(cmd)])
            if live[0][0] != "ok":
                fails += 1
                print("FAIL 6ek %s: PostgreSQL 16 says %r, expected an answer" % (label, live[0]))
    for label, cmd, how, tag in ODD:
        s = how(stmt(cmd))
        eng = engine_run(ec, ["create table odd (id integer primary key)"], [s])
        refused += 1
        if eng[0][0] != "refused " + tag:
            fails += 1
            print("FAIL 6ek %s: the engine says %s, expected refused %s" % (label, eng[0][0], tag))
        if on16 and live16(ec, ["create table odd (id integer primary key)"], [s])[0][0] != "ok":
            fails += 1
            print("FAIL 6ek %s: PostgreSQL 16 does not answer it" % label)
    print("engine_check: 6ek: %d statements of psql's \\di, \\du and \\df answered as PostgreSQL 16 answers them (%s), %d refused on purpose with "
          "their tags" % (answered, "live" if on16 else "recorded answers", refused))
    return fails


DI = (["Schema", "Name", "Type", "Owner", "Table"], [19, 19, 25, 19, 19])
DU = (["rolname", "rolsuper", "rolinherit", "rolcreaterole", "rolcreatedb", "rolcanlogin", "rolconnlimit", "rolvaliduntil", "rolreplication",
       "rolbypassrls"], [19, 16, 16, 16, 16, 16, 23, 1184, 16, 16])
DF = (["Schema", "Name", "Result data type", "Argument data types", "Type"], [19, 19, 25, 25, 25])
ROLE = [["postgres", "t", "t", "t", "t", "t", "-1", None, "t", "t"]]

# PostgreSQL 16.15's answers (database UTF8, collation C, from template0; a cluster made by `initdb -U postgres`), recorded by this file's statements
# on 16 (`ENGINE_CHECK_ONLY=pgcat`, which on 16 fails where the live answer is another): names, types, rows.
RECORDED = {
    "tables \\di": DI + ([["public", "Big", "index", "postgres", "Mixed"],
                          ["public", "Mixed_pkey", "index", "postgres", "Mixed"],
                          ["public", LONG[:58] + "_pkey", "index", "postgres", LONG],
                          ["public", "depot_code_key", "index", "postgres", "depot"],
                          ["public", "depot_n_uq", "index", "postgres", "depot"],
                          ["public", "depot_part", "index", "postgres", "depot"],
                          ["public", "depot_pkey", "index", "postgres", "depot"],
                          ["public", "spool_pkey", "index", "postgres", "spool"]],),
    "tables \\du": DU + (ROLE,),
    "tables \\df": DF + ([],),
    "none \\di": DI + ([],),
    "none \\du": DU + (ROLE,),
    "none \\df": DF + ([],),
    "dropped \\di": DI + ([["public", "kept_n", "index", "postgres", "kept"],
                           ["public", "kept_pkey", "index", "postgres", "kept"]],),
    "one \\di": DI + ([["public", "solo_pkey", "index", "postgres", "solo"]],),
    "one \\df": DF + ([],),
    "temporary \\di": DI + ([["public", "t1_pkey", "index", "postgres", "t1"]],),
}
