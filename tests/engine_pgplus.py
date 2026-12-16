"""psql's `+` forms and name patterns (docs/m3-engine.md 6en): each command run in psql 16's own text (tests/clients/psql.sql) on the engine and on
PostgreSQL over the tables it was recorded over, a pattern psql writes otherwise made from the recorded text by its pattern alone, and what is refused on
purpose beside PostgreSQL's answer. Run from tests/engine_pgcat.py (`ENGINE_CHECK_ONLY=pgcat`).

PostgreSQL 16's answers are recorded below (`RECORDED`): on 16 the live answer must be the recorded one, on another major the engine is held to it and
the server is not asked. A table's oid in an answer is written `OID:T`; a list of roles is read for PostgreSQL's own fifteen alone (the cluster the gate
runs on may hold the roles of other tests); `\\l`'s pattern names, on PostgreSQL's side, the database of its own the test makes, and its row is read as
the branch's (`main`). Every table here is this repository's own invention.
"""
import os
import tempfile

import engine_pgcat
import engine_pgdesc

# The tables of the recording (tests/engine_pgcat.py's first three), and one more: `widget_part` references `gadget`, has a unique column and an index.
TABLES = [
    "create table gadget (id bigserial primary key, name text not null, made timestamptz default now(), weight integer)",
    "create table widget_part (id integer primary key, gadget_id bigint references gadget(id), label text unique, active boolean not null default true)",
    "create index widget_part_gadget_idx on widget_part (gadget_id)",
    "create table gauge (id integer primary key, n integer)",
]

# The oid psql's recording names `gadget` by.
REC_OID = "'16386'"


def edit(call, *pairs):
    """psql's statements of `call`, each pair (old, new) replaced in them: the old text must be there."""
    out = []
    for s in engine_pgcat.psql(call):
        for old, new in pairs:
            if old in s:
                s = s.replace(old, new)
        out.append(s)
    joined = " ".join(engine_pgcat.psql(call))
    for old, _ in pairs:
        if old not in joined:
            raise SystemExit("engine_check: 6en: psql's %s does not hold %s" % (call, old))
    return out


# (label, statements): answered as PostgreSQL 16 answers them. psql's recorded commands, then its patterns otherwise, each as psql 16 writes it.
def answered():
    return [(c, engine_pgcat.psql(c)) for c in [
        "\\d+ gadget", "\\dn+", "\\du+", "\\dg", "\\dg+", "\\df+", "\\dt gad*", "\\dt public.wid*", "\\dt \"Gad\"*", "\\d gad?et", "\\di *_pkey",
        "\\di public.*", "\\df foo", "\\df public.*", "\\du post*", "\\du *", "\\dn pub*", "\\dn+ pub*", "\\l main"]] + [
        ("\\d+ widget_part", edit("\\d+ gadget", ("'^(gadget)$'", "'^(widget_part)$'"))),
        ("\\dt g*", edit("\\dt gad*", ("'^(gad.*)$'", "'^(g.*)$'"))),
        ("\\dt ga?ge", edit("\\dt gad*", ("'^(gad.*)$'", "'^(ga.ge)$'"))),
        ("\\dt nothing*", edit("\\dt gad*", ("'^(gad.*)$'", "'^(nothing.*)$'"))),
        ("\\dt *.gauge", edit("\\dt public.wid*", ("'^(wid.*)$'", "'^(gauge)$'"), (" AND n.nspname OPERATOR(pg_catalog.~) '^(public)$' COLLATE "
                                                                                   "pg_catalog.default", ""))),
        ("\\dt public.*", edit("\\dt public.wid*", (" AND c.relname OPERATOR(pg_catalog.~) '^(wid.*)$' COLLATE pg_catalog.default", ""))),
        ("\\dt pub?ic.g*", edit("\\dt public.wid*", ("'^(wid.*)$'", "'^(g.*)$'"), ("'^(public)$'", "'^(pub.ic)$'"))),
        ("\\dt information_schema.c*", edit("\\dt public.wid*", ("'^(wid.*)$'", "'^(c.*)$'"), ("'^(public)$'", "'^(information_schema)$'"))),
        ("\\dt x.y", edit("\\dt gad*", ("'^(gad.*)$'", "E'^(x\\\\.y)$'"))),
        ("\\dt a$b", edit("\\dt gad*", ("'^(gad.*)$'", "E'^(a\\\\$b)$'"))),
        ("\\di widget*", edit("\\di *_pkey", ("'^(.*_pkey)$'", "'^(widget.*)$'"))),
        ("\\di *.gadget*", edit("\\di *_pkey", ("'^(.*_pkey)$'", "'^(gadget.*)$'"), (" AND pg_catalog.pg_table_is_visible(c.oid)", ""))),
        ("\\df public.f?o", edit("\\df foo", ("'^(foo)$'", "'^(f.o)$'"), (" AND pg_catalog.pg_function_is_visible(p.oid)", " AND n.nspname "
                                                                             "OPERATOR(pg_catalog.~) '^(public)$' COLLATE pg_catalog.default"))),
        ("\\du pg_read*", edit("\\du post*", ("'^(post.*)$'", "'^(pg_read.*)$'"))),
        ("\\dn nothing", edit("\\dn pub*", ("'^(pub.*)$'", "'^(nothing)$'"), ("= 'pub*'", "= 'nothing'"))),
        ("\\dn *", edit("\\dn pub*", (" WHERE n.nspname OPERATOR(pg_catalog.~) '^(pub.*)$' COLLATE pg_catalog.default", ""), ("= 'pub*'", "= '*'"))),
        ("\\l nothing", edit("\\l main", ("'^(main)$'", "'^(nothing)$'"))),
        ("\\dn+ *", edit("\\dn+ pub*", (" WHERE n.nspname OPERATOR(pg_catalog.~) '^(pub.*)$' COLLATE pg_catalog.default", ""), ("= 'pub*'", "= '*'"))),
        ("\\di information_schema.*", edit("\\di public.*", ("'^(public)$'", "'^(information_schema)$'"))),
        # (a pattern holding a newline, which psql writes in an escape string: a name of one, written as a plain string before it is read, 6eu)
        ("\\df a\\n", edit("\\df foo", ("'^(foo)$'", "E'^(a\\n)$'"))),
        ("\\dt a\\n", edit("\\dt gad*", ("'^(gad.*)$'", "E'^(a\\n)$'"))),
        # (a function of information_schema's, which is not visible)
        ("\\df _pg_expandarray", edit("\\df foo", ("'^(foo)$'", "'^(_pg_expandarray)$'"))),
    ]


# (label, statement, tag): refused on purpose, PostgreSQL 16 answering each. A size (6en 4); a pattern that reaches PostgreSQL's own relations or
# functions (6en 3); a pattern psql writes that is not of the subset the engine reads (6en 1).
def refused():
    return [
        ("\\dt+", engine_pgcat.psql("\\dt+")[0], "catalog-size"),
        ("\\di+", engine_pgcat.psql("\\di+")[0], "catalog-size"),
        ("\\d+", engine_pgcat.psql("\\d+")[0], "catalog-size"),
        ("\\l+", engine_pgcat.psql("\\l+")[0], "catalog-size"),
        ("\\dt+ gad*", engine_pgcat.psql("\\dt+ gad*")[0], "catalog-size"),
        ("\\dt *", engine_pgcat.psql("\\dt *")[0], "catalog-system"),
        ("\\dt pg_c*", edit("\\dt gad*", ("'^(gad.*)$'", "'^(pg_c.*)$'"))[0], "catalog-system"),
        ("\\dt *.pg_class", edit("\\dt public.wid*", ("'^(wid.*)$'", "'^(pg_class)$'"), (" AND n.nspname OPERATOR(pg_catalog.~) '^(public)$' COLLATE "
                                                                                           "pg_catalog.default", ""))[0], "catalog-system"),
        ("\\dt *.columns", edit("\\dt public.wid*", ("'^(wid.*)$'", "'^(columns)$'"), ("WHERE c.relkind IN ('r','p','t','s','')", "WHERE c.relkind IN "
                            "('r','p','v','m','S','f','t','s','')"), (" AND n.nspname OPERATOR(pg_catalog.~) '^(public)$' COLLATE pg_catalog.default", ""))[0],
         "catalog-system"),
        ("\\dt pg_toast.pg*", edit("\\dt public.wid*", ("'^(wid.*)$'", "'^(pg.*)$'"), ("'^(public)$'", "'^(pg_toast)$'"))[0], "catalog-system"),
        ("\\di *.pg_toast*", edit("\\di *_pkey", ("'^(.*_pkey)$'", "'^(pg_toast.*)$'"), (" AND pg_catalog.pg_table_is_visible(c.oid)", ""))[0],
         "catalog-system"),
        ("\\di pg_class*", edit("\\di *_pkey", ("'^(.*_pkey)$'", "'^(pg_class.*)$'"))[0], "catalog-system"),
        ("\\df lower", edit("\\df foo", ("'^(foo)$'", "'^(lower)$'"))[0], "catalog-system"),
        ("\\df *_ident", edit("\\df foo", ("'^(foo)$'", "'^(.*_ident)$'"), (" AND pg_catalog.pg_function_is_visible(p.oid)", ""))[0], "catalog-system"),
        ("\\dt gad|wid", edit("\\dt gad*", ("'^(gad.*)$'", "'^(gad|wid)$'"))[0], "catalog-pattern"),
        ("\\dt [gw]*", edit("\\dt gad*", ("'^(gad.*)$'", "'^([gw].*)$'"))[0], "catalog-pattern"),
        ("\\di gad+", edit("\\di *_pkey", ("'^(.*_pkey)$'", "'^(gad+)$'"))[0], "catalog-pattern"),
        ("\\du p(o)*", edit("\\du post*", ("'^(post.*)$'", "'^(p(o).*)$'"))[0], "catalog-pattern"),
        ("\\dt a\\\\b", edit("\\dt gad*", ("'^(gad.*)$'", "E'^(a\\\\b)$'"))[0], "catalog-pattern"),
        # (psql's text otherwise, as psql 16 does not send it: no such list, so `pg_index` is read)
        ("\\di *_pkey in another collation", edit("\\di *_pkey", (" COLLATE pg_catalog.default", " COLLATE pg_catalog.\"POSIX\""))[0],
         "catalog-relation"),
        # (`obj_description` of a schema in another catalogue's name: what `\\dn+` does not write)
        ("obj_description of pg_class", "SELECT n.nspname, pg_catalog.obj_description(n.oid, 'pg_class') FROM pg_catalog.pg_namespace n ORDER BY 1",
         "catalog-function"),
        ("\\df *._pg_char*", edit("\\df foo", ("'^(foo)$'", "'^(_pg_char.*)$'"), (" AND pg_catalog.pg_function_is_visible(p.oid)", ""))[0],
         "catalog-system"),
    ]


# PostgreSQL's own roles (16): a list of roles is read for these alone.
ROLES = ["pg_checkpoint", "pg_create_subscription", "pg_database_owner", "pg_execute_server_program", "pg_monitor", "pg_read_all_data",
         "pg_read_all_settings", "pg_read_all_stats", "pg_read_server_files", "pg_signal_backend", "pg_stat_scan_tables", "pg_use_reserved_connections",
         "pg_write_all_data", "pg_write_server_files", "postgres"]


# The tables psql's `\\d` and `\\d+` describe: each group of statements names the table of its label (else `gadget`) where psql's recording names `gadget` by
# its oid.
DESCRIBED = ["gadget", "widget_part"]


def described(label):
    return "widget_part" if "widget_part" in label else "gadget"


def finds():
    return [engine_pgdesc.psql_three()[0].replace("{name}", t) for t in DESCRIBED]


def oids_of(answers):
    """The oid each table of DESCRIBED was found by."""
    out = {}
    for t, a in zip(DESCRIBED, answers):
        if a[0] != "ok" or len(a[3]) != 1:
            raise SystemExit("engine_check: 6en: the find of %s answers %r" % (t, a))
        out[t] = int(a[3][0][0])
    return out


def engine_run(ec, groups):
    """The engine's answers to each group of statements after the tables, under a log (the server keeps one), each `'16386'` the oid the engine gave the
    group's table; and those oids."""
    def run(st):
        with tempfile.TemporaryDirectory() as d:
            eng = ec.run_engine(os.path.join(d, "plus.db"), ["!log " + bytes(range(32)).hex()] + TABLES + st)
        return [engine_pgdesc.answer([x for x in a if not x.startswith("L ")]) for a in eng[len(TABLES):]]
    oids = oids_of(run(finds()))
    flat = [s.replace(REC_OID, "'%d'" % oids[described(label)]) for label, st in groups for s in st]
    got = run(flat)
    out, at = [], 0
    for _, st in groups:
        out.append(got[at:at + len(st)])
        at += len(st)
    return out, oids


def live16(ec, groups):
    """PostgreSQL's answers to each group of statements, in a database of its own holding the tables, as the engine's; the oids; the database's name."""
    db = ec.DB + "_pgplus"
    pg = engine_pgcat.fresh(ec, db)
    for t in TABLES:
        r = engine_pgdesc.theirs(pg, t)
        if r[0] != "ok":
            raise SystemExit("engine_check: 6en: PostgreSQL: %s: %s" % (t, r[0]))
    oids = oids_of([engine_pgdesc.theirs(pg, f) for f in finds()])
    out = []
    for label, stmts in groups:
        got = []
        for s in stmts:
            s = s.replace(REC_OID, "'%d'" % oids[described(label)]).replace("'^(main)$'", "'^(%s)$'" % db)
            got.append(engine_pgdesc.theirs(pg, s))
            if got[-1][0] != "ok":
                pg.query("rollback")
        out.append(got)
    pg.query("rollback")
    pg.s.close()
    ec.admin("drop database if exists %s with (force)" % db)
    return out, oids, db


def read(a, oids, db):
    """An answer as this test reads it: a described table's oid written `OID:T`, a list of roles kept to PostgreSQL's own, the test's database as
    `main`."""
    if a[0] != "ok":
        return a
    a = engine_pgdesc.placed(a, oids)
    rows = a[3]
    if a[1] and a[1][0] == "rolname":
        rows = [r for r in rows if r[0] in ROLES]
    if db is not None and a[1] and a[1][0] == "Name":
        rows = [["main"] + r[1:] if r[0] == db else r for r in rows]
    return (a[0], a[1], a[2], rows)


def pgplus(ec):
    """The answers held to PostgreSQL 16's, and the refusals. How many disagreements."""
    fails = n = 0
    A, R = answered(), refused()
    on16 = ec.PGMAJOR[0] == 16
    groups = A + [(label, [s]) for label, s, _ in R]
    eng, eoids = engine_run(ec, groups)
    live = live16(ec, groups) if on16 else None
    for gi, (label, st) in enumerate(A):
        for j in range(len(st)):
            key = "%s %d" % (label, j)
            mine = read(eng[gi][j], eoids, None)
            rec = RECORDED.get(key)
            if on16:
                theirs = read(live[0][gi][j], live[1], live[2])
                if theirs != rec:
                    fails += 1
                    print("FAIL 6en %s: PostgreSQL 16 answers %r, the answer recorded for it is %r" % (key, theirs, rec))
            if mine != rec:
                fails += 1
                print("FAIL 6en %s: the engine says %r\n     PostgreSQL 16: %r" % (key, mine, rec))
            n += 1
    for i, (label, _, tag) in enumerate(R):
        got = eng[len(A) + i][0]
        if got[0] != "refused " + tag:
            fails += 1
            print("FAIL 6en %s: the engine says %s, expected refused %s" % (label, got[0], tag))
        if on16 and live[0][len(A) + i][0][0] != "ok":
            fails += 1
            print("FAIL 6en %s: PostgreSQL 16 says %r, expected an answer" % (label, live[0][len(A) + i][0]))
    if on16 and os.environ.get("PGPLUS_DUMP"):
        # (PostgreSQL 16's answers as this test reads them, written for RECORDED)
        import pprint
        rec = {"%s %d" % (label, j): read(live[0][gi][j], live[1], live[2]) for gi, (label, st) in enumerate(A) for j in range(len(st))}
        with open(os.environ["PGPLUS_DUMP"], "w") as f:
            f.write(pprint.pformat(rec, width=150))
    print("engine_check: 6en: %d statements of psql's + forms and patterns answered as PostgreSQL 16 answers them (%s), %d refused on purpose with "
          "their tags" % (n, "live" if on16 else "recorded answers", len(R)))
    return fails


# PostgreSQL 16.15's answers (database UTF8, collation C, from template0; a cluster made by `initdb -U postgres`), as this test reads them, written by
# `PGPLUS_DUMP=FILE` on 16 (`ENGINE_CHECK_ONLY=pgcat`, which on 16 fails where the live answer is another).
RECORDED = {'\\d gad?et 0': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:gadget', 'public', 'gadget']]),
 '\\d gad?et 1': ('ok',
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
 '\\d gad?et 10': ('ok', ['oid'], [2205], []),
 '\\d gad?et 11': ('ok', ['oid', 'relkind', 'inhdetachpending', 'pg_get_expr'], [2205, 18, 16, 25], []),
 '\\d gad?et 2': ('ok',
                  ['attname', 'format_type', 'pg_get_expr', 'attnotnull', 'attcollation', 'attidentity', 'attgenerated'],
                  [19, 25, 25, 16, 19, 18, 18],
                  [['id', 'bigint', "nextval('gadget_id_seq'::regclass)", 't', None, '', ''],
                   ['name', 'text', None, 't', None, '', ''],
                   ['made', 'timestamp with time zone', 'now()', 'f', None, '', ''],
                   ['weight', 'integer', None, 'f', None, '', '']]),
 '\\d gad?et 3': ('ok',
                  ['relname',
                   'indisprimary',
                   'indisunique',
                   'indisclustered',
                   'indisvalid',
                   'pg_get_indexdef',
                   'pg_get_constraintdef',
                   'contype',
                   'condeferrable',
                   'condeferred',
                   'indisreplident',
                   'reltablespace'],
                  [19, 16, 16, 16, 16, 25, 25, 18, 16, 16, 16, 26],
                  [['gadget_pkey',
                    't',
                    't',
                    'f',
                    't',
                    'CREATE UNIQUE INDEX gadget_pkey ON gadget USING btree (id)',
                    'PRIMARY KEY (id)',
                    'p',
                    'f',
                    'f',
                    'f',
                    '0']]),
 '\\d gad?et 4': ('ok', ['sametable', 'conname', 'condef', 'ontable'], [16, 19, 25, 2205], []),
 '\\d gad?et 5': ('ok',
                  ['conname', 'ontable', 'condef'],
                  [19, 2205, 25],
                  [['widget_part_gadget_id_fkey', 'widget_part', 'FOREIGN KEY (gadget_id) REFERENCES gadget(id)']]),
 '\\d gad?et 6': ('ok', ['polname', 'polpermissive', 'array_to_string', 'pg_get_expr', 'pg_get_expr', 'cmd'], [19, 16, 25, 25, 25, 25], []),
 '\\d gad?et 7': ('ok',
                  ['oid', 'stxrelid', 'nsp', 'stxname', 'columns', 'ndist_enabled', 'deps_enabled', 'mcv_enabled', 'stxstattarget'],
                  [26, 2205, 25, 19, 25, 16, 16, 16, 23],
                  []),
 '\\d gad?et 8': ('ok', ['pubname', '?column?', '?column?'], [19, 25, 25], []),
 '\\d gad?et 9': ('ok', ['tgname', 'pg_get_triggerdef', 'tgenabled', 'tgisinternal', 'parent'], [19, 25, 18, 16, 2205], []),
 '\\d+ gadget 0': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:gadget', 'public', 'gadget']]),
 '\\d+ gadget 1': ('ok',
                   ['relchecks',
                    'relkind',
                    'relhasindex',
                    'relhasrules',
                    'relhastriggers',
                    'relrowsecurity',
                    'relforcerowsecurity',
                    'relhasoids',
                    'relispartition',
                    'array_to_string',
                    'reltablespace',
                    'reloftype',
                    'relpersistence',
                    'relreplident',
                    'amname'],
                   [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
                   [['0', 'r', 't', 'f', 't', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'd', 'heap']]),
 '\\d+ gadget 10': ('ok', ['oid'], [2205], []),
 '\\d+ gadget 11': ('ok', ['oid', 'relkind', 'inhdetachpending', 'pg_get_expr'], [2205, 18, 16, 25], []),
 '\\d+ gadget 2': ('ok',
                   ['attname',
                    'format_type',
                    'pg_get_expr',
                    'attnotnull',
                    'attcollation',
                    'attidentity',
                    'attgenerated',
                    'attstorage',
                    'attcompression',
                    'attstattarget',
                    'col_description'],
                   [19, 25, 25, 16, 19, 18, 18, 18, 18, 21, 25],
                   [['id', 'bigint', "nextval('gadget_id_seq'::regclass)", 't', None, '', '', 'p', '', None, None],
                    ['name', 'text', None, 't', None, '', '', 'x', '', None, None],
                    ['made', 'timestamp with time zone', 'now()', 'f', None, '', '', 'p', '', None, None],
                    ['weight', 'integer', None, 'f', None, '', '', 'p', '', None, None]]),
 '\\d+ gadget 3': ('ok',
                   ['relname',
                    'indisprimary',
                    'indisunique',
                    'indisclustered',
                    'indisvalid',
                    'pg_get_indexdef',
                    'pg_get_constraintdef',
                    'contype',
                    'condeferrable',
                    'condeferred',
                    'indisreplident',
                    'reltablespace'],
                   [19, 16, 16, 16, 16, 25, 25, 18, 16, 16, 16, 26],
                   [['gadget_pkey',
                     't',
                     't',
                     'f',
                     't',
                     'CREATE UNIQUE INDEX gadget_pkey ON gadget USING btree (id)',
                     'PRIMARY KEY (id)',
                     'p',
                     'f',
                     'f',
                     'f',
                     '0']]),
 '\\d+ gadget 4': ('ok', ['sametable', 'conname', 'condef', 'ontable'], [16, 19, 25, 2205], []),
 '\\d+ gadget 5': ('ok',
                   ['conname', 'ontable', 'condef'],
                   [19, 2205, 25],
                   [['widget_part_gadget_id_fkey', 'widget_part', 'FOREIGN KEY (gadget_id) REFERENCES gadget(id)']]),
 '\\d+ gadget 6': ('ok', ['polname', 'polpermissive', 'array_to_string', 'pg_get_expr', 'pg_get_expr', 'cmd'], [19, 16, 25, 25, 25, 25], []),
 '\\d+ gadget 7': ('ok',
                   ['oid', 'stxrelid', 'nsp', 'stxname', 'columns', 'ndist_enabled', 'deps_enabled', 'mcv_enabled', 'stxstattarget'],
                   [26, 2205, 25, 19, 25, 16, 16, 16, 23],
                   []),
 '\\d+ gadget 8': ('ok', ['pubname', '?column?', '?column?'], [19, 25, 25], []),
 '\\d+ gadget 9': ('ok', ['tgname', 'pg_get_triggerdef', 'tgenabled', 'tgisinternal', 'parent'], [19, 25, 18, 16, 2205], []),
 '\\d+ widget_part 0': ('ok', ['oid', 'nspname', 'relname'], [26, 19, 19], [['OID:widget_part', 'public', 'widget_part']]),
 '\\d+ widget_part 1': ('ok',
                        ['relchecks',
                         'relkind',
                         'relhasindex',
                         'relhasrules',
                         'relhastriggers',
                         'relrowsecurity',
                         'relforcerowsecurity',
                         'relhasoids',
                         'relispartition',
                         'array_to_string',
                         'reltablespace',
                         'reloftype',
                         'relpersistence',
                         'relreplident',
                         'amname'],
                        [21, 18, 16, 16, 16, 16, 16, 16, 16, 25, 26, 25, 18, 18, 19],
                        [['0', 'r', 't', 'f', 't', 'f', 'f', 'f', 'f', '', '0', '', 'p', 'd', 'heap']]),
 '\\d+ widget_part 10': ('ok', ['oid'], [2205], []),
 '\\d+ widget_part 11': ('ok', ['oid', 'relkind', 'inhdetachpending', 'pg_get_expr'], [2205, 18, 16, 25], []),
 '\\d+ widget_part 2': ('ok',
                        ['attname',
                         'format_type',
                         'pg_get_expr',
                         'attnotnull',
                         'attcollation',
                         'attidentity',
                         'attgenerated',
                         'attstorage',
                         'attcompression',
                         'attstattarget',
                         'col_description'],
                        [19, 25, 25, 16, 19, 18, 18, 18, 18, 21, 25],
                        [['id', 'integer', None, 't', None, '', '', 'p', '', None, None],
                         ['gadget_id', 'bigint', None, 'f', None, '', '', 'p', '', None, None],
                         ['label', 'text', None, 'f', None, '', '', 'x', '', None, None],
                         ['active', 'boolean', 'true', 't', None, '', '', 'p', '', None, None]]),
 '\\d+ widget_part 3': ('ok',
                        ['relname',
                         'indisprimary',
                         'indisunique',
                         'indisclustered',
                         'indisvalid',
                         'pg_get_indexdef',
                         'pg_get_constraintdef',
                         'contype',
                         'condeferrable',
                         'condeferred',
                         'indisreplident',
                         'reltablespace'],
                        [19, 16, 16, 16, 16, 25, 25, 18, 16, 16, 16, 26],
                        [['widget_part_pkey',
                          't',
                          't',
                          'f',
                          't',
                          'CREATE UNIQUE INDEX widget_part_pkey ON widget_part USING btree (id)',
                          'PRIMARY KEY (id)',
                          'p',
                          'f',
                          'f',
                          'f',
                          '0'],
                         ['widget_part_gadget_idx',
                          'f',
                          'f',
                          'f',
                          't',
                          'CREATE INDEX widget_part_gadget_idx ON widget_part USING btree (gadget_id)',
                          None,
                          None,
                          None,
                          None,
                          'f',
                          '0'],
                         ['widget_part_label_key',
                          'f',
                          't',
                          'f',
                          't',
                          'CREATE UNIQUE INDEX widget_part_label_key ON widget_part USING btree (label)',
                          'UNIQUE (label)',
                          'u',
                          'f',
                          'f',
                          'f',
                          '0']]),
 '\\d+ widget_part 4': ('ok',
                        ['sametable', 'conname', 'condef', 'ontable'],
                        [16, 19, 25, 2205],
                        [['t', 'widget_part_gadget_id_fkey', 'FOREIGN KEY (gadget_id) REFERENCES gadget(id)', 'widget_part']]),
 '\\d+ widget_part 5': ('ok', ['conname', 'ontable', 'condef'], [19, 2205, 25], []),
 '\\d+ widget_part 6': ('ok', ['polname', 'polpermissive', 'array_to_string', 'pg_get_expr', 'pg_get_expr', 'cmd'], [19, 16, 25, 25, 25, 25], []),
 '\\d+ widget_part 7': ('ok',
                        ['oid', 'stxrelid', 'nsp', 'stxname', 'columns', 'ndist_enabled', 'deps_enabled', 'mcv_enabled', 'stxstattarget'],
                        [26, 2205, 25, 19, 25, 16, 16, 16, 23],
                        []),
 '\\d+ widget_part 8': ('ok', ['pubname', '?column?', '?column?'], [19, 25, 25], []),
 '\\d+ widget_part 9': ('ok', ['tgname', 'pg_get_triggerdef', 'tgenabled', 'tgisinternal', 'parent'], [19, 25, 18, 16, 2205], []),
 '\\df _pg_expandarray 0': ('ok', ['Schema', 'Name', 'Result data type', 'Argument data types', 'Type'], [19, 19, 25, 25, 25], []),
 '\\df a\\n 0': ('ok', ['Schema', 'Name', 'Result data type', 'Argument data types', 'Type'], [19, 19, 25, 25, 25], []),
 '\\df foo 0': ('ok', ['Schema', 'Name', 'Result data type', 'Argument data types', 'Type'], [19, 19, 25, 25, 25], []),
 '\\df public.* 0': ('ok', ['Schema', 'Name', 'Result data type', 'Argument data types', 'Type'], [19, 19, 25, 25, 25], []),
 '\\df public.f?o 0': ('ok', ['Schema', 'Name', 'Result data type', 'Argument data types', 'Type'], [19, 19, 25, 25, 25], []),
 '\\df+ 0': ('ok',
             ['Schema',
              'Name',
              'Result data type',
              'Argument data types',
              'Type',
              'Volatility',
              'Parallel',
              'Owner',
              'Security',
              'Access privileges',
              'Language',
              'Internal name',
              'Description'],
             [19, 19, 25, 25, 25, 25, 25, 19, 25, 25, 19, 25, 25],
             []),
 '\\dg 0': ('ok',
            ['rolname',
             'rolsuper',
             'rolinherit',
             'rolcreaterole',
             'rolcreatedb',
             'rolcanlogin',
             'rolconnlimit',
             'rolvaliduntil',
             'rolreplication',
             'rolbypassrls'],
            [19, 16, 16, 16, 16, 16, 23, 1184, 16, 16],
            [['postgres', 't', 't', 't', 't', 't', '-1', None, 't', 't']]),
 '\\dg+ 0': ('ok',
             ['rolname',
              'rolsuper',
              'rolinherit',
              'rolcreaterole',
              'rolcreatedb',
              'rolcanlogin',
              'rolconnlimit',
              'rolvaliduntil',
              'description',
              'rolreplication',
              'rolbypassrls'],
             [19, 16, 16, 16, 16, 16, 23, 1184, 25, 16, 16],
             [['postgres', 't', 't', 't', 't', 't', '-1', None, None, 't', 't']]),
 '\\di *.gadget* 0': ('ok',
                      ['Schema', 'Name', 'Type', 'Owner', 'Table'],
                      [19, 19, 25, 19, 19],
                      [['public', 'gadget_pkey', 'index', 'postgres', 'gadget']]),
 '\\di *_pkey 0': ('ok',
                   ['Schema', 'Name', 'Type', 'Owner', 'Table'],
                   [19, 19, 25, 19, 19],
                   [['public', 'gadget_pkey', 'index', 'postgres', 'gadget'],
                    ['public', 'gauge_pkey', 'index', 'postgres', 'gauge'],
                    ['public', 'widget_part_pkey', 'index', 'postgres', 'widget_part']]),
 '\\di information_schema.* 0': ('ok', ['Schema', 'Name', 'Type', 'Owner', 'Table'], [19, 19, 25, 19, 19], []),
 '\\di public.* 0': ('ok',
                     ['Schema', 'Name', 'Type', 'Owner', 'Table'],
                     [19, 19, 25, 19, 19],
                     [['public', 'gadget_pkey', 'index', 'postgres', 'gadget'],
                      ['public', 'gauge_pkey', 'index', 'postgres', 'gauge'],
                      ['public', 'widget_part_gadget_idx', 'index', 'postgres', 'widget_part'],
                      ['public', 'widget_part_label_key', 'index', 'postgres', 'widget_part'],
                      ['public', 'widget_part_pkey', 'index', 'postgres', 'widget_part']]),
 '\\di widget* 0': ('ok',
                    ['Schema', 'Name', 'Type', 'Owner', 'Table'],
                    [19, 19, 25, 19, 19],
                    [['public', 'widget_part_gadget_idx', 'index', 'postgres', 'widget_part'],
                     ['public', 'widget_part_label_key', 'index', 'postgres', 'widget_part'],
                     ['public', 'widget_part_pkey', 'index', 'postgres', 'widget_part']]),
 '\\dn * 0': ('ok',
              ['Name', 'Owner'],
              [19, 19],
              [['information_schema', 'postgres'], ['pg_catalog', 'postgres'], ['pg_toast', 'postgres'], ['public', 'pg_database_owner']]),
 '\\dn * 1': ('ok', ['pubname'], [19], []),
 '\\dn nothing 0': ('ok', ['Name', 'Owner'], [19, 19], []),
 '\\dn nothing 1': ('ok', ['pubname'], [19], []),
 '\\dn pub* 0': ('ok', ['Name', 'Owner'], [19, 19], [['public', 'pg_database_owner']]),
 '\\dn pub* 1': ('ok', ['pubname'], [19], []),
 '\\dn+ * 0': ('ok',
               ['Name', 'Owner', 'Access privileges', 'Description'],
               [19, 19, 25, 25],
               [['information_schema', 'postgres', 'postgres=UC/postgres\n=U/postgres', None],
                ['pg_catalog', 'postgres', 'postgres=UC/postgres\n=U/postgres', 'system catalog schema'],
                ['pg_toast', 'postgres', None, 'reserved schema for TOAST tables'],
                ['public', 'pg_database_owner', 'pg_database_owner=UC/pg_database_owner\n=U/pg_database_owner', 'standard public schema']]),
 '\\dn+ * 1': ('ok', ['pubname'], [19], []),
 '\\dn+ 0': ('ok',
             ['Name', 'Owner', 'Access privileges', 'Description'],
             [19, 19, 25, 25],
             [['public', 'pg_database_owner', 'pg_database_owner=UC/pg_database_owner\n=U/pg_database_owner', 'standard public schema']]),
 '\\dn+ pub* 0': ('ok',
                  ['Name', 'Owner', 'Access privileges', 'Description'],
                  [19, 19, 25, 25],
                  [['public', 'pg_database_owner', 'pg_database_owner=UC/pg_database_owner\n=U/pg_database_owner', 'standard public schema']]),
 '\\dn+ pub* 1': ('ok', ['pubname'], [19], []),
 '\\dt "Gad"* 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], []),
 '\\dt *.gauge 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], [['public', 'gauge', 'table', 'postgres']]),
 '\\dt a$b 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], []),
 '\\dt a\\n 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], []),
 '\\dt g* 0': ('ok',
               ['Schema', 'Name', 'Type', 'Owner'],
               [19, 19, 25, 19],
               [['public', 'gadget', 'table', 'postgres'], ['public', 'gauge', 'table', 'postgres']]),
 '\\dt ga?ge 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], [['public', 'gauge', 'table', 'postgres']]),
 '\\dt gad* 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], [['public', 'gadget', 'table', 'postgres']]),
 '\\dt information_schema.c* 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], []),
 '\\dt nothing* 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], []),
 '\\dt pub?ic.g* 0': ('ok',
                      ['Schema', 'Name', 'Type', 'Owner'],
                      [19, 19, 25, 19],
                      [['public', 'gadget', 'table', 'postgres'], ['public', 'gauge', 'table', 'postgres']]),
 '\\dt public.* 0': ('ok',
                     ['Schema', 'Name', 'Type', 'Owner'],
                     [19, 19, 25, 19],
                     [['public', 'gadget', 'table', 'postgres'],
                      ['public', 'gauge', 'table', 'postgres'],
                      ['public', 'widget_part', 'table', 'postgres']]),
 '\\dt public.wid* 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], [['public', 'widget_part', 'table', 'postgres']]),
 '\\dt x.y 0': ('ok', ['Schema', 'Name', 'Type', 'Owner'], [19, 19, 25, 19], []),
 '\\du * 0': ('ok',
              ['rolname',
               'rolsuper',
               'rolinherit',
               'rolcreaterole',
               'rolcreatedb',
               'rolcanlogin',
               'rolconnlimit',
               'rolvaliduntil',
               'rolreplication',
               'rolbypassrls'],
              [19, 16, 16, 16, 16, 16, 23, 1184, 16, 16],
              [['pg_checkpoint', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_create_subscription', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_database_owner', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_execute_server_program', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_monitor', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_read_all_data', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_read_all_settings', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_read_all_stats', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_read_server_files', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_signal_backend', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_stat_scan_tables', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_use_reserved_connections', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_write_all_data', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['pg_write_server_files', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
               ['postgres', 't', 't', 't', 't', 't', '-1', None, 't', 't']]),
 '\\du pg_read* 0': ('ok',
                     ['rolname',
                      'rolsuper',
                      'rolinherit',
                      'rolcreaterole',
                      'rolcreatedb',
                      'rolcanlogin',
                      'rolconnlimit',
                      'rolvaliduntil',
                      'rolreplication',
                      'rolbypassrls'],
                     [19, 16, 16, 16, 16, 16, 23, 1184, 16, 16],
                     [['pg_read_all_data', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
                      ['pg_read_all_settings', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
                      ['pg_read_all_stats', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f'],
                      ['pg_read_server_files', 'f', 't', 'f', 'f', 'f', '-1', None, 'f', 'f']]),
 '\\du post* 0': ('ok',
                  ['rolname',
                   'rolsuper',
                   'rolinherit',
                   'rolcreaterole',
                   'rolcreatedb',
                   'rolcanlogin',
                   'rolconnlimit',
                   'rolvaliduntil',
                   'rolreplication',
                   'rolbypassrls'],
                  [19, 16, 16, 16, 16, 16, 23, 1184, 16, 16],
                  [['postgres', 't', 't', 't', 't', 't', '-1', None, 't', 't']]),
 '\\du+ 0': ('ok',
             ['rolname',
              'rolsuper',
              'rolinherit',
              'rolcreaterole',
              'rolcreatedb',
              'rolcanlogin',
              'rolconnlimit',
              'rolvaliduntil',
              'description',
              'rolreplication',
              'rolbypassrls'],
             [19, 16, 16, 16, 16, 16, 23, 1184, 25, 16, 16],
             [['postgres', 't', 't', 't', 't', 't', '-1', None, None, 't', 't']]),
 '\\l main 0': ('ok',
                ['Name', 'Owner', 'Encoding', 'Locale Provider', 'Collate', 'Ctype', 'ICU Locale', 'ICU Rules', 'Access privileges'],
                [19, 19, 19, 25, 25, 25, 25, 25, 25],
                [['main', 'postgres', 'UTF8', 'libc', 'C', 'C', None, None, None]]),
 '\\l nothing 0': ('ok',
                   ['Name', 'Owner', 'Encoding', 'Locale Provider', 'Collate', 'Ctype', 'ICU Locale', 'ICU Rules', 'Access privileges'],
                   [19, 19, 19, 25, 25, 25, 25, 25, 25],
                   [])}
