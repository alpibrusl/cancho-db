"""psql's `\\dv`, `\\ds`, `\\dT` and `\\dx`, their `+` forms and patterns (docs/m3-engine.md 6ep): each command run in psql 16's own text
(tests/clients/psql.sql) on the engine and on PostgreSQL over the tables it was recorded over, a pattern psql writes otherwise made from the recorded text
by its pattern alone, and what is refused on purpose beside PostgreSQL's answer. Run from tests/engine_pgcat.py (`ENGINE_CHECK_ONLY=pgcat`).

PostgreSQL 16's answers are recorded below (`RECORDED`): on 16 the live answer must be the recorded one, on another major the engine is held to it and
the server is not asked. `plpgsql`'s oid is read on each side for itself: `\\dx+`'s second statement names, on PostgreSQL's side, the oid its first answered
there, and the engine's first must answer 13608 (6ep 3); in an answer it is written `OID:plpgsql`. Every table here is this repository's own invention.
"""
import os
import tempfile

import engine_pgcat
import engine_pgdesc


def tables():
    """The tables of tests/engine_pgcat.py: two tables, a `bigserial`, an identity, a sequence and an index."""
    return [t[0] for t in engine_pgcat.TABLES]


TEMP = "create temp table held as select 1 as a"

# The oid psql's recording names `plpgsql` by, and the engine's.
REC_OID = "'13608'"
OID = 13608


def edit(call, *pairs, at=0):
    """psql's statement `at` of `call`, each pair (old, new) replaced in it: the old text must be there."""
    s = engine_pgcat.psql(call)[at]
    for old, new in pairs:
        if old not in s:
            raise SystemExit("engine_check: 6ep: psql's %s does not hold %s" % (call, old))
        s = s.replace(old, new)
    return s


def dt_pat(x):
    """`\\dT gad*`'s name condition, with X for `gad.*`."""
    return ("'^(gad.*)$'", x)


TYPE_NAME = (" AND (t.typname OPERATOR(pg_catalog.~) '^(gad.*)$' COLLATE pg_catalog.default OR pg_catalog.format_type(t.oid, NULL) "
             "OPERATOR(pg_catalog.~) '^(gad.*)$' COLLATE pg_catalog.default)")
TYPE_VISIBLE = " AND pg_catalog.pg_type_is_visible(t.oid)"
REL_NAME = " AND c.relname OPERATOR(pg_catalog.~) '^(gad.*)$' COLLATE pg_catalog.default"
REL_VISIBLE = " AND pg_catalog.pg_table_is_visible(c.oid)"


def schema(name):
    return " AND n.nspname OPERATOR(pg_catalog.~) '^(%s)$' COLLATE pg_catalog.default" % name


def ext_where(x):
    return (" ORDER BY 1", " WHERE e.extname OPERATOR(pg_catalog.~) '^(%s)$' COLLATE pg_catalog.default ORDER BY 1" % x)


# (label, statements): answered as PostgreSQL 16 answers them. psql's recorded commands, then its patterns otherwise, each as psql 16 writes it; `{oid}`
# is plpgsql's oid on each side.
def answered():
    return [(c, engine_pgcat.psql(c)) for c in [
        "\\dv", "\\ds", "\\dT", "\\dT+", "\\dx", "\\dx+", "\\dv gad*", "\\ds gad*", "\\dT gad*", "\\dT+ gad*", "\\dx plpgsql"]] + [
        ("\\ds part*", [edit("\\ds gad*", ("'^(gad.*)$'", "'^(part.*)$'"))]),
        ("\\ds *_seq", [edit("\\ds gad*", ("'^(gad.*)$'", "'^(.*_seq)$'"))]),
        ("\\ds public.*", [edit("\\ds gad*", (REL_NAME + REL_VISIBLE, schema("public")))]),
        ("\\dv nothing", [edit("\\dv gad*", ("'^(gad.*)$'", "'^(nothing)$'"))]),
        ("\\dT public.*", [edit("\\dT gad*", (TYPE_NAME + TYPE_VISIBLE, schema("public")))]),
        ("\\dT public.gad*", [edit("\\dT gad*", (TYPE_VISIBLE, schema("public")))]),
        ("\\dT *.gad*", [edit("\\dT gad*", (TYPE_VISIBLE, ""))]),
        ("\\dT information_schema.x*", [edit("\\dT gad*", ("'^(gad.*)$'", "'^(x.*)$'"), (TYPE_VISIBLE, schema("information_schema")))]),
        # (a domain of information_schema's by the name format_type prints, which is not visible)
        ("\\dT \"information_schema.yes_or_no\"", [edit("\\dT gad*", ("'^(gad.*)$'", "E'^(information_schema\\\\.yes_or_no)$'"))]),
        ("\\dT+ public.gad*", [edit("\\dT+ gad*", (TYPE_VISIBLE, schema("public")))]),
        ("\\dx pl*", [edit("\\dx plpgsql", ("'^(plpgsql)$'", "'^(pl.*)$'"))]),
        ("\\dx nothing", [edit("\\dx plpgsql", ("'^(plpgsql)$'", "'^(nothing)$'"))]),
        ("\\dx+ plpgsql", [edit("\\dx+", ext_where("plpgsql")), edit("\\dx+", at=1)]),
        ("\\dx+ nothing", [edit("\\dx+", ext_where("nothing"))]),
        ("\\dx+ of the oid 0", [edit("\\dx+", (REC_OID, "'0'"), at=1)]),
        ("\\dx+ of the oid 2^32 - 1", [edit("\\dx+", (REC_OID, "'4294967295'"), at=1)]),
        ("\\dx+ of the oid 1", [edit("\\dx+", (REC_OID, "'1'"), at=1)]),
        # (the oid in an escape string, written as a plain one before it is read: 6eu)
        ("\\dx+ of the oid in an E string", [edit("\\dx+", (REC_OID, "E'{oid}'"), at=1)]),
    ]


# The same, while the connection holds a temporary table: its row type is of a relation of kind `r`, which psql leaves out.
def answered_temp():
    return [(c, engine_pgcat.psql(c)) for c in ["\\dT", "\\dT gad*", "\\dx", "\\dx+"]]


# (label, statement, tag, PostgreSQL's answer): refused on purpose, PostgreSQL 16 answering each ("ok") or refusing it (its SQLSTATE). A size (6en 4); a
# pattern that reaches PostgreSQL's own views or types (6ep 1, 2); a pattern of another form; psql's text otherwise; an oid as PostgreSQL reads it
# otherwise than the engine (6ep 3).
def refused():
    return [
        ("\\dv+", engine_pgcat.psql("\\dv+")[0], "catalog-size", "ok"),
        ("\\ds+", engine_pgcat.psql("\\ds+")[0], "catalog-size", "ok"),
        ("\\dv *", edit("\\dv gad*", (REL_NAME, "")), "catalog-system", "ok"),
        ("\\dv pg_stat*", edit("\\dv gad*", ("'^(gad.*)$'", "'^(pg_stat.*)$'")), "catalog-system", "ok"),
        ("\\dv *.tables", edit("\\dv gad*", ("'^(gad.*)$'", "'^(tables)$'"), (REL_VISIBLE, "")), "catalog-system", "ok"),
        ("\\dT int*", edit("\\dT gad*", dt_pat("'^(int.*)$'")), "catalog-system", "ok"),
        ("\\dT *", edit("\\dT gad*", (TYPE_NAME, "")), "catalog-system", "ok"),
        ("\\dT pg_catalog.*", edit("\\dT gad*", (TYPE_NAME + TYPE_VISIBLE, schema("pg_catalog"))), "catalog-system", "ok"),
        ("\\dT \"timestamp with time zone\"", edit("\\dT gad*", dt_pat("'^(timestamp with time zone)$'")), "catalog-system", "ok"),
        ("\\dT *.card*", edit("\\dT gad*", dt_pat("'^(card.*)$'"), (TYPE_VISIBLE, "")), "catalog-system", "ok"),
        ("\\dT information_schema.s*", edit("\\dT gad*", dt_pat("'^(s.*)$'"), (TYPE_VISIBLE, schema("information_schema"))), "catalog-system", "ok"),
        ("\\dT *.\"information_schema.yes_or_no\"", edit("\\dT gad*", dt_pat("E'^(information_schema\\\\.yes_or_no)$'"), (TYPE_VISIBLE, "")),
         "catalog-system", "ok"),
        ("\\dT+ int*", edit("\\dT+ gad*", dt_pat("'^(int.*)$'")), "catalog-system", "ok"),
        ("\\dT gad|wid", edit("\\dT gad*", dt_pat("'^(gad|wid)$'")), "catalog-pattern", "ok"),
        ("\\dx pl+", edit("\\dx plpgsql", ("'^(plpgsql)$'", "'^(pl+)$'")), "catalog-pattern", "ok"),
        # (psql's text otherwise, as psql 16 does not send it: two patterns in `\\dT`'s one condition, `\\dx` limited)
        ("\\dT of two patterns", edit("\\dT gad*", ("OPERATOR(pg_catalog.~) '^(gad.*)$' COLLATE pg_catalog.default)",
                                                     "OPERATOR(pg_catalog.~) '^(wid.*)$' COLLATE pg_catalog.default)")), "catalog-relation", "ok"),
        ("\\dx and more", engine_pgcat.psql("\\dx")[0] + " LIMIT 1", "catalog-relation", "ok"),
        ("\\dx+ of a blank and the oid", edit("\\dx+", (REC_OID, "' {oid}'"), at=1), "catalog-oid", "ok"),
        ("\\dx+ of the oid in hex", edit("\\dx+", (REC_OID, "'{hex}'"), at=1), "catalog-oid", "ok"),
        ("\\dx+ of the oid 010", edit("\\dx+", (REC_OID, "'010'"), at=1), "catalog-oid", "ok"),
        ("\\dx+ of no oid", edit("\\dx+", (REC_OID, "'abc'"), at=1), "catalog-oid", "22P02"),
        ("\\dx+ of the oid 2^32", edit("\\dx+", (REC_OID, "'4294967296'"), at=1), "catalog-oid", "22003"),
        ("\\dx+ of the oid ''", edit("\\dx+", (REC_OID, "''"), at=1), "catalog-oid", "22P02"),
        ("\\dx+ of the oid 2^64 + 13608", edit("\\dx+", (REC_OID, "'18446744073709565224'"), at=1), "catalog-oid", "22003"),
        # (psql's text otherwise: a schema's condition or a visibility in `\dx`, which psql does not write; `\dT`'s second comparison of another
        # function or collation)
        ("\\dx with a schema", edit("\\dx plpgsql", (" ORDER BY 1", schema("pg_catalog") + " ORDER BY 1")), "catalog-relation", "ok"),
        ("\\dx with a visibility", edit("\\dx plpgsql", (" ORDER BY 1", " AND pg_catalog.pg_function_is_visible(p.oid) ORDER BY 1")),
         "catalog-relation", "42P01"),
        ("\\dT of another typmod", edit("\\dT gad*", (" OR pg_catalog.format_type(t.oid, NULL)", " OR pg_catalog.format_type(t.oid, (-1))")),
         "catalog-relation", "ok"),
        ("\\dT in another collation", edit("\\dT gad*", ("COLLATE pg_catalog.default)", "COLLATE pg_catalog.\"POSIX\")")), "catalog-relation", "ok"),
    ]


# The same, while the connection holds a temporary table (6ee 5).
def refused_temp():
    return [("\\dv with a temporary table", engine_pgcat.psql("\\dv")[0], "catalog-temporary", "ok"),
            ("\\ds with a temporary table", engine_pgcat.psql("\\ds")[0], "catalog-temporary", "ok"),
            ("\\ds gad* with a temporary table", engine_pgcat.psql("\\ds gad*")[0], "catalog-temporary", "ok")]


def with_oid(s, oid):
    """`s` naming plpgsql's oid `oid`: `{oid}` and `{hex}` in it, and the recording's `'13608'`."""
    return s.replace(REC_OID, "'%d'" % oid).replace("{oid}", str(oid)).replace("{hex}", "0x%x" % oid)


def engine_run(ec, stmts, temp):
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "more.db"), tables() + ([TEMP] if temp else []) + [with_oid(s, OID) for s in stmts])
    return [engine_pgdesc.answer(a) for a in eng[len(tables()) + (1 if temp else 0):]]


def live16(ec, plain, temp):
    """PostgreSQL's answers to the statements `plain`, then (in a connection of its own holding a temporary table) to `temp`, in a database of its own
    holding the tables, as the engine's."""
    db = ec.DB + "_pgmore"
    pg = engine_pgcat.fresh(ec, db)
    for t in tables():
        r = engine_pgdesc.theirs(pg, t)
        if r[0] != "ok":
            raise SystemExit("engine_check: 6ep: PostgreSQL: %s: %s" % (t, r[0]))
    a = engine_pgdesc.theirs(pg, "select oid from pg_catalog.pg_extension where extname = 'plpgsql'")
    oid = int(a[3][0][0])
    out = []
    for stmts, temporary in ((plain, False), (temp, True)):
        if temporary:
            pg.s.close()
            pg = ec.Pg(db)
            engine_pgdesc.theirs(pg, TEMP)
        got = []
        for s in stmts:
            got.append(engine_pgdesc.theirs(pg, with_oid(s, oid)))
        out.append(got)
    pg.s.close()
    ec.admin("drop database if exists %s with (force)" % db)
    return out[0], out[1], oid


def read(a, oid):
    """An answer as this test reads it: plpgsql's oid `oid` written `OID:plpgsql`."""
    if a[0] != "ok" or a[1] != ["extname", "oid"]:
        return a
    return (a[0], a[1], a[2], [[r[0], "OID:plpgsql" if r[1] == str(oid) else r[1]] for r in a[3]])


def pgmore(ec):
    """The answers held to PostgreSQL 16's, and the refusals. How many disagreements."""
    fails = n = 0
    A, AT, R, RT = answered(), answered_temp(), refused(), refused_temp()
    on16 = ec.PGMAJOR[0] == 16
    plain = [s for _, st in A for s in st] + [x[1] for x in R]
    temp = [s for _, st in AT for s in st] + [x[1] for x in RT]
    eng = engine_run(ec, plain, False)
    eng_t = engine_run(ec, temp, True)
    if on16:
        live, live_t, oid = live16(ec, plain, temp)
    at = 0
    for groups, mine_all, theirs_all, tag in ((A, eng, live if on16 else None, ""), (AT, eng_t, live_t if on16 else None, " (temporary)")):
        at = 0
        for label, st in groups:
            for j in range(len(st)):
                key = "%s%s %d" % (label, tag, j)
                mine = read(mine_all[at], OID)
                rec = RECORDED.get(key)
                if on16:
                    theirs = read(theirs_all[at], oid)
                    if theirs != rec:
                        fails += 1
                        print("FAIL 6ep %s: PostgreSQL 16 answers %r, the answer recorded for it is %r" % (key, theirs, rec))
                if mine != rec:
                    fails += 1
                    print("FAIL 6ep %s: the engine says %r\n     PostgreSQL 16: %r" % (key, mine, rec))
                n += 1
                at += 1
    for refs, mine_all, theirs_all, base in ((R, eng, live if on16 else None, len(plain) - len(R)),
                                             (RT, eng_t, live_t if on16 else None, len(temp) - len(RT))):
        for i, (label, _, tag, want) in enumerate(refs):
            got = mine_all[base + i]
            if got[0] != "refused " + tag:
                fails += 1
                print("FAIL 6ep %s: the engine says %s, expected refused %s" % (label, got[0], tag))
            if on16:
                theirs = theirs_all[base + i][0]
                if theirs != (want if want == "ok" else "error " + want):
                    fails += 1
                    print("FAIL 6ep %s: PostgreSQL 16 says %r, expected %s" % (label, theirs, want))
    if on16 and os.environ.get("PGMORE_DUMP"):
        # (PostgreSQL 16's answers as this test reads them, written for RECORDED)
        import pprint
        rec, at = {}, 0
        for groups, theirs_all, tag in ((A, live, ""), (AT, live_t, " (temporary)")):
            at = 0
            for label, st in groups:
                for j in range(len(st)):
                    rec["%s%s %d" % (label, tag, j)] = read(theirs_all[at], oid)
                    at += 1
        with open(os.environ["PGMORE_DUMP"], "w") as f:
            f.write(pprint.pformat(rec, width=150))
    print("engine_check: 6ep: %d statements of psql's \\dv, \\ds, \\dT and \\dx answered as PostgreSQL 16 answers them (%s), %d refused on purpose with "
          "their tags" % (n, "live" if on16 else "recorded answers", len(R) + len(RT)))
    return fails


# PostgreSQL 16.15's answers (database UTF8, collation C, from template0; a cluster made by `initdb -U postgres`), as this test reads them, written by
# `PGMORE_DUMP=FILE` on 16 (`ENGINE_CHECK_ONLY=pgcat`, which on 16 fails where the live answer is another).
RECORDED = {'\\dT "information_schema.yes_or_no" 0': ('ok', ['Schema', 'Name', 'Description'], [19, 25, 25], []),
 '\\dT (temporary) 0': ('ok', ['Schema', 'Name', 'Description'], [19, 25, 25], []),
 '\\dT *.gad* 0': ('ok', ['Schema', 'Name', 'Description'], [19, 25, 25], []),
 '\\dT 0': ('ok', ['Schema', 'Name', 'Description'], [19, 25, 25], []),
 '\\dT gad* (temporary) 0': ('ok', ['Schema', 'Name', 'Description'], [19, 25, 25], []),
 '\\dT gad* 0': ('ok', ['Schema', 'Name', 'Description'], [19, 25, 25], []),
 '\\dT information_schema.x* 0': ('ok', ['Schema', 'Name', 'Description'], [19, 25, 25], []),
 '\\dT public.* 0': ('ok', ['Schema', 'Name', 'Description'], [19, 25, 25], []),
 '\\dT public.gad* 0': ('ok', ['Schema', 'Name', 'Description'], [19, 25, 25], []),
 '\\dT+ 0': ('ok',
             ['Schema', 'Name', 'Internal name', 'Size', 'Elements', 'Owner', 'Access privileges', 'Description'],
             [19, 25, 19, 25, 25, 19, 25, 25],
             []),
 '\\dT+ gad* 0': ('ok',
                  ['Schema', 'Name', 'Internal name', 'Size', 'Elements', 'Owner', 'Access privileges', 'Description'],
                  [19, 25, 19, 25, 25, 19, 25, 25],
                  []),
 '\\dT+ public.gad* 0': ('ok',
                         ['Schema', 'Name', 'Internal name', 'Size', 'Elements', 'Owner', 'Access privileges', 'Description'],
                         [19, 25, 19, 25, 25, 19, 25, 25],
                         []),
 '\\ds *_seq 0': ('ok',
                  ['Schema', 'Name', 'Type', 'Owner'],
                  [19, 19, 25, 19],
                  [['public', 'gadget_id_seq', 'sequence', 'postgres'], ['public', 'tally_id_seq', 'sequence', 'postgres']]),
 '\\ds 0': ('ok',
            ['Schema', 'Name', 'Type', 'Owner'],
            [19, 19, 25, 19],
            [['public', 'gadget_id_seq', 'sequence', 'postgres'],
             ['public', 'part_no', 'sequence', 'postgres'],
             ['public', 'tally_id_seq', 'sequence', 'postgres']]),
 '\\ds gad* 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], [['public', 'gadget_id_seq', 'sequence', 'postgres']]),
 '\\ds part* 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], [['public', 'part_no', 'sequence', 'postgres']]),
 '\\ds public.* 0': ('ok',
                     ['Schema', 'Name', 'Type', 'Owner'],
                     [19, 19, 25, 19],
                     [['public', 'gadget_id_seq', 'sequence', 'postgres'],
                      ['public', 'part_no', 'sequence', 'postgres'],
                      ['public', 'tally_id_seq', 'sequence', 'postgres']]),
 '\\dv 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], []),
 '\\dv gad* 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], []),
 '\\dv nothing 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], []),
 '\\dx (temporary) 0': ('ok',
                        ['Name', 'Version', 'Schema', 'Description'],
                        [19, 25, 19, 25],
                        [['plpgsql', '1.0', 'pg_catalog', 'PL/pgSQL procedural language']]),
 '\\dx 0': ('ok', ['Name', 'Version', 'Schema', 'Description'], [19, 25, 19, 25], [['plpgsql', '1.0', 'pg_catalog', 'PL/pgSQL procedural language']]),
 '\\dx nothing 0': ('ok', ['Name', 'Version', 'Schema', 'Description'], [19, 25, 19, 25], []),
 '\\dx pl* 0': ('ok',
                ['Name', 'Version', 'Schema', 'Description'],
                [19, 25, 19, 25],
                [['plpgsql', '1.0', 'pg_catalog', 'PL/pgSQL procedural language']]),
 '\\dx plpgsql 0': ('ok',
                    ['Name', 'Version', 'Schema', 'Description'],
                    [19, 25, 19, 25],
                    [['plpgsql', '1.0', 'pg_catalog', 'PL/pgSQL procedural language']]),
 '\\dx+ (temporary) 0': ('ok', ['extname', 'oid'], [19, 26], [['plpgsql', 'OID:plpgsql']]),
 '\\dx+ (temporary) 1': ('ok',
                         ['Object description'],
                         [25],
                         [['function plpgsql_call_handler()'],
                          ['function plpgsql_inline_handler(internal)'],
                          ['function plpgsql_validator(oid)'],
                          ['language plpgsql']]),
 '\\dx+ 0': ('ok', ['extname', 'oid'], [19, 26], [['plpgsql', 'OID:plpgsql']]),
 '\\dx+ 1': ('ok',
             ['Object description'],
             [25],
             [['function plpgsql_call_handler()'],
              ['function plpgsql_inline_handler(internal)'],
              ['function plpgsql_validator(oid)'],
              ['language plpgsql']]),
 '\\dx+ nothing 0': ('ok', ['extname', 'oid'], [19, 26], []),
 '\\dx+ of the oid 0 0': ('ok', ['Object description'], [25], []),
 '\\dx+ of the oid 1 0': ('ok', ['Object description'], [25], []),
 '\\dx+ of the oid 2^32 - 1 0': ('ok', ['Object description'], [25], []),
 '\\dx+ of the oid in an E string 0': ('ok',
                                      ['Object description'],
                                      [25],
                                      [['function plpgsql_call_handler()'],
                                       ['function plpgsql_inline_handler(internal)'],
                                       ['function plpgsql_validator(oid)'],
                                       ['language plpgsql']]),
 '\\dx+ plpgsql 0': ('ok', ['extname', 'oid'], [19, 26], [['plpgsql', 'OID:plpgsql']]),
 '\\dx+ plpgsql 1': ('ok',
                     ['Object description'],
                     [25],
                     [['function plpgsql_call_handler()'],
                      ['function plpgsql_inline_handler(internal)'],
                      ['function plpgsql_validator(oid)'],
                      ['language plpgsql']])}
