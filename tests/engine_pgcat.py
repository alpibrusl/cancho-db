"""psql's commands over `pg_catalog` (docs/m3-engine.md 6ee): the statements of `ENGINE_CHECK_ONLY=pgcat` of tests/engine_check.py, kept here because that
file is past 2,000 lines. The statements psql 16 sends for `\\d`, `\\dt`, `\\dn` and `\\l`, read from the recording tests/clients/psql.sql, each answered as
PostgreSQL answers it with its column types; more statements over `pg_class`, `pg_namespace`, `pg_am` and `pg_database`; what is refused on purpose, beside
PostgreSQL's answer; and every statement of the two recordings run through the engine, counted by what it answers.

PostgreSQL's side runs in a database of its own for each scene (UTF8, collation C, from template0), so that its schema `public` holds the tables the engine's
holds and nothing else. Every table here is this repository's own invention.
"""
import os
import re
import tempfile

import engine_pgdesc
import engine_pgfoot
import engine_pglists
import engine_pgmore
import engine_pgplus

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENTS = os.path.join(HERE, "clients")


def recorded(name):
    """The statements of tests/clients/NAME.sql: [(call, statement, parameters)], each statement on one line and without its last `;` (the server cuts a
    Query's text at its semicolons, 6cm, and the test program reads a line a statement)."""
    out, call, cur, params = [], None, None, None
    for line in open(os.path.join(CLIENTS, name + ".sql")).read().split("\n"):
        if line.startswith("-- call: ") or re.match(r"-- statement \d+$", line):
            if cur is not None:
                out.append((cur[0], " ".join(cur[1]).strip().rstrip(";").rstrip(), cur[2]))
            cur = None
            if line.startswith("-- call: "):
                call = line[len("-- call: "):]
            else:
                cur = (call, [], None)
        elif line.startswith("-- parameters: ") and cur is not None:
            cur = (cur[0], cur[1], re.findall(r"\$\d+ = '((?:[^']|'')*)'", line))
        elif line.startswith("-- ") or cur is None:
            continue
        elif line.strip():
            cur[1].append(line.strip())
    if cur is not None:
        out.append((cur[0], " ".join(cur[1]).strip().rstrip(";").rstrip(), cur[2]))
    return out


def psql(call):
    """The statements psql sent for `call`."""
    got = [s for c, s, _ in recorded("psql") if c == call]
    if not got:
        raise SystemExit("engine_check: 6ee: no statement of psql's %s in tests/clients/psql.sql" % call)
    return got


TABLES = [
    ("create table gadget (id bigserial primary key, name text not null, made timestamptz default now(), weight integer)", "ddl"),
    ("create table widget_part (id integer primary key, gadget_id bigint references gadget(id), label text unique, active boolean not null default true)", "ddl"),
    ("create index widget_part_gadget_idx on widget_part (gadget_id)", "ddl"),
    ("create sequence part_no", "ddl"),
    ("create table tally (id integer generated always as identity primary key, n integer)", "ddl"),
]

# (statement, how) is answered as PostgreSQL answers it; (statement, how, (tag, PostgreSQL's code or None)) is refused with that tag.
MAIN = TABLES + [(s, "order") for s in psql("\\d") + psql("\\dt") + psql("\\dn")] + [
    # the relations' rows and the functions psql calls on them
    ("select relname, relkind from pg_class where relnamespace = 2200 and relkind in ('r', 'S') order by 1", "order"),
    ("select c.relname, n.nspname, pg_catalog.pg_get_userbyid(c.relowner) from pg_class c join pg_namespace n on n.oid = c.relnamespace "
     "where n.nspname = 'public' and c.relkind = 'r' order by 1", "order"),
    ("select c.relname from pg_catalog.pg_class c, pg_catalog.pg_namespace n where n.nspname = 'public' and c.relkind = 'S' and c.relnamespace = n.oid order by 1", "order"),
    ("select count(*) from pg_class c where c.relkind = 'S' and pg_table_is_visible(c.oid)", "set"),
    ("select relname, relpersistence, relispartition, relowner, am.amname from pg_class c left join pg_am am on am.oid = c.relam "
     "where c.relnamespace = 2200 and c.relkind in ('r', 'S') order by 1", "order"),
    ("select relname from pg_class where relkind = 'r' and relnamespace = 2200 and relname like 'w%' order by 1", "order"),
    ("select relname from pg_class c where c.relkind = 'r' and c.relnamespace = 2200 and c.relname not in ('gadget') order by relname desc", "order"),
    ("select count(*), max(c.relname) from pg_class c where c.relkind = 'r' and pg_catalog.pg_table_is_visible(c.oid) and c.relnamespace = 2200", "set"),
    ("select n.nspname, pg_get_userbyid(n.nspowner) as owner, n.nspowner from pg_namespace n order by 1", "order"),
    ("select oid, nspname from pg_namespace order by oid", "order"),
    ("select nspname from pg_namespace where nspname !~ '^pg_' and nspname <> 'information_schema'", "set"),
    ("select oid, amname, amtype from pg_am order by oid", "order"),
    ("select amname from pg_am where amtype = 'i' order by 1", "order"),
    ("select n.nspname, count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace where c.relkind = 'r' and n.nspname = 'public' group by 1", "set"),
    ("select g.name from gadget g, pg_class c where c.relname = 'gadget' and c.relkind = 'r' and c.relnamespace = 2200", "set"),
    (("P", "select relname from pg_class where relnamespace = 2200 and relkind = $1 order by 1", "r"), "order"),
    ("select c.relname from pg_class c join pg_class d on d.oid = c.oid where c.relkind = 'r' and c.relnamespace = 2200 and d.relkind = 'r' "
     "and d.relnamespace = 2200 order by 1", "order"),
    ("select count(*) from pg_class c where c.relkind = 't' and pg_table_is_visible(c.oid)", "set"),
    ("drop table tally", "ddl"),
    ("select relname from pg_class where relkind in ('r', 'S') and relnamespace = 2200 order by 1", "order"),
    # refused on purpose: PostgreSQL's own rows, an index's, a TOAST table's could reach the answer
    ("select count(*) from pg_class", "set", ("catalog-system", None)),
    ("select relname from pg_class where relnamespace = 2200 order by 1", "order", ("catalog-system", None)),
    ("select relname from pg_class where relkind = 'r' order by 1", "order", ("catalog-system", None)),
    ("select count(*) from pg_class c where c.relkind = 'r' or c.relnamespace = 2200", "set", ("catalog-system", None)),
    ("select count(*) from pg_class c where pg_table_is_visible(c.oid)", "set", ("catalog-system", None)),
    ("select count(*) from pg_namespace n left join pg_class c on c.relnamespace = n.oid where c.relkind = 'r'", "set", ("catalog-system", None)),
    ("select count(*) from pg_class c, pg_class d where c.relkind = 'r' and c.relnamespace = 2200 and d.relname = c.relname", "set", ("catalog-system", None)),
    ("select relname from pg_class where relkind = 't'", "set", ("catalog-system", None)),
    ("select relname from pg_class where relkind = 'v' and relnamespace = 13256", "set", ("catalog-system", None)),
    # (on the side of an outer join that may be null: a row not held is a row of nulls that the WHERE may keep)
    ("select n.nspname from pg_namespace n left join pg_class c on c.relnamespace = n.oid where c.relkind is null", "set", ("catalog-system", None)),
    ("select n.nspname from pg_class c right join pg_namespace n on n.oid = c.relnamespace where c.relkind is null", "set", ("catalog-system", None)),
    # (a join to the schemas whose ON says more: the schema's row may be null)
    ("select count(*) from pg_class c left join pg_namespace n on n.oid = c.relnamespace and n.nspname = 'zzz' where n.nspname is null and c.relkind = 'r'", "set", ("catalog-system", None)),
    # (a join to the schemas with an OR beside it: the probe cannot read `n.nspname` as the row's)
    ("select count(*) from pg_class c, pg_namespace n where c.relnamespace = n.oid and c.relkind = 'r' and (n.nspname = 'public' or c.relname = 'x')", "set", ("catalog-system", None)),
    # an oid the engine numbers itself, read rather than compared
    ("select oid, relname from pg_class where relkind = 'r' and relnamespace = 2200", "set", ("catalog-oid", None)),
    ("select c.relname from pg_class c where c.oid > 0 and c.relkind = 'r' and c.relnamespace = 2200", "set", ("catalog-oid", None)),
    ("select datname, oid from pg_database", "set", ("catalog-oid", None)),
    # a column not built, all of them, a name of the room's
    ("select relname, relpages from pg_class where relkind = 'r' and relnamespace = 2200", "set", ("catalog-column", None)),
    ("select * from pg_namespace", "set", ("catalog-column", None)),
    ("select n.* from pg_namespace n", "set", ("catalog-column", None)),
    ("select \"#u\" from pg_namespace", "set", ("catalog-column", "42703")),
    ("select datname from pg_database where datfrozenxid is not null", "set", ("catalog-column", None)),
    # a function of the catalogue's on what it is not built for, or another
    ("select pg_get_userbyid(n.oid) from pg_namespace n", "set", ("catalog-function", None)),
    ("select n.nspname from pg_namespace n where pg_catalog.has_schema_privilege(n.oid, 'USAGE')", "set", ("catalog-function", None)),
    ("select pg_catalog.pg_encoding_to_char(d.datdba) from pg_database d", "set", ("catalog-function", "42883")),
    # (a function's column bare, which psql does not write)
    ("select count(*) from pg_class where relkind = 'r' and relnamespace = 2200 and pg_table_is_visible(oid)", "set", ("catalog-function", None)),
    # an item whose type follows an oid, or a column of the catalogue's
    ("select nspowner::text from pg_namespace", "set", ("catalog-type", None)),
    ("select coalesce(nspname, 'x') from pg_namespace", "set", ("catalog-type", None)),
    # the relations not built, and writes
    ("select count(*) from pg_type", "set", ("catalog-relation", None)),
    ("select count(*) from pg_catalog.pg_index i join pg_class c on c.oid = i.indrelid where c.relkind = 'r' and c.relnamespace = 2200", "set", ("catalog-relation", None)),
    ("select count(*) from pg_index i join pg_class c on c.oid = i.indrelid where c.relkind = 'r' and c.relnamespace = 2200", "set", ("catalog-relation", None)),
    ("delete from pg_namespace where false", "write", ("catalog-write", None)),
    ("update pg_class set relname = 'x' where false", "write", ("catalog-write", None)),
    # a string `E'\n'` that is not `array_to_string`'s second argument: a plain string holding a newline by the time it is read (6eu)
    ("select nspname from pg_namespace where nspname <> E'\\n'", "set"),
    # `array_to_string` of the privileges with another separator, a newline and more or another byte: not what psql writes (6eu)
    ("select pg_catalog.array_to_string(d.datacl, E'\\n,') from pg_database d", "set", ("catalog-function", None)),
    ("select pg_catalog.array_to_string(d.datacl, E'\\t') from pg_database d", "set", ("catalog-function", None)),
    # the connection's temporary tables, which PostgreSQL lists in a schema of the backend's
    ("create temp table held as select 1 as a", "ddl"),
    ("select relname from pg_class where relkind = 'r' and relnamespace = 2200", "set", ("catalog-temporary", None)),
]

# a table whose name begins `pg_`; an identity's sequence whose name PostgreSQL would have chosen otherwise: a sequence of that name made first, a table name
# that, with its column's, is past 63 bytes
HIDDEN = [
    ("create table pg_thing (id integer primary key)", "ddl"),
    ("select relname from pg_class where relkind = 'r' and relnamespace = 2200", "set", ("catalog-system", None)),
    ("select nspname from pg_namespace order by 1", "order"),
]
TAKEN = [
    ("create sequence spool_id_seq", "ddl"),
    ("create table spool (id serial primary key)", "ddl"),
    ("select relname from pg_class where relkind = 'S' and relnamespace = 2200", "set", ("catalog-system", None)),
    ("select relname from pg_class where relkind = 'r' and relnamespace = 2200", "set", ("catalog-system", None)),
]
LONG = [
    ("create table a_table_whose_name_is_long_enough_that_its_sequences_is_cut (an_id serial primary key)", "ddl"),
    ("select relname from pg_class where relkind = 'S' and relnamespace = 2200", "set", ("catalog-system", None)),
]
# no table: the lists psql prints for an empty database
EMPTY = [(s, "order") for s in psql("\\d") + psql("\\dt") + psql("\\dn")]

SCENES = [("main", MAIN), ("hidden", HIDDEN), ("taken", TAKEN), ("long", LONG), ("empty", EMPTY)]

# PostgreSQL 16's answer, as a statement any later server answers the same way, for each statement whose answer another major version changes: the engine
# answers as 16 does. On 16 the live answer is compared and must be this one too; on another major, this is what the engine is held to. (PostgreSQL 18 gives
# `information_schema` the oid 13330.)
PG16 = {
    "select oid, nspname from pg_namespace order by oid":
        "select oid, nspname from (values (11::oid, 'pg_catalog'::name), (99::oid, 'pg_toast'::name), (2200::oid, 'public'::name), "
        "(13256::oid, 'information_schema'::name)) v (oid, nspname) order by oid",
}

# psql 16's `\l`, the row of PostgreSQL 16's own database made as a branch is (UTF8, collation C, from template0), named as the branch: its column names, types
# and values. PostgreSQL 17 renamed `daticulocale` (`datlocale`), so psql 16's statement is an error there (42703); on 16 the live row must be this one.
L16 = ([b"Name", b"Owner", b"Encoding", b"Locale Provider", b"Collate", b"Ctype", b"ICU Locale", b"ICU Rules", b"Access privileges"],
       [19, 19, 19, 25, 25, 25, 25, 25, 25],
       [b"main", b"postgres", b"UTF8", b"libc", b"C", b"C", None, None, None])


def as_stmt(ec, s):
    if isinstance(s, tuple):
        return ec.P(s[1], *s[2:])
    return s


def fresh(ec, db):
    ec.admin("drop database if exists %s with (force)" % db)
    r = ec.admin("create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" % db)
    if r.returncode != 0:
        raise SystemExit("engine_check: 6ee: " + r.stderr)
    ec.admin("alter database %s set timezone to 'UTC'" % db)
    return ec.Pg(db)


def scene(ec, name, items):
    """One scene: a database of PostgreSQL's of its own and a page file of the engine's, the statements of `items` run on both."""
    db = ec.DB + "_pgcat"
    pg = fresh(ec, db)
    stmts = [as_stmt(ec, x[0]) for x in items]
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, name + ".db"), ec.lines(stmts))
    fails = recorded16(ec, pg, stmts)
    theirs = [PG16[s] if s in PG16 and ec.PGMAJOR[0] != 16 else s for s in stmts]
    ec.ERRS[:] = []
    counts, more, _, _ = ec.compare(pg, [(s, x[1], "gadget") for s, x in zip(theirs, items)], eng, False)
    fails += more
    errs = list(ec.ERRS)
    refused = 0
    for i, x in enumerate(items):
        head = eng[i][0] if eng[i] else ""
        if len(x) < 3:
            if head.startswith("refused "):
                fails += 1
                print("FAIL 6ee %s: %s: refused (%s), and this statement is one the engine answers" % (name, str(stmts[i])[:160], head))
            continue
        refused += 1
        tag, want = x[2]
        if head != "refused " + tag:
            fails += 1
            print("FAIL 6ee %s: %s: the engine says %s, expected refused %s" % (name, str(stmts[i])[:160], head, tag))
        if errs[i] != want and ec.PGMAJOR[0] == 16:
            fails += 1
            print("FAIL 6ee %s: %s: PostgreSQL says %s, expected %s" % (name, str(stmts[i])[:160], errs[i], want))
    pg.query("rollback")
    pg.s.close()
    ec.admin("drop database if exists %s with (force)" % db)
    print("engine_check: 6ee, %s: %d statements, %d of them refused on purpose with their tags beside PostgreSQL's answer: %s"
          % (name, len(items), refused, ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    return fails


def recorded16(ec, pg, stmts):
    """On PostgreSQL 16, each statement of `stmts` that PG16 records an answer for: the live answer and the recorded one agree (names, types, rows)."""
    fails = 0
    for s in stmts:
        if s in PG16 and ec.PGMAJOR[0] == 16:
            live = pg.query(s)
            ln = list(pg.names)
            rec = pg.query(PG16[s])
            if (live, ln) != (rec, list(pg.names)):
                fails += 1
                print("FAIL 6ee: %s: PostgreSQL 16 answers %s, the answer recorded for it is %s" % (s, (live, ln), (rec, list(pg.names))))
    return fails


def databases(ec):
    """`\\l`: the branch's row is PostgreSQL's row of a database made as a branch is (UTF8, collation C, from template0), with its types and names; the
    statement's text is psql's, and PostgreSQL's side is read for its own database alone, named as the branch."""
    (sql,) = psql("\\l")
    db = ec.DB + "_pgcat"
    pg = fresh(ec, db)
    mine = sql.replace("FROM pg_catalog.pg_database d", "FROM pg_catalog.pg_database d WHERE d.datname = current_database()")
    if mine == sql:
        raise SystemExit("engine_check: 6ee: psql's \\l is not the statement this check reads")
    err, oids, rows, _ = pg.query(mine)
    names = list(pg.names)
    pg.s.close()
    ec.admin("drop database if exists %s with (force)" % db)
    fails = 0
    if ec.PGMAJOR[0] == 16:
        if err or len(rows) != 1 or (names, oids, [b"main"] + list(rows[0][1:])) != L16:
            fails += 1
            print("FAIL 6ee \\l: PostgreSQL 16's row of its own database is %s, the row recorded for it %s" % ((err, names, oids, rows), L16))
    else:
        # (psql 16's statement is no statement of this server's: the engine is held to 16's row)
        err, names, oids, rows = None, L16[0], L16[1], [L16[2]]
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "l.db"), [sql, "select datname, datallowconn, datistemplate, datconnlimit from pg_catalog.pg_database where datallowconn = true order by datname"])
    want = ["ok SELECT 1", "G SELECT 1", "N " + " ".join(n.hex() if isinstance(n, bytes) else n.encode().hex() for n in names),
            "T " + " ".join(str(o) for o in oids), "R " + " ".join(ec_hex(v) for v in [b"main"] + list(rows[0][1:]))] if not err and len(rows) == 1 else None
    got = [l for l in eng[0] if not l.startswith("S ")]
    if want is None or got != want:
        fails += 1
        print("FAIL 6ee \\l: the engine says %s\n     PostgreSQL's row of its own database (as the branch): %s" % (got, want or (err, rows)))
    other = [l for l in eng[1] if l.startswith("R ")]
    if other != ["R " + " ".join(ec_hex(v) for v in (b"main", b"t", b"f", b"-1"))]:
        fails += 1
        print("FAIL 6ee: pg_database's row of the branch: %s" % other)
    print("engine_check: 6ee: psql's \\l gives the branch's row as PostgreSQL gives its own database's (%d columns, their types)" % len(names))
    return fails


def ec_hex(v):
    if v is None:
        return "-"
    if v == b"":
        return "."
    return v.hex()


# psql's calls of the recording that are refused on purpose (6en, 6ep): a size, which PostgreSQL measures on its files and the engine does not have;
# every relation of every schema, PostgreSQL's own among them.
PSQL_REFUSED = {"\\dt+": "catalog-size", "\\di+": "catalog-size", "\\d+": "catalog-size", "\\l+": "catalog-size", "\\dt+ gad*": "catalog-size",
                "\\dt *": "catalog-system", "\\dv+": "catalog-size", "\\ds+": "catalog-size"}


def tally(ec):
    """Every statement of the two recordings through the test program, with the tables they were recorded over: how many the engine answers, and each
    refusal by its tag. Every statement of psql's must be answered (6ee to 6ep), but for the calls of PSQL_REFUSED, each refused with its tag."""
    counts = {}
    for client in ("psql", "pgjdbc"):
        st = recorded(client)
        stmts = [ec.P(s, *[p.replace("''", "'") for p in ps]) if ps else s for _, s, ps in st]
        with tempfile.TemporaryDirectory() as d:
            eng = ec.run_engine(os.path.join(d, client + ".db"), [t[0] for t in TABLES[:3]] + ec.lines(stmts))
        heads = [a[0] if a else "" for a in eng[3:]]
        if len(heads) != len(st):
            raise SystemExit("engine_check: 6ee: %d answers for %d statements of %s" % (len(heads), len(st), client))
        c = {}
        for (call, s, _), h in zip(st, heads):
            k = h if h.startswith("refused") else h.split(" ")[0]
            c[k] = c.get(k, 0) + 1
            want = PSQL_REFUSED.get(call) if client == "psql" else None
            if want is not None and h != "refused " + want:
                raise SystemExit("engine_check: 6en: psql's %s is not refused %s: %s" % (call, want, h))
            if client == "psql" and want is None and not h.startswith("ok "):
                raise SystemExit("engine_check: 6ee: psql's %s is not answered: %s" % (call, h))
        counts[client] = c
        print("engine_check: 6ee: %s's %d recorded statements: %s" % (client, len(st), ", ".join("%s=%d" % kv for kv in sorted(c.items()))))
    return counts


def pgcat(pg, ec):
    """6ee's scenes, `\\l`, 6ef's and 6eg's `\\d TABLE`, 6ek's `\\di`, `\\du` and `\\df`, 6en's `+` forms and patterns, 6ep's `\\dv`, `\\ds`,
    `\\dT` and `\\dx`, and the recordings counted (docs/m3-engine.md 6ee to 6ep)."""
    fails = 0
    for name, items in SCENES:
        fails += scene(ec, name, items)
    fails += databases(ec)
    fails += engine_pgdesc.pgdesc(ec)
    fails += engine_pgfoot.pgfoot(ec)
    fails += engine_pglists.pglists(ec)
    fails += engine_pgplus.pgplus(ec)
    fails += engine_pgmore.pgmore(ec)
    tally(ec)
    return fails, []
