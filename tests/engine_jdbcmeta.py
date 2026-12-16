#!/usr/bin/env python3
"""pgJDBC's metadata on the engine's server (docs/m3-engine.md 6ei, 6ej, 6el, 6em, 6eq, 6er).

    PG_E2E_PORT=5532 [JDBC_JAR=postgresql-42.7.15.jar] python3 tests/engine_jdbcmeta.py ENGINE_SERVER ENGINECHECK
    PG_E2E_PORT=5532 python3 tests/engine_jdbcmeta.py --record      (a PostgreSQL 16 on the port: writes tests/clients/jdbcmeta16.json)

  * Message by message, what pgJDBC 42.7.15 sends for `getSchemas`, `getTables`, `getColumns`, `getPrimaryKeys`, `getIndexInfo`, `getImportedKeys`,
    `getExportedKeys`, `getCrossReference`, `getProcedures`, `getFunctions`, `max_index_keys`, `getTypeInfo`, `getTablePrivileges`, `getColumnPrivileges`,
    `getBestRowIdentifier`, `getSQLKeywords`, `getDefaultTransactionIsolation`, `getMaxTableNameLength`, the two type lookups of `getVersionColumns` (by
    name, and by an oid declared `int8` in binary), `getProcedureColumns` and `getFunctionColumns` (one text, 6eq) and `getUDTs` (its filters literals in its text, its CASE as long as pgJDBC writes it after getTypeInfo) (its texts are tests/clients/pgjdbc.sql's,
    with the filters and table types it may add; `getCrossReference`'s is `getImportedKeys`' with the four filters pgJDBC may write), on invented tables (`serial`, `bigserial`, `smallserial` and identity columns of both kinds among them): Parse declaring each parameter
    `varchar`, as pgJDBC does, Bind, Describe of the portal, Execute, Sync. The engine's answer (its columns' names, types, sizes and formats; its rows; its
    tag) is held to PostgreSQL 16.15's, recorded in tests/clients/jdbcmeta16.json, and with a PostgreSQL 16 on the port to its live answer too; another
    major's live answers that differ are printed, not judged. A column's table and number in RowDescription are left out: PostgreSQL names `pg_catalog`'s,
    the engine none (6ei 1); the oid of a type a table made is written `table's` (6ej 3).
  * The same with every column asked in binary (6ei 4), and a SELECT of each type the engine writes in binary.
  * A Describe of a metadata statement, as pgJDBC sends one once it prepares it on the server.
  * (6er) Each case with a parameter as pgJDBC's simple-protocol mode sends it, by a Query, its values written into the text: answered as by the
    extended protocol. Statements an application prepares, as that mode writes them (integers cast as `int2`, `int4`, `int8`).
  * (6et) Statements an application prepares with parameters declared `varchar`, as pgJDBC's `setString` declares them: their answers in text and in binary,
    and a Describe of each, recorded (6ex: `coalesce`, `nullif`, `greatest`, `least` and a CASE of one among them); an error by its code alone (PostgreSQL's
    42883 for a text compared with an integer, a time or a boolean, its 42804 for a text stored in an integer column).
  * Refused, with their tags, where PostgreSQL answers: a system schema reachable, a pattern ending in its escape, the connection's temporary table, a
    column whose default the engine does not know, `getTypeInfo` with a table whose array PostgreSQL names otherwise, a reference whose name PostgreSQL
    would cut, a filter too long, a column ORDER BY leaves in PostgreSQL's plan's order, an oid no type can have; and (6et) a cast to `varchar` of what is not a
    parameter.
  * pgJDBC itself (`JDBC_JAR`, java): tests/clients/JdbcMeta.java's printed ResultSets against the server are tests/clients/jdbcmeta16.txt, PostgreSQL
    16.15's, in pgJDBC's default mode and in `extendedForPrepared`, tests/clients/jdbcsimple16.txt in its simple-protocol mode (6er), and
    tests/clients/jdbcunspec16.txt with `stringtype=unspecified` (6et); against a PostgreSQL 16 on the port too.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIENTS = os.path.join(ROOT, "tests", "clients")
RECORDING = os.path.join(CLIENTS, "jdbcmeta16.json")
JAVA_OUT = os.path.join(CLIENTS, "jdbcmeta16.txt")
# (6er) what it prints in pgJDBC's simple-protocol mode: the same calls, a `real` read as text, then statements an application prepares
JAVA_SIMPLE = os.path.join(CLIENTS, "jdbcsimple16.txt")
# (6et) with `stringtype=unspecified`, where pgJDBC declares a text no type: the same calls, and statements prepared with texts
JAVA_UNSPEC = os.path.join(CLIENTS, "jdbcunspec16.txt")
PG = int(os.environ.get("PG_E2E_PORT", "5532"))
JDBC_SHA1 = "b914f940d45e3a661e9faab38b0091f432b65c27"
VARCHAR = 1043

DDL = [
    "create table depot (id bigint primary key, label text not null unique, qty integer default 0, note text)",
    "create table crate (k integer primary key, depot_id bigint references depot (id) on delete cascade, made timestamptz default now(), flag boolean, "
    "small smallint not null, body json)",
    "create index crate_flag on crate (flag)",
    "create unique index crate_two on crate (small, k)",
    "create table \"Mixed\" (\"Key\" text primary key, ref integer references crate (k) on delete set null, t timestamp)",
    "create table plank (a integer primary key, b text default 'it''s')",
    "create sequence part_no",
    "create table seqd (id integer generated always as identity primary key, n integer)",
    "create table shelf (id integer primary key, \"On\" boolean, w text)",
    "create index shelf_on on shelf (w) where \"On\"",
    "create table gen (id integer primary key, d integer generated always as (id * 2) stored)",
    "create table reel (id serial primary key, n integer)",
    "create table \"Tally\" (\"Id\" bigserial primary key, w text)",
    "create table nib (id integer primary key, s smallserial)",
    # (named as a type of pg_catalog: its row type and its array are not visible, 6ej 3; as one of information_schema, they are)
    "create table line (k integer primary key)",
    "create table views (k integer primary key)",
    "create table pair (b integer, a integer, primary key (a, b))",
    # references (6el): one table referencing two, explicit `no action`s, a quoted one, and names whose constraints sort otherwise than their tables
    "create table bay (id integer primary key, depot_id bigint references depot on delete set null, crate_k integer references crate (k) on update no action "
    "on delete no action)",
    "create table bay_a (id integer primary key, dep bigint references depot (id))",
    "create table \"Slot\" (\"No\" integer primary key, \"Bay\" integer references bay_a (id) on delete cascade)",
    "create table bins (k integer primary key, a smallint, b bigint, c boolean, d text, e timestamptz, f timestamp, g json)",
    "insert into bins values (-2147483648, -32768, -9223372036854775807, true, 'x', '2001-02-03 04:05:06.789+00', '1999-12-31 23:59:59.5', '{\"a\": 1}')",
    "insert into bins values (0, 32767, 9223372036854775807, false, '', '1970-01-01 00:00:00+00', '2000-01-01 00:00:00', '[]')",
    "insert into bins values (7, null, -1, null, null, null, null, null)",
    # (6es) `generated by default as identity`: `attidentity` `d`
    "create table stub (id bigint generated by default as identity primary key, w text)",
]


def message(t, body):
    return t + struct.pack(">I", len(body) + 4) + body


def squash(s):
    return re.sub(r"\s+", " ", s).strip()


def recorded():
    """tests/clients/pgjdbc.sql's statements by their call, each squashed (the first of a call that has more than one is not a metadata statement's)."""
    out, call, cur = {}, None, None
    for line in open(os.path.join(CLIENTS, "pgjdbc.sql")).read().split("\n"):
        if line.startswith("-- call: ") or re.match(r"-- statement \d+$", line):
            if cur is not None:
                out.setdefault(cur[0], []).append(squash(" ".join(cur[1])).rstrip(";").rstrip())
            cur = None
            if line.startswith("-- call: "):
                call = line[len("-- call: "):]
            else:
                cur = (call, [])
        elif line.startswith("-- ") or cur is None:
            continue
        elif line.strip():
            cur[1].append(line.strip())
    if cur is not None:
        out.setdefault(cur[0], []).append(squash(" ".join(cur[1])).rstrip(";").rstrip())
    return out


# pgJDBC's clauses of `getTables`'s table types (`PgDatabaseMetaData.tableTypeClauses`), as it sends them
CLAUSES = {
    "TABLE": "( c.relkind = 'r' AND n.nspname OPERATOR(pg_catalog.!~) '^pg_' AND n.nspname <> 'information_schema' )",
    "VIEW": "( c.relkind = 'v' AND n.nspname <> 'pg_catalog' AND n.nspname <> 'information_schema' )",
    "FOREIGN TABLE": "( c.relkind = 'f' )",
    "INDEX": "( c.relkind = 'i' AND n.nspname OPERATOR(pg_catalog.!~) '^pg_' AND n.nspname <> 'information_schema' )",
    "MATERIALIZED VIEW": "( c.relkind = 'm' )",
    "PARTITIONED INDEX": "( c.relkind = 'I' AND n.nspname OPERATOR(pg_catalog.!~) '^pg_' AND n.nspname <> 'information_schema' )",
    "PARTITIONED TABLE": "( c.relkind = 'p' AND n.nspname OPERATOR(pg_catalog.!~) '^pg_' AND n.nspname <> 'information_schema' )",
    "SEQUENCE": "( c.relkind = 'S' )",
    "SYSTEM INDEX": "( c.relkind = 'i' AND (n.nspname = 'pg_catalog' OR n.nspname = 'information_schema') )",
    "SYSTEM TABLE": "( c.relkind = 'r' AND (n.nspname = 'pg_catalog' OR n.nspname = 'information_schema') )",
    "SYSTEM TOAST INDEX": "( c.relkind = 'i' AND n.nspname = 'pg_toast' )",
    "SYSTEM TOAST TABLE": "( c.relkind = 'r' AND n.nspname = 'pg_toast' )",
    "SYSTEM VIEW": "( c.relkind = 'v' AND (n.nspname = 'pg_catalog' OR n.nspname = 'information_schema') )",
    "TEMPORARY INDEX": "( c.relkind = 'i' AND n.nspname OPERATOR(pg_catalog.~) '^pg_temp_' )",
    "TEMPORARY SEQUENCE": "( c.relkind = 'S' AND n.nspname OPERATOR(pg_catalog.~) '^pg_temp_' )",
    "TEMPORARY TABLE": "( c.relkind IN ('r','p') AND n.nspname OPERATOR(pg_catalog.~) '^pg_temp_' )",
    "TEMPORARY VIEW": "( c.relkind = 'v' AND n.nspname OPERATOR(pg_catalog.~) '^pg_temp_' )",
    "TYPE": "( c.relkind = 'c' AND n.nspname OPERATOR(pg_catalog.!~) '^pg_' AND n.nspname <> 'information_schema' )",
}


def statements():
    """Each family's text as pgJDBC writes it, with `{ns}`, `{rel}`, `{col}`, `{types}`, `{unique}` where its filters go (each filled by `fill`)."""
    r = recorded()
    one = lambda call, k=0: r[call][k]
    S = {}
    S["schemas"] = one("getSchemas").replace(' ORDER BY "TABLE_SCHEM"', '{ns} ORDER BY "TABLE_SCHEM"')
    t = one("getTables(public, %, null)")
    S["tables"] = t.replace(" AND n.nspname OPERATOR(pg_catalog.~~) $1 AND c.relname OPERATOR(pg_catalog.~~) $2 ORDER BY", "{ns}{rel}{types} ORDER BY")
    c = one("getColumns(public, gadget, %)", 1)
    S["columns"] = c.replace(" AND n.nspname OPERATOR(pg_catalog.~~) $1 AND c.relname OPERATOR(pg_catalog.~~) $2) c WHERE true AND attname OPERATOR(pg_catalog.~~) $3",
                             "{ns}{rel}) c WHERE true{col}")
    S["pkeys"] = one("getPrimaryKeys(public, gadget)").replace(" AND n.nspname OPERATOR(pg_catalog.=) $1 AND ct.relname OPERATOR(pg_catalog.=) $2 )", "{ns}{rel} )")
    S["index"] = one("getIndexInfo(public, gadget)").replace(" AND n.nspname OPERATOR(pg_catalog.=) $1 AND ct.relname OPERATOR(pg_catalog.=) $2) AS tmp",
                                                            "{ns}{rel}{unique}) AS tmp")
    S["maxkeys"] = one("getImportedKeys(public, gadget)", 0)
    S["imported"] = one("getImportedKeys(public, gadget)", 1).replace(" AND fkn.nspname OPERATOR(pg_catalog.=) $1 AND fkc.relname OPERATOR(pg_catalog.=) $2", "{ns}{rel}")
    S["exported"] = one("getExportedKeys(public, gadget)").replace(" AND pkn.nspname OPERATOR(pg_catalog.=) $1 AND pkc.relname OPERATOR(pg_catalog.=) $2", "{ns}{rel}")
    # (pgJDBC writes `getCrossReference` as it writes the two above, with any of the four filters: read from PostgreSQL's log, 6el 1)
    S["cross"] = S["imported"].replace("{ns}{rel} ORDER BY pkn.nspname,pkc.relname, con.conname,pos.n", "{refs}")
    S["procs"] = one("getProcedures(public, %)").replace(" AND n.nspname OPERATOR(pg_catalog.~~) $1 AND p.proname OPERATOR(pg_catalog.~~) $2", "{ns}{rel}")
    S["funcs"] = one("getFunctions(public, %)").replace(" AND n.nspname OPERATOR(pg_catalog.~~) $1 AND p.proname OPERATOR(pg_catalog.~~) $2", "{ns}{rel}")
    S["typenames"] = squash(one("getTypeInfo", 0))
    S["typekinds"] = squash(one("getTypeInfo", 1))
    # (6em) the privileges, a table's best row identifier, the whole texts, the type lookups of a connection that has met no type, and getUDTs, whose
    # filters are literals in its text
    S["tprivs"] = one("getTablePrivileges(public, %)").replace(" AND n.nspname OPERATOR(pg_catalog.~~) $1 AND c.relname OPERATOR(pg_catalog.~~) $2 ORDER BY",
                                                                "{ns}{rel} ORDER BY")
    S["cprivs"] = one("getColumnPrivileges(public, gadget, %)").replace(
        " AND n.nspname OPERATOR(pg_catalog.=) $1 AND c.relname OPERATOR(pg_catalog.=) $2 AND a.attname OPERATOR(pg_catalog.~~) $3 ORDER BY", "{ns}{rel}{col} ORDER BY")
    S["bestrow"] = one("getBestRowIdentifier(public, gadget)").replace(" AND n.nspname OPERATOR(pg_catalog.=) $1 AND ct.relname OPERATOR(pg_catalog.=) $2 AND",
                                                                       "{ns}{rel} AND")
    S["keywords"] = one("getSQLKeywords")
    S["isolation"] = one("getDefaultTransactionIsolation")
    S["namelen"] = one("getMaxTableNameLength")
    S["typename"] = one("getVersionColumns(public, gadget)", 1)
    S["typeoid"] = one("getVersionColumns(public, gadget)", 2)
    # (6eq) a routine's columns: `getProcedureColumns` and `getFunctionColumns` send one text
    S["pcols"] = one("getProcedureColumns(public, %, %)").replace(" AND n.nspname OPERATOR(pg_catalog.~~) $1 AND p.proname OPERATOR(pg_catalog.~~) $2", "{ns}{rel}")
    if one("getFunctionColumns(public, %, %)") != one("getProcedureColumns(public, %, %)"):
        raise SystemExit("engine_jdbcmeta: pgJDBC's getFunctionColumns in tests/clients/pgjdbc.sql is not getProcedureColumns' text")
    S["udts"] = one("getUDTs(public, null)").replace(" and t.typtype IN ('c','d') and n.nspname OPERATOR(pg_catalog.~~) 'public' order by", "{kinds}{tn}{sn} order by")
    for k, v in S.items():
        if k not in ("maxkeys", "typenames", "typekinds", "keywords", "isolation", "namelen", "typename", "typeoid") and "{" not in v:
            raise SystemExit("engine_jdbcmeta: pgJDBC's %s in tests/clients/pgjdbc.sql is not the text this test reads" % k)
    return S


# where each family's filters are, and the operator of each: (schema's, relation's, column's)
FILTERS = {
    "schemas": (" AND nspname OPERATOR(pg_catalog.~~) ", None, None),
    "tables": (" AND n.nspname OPERATOR(pg_catalog.~~) ", " AND c.relname OPERATOR(pg_catalog.~~) ", None),
    "columns": (" AND n.nspname OPERATOR(pg_catalog.~~) ", " AND c.relname OPERATOR(pg_catalog.~~) ", " AND attname OPERATOR(pg_catalog.~~) "),
    "pkeys": (" AND n.nspname OPERATOR(pg_catalog.=) ", " AND ct.relname OPERATOR(pg_catalog.=) ", None),
    "index": (" AND n.nspname OPERATOR(pg_catalog.=) ", " AND ct.relname OPERATOR(pg_catalog.=) ", None),
    "imported": (" AND fkn.nspname OPERATOR(pg_catalog.=) ", " AND fkc.relname OPERATOR(pg_catalog.=) ", None),
    "exported": (" AND pkn.nspname OPERATOR(pg_catalog.=) ", " AND pkc.relname OPERATOR(pg_catalog.=) ", None),
    "cross": (None, None, None),
    "procs": (" AND n.nspname OPERATOR(pg_catalog.~~) ", " AND p.proname OPERATOR(pg_catalog.~~) ", None),
    "funcs": (" AND n.nspname OPERATOR(pg_catalog.~~) ", " AND p.proname OPERATOR(pg_catalog.~~) ", None),
    "tprivs": (" AND n.nspname OPERATOR(pg_catalog.~~) ", " AND c.relname OPERATOR(pg_catalog.~~) ", None),
    "cprivs": (" AND n.nspname OPERATOR(pg_catalog.=) ", " AND c.relname OPERATOR(pg_catalog.=) ", " AND a.attname OPERATOR(pg_catalog.~~) "),
    "bestrow": (" AND n.nspname OPERATOR(pg_catalog.=) ", " AND ct.relname OPERATOR(pg_catalog.=) ", None),
    "pcols": (" AND n.nspname OPERATOR(pg_catalog.~~) ", " AND p.proname OPERATOR(pg_catalog.~~) ", None),
}


def udts(S, ns=None, name=None, kinds=None, whens=1, first=""):
    """getUDTs' text as pgJDBC writes it: its filters are literals, its quotes doubled (`escapeQuotes`); `kinds` None for both kinds as pgJDBC writes
    them with no types asked, else the list of `c` and `d` it writes for the types asked; the CASE's `when`s repeated `whens` times (pgJDBC writes one
    for each type it has met, 617 after getTypeInfo), `first` written before them."""
    lit = lambda v: "'" + v.replace("'", "''") + "'"
    k = " and t.typtype IN ('c','d')" if kinds is None else " and (false" + "".join(" or t.typtype = '%s'" % x for x in kinds) + " )"
    sql = S["udts"].replace("{kinds}", k).replace("{tn}", "" if name is None else " and t.typname OPERATOR(pg_catalog.~~) " + lit(name))
    sql = sql.replace("{sn}", "" if ns is None else " and n.nspname OPERATOR(pg_catalog.~~) " + lit(ns))
    a, b = sql.index(" when base_type.oid"), sql.index(" else 1111 end from pg_type base_type")
    return sql[:a] + first + sql[a:b] * whens + sql[b:]


def raw(call):
    """The text of tests/clients/pgjdbc.sql's last statement of `call` as pgJDBC sent it, its white space as it was."""
    lines = open(os.path.join(CLIENTS, "pgjdbc.sql")).read().split("\n")
    at = lines.index("-- call: " + call)
    return [l for l in lines[at:] if l and not l.startswith("-- ")][0]


def fill(S, fam, ns=None, rel=None, col=None, types=None, unique=False, pk=(None, None), fk=(None, None)):
    """The statement pgJDBC sends for these arguments (None: no filter, as pgJDBC writes none for a null or empty one) and its parameters. For
    `getCrossReference`, `pk` and `fk` are the schema and table of the referenced and of the referencing table; its order is by the referencing table
    when the referenced one is named."""
    params, parts = [], {}
    if fam == "cross":
        refs = ""
        for v, op in ((pk[0], " AND pkn.nspname OPERATOR(pg_catalog.=) "), (fk[0], " AND fkn.nspname OPERATOR(pg_catalog.=) "),
                      (pk[1], " AND pkc.relname OPERATOR(pg_catalog.=) "), (fk[1], " AND fkc.relname OPERATOR(pg_catalog.=) ")):
            if v is not None:
                params.append(v)
                refs += op + "$%d" % len(params)
        refs += " ORDER BY fkn.nspname,fkc.relname,con.conname,pos.n" if pk[1] is not None else " ORDER BY pkn.nspname,pkc.relname, con.conname,pos.n"
        return squash(S[fam].replace("{refs}", refs)), params
    for key, v, op in (("ns", ns, FILTERS.get(fam, (None,) * 3)[0]), ("rel", rel, FILTERS.get(fam, (None,) * 3)[1]), ("col", col, FILTERS.get(fam, (None,) * 3)[2])):
        if v is None or op is None:
            parts[key] = ""
        else:
            params.append(v)
            parts[key] = op + "$%d" % len(params)
    parts["types"] = "" if types is None else " AND (false" + "".join(" OR " + CLAUSES[t] for t in types) + " )"
    parts["unique"] = " AND i.indisunique " if unique else ""
    sql = S[fam]
    for k, v in parts.items():
        sql = sql.replace("{" + k + "}", v)
    return squash(sql), params


def cases(S):
    """(label, statement, parameters): every call of a GUI's schema browser on the invented tables, and the filters' edges."""
    out = []

    def add(label, fam, **kw):
        sql, params = fill(S, fam, **kw)
        out.append((label, sql, params))
    add("getSchemas", "schemas")
    for p in ("p%", "pub_ic", "%schema", "x"):
        add("getSchemas(%s)" % p, "schemas", ns=p)
    add("getTables(public, %, TABLE VIEW)", "tables", ns="public", rel="%", types=["TABLE", "VIEW"])
    add("getTables(public, %, null)", "tables", ns="public", rel="%")
    add("getTables(public, cr%, null)", "tables", ns="public", rel="cr%")
    add("getTables(public, %, SEQUENCE INDEX)", "tables", ns="public", rel="%", types=["SEQUENCE", "INDEX"])
    add("getTables(public, %, every type)", "tables", ns="public", rel="%", types=list(CLAUSES))
    add("getTables(public, %, no type)", "tables", ns="public", rel="%", types=[])
    add("getTables(public, s_e%, null)", "tables", ns="public", rel="s_e%")
    add("getTables(public, s\\_e%, null)", "tables", ns="public", rel="s\\_e%")
    # (6er: a quote, a backslash and two, which the simple-protocol mode writes into the text as `''` and `E'...\\...'`)
    add("getTables(public, it's%, null)", "tables", ns="public", rel="it's%")
    add("getTables(public, 200 quotes, null)", "tables", ns="public", rel="'" * 200)
    add("getColumns(public, bay\\_a, %)", "columns", ns="public", rel="bay\\_a", col="%")
    add("getTables(public, bay\\\\_a, null)", "tables", ns="public", rel="bay\\\\_a")
    add("getTables(p_bli%, c%, TABLE)", "tables", ns="p_bli%", rel="c%", types=["TABLE"])
    add("getTables(null, cr%, TABLE)", "tables", rel="cr%", types=["TABLE"])
    add("getTables(public, null, TABLE)", "tables", ns="public", types=["TABLE"])
    for t in ("depot", "crate", "Mixed", "plank", "shelf", "bins", "pair", "seqd", "reel", "Tally", "nib", "bay", "bay_a", "Slot", "nothing"):
        add("getColumns(public, %s, %%)" % t, "columns", ns="public", rel=t, col="%")
        add("getPrimaryKeys(public, %s)" % t, "pkeys", ns="public", rel=t)
        add("getIndexInfo(public, %s, false)" % t, "index", ns="public", rel=t)
        add("getIndexInfo(public, %s, true)" % t, "index", ns="public", rel=t, unique=True)
        add("getImportedKeys(public, %s)" % t, "imported", ns="public", rel=t)
        add("getExportedKeys(public, %s)" % t, "exported", ns="public", rel=t)
    add("getColumns(public, stub, %)", "columns", ns="public", rel="stub", col="%")
    add("getColumns(public, %, l%)", "columns", ns="public", rel="%", col="l%")
    add("getColumns(null, depot, null)", "columns", rel="depot")
    add("getColumns(public, _rate, %e%)", "columns", ns="public", rel="_rate", col="%e%")
    add("getColumns(public, Mixed, K__)", "columns", ns="public", rel="Mixed", col="K__")
    add("getPrimaryKeys(null, depot)", "pkeys", rel="depot")
    add("getIndexInfo(null, crate, false)", "index", rel="crate")
    add("getImportedKeys(null, crate)", "imported", rel="crate")
    add("getExportedKeys(null, depot)", "exported", rel="depot")
    add("getPrimaryKeys(PUBLIC, depot)", "pkeys", ns="PUBLIC", rel="depot")
    # getCrossReference (6el): (the referenced table's schema and name, the referencing table's)
    for pk, fk in ((("public", "depot"), ("public", "crate")), (("public", "depot"), ("public", "bay")), (("public", "crate"), ("public", "bay")),
                   (("public", "crate"), ("public", "depot")), (("public", "bay_a"), ("public", "Slot")), (("public", "crate"), ("public", "Mixed")),
                   ((None, "depot"), (None, "crate")), ((None, None), (None, "bay")), (("public", None), ("public", None)), ((None, "depot"), (None, None)),
                   ((None, None), (None, None)), (("", ""), ("", "")), (("PUBLIC", "depot"), ("public", "crate")), (("public", "depot"), ("PUBLIC", "crate")),
                   (("public", "nothing"), ("public", "crate")), (("public", "depot"), ("public", "Bay")), ((None, "depot"), ("public", None)),
                   (("public", None), (None, "bay"))):
        add("getCrossReference(%s, %s, %s, %s)" % tuple("null" if v is None else (v or "''") for v in pk + fk), "cross", pk=pk, fk=fk)
    add("max_index_keys", "maxkeys")
    add("getProcedures(public, %)", "procs", ns="public", rel="%")
    add("getFunctions(public, %)", "funcs", ns="public", rel="%")
    add("getFunctions(public, null)", "funcs", ns="public")
    out.append(("getTypeInfo: each type's name and oid", S["typenames"], []))
    out.append(("getTypeInfo: every type", S["typekinds"], []))
    # 6em
    add("getTablePrivileges(public, %)", "tprivs", ns="public", rel="%")
    add("getTablePrivileges(public, null)", "tprivs", ns="public")
    add("getTablePrivileges(public, cr%)", "tprivs", ns="public", rel="cr%")
    add("getTablePrivileges(PUBLIC, %)", "tprivs", ns="PUBLIC", rel="%")
    add("getTablePrivileges(publi_, M%)", "tprivs", ns="publi_", rel="M%")
    for t, c in (("depot", "%"), ("crate", "%a%"), ("Mixed", None), ("pair", "_"), ("nothing", "%")):
        add("getColumnPrivileges(public, %s, %s)" % (t, c), "cprivs", ns="public", rel=t, col=c)
    add("getColumnPrivileges(null, depot, %)", "cprivs", rel="depot", col="%")
    # (`=`: a table named with a backslash at its end is no pattern)
    add("getColumnPrivileges(public, depot\\, %)", "cprivs", ns="public", rel="depot\\", col="%")
    add("getColumnPrivileges(public, dep_t, %)", "cprivs", ns="public", rel="dep_t", col="%")
    for t in ("depot", "pair", "crate", "Mixed", "seqd", "bins", "nothing"):
        add("getBestRowIdentifier(public, %s)" % t, "bestrow", ns="public", rel=t)
    add("getBestRowIdentifier(null, crate)", "bestrow", rel="crate")
    add("getBestRowIdentifier(public, depot\\)", "bestrow", ns="public", rel="depot\\")
    add("getBestRowIdentifier(public, dep_t)", "bestrow", ns="public", rel="dep_t")
    out.append(("getSQLKeywords", S["keywords"], []))
    out.append(("getDefaultTransactionIsolation", S["isolation"], []))
    out.append(("getMaxTableNameLength", S["namelen"], []))
    # (a table's types too: `line`'s is not visible, `pg_catalog` having a type `line`, which is the one answered)
    for n in ("tid", "int4", "_int8", "int_", "cardinal_number", "sql_identifier", "tables", "_tables", "nothing", "", "depot", "_depot", "line", "_line", "views", "int4\\"):
        out.append(("a type by its name: %s" % (n or "''"), S["typename"], [n]))
    # (6eq) a routine's columns: no row where no system schema is reached
    for ns, rel in (("public", "%"), ("public", None), ("", ""), ("PUBLIC", "%"), ("PG_CATALOG", "%"), ("pub%", "x"), ("p_blic", "f%"), ("pg_temp%", "%"), ("public", "_pg_%")):
        add("getProcedureColumns(%s, %s)" % ("''" if ns == "" else ns, "null" if rel is None else (rel or "''")), "pcols", ns=ns, rel=rel)
    out.append(("getFunctionColumns(public, %) as pgJDBC sent it", raw("getFunctionColumns(public, %, %)"), ["public", "%"]))
    out.append(("getUDTs(public, null)", udts(S, "public"), []))
    out.append(("getUDTs(null, null)", udts(S), []))
    out.append(("getUDTs(information_schema, %_number)", udts(S, "information_schema", "%_number"), []))
    out.append(("getUDTs(null, %e%, STRUCT)", udts(S, None, "%e%", ["c"]), []))
    out.append(("getUDTs(null, null, DISTINCT)", udts(S, None, None, ["d"]), []))
    out.append(("getUDTs(null, null, STRUCT DISTINCT)", udts(S, None, None, ["c", "d"]), []))
    out.append(("getUDTs(null, null, JAVA_OBJECT)", udts(S, None, None, []), []))
    out.append(("getUDTs(p_bl%, d%)", udts(S, "p_bl%", "d%"), []))
    out.append(("getUDTs(null, it's)", udts(S, None, "it's"), []))
    out.append(("getUDTs(null, null) with 649 whens", udts(S, whens=11), []))
    out.append(("getUDTs(public, null) as pgJDBC sent it", raw("getUDTs(public, null)"), []))
    # (a CASE naming no domain's base: `java.sql.Types.OTHER`)
    out.append(("getUDTs(information_schema, null) with bool alone named", udts(S, "information_schema", whens=0, first=" when base_type.oid OPERATOR(pg_catalog.=) 16 then -7"), []))
    out.append(("getUDTs(null, null) over lines", udts(S).replace(" when ", "\n\twhen ").replace(" and ", "\n  and "), []))
    # (the first `when` of a base is the CASE's: `int4` named -5 before pgJDBC's 4)
    out.append(("getUDTs(information_schema, null) with int4 named twice", udts(S, "information_schema", first=" when base_type.oid OPERATOR(pg_catalog.=) 23 then -5"), []))
    return out


def inline(sql, params, int8=False):
    """The text pgJDBC 42.7.15 sends in its simple-protocol mode (`preferQueryMode=simple`, 6er): each `$n` its value written in, `('...')` with each quote
    doubled, `(E'...')` with each backslash doubled too when the value holds one; an `int8` it binds as `('...'::int8)`; a null `(NULL)`."""
    def one(m):
        v = params[int(m.group(1)) - 1]
        if v is None:
            return "(NULL)"
        q = v.replace("'", "''")
        if "\\" in v:
            return "(E'" + q.replace("\\", "\\\\") + "')"
        return "('" + q + ("'::int8)" if int8 else "')")
    return re.sub(r"\$(\d+)", one, sql)


def simple_mode(en, pg, pg_db, major, S, want):
    """6er: every case with a parameter, in the simple-protocol mode: the answer is the extended protocol's in text (recorded); on PostgreSQL 16 too.
    Then the refusals in that mode, each answered by PostgreSQL; and an ordinary statement as pgJDBC writes it, refused where the engine cannot."""
    fails, n = 0, 0
    sent = [(label, inline(sql, params), label.startswith("a type by its name")) for label, sql, params in cases(S) if params]
    for o in ("27", "1007", "00025", " 23 ", "+23", "-0", "4294967295"):
        sent.append(("a type by its oid: %s (int8, text)" % o, inline(S["typeoid"], [o], True), False))
    # (a backslash in `('...')`, which pgJDBC writes as `E'...'`: itself, `standard_conforming_strings` being on)
    sent.append(("getTables(public, s\\_e%, null)", fill(S, "tables", ns="public", rel="%")[0].replace("$1", "('public')").replace("$2", "('s\\_e%')"), False))
    for label, sql, own in sent:
        n += 1
        for who, conn in (("the engine", en), ("PostgreSQL 16", pg if major == 16 else None)):
            if conn is None:
                continue
            r = answer(conn.simple(sql), None if conn is en else pg_db)
            r = own_oids(r, False, 0) if own else r
            if r != want[label]:
                fails += 1
                print("FAIL 6er %s in the simple-protocol mode: %s answers %s\n     PostgreSQL 16.15's (recorded): %s" % (label, who, json.dumps(r)[:800], json.dumps(want[label])[:800]))
    # refused as by the extended protocol; and where the text is not what pgJDBC writes for a value, as any other statement is (a null and an oid with no
    # cast over pg_catalog), or too long (a value of 300 blanks, kept as it is)
    refused = [(label, inline(*fill(S, fam, **kw)), tag) for label, fam, kw, tag in REFUSED + BAD_PATTERNS]
    refused += [("getTables(public, (NULL))", inline(fill(S, "tables", ns="public", rel="%")[0], ["public", None]), "catalog-relation"),
                ("a type by its oid: ('27')", inline(S["typeoid"], ["27"]), "catalog-relation"),
                ("getTables(public, % and 300 blanks)", inline(*fill(S, "tables", ns="public", rel="%" + " " * 300)), "engine-too-big"),
                ("getTables('public', '%'), with no parentheses", fill(S, "tables", ns="public", rel="%")[0].replace("$1", "'public'").replace("$2", "'%'"), "catalog-relation"),
                # (an ordinary statement as pgJDBC writes it: a `float8`, which the engine has not)
                ("select ('2.5'::double precision)", "select ('2.5'::double precision)", "unknown-type")]
    # (a value whose quote is not closed: PostgreSQL's syntax error, the engine's refusal by its lexer)
    sql = fill(S, "tables", ns="public", rel="%")[0].replace("$1", "('public')").replace(" AND c.relname OPERATOR(pg_catalog.~~) $2", " AND c.relname OPERATOR(pg_catalog.~~) ('%")
    r, p = answer(en.simple(sql)), answer(pg.simple(sql)) if pg else ["E", "42601"]
    if not r[2].startswith("cancho-db: refused ") or p[:2] != ["E", "42601"]:
        fails += 1
        print("FAIL 6er a value whose quote is not closed: %r (PostgreSQL: %r)" % (r, p))
    for label, sql, tag in refused:
        r = answer(en.simple(sql))
        if tag_of(r) != tag:
            fails += 1
            print("FAIL 6er %s in the simple-protocol mode: %r, not %s" % (label, r, tag))
        if pg:
            p = answer(pg.simple(sql))
            if p[0] == "E" and (tag != "catalog-pattern" or p[1] != "22025"):
                fails += 1
                print("FAIL 6er %s: PostgreSQL does not answer it: %r" % (label, p))
    # (6eu: an escape string pgJDBC does not write, a lone backslash before `_`, which is `_`; an ordinary statement as pgJDBC writes it, a value with a
    # backslash, and with a quote too: each written as a plain string before it is read, and answered as PostgreSQL answers it)
    live = [("getTables(public, (E'bay\\_a'))", fill(S, "tables", ns="public", rel="%")[0].replace("$1", "('public')").replace("$2", "(E'bay\\_a')")),
            ("select (E'a\\\\b')", "select k from bins where d = (E'a\\\\b')"),
            ("select (E'a''\\\\b')", "select d from bins where d <> (E'a''\\\\b') order by d"),
            # (6ew) `setBigDecimal`'s values as pgJDBC writes them, `numeric`s
            ("select ('1.5'::numeric)", "select ('1.5'::numeric), k * ('-0.50'::numeric) from bins where k > ('0.5'::numeric) order by k")]
    for label, sql in live:
        r = answer(en.simple(sql))
        p = answer(pg.simple(sql), pg_db) if pg else r
        if r != p or r[0] == "E":
            fails += 1
            print("FAIL 6eu %s in the simple-protocol mode: %r\n     PostgreSQL: %r" % (label, r, p))
    print("engine_jdbcmeta: %d statements in the simple-protocol mode, their values written into the text, answered as by the extended protocol "
          "(PostgreSQL 16.15's recorded answers); %d refused with their tags, PostgreSQL answering each; a value whose quote is not closed refused; %d "
          "with an escape string or a `numeric` answered as PostgreSQL answers them" % (n, len(refused), len(live)))
    return fails


# a null parameter: no row passes its filter
NULLS = [("getTables(public, null-valued)", "tables", dict(ns="public", rel="%"), [None, "%"]),
         ("getCrossReference(public, depot, public, null-valued)", "cross", dict(pk=("public", "depot"), fk=("public", "crate")), ["public", "public", "depot", None]),
         ("getCrossReference(null-valued, depot, null, crate)", "cross", dict(pk=("public", "depot"), fk=(None, "crate")), [None, "depot", "crate"]),
         ("getTablePrivileges(public, null-valued)", "tprivs", dict(ns="public", rel="%"), ["public", None]),
         ("getColumnPrivileges(public, depot, null-valued)", "cprivs", dict(ns="public", rel="depot", col="%"), ["public", "depot", None]),
         ("getBestRowIdentifier(null-valued, depot)", "bestrow", dict(ns="public", rel="depot"), [None, "depot"]),
         ("getProcedureColumns(public, null-valued)", "pcols", dict(ns="public", rel="%"), ["public", None]),
         ("getProcedureColumns(null-valued, %)", "pcols", dict(ns="public", rel="%"), [None, "%"])]

# (label, family, filters, tag): refused, PostgreSQL answering
REFUSED = [
    ("getTables(null, %, null)", "tables", dict(rel="%"), "catalog-system"),
    ("getTables(%, %, SYSTEM TABLE)", "tables", dict(ns="%", rel="%", types=["SYSTEM TABLE"]), "catalog-system"),
    ("getTables(pg_catalog, pg%, SYSTEM INDEX)", "tables", dict(ns="pg_catalog", rel="pg%", types=["SYSTEM INDEX"]), "catalog-system"),
    ("getTables(information_schema, %s, SYSTEM VIEW)", "tables", dict(ns="information_schema", rel="%s", types=["SYSTEM VIEW"]), "catalog-system"),
    ("getTables(null, pg_t%, SYSTEM TOAST TABLE)", "tables", dict(rel="pg_t%", types=["SYSTEM TOAST TABLE"]), "catalog-system"),
    ("getTables(information_schema, %, null)", "tables", dict(ns="information_schema", rel="%"), "catalog-system"),
    ("getTables(information_schema, sql%, SYSTEM TABLE)", "tables", dict(ns="information_schema", rel="sql%", types=["SYSTEM TABLE"]), "catalog-system"),
    ("getColumns(null, _g_class, %)", "columns", dict(rel="_g_class", col="%"), "catalog-system"),
    ("getColumns(null, %, %)", "columns", dict(rel="%", col="%"), "catalog-system"),
    ("getColumns(null, tables, %)", "columns", dict(rel="tables", col="%"), "catalog-system"),
    ("getColumns(pg_catalog, pg_class, %)", "columns", dict(ns="pg_catalog", rel="pg_class", col="%"), "catalog-system"),
    ("getPrimaryKeys(null, pg_class)", "pkeys", dict(rel="pg_class"), "catalog-system"),
    ("getIndexInfo(pg_catalog, pg_class)", "index", dict(ns="pg_catalog", rel="pg_class"), "catalog-system"),
    ("getProcedures(%, %)", "procs", dict(ns="%", rel="%"), "catalog-system"),
    ("getFunctions(null, abs)", "funcs", dict(rel="abs"), "catalog-system"),
    ("getColumns(public, gen, %): a generated column", "columns", dict(ns="public", rel="gen", col="%"), "catalog-column"),
    ("getTablePrivileges(null, %)", "tprivs", dict(rel="%"), "catalog-system"),
    ("getTablePrivileges(p%, %)", "tprivs", dict(ns="p%", rel="%"), "catalog-system"),
    ("getTablePrivileges(information_schema, tables)", "tprivs", dict(ns="information_schema", rel="tables"), "catalog-system"),
    ("getColumnPrivileges(null, pg_class, %)", "cprivs", dict(rel="pg_class", col="%"), "catalog-system"),
    ("getColumnPrivileges(pg_catalog, pg_class, %)", "cprivs", dict(ns="pg_catalog", rel="pg_class", col="%"), "catalog-system"),
    ("getBestRowIdentifier(pg_catalog, pg_class)", "bestrow", dict(ns="pg_catalog", rel="pg_class"), "catalog-system"),
    ("getBestRowIdentifier(null, pg_toast_2619)", "bestrow", dict(rel="pg_toast_2619"), "catalog-system"),
    # (6eq: `pg_catalog`'s 3,286 routines and `information_schema`'s 11, named anything)
    ("getProcedureColumns(null, null)", "pcols", {}, "catalog-system"),
    ("getProcedureColumns(null, abs)", "pcols", dict(rel="abs"), "catalog-system"),
    ("getProcedureColumns(%, %)", "pcols", dict(ns="%", rel="%"), "catalog-system"),
    ("getProcedureColumns(pg_catalog, abs)", "pcols", dict(ns="pg_catalog", rel="abs"), "catalog-system"),
    ("getProcedureColumns(pg\\_%, %)", "pcols", dict(ns="pg\\_%", rel="%"), "catalog-system"),
    ("getProcedureColumns(information_schema, %)", "pcols", dict(ns="information_schema", rel="%"), "catalog-system"),
    ("getProcedureColumns(%_schema, _pg_%)", "pcols", dict(ns="%_schema", rel="_pg_%"), "catalog-system"),
    # (one ORDER BY column that rows of two tables share: PostgreSQL's order among them is its plan's)
    ("getColumnPrivileges(public, null, %)", "cprivs", dict(ns="public", col="%"), "engine-order-dependent"),
    ("getBestRowIdentifier(public, null)", "bestrow", dict(ns="public"), "engine-order-dependent"),
]
# a pattern that ends in its escape, which the engine refuses: PostgreSQL 16 answers `c%\\` with 22025 and
# `crate\\` with no rows (its planner makes the pattern an equality, and the matcher never reaches the escape)
BAD_PATTERNS = [("getTables(public, c%\\)", "tables", dict(ns="public", rel="c%\\"), "catalog-pattern"),
                ("getTables(public, crate\\)", "tables", dict(ns="public", rel="crate\\"), "catalog-pattern"),
                ("getTablePrivileges(public, c%\\)", "tprivs", dict(ns="public", rel="c%\\"), "catalog-pattern"),
                ("getColumnPrivileges(public, depot, l%\\)", "cprivs", dict(ns="public", rel="depot", col="l%\\"), "catalog-pattern"),
                ("getProcedureColumns(public, f%\\)", "pcols", dict(ns="public", rel="f%\\"), "catalog-pattern"),
                ("getProcedureColumns(p%\\, %)", "pcols", dict(ns="p%\\", rel="%"), "catalog-pattern")]
# while the connection holds a temporary table
TEMPORARY = [("getSchemas", "schemas", {}, "catalog-temporary"),
             ("getColumns(null, depot, %)", "columns", dict(rel="depot", col="%"), "catalog-temporary"),
             ("getTables(pg_temp%, %, TEMPORARY TABLE)", "tables", dict(ns="pg_temp%", rel="%", types=["TEMPORARY TABLE"]), "catalog-temporary"),
             ("getTypeInfo: each type's name and oid", "typenames", None, "catalog-temporary"),
             ("getTypeInfo: every type", "typekinds", None, "catalog-temporary"),
             ("getImportedKeys(null, crate)", "imported", dict(rel="crate"), "catalog-temporary"),
             ("getCrossReference(null, depot, pg_temp_3, crate)", "cross", dict(pk=(None, "depot"), fk=("pg_temp_3", "crate")), "catalog-temporary"),
             ("getCrossReference(null, depot, pg_toast_temp_3, crate)", "cross", dict(pk=(None, "depot"), fk=("pg_toast_temp_3", "crate")), "catalog-temporary"),
             ("getTablePrivileges(pg_temp%, %)", "tprivs", dict(ns="pg_temp%", rel="%"), "catalog-temporary")]
# answered while the connection holds a temporary table, as without one: a schema filter that no temporary schema passes, on either side
TEMPORARY_ANSWERED = [("getImportedKeys(public, crate)", "imported", dict(ns="public", rel="crate")),
                      ("getCrossReference(null, depot, public, null)", "cross", dict(pk=(None, "depot"), fk=("public", None))),
                      ("getCrossReference(public, null, null, bay)", "cross", dict(pk=("public", None), fk=(None, "bay"))),
                      ("getTablePrivileges(public, %)", "tprivs", dict(ns="public", rel="%")),
                      ("getColumnPrivileges(public, depot, %)", "cprivs", dict(ns="public", rel="depot", col="%")),
                      ("getBestRowIdentifier(public, depot)", "bestrow", dict(ns="public", rel="depot")),
                      ("getProcedureColumns(public, %)", "pcols", dict(ns="public", rel="%")),
                      ("getProcedureColumns(pg_temp%, %)", "pcols", dict(ns="pg_temp%", rel="%"))]


class Conn:
    def __init__(self, port, db):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=30)
        body = struct.pack(">I", 196608) + b"user\0postgres\0database\0" + db.encode() + b"\0client_encoding\0UTF8\0DateStyle\0ISO\0TimeZone\0Etc/UTC\0\0"
        self.s.sendall(struct.pack(">I", len(body) + 4) + body)
        self.buf = b""
        self.read()

    def read(self):
        out = []
        while True:
            while len(self.buf) < 5 or len(self.buf) < 1 + struct.unpack(">I", self.buf[1:5])[0]:
                d = self.s.recv(65536)
                if not d:
                    return out
                self.buf += d
            n = struct.unpack(">I", self.buf[1:5])[0]
            t, b = self.buf[:1].decode(), self.buf[5:1 + n]
            self.buf = self.buf[1 + n:]
            out.append((t, b))
            if t == "Z":
                return out

    def simple(self, sql):
        self.s.sendall(message(b"Q", sql.encode() + b"\0"))
        return self.read()

    def extended(self, sql, params, binary=False, types=None):
        """Parse (each parameter declared `varchar`, as pgJDBC declares its metadata's), Bind (the values as text; the results in text, all binary, or by a code for each column),
        Describe of the portal, Execute, Sync."""
        types = [VARCHAR] * len(params) if types is None else types
        p = b"\0" + sql.encode() + b"\0" + struct.pack(">H", len(types)) + b"".join(struct.pack(">I", t) for t in types)
        # (a value given as bytes is sent in binary, as pgJDBC sends an `int8` it declares)
        b = b"\0\0" + struct.pack(">H", len(params)) + b"".join(struct.pack(">H", 1 if isinstance(v, bytes) else 0) for v in params) + struct.pack(">H", len(params))
        for v in params:
            v = v.encode() if isinstance(v, str) else v
            b += struct.pack(">i", -1) if v is None else struct.pack(">i", len(v)) + v
        if isinstance(binary, list):
            b += struct.pack(">H", len(binary)) + b"".join(struct.pack(">H", f) for f in binary)
        else:
            b += struct.pack(">HH", 1, 1) if binary else struct.pack(">H", 0)
        self.s.sendall(message(b"P", p) + message(b"B", b) + message(b"D", b"P\0") + message(b"E", b"\0\0\0\0\0") + message(b"S", b""))
        return self.read()

    def described(self, name, sql, n, types=None):
        """Parse of a named statement and a Describe of it, as pgJDBC prepares a statement on the server; then Close."""
        types = [VARCHAR] * n if types is None else types
        p = name + b"\0" + sql.encode() + b"\0" + struct.pack(">H", n) + b"".join(struct.pack(">I", t) for t in types)
        self.s.sendall(message(b"P", p) + message(b"D", b"S" + name + b"\0") + message(b"S", b""))
        got = self.read()
        self.s.sendall(message(b"C", b"S" + name + b"\0") + message(b"S", b""))
        self.read()
        return got

    def close(self):
        try:
            self.s.sendall(message(b"X", b""))
            self.s.close()
        except OSError:
            pass


def answer(msgs, db=None):
    """An answer as [description, rows, tag] (each column's name, type, size, modifier and format: not its table and number, 6ei 1), or ["E", code,
    message]. The database's name `db` is the branch's, `main`, in a value."""
    desc, rows, tag = None, [], None
    for t, b in msgs:
        if t == "E":
            fields = dict((f[:1], f[1:]) for f in b.split(b"\0") if f)
            return ["E", fields.get(b"C", b"").decode(), fields.get(b"M", b"").decode()]
        if t == "T":
            n, at, desc = struct.unpack(">H", b[:2])[0], 2, []
            for _ in range(n):
                e = b.index(b"\0", at)
                name = b[at:e].decode()
                _, _, oid, size, mod, fmt = struct.unpack(">IhIhih", b[e + 1:e + 19])
                desc.append([name, oid, size, mod, fmt])
                at = e + 19
        elif t == "D":
            n, at, vals = struct.unpack(">H", b[:2])[0], 2, []
            for _ in range(n):
                ln = struct.unpack(">i", b[at:at + 4])[0]
                v = b[at + 4:at + 4 + ln] if ln >= 0 else None
                at += 4 + max(ln, 0)
                if v is not None and db is not None and v == db.encode():
                    v = b"main"
                vals.append(None if v is None else v.hex())
            rows.append(vals)
        elif t == "C":
            tag = b.rstrip(b"\0").decode()
    return [desc, rows, tag]


BINS = "select k, a, b, c, d, e, f, g from bins order by k"
# (6er) statements an application prepares, as pgJDBC's simple-protocol mode writes them: an integer with its cast (`int2`, `int4`, `int8`, PostgreSQL's names),
# a boolean's, a text and a null as they are
ORDINARY = ["select k, a, b, d from bins where k = ('7'::int4) or a = ('32767'::int2) or b = ('-9223372036854775807'::int8) order by k",
            "select k from bins where c = ('TRUE'::boolean) and d = ('x') and g is not null",
            "select k from bins where d = (NULL) or k = ('-2147483648'::int4)",
            "select ('-5'::int4), ('5'::int8), ('5'::int2), ('it''s')",
            "select cast(a as int4), b::int8, k::int8 + ('1'::int2) from bins order by k"]


# (6et) statements an application prepares, each parameter declared `varchar` (as pgJDBC's `setString` declares it) unless its types are given: compared,
# matched, joined, given back (an item that is the parameter alone is `varchar`, named `?column?`), cast, through a derived table, written; the writes on
# `plank`, undone by the last
SET_STRING = [("select k, d from bins where d = $1 order by k", ["x"], None),
           ("select k from bins where d like $1 or d in ($2, $3) or d >= $4 and d < $5 order by k", ["%", "x", "", "a", "y"], None),
           ("select k from bins where d = $1", [None], None),
           ("select $1, $2 as v, $3 ::text, '0'::text, k from bins where d = $4 order by k", ["it's", "", "b", "x"], None),
           ("select $1, $2 as v", ["a", "b"], None),
           ("select case when d = $1 then 1 else 2 end from bins order by k", ["x"], None),
           ("select upper($1) || d, length($1), $1 = d, d || $1 from bins where d is not null order by k", ["x"], None),
           ("select k from bins where k = $1::integer or e > $2::timestamptz or c = cast($3 as boolean) or b = $4 order by k",
            ["7", "2001-01-01 00:00:00+00", "t", "-1"], [1043, 1043, 1043, 20]),
           ("select $1::varchar, cast($2 as varchar), $3::varchar from bins where k = 0", ["a", "b", "c"], [1043, 1043, 0]),
           ("select x, k from (select $1 as x, k from bins) s order by k", ["q"], None),
           ("select d, $1 as v from bins group by d order by d", ["v"], None),
           ("select b1.k from bins b1 join bins b2 on b1.k = b2.k and b2.d = $1 where exists (select 1 from bins b3 where b3.d = $2) order by 1", ["x", ""], None),
           ("insert into plank (a, b) values (100, $1) returning a, b, $1", ["x"], None),
           ("update plank set b = $1 where a = 100 and b = $2", ["z", "x"], None),
           ("delete from plank where a = $1::integer and b = $2", ["100", "z"], None),
           # (6ex) an item whose type is its arguments' or results': the first with a type gives it, a CASE's ELSE first; `nullif` a text
           ("select coalesce($1, d), coalesce(d, $1), greatest($1, d), least(d, $1) from bins order by k", ["m"], None),
           ("select nullif($1, 'x'), nullif($2, 'x')", ["x", "y"], None),
           ("select case when k = 7 then $1 else d end, case when k = 7 then 'q' else $1 end from bins order by k", ["v"], None)]
# (6et) PostgreSQL's errors, held by their code: a text compared with an integer, a time or a boolean (42883), stored in an integer column (42804)
SET_STRING_ERRORS = [("select k from bins where k = $1", ["7"]), ("select k from bins where b = $1", ["7"]), ("select k from bins where e = $1", ["2001-01-01"]),
                  ("select k from bins where c = $1", ["t"]), ("select $1 + 1", ["1"]), ("insert into plank (a, b) values ($1, 'x')", ["101"]),
                  ("update bins set a = $1 where k = 0", ["1"])]
# (6et) refused `engine-unsupported`: a cast to `varchar` of what is not a parameter; PostgreSQL answers it
SET_STRING_REFUSED = [("select d::varchar, $1 from bins order by k", "engine-unsupported")]


def own_oids(r, binary, at=None):
    """`getTypeInfo`'s answer with the oid of each type a table made written `table's`: PostgreSQL's are its next free ones, the engine's its own (6ej 3).
    Their order is in the answer."""
    if r[0] == "E":
        return r
    if at is None:
        at = len(r[0]) - 1 if r[0] else 0
    for v in r[1]:
        o = int(v[at], 16) if binary else int(bytes.fromhex(v[at]).decode())
        if o >= 16384:
            v[at] = "table's"
    return r


def run_all(conn, S, db=None):
    """Every case's answer, in text and in binary; the SELECT of `bins` in binary; the Describe of each family's statement."""
    got = {}
    for label, sql, params in cases(S):
        got[label] = answer(conn.extended(sql, params), db)
        got[label + " [binary]"] = answer(conn.extended(sql, params, True), db)
        if label.startswith("getTypeInfo"):
            got[label] = own_oids(got[label], False)
            got[label + " [binary]"] = own_oids(got[label + " [binary]"], True)
        if label.startswith("a type by its name"):
            got[label] = own_oids(got[label], False, 0)
            got[label + " [binary]"] = own_oids(got[label + " [binary]"], True, 0)
    for label, fam, kw, vals in NULLS:
        sql, _ = fill(S, fam, **kw)
        got[label] = answer(conn.extended(sql, vals), db)
    got["select of bins [binary]"] = answer(conn.extended(BINS, [], True), db)
    got["select of bins"] = answer(conn.extended(BINS, []), db)
    got["select of bins [binary, text, ...]"] = answer(conn.extended(BINS, [], [1, 0] * 4), db)
    for sql in ORDINARY:
        got["simple: " + sql] = answer(conn.simple(sql), db)
    for sql, params, types in SET_STRING:
        # (the engine describes no `returning`: 6da)
        if " returning " not in sql:
            msgs = conn.described(b"S_2", sql, len(params), types)
            got["varchar: Describe of " + sql] = [[t, b.hex()] for t, b in msgs if t in "tn"] + [answer(msgs)[:2]]
        got["varchar: " + sql] = answer(conn.extended(sql, params, types=types), db)
        if not sql.startswith(("insert", "update", "delete")):
            got["varchar: " + sql + " [binary]"] = answer(conn.extended(sql, params, True, types), db)
    for sql, params in SET_STRING_ERRORS:
        got["varchar: " + sql] = answer(conn.extended(sql, params), db)[:2]
    for fam in ("schemas", "tables", "columns", "pkeys", "index", "imported", "exported", "cross", "tprivs", "cprivs", "bestrow", "pcols"):
        sql, params = fill(S, fam, ns="public", rel="crate", col="%", pk=("public", "depot"), fk=("public", "crate"))
        msgs = conn.described(b"S_1", sql, len(params))
        got["Describe of %s" % fam] = [[t, b.hex()] for t, b in msgs if t in "t"] + [answer(msgs)]
    for fam in ("typename", "keywords", "isolation", "namelen"):
        msgs = conn.described(b"S_1", S[fam], 1 if fam == "typename" else 0)
        got["Describe of %s" % fam] = [[t, b.hex()] for t, b in msgs if t in "t"] + [answer(msgs)]
    # (6em) a type by its oid as pgJDBC asks it: the parameter declared `int8`, its value in binary
    for o in (27, 23, 0):
        got["a type by its oid: %d (int8, binary)" % o] = answer(conn.extended(S["typeoid"], [struct.pack(">q", o)], types=[20]), db)
    got["a type by its oid: null (int8)"] = answer(conn.extended(S["typeoid"], [None], types=[20]), db)
    for o in ("27", "1007", "00025", " 23 ", "+23", "-0", "4294967295"):
        got["a type by its oid: %s (int8, text)" % o] = answer(conn.extended(S["typeoid"], [o], types=[20]), db)
    return got


def ddl(conn):
    for d in DDL:
        r = answer(conn.simple(d))
        if r[0] == "E":
            raise SystemExit("engine_jdbcmeta: %r: %r" % (d, r))


def fresh_pg(name):
    q = ["psql", "-X", "-q", "-h", "127.0.0.1", "-p", str(PG), "-U", "postgres", "-d", "postgres"]
    subprocess.run(q + ["-c", "drop database if exists %s" % name, "-c", "create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" % name],
                   capture_output=True)


def drop_pg(name):
    subprocess.run(["psql", "-X", "-q", "-h", "127.0.0.1", "-p", str(PG), "-U", "postgres", "-d", "postgres", "-c", "drop database if exists %s" % name],
                   capture_output=True)


def pg_major():
    if subprocess.run(["pg_isready", "-h", "127.0.0.1", "-p", str(PG)], capture_output=True).returncode != 0:
        return 0
    q = ["psql", "-X", "-q", "-h", "127.0.0.1", "-p", str(PG), "-U", "postgres", "-d", "postgres", "-Atc", "show server_version_num"]
    return int(subprocess.run(q, capture_output=True, text=True).stdout.strip() or "0") // 10000


def record():
    if pg_major() != 16:
        raise SystemExit("engine_jdbcmeta --record: no PostgreSQL 16 on port %d" % PG)
    db = os.environ.get("E2E_DB", "cdb_e2e") + "_jdbcmeta"
    fresh_pg(db)
    c = Conn(PG, db)
    ddl(c)
    got = run_all(c, statements(), db)
    c.close()
    drop_pg(db)
    with open(RECORDING, "w") as f:
        # (one answer to a line)
        f.write("{\n" + ",\n".join("%s: %s" % (json.dumps(k), json.dumps(got[k])) for k in sorted(got)) + "\n}\n")
        f.write("\n")
    print("engine_jdbcmeta: %d answers of PostgreSQL 16 recorded in %s" % (len(got), RECORDING))


def tag_of(r):
    return r[2].replace("cancho-db: refused ", "") if r[0] == "E" and r[2].startswith("cancho-db: refused ") else None


def compare(srv_port, pg_db, major, S):
    fails = 0
    want = json.load(open(RECORDING))
    en = Conn(srv_port, "main")
    ddl(en)
    got = run_all(en, S)
    for label in sorted(set(want) | set(got)):
        if got.get(label) != want.get(label):
            fails += 1
            print("FAIL 6ei %s: the engine answers %s\n     PostgreSQL 16.15's (recorded): %s" % (label, json.dumps(got.get(label))[:1500], json.dumps(want.get(label))[:1500]))
    print("engine_jdbcmeta: %d answers of the server held to PostgreSQL 16.15's (%d statements, in text and in binary; Describes; a null value)"
          % (len(want), len(cases(S))))
    pg = None
    if pg_db:
        pg = Conn(PG, pg_db)
        ddl(pg)
        live = run_all(pg, S, pg_db)
        for label in sorted(want):
            if live.get(label) != want[label]:
                if major == 16:
                    fails += 1
                    print("FAIL 6ei %s: PostgreSQL 16 answers %s, not what is recorded" % (label, json.dumps(live.get(label))[:800]))
                else:
                    print("     6ei %s: PostgreSQL %d answers %s (16.15's is recorded)" % (label, major, json.dumps(live.get(label))[:800]))
    fails += simple_mode(en, pg, pg_db, major, S, want)
    # refused, each with its tag; PostgreSQL answers each
    refused = REFUSED + BAD_PATTERNS
    for label, fam, kw, tag in refused:
        sql, params = fill(S, fam, **kw)
        r = answer(en.extended(sql, params))
        if tag_of(r) != tag or r[1] != "0A000":
            fails += 1
            print("FAIL 6ei %s: refused %s, not %r" % (label, tag, r))
        if pg:
            p = answer(pg.extended(sql, params))
            # a pattern ending in its escape: PostgreSQL's answer depends on its plan (22025 when the
            # matcher reaches the escape with text left, else no rows); every other refusal is answered
            if p[0] == "E" and (tag != "catalog-pattern" or p[1] != "22025"):
                fails += 1
                print("FAIL 6ei %s: PostgreSQL does not answer it: %r" % (label, p))
    # (6et) a cast to `varchar` of what is not a parameter
    for sql, tag in SET_STRING_REFUSED:
        r = answer(en.extended(sql, ["x"]))
        if tag_of(r) != tag:
            fails += 1
            print("FAIL 6et %s: %r, not %s" % (sql, r, tag))
        if pg and answer(pg.extended(sql, ["x"]))[0] == "E":
            fails += 1
            print("FAIL 6et %s: PostgreSQL does not answer it" % sql)
    # a column asked in binary whose binary form the engine does not write; and a write asked so
    r = answer(en.extended("select k, interval '1 day' from bins order by k", [], True))
    w = answer(en.extended("insert into plank values (90, 'x') returning a", [], True))
    after = answer(en.extended("select count(*) from plank where a = 90", []))
    if tag_of(r) != "binary-format" or tag_of(w) != "binary-format" or after[1] != [[b"0".hex()]]:
        fails += 1
        print("FAIL 6ei binary results: an interval %r, a write %r (then %r)" % (r, w, after))
    # the connection's temporary table: what PostgreSQL lists under its backend's schema
    t = Conn(srv_port, "main")
    if answer(t.simple("create temp table scratch as select 1 as k"))[0] == "E":
        fails += 1
        print("FAIL 6ei a temporary table is not made")
    for label, fam, kw, tag in TEMPORARY:
        sql, params = (S[fam], []) if kw is None else fill(S, fam, **kw)
        r = answer(t.extended(sql, params))
        if tag_of(r) != tag:
            fails += 1
            print("FAIL 6ei with a temporary table, %s: %r, not %s" % (label, r, tag))
    sql, params = fill(S, "tables", ns="public", rel="%")
    if answer(t.extended(sql, params)) != want["getTables(public, %, null)"]:
        fails += 1
        print("FAIL 6ei with a temporary table, getTables(public, %, null) is not answered as without one")
    for label, fam, kw in TEMPORARY_ANSWERED:
        sql, params = fill(S, fam, **kw)
        if answer(t.extended(sql, params)) != want[label]:
            fails += 1
            print("FAIL 6el with a temporary table, %s is not answered as without one" % label)
    # (6em) a type looked up, and getUDTs listing composite types, while the connection's temporary table has its row type in its backend's schema
    for label, sql, params, tag in (("a type by its name: tid", S["typename"], ["tid"], "catalog-temporary"),
                                    ("getUDTs(null, null)", udts(S), [], "catalog-temporary"), ("getUDTs(p%, null)", udts(S, "p%"), [], "catalog-temporary"),
                                    ("getUDTs(public, null)", udts(S, "public"), [], None), ("getUDTs(null, null, DISTINCT)", udts(S, None, None, ["d"]), [], None)):
        r = answer(t.extended(sql, params))
        if tag is not None and tag_of(r) != tag or tag is None and r != want[label]:
            fails += 1
            print("FAIL 6em with a temporary table, %s: %r, not %s" % (label, r, tag or "as without one"))
    t.close()
    # (6em) refused where PostgreSQL answers, or fails with its own error (a pattern ending in its escape; an oid that is no integer: 22P02)
    for label, sql, params, types, tag, err in (("getUDTs(null, c%\\)", udts(S, None, "c%\\"), [], None, "catalog-pattern", "22025"),
                                                ("getUDTs(c%\\, null)", udts(S, "c%\\"), [], None, "catalog-pattern", "22025"),
                                                ("getUDTs(null, %) with a literal over 256 bytes", udts(S, None, "%" + "x" * 300), [], None, "engine-too-big", None),
                                                # (an oid that is no int8: PostgreSQL's own error at the Bind, its message too, 6ey 4)
                                                ("a type by its oid: x", S["typeoid"], ["x"], [20], "22P02", "22P02"),
                                                ("a type by its oid: 2 3", S["typeoid"], ["2 3"], [20], "22P02", "22P02"),
                                                ("a type by its oid: -1 (int8, binary)", S["typeoid"], [struct.pack(">q", -1)], [20], "catalog-oid", "22003"),
                                                ("a type by its oid: 4294967296", S["typeoid"], ["4294967296"], [20], "catalog-oid", "22003"),
                                                # (an int8 the Bind takes, in a form the oid's reading does not: PostgreSQL answers int8's row)
                                                ("a type by its oid: 0x14", S["typeoid"], ["0x14"], [20], "catalog-oid", None),
                                                # (6eq: a filter of 300 bytes, of either)
                                                ("getProcedureColumns(public, 300 bytes)", fill(S, "pcols", ns="public", rel="f" * 300)[0], ["public", "f" * 300], None, "engine-too-big", None),
                                                ("getProcedureColumns(300 bytes, %)", fill(S, "pcols", ns="p" * 300, rel="%")[0], ["p" * 300, "%"], None, "engine-too-big", None),
                                                # (another statement: as any over `pg_type`)
                                                ("getUDTs(null, null) limit 1", udts(S) + " limit 1", [], None, "catalog-relation", None)):
        r = answer(en.extended(sql, params, types=types))
        if (r[:2] != ["E", tag] or r[2] != 'invalid input syntax for type bigint: "%s"' % params[0]) if tag[0].isdigit() else tag_of(r) != tag:
            fails += 1
            print("FAIL 6em %s: %r, not %s" % (label, r, tag))
        if pg:
            p = answer(pg.extended(sql, params, types=types))
            if p[0] == "E" and p[1] != err or tag[0].isdigit() and p != r:
                fails += 1
                print("FAIL 6em %s: PostgreSQL does not answer it: %r" % (label, p))
    print("engine_jdbcmeta: %d refused with their tags (PostgreSQL answers each, a pattern ending in its escape by its plan, an oid out of range with its error, an oid in hex), 2 oids "
          "that are no int8 with PostgreSQL's 22P02 at the Bind; %d with the connection's temporary table; %d cast to varchar engine-unsupported; an interval and a "
          "write asked in binary refused binary-format" % (len(refused) + 9, len(TEMPORARY) + 3, len(SET_STRING_REFUSED)))
    # a table whose array PostgreSQL names otherwise than `_` and its name (6ej 3): refused while it is there; PostgreSQL answers
    for name in ("_under", "l" * 63):
        for fam in ("typenames", "typekinds"):
            made = answer(en.simple('create table "%s" (k integer primary key)' % name))
            r = answer(en.extended(S[fam], []))
            answer(en.simple('drop table "%s"' % name))
            if made[0] == "E" or tag_of(r) != "catalog-system":
                fails += 1
                print("FAIL 6ej getTypeInfo with a table %s: %r (made: %r), not catalog-system" % (name[:8], r, made))
            if pg:
                answer(pg.simple('create table "%s" (k integer primary key)' % name))
                p = answer(pg.extended(S[fam], []))
                answer(pg.simple('drop table "%s"' % name))
                if p[0] == "E":
                    fails += 1
                    print("FAIL 6ej PostgreSQL does not answer getTypeInfo with a table %s: %r" % (name[:8], p))
    print("engine_jdbcmeta: getTypeInfo with a table named `_under`, or of 63 bytes, refused catalog-system")
    # a reference whose name PostgreSQL would cut (6el): every call that lists it refused catalog-system; PostgreSQL answers
    long_t, long_c = "w" * 40, "c" * 20
    made = answer(en.simple("create table %s (id integer primary key, %s bigint references depot)" % (long_t, long_c)))
    if pg:
        answer(pg.simple("create table %s (id integer primary key, %s bigint references depot)" % (long_t, long_c)))
    for label, fam, kw in (("getImportedKeys(public, w...)", "imported", dict(ns="public", rel=long_t)), ("getExportedKeys(public, depot)", "exported", dict(ns="public", rel="depot")),
                           ("getCrossReference(public, depot, public, w...)", "cross", dict(pk=("public", "depot"), fk=("public", long_t)))):
        sql, params = fill(S, fam, **kw)
        r = answer(en.extended(sql, params))
        if made[0] == "E" or tag_of(r) != "catalog-system":
            fails += 1
            print("FAIL 6el %s with a reference PostgreSQL names cut: %r (made: %r), not catalog-system" % (label, r, made))
        if pg:
            p = answer(pg.extended(sql, params))
            if p[0] == "E" or not p[1]:
                fails += 1
                print("FAIL 6el PostgreSQL does not list %s's reference named cut: %r" % (label, p))
    answer(en.simple("drop table %s" % long_t))
    if pg:
        answer(pg.simple("drop table %s" % long_t))
    # a filter of the referencing table's schema or name too long to be read: engine-too-big (PostgreSQL: no rows)
    for fk in (("x" * 300, "crate"), ("public", "x" * 300)):
        sql, params = fill(S, "cross", pk=("public", "depot"), fk=fk)
        r = answer(en.extended(sql, params))
        if tag_of(r) != "engine-too-big":
            fails += 1
            print("FAIL 6el getCrossReference with a filter of 300 bytes: %r, not engine-too-big" % (r,))
    print("engine_jdbcmeta: the references of a table whose constraint PostgreSQL would name cut refused catalog-system (3 calls); a filter of 300 bytes, of either, engine-too-big")
    # (6ey) a metadata statement whose parameters are declared no type (pgJDBC's `stringtype=unspecified`) is not typed by the server: each is described
    # `text`, as 6ei 2 reads them (PostgreSQL describes the type of the column each meets)
    sql, params = fill(S, "tables", ns="public", rel="crate")
    msgs = en.described(b"S_1", sql, len(params), [0] * len(params))
    texts = struct.pack(">H", len(params)) + struct.pack(">I", 25) * len(params)
    if not params or [b for t, b in msgs if t == "t"] != [texts]:
        fails += 1
        print("FAIL 6ey getTables' statement with %d parameters declared no type: %r, not described text" % (len(params), [m for m in msgs if m[0] == "t"]))
    print("engine_jdbcmeta: getTables' statement with %d parameters declared no type described text" % len(params))
    en.close()
    if pg:
        pg.close()
    return fails


def jdbc(major):
    jar = os.environ.get("JDBC_JAR", "")
    if not jar or shutil.which("java") is None:
        print("skip pgJDBC's metadata: no JDBC_JAR, or no java")
        return 0
    with open(jar, "rb") as f:
        if hashlib.sha1(f.read()).hexdigest() != JDBC_SHA1:
            print("FAIL 6ei: the pgJDBC jar is not the one recorded (tools/record_clients.sh)")
            return 1
    fails = 0

    def java(port, db, mode):
        r = subprocess.run(["java", "-cp", jar, os.path.join(CLIENTS, "JdbcMeta.java"), str(port), db, "ddl", mode], capture_output=True, text=True, timeout=300)
        return r.returncode, "".join(l + "\n" for l in r.stdout.split("\n") if l and not l.startswith("Picked up JAVA_TOOL_OPTIONS"))
    # (pgJDBC's modes: `extendedForPrepared` sends a statement it does not prepare by the simple protocol, `simple` every statement, 6er)
    for mode, path in (("extended", JAVA_OUT), ("extendedForPrepared", JAVA_OUT), ("simple", JAVA_SIMPLE), ("unspecified", JAVA_UNSPEC)):
        want = open(path).read()
        with tempfile.TemporaryDirectory() as d:
            srv = ew.Server(os.path.join(d, "j.db"))
            try:
                rc, out = java(srv.port, "main", mode)
            finally:
                srv.stop()
        if rc != 0 or out != want:
            fails += 1
            print("FAIL 6ei pgJDBC's metadata against the server, preferQueryMode=%s (%d):\n%s" % (mode, rc, "".join(l + "\n" for l in out.split("\n")[:12])))
        else:
            print("engine_jdbcmeta: pgJDBC 42.7.15's getSchemas, getTables, getColumns, getPrimaryKeys, getIndexInfo, getImportedKeys, getExportedKeys, getCrossReference, "
                  "getProcedures, getFunctions, getProcedureColumns, getFunctionColumns, getTablePrivileges, getColumnPrivileges, getBestRowIdentifier, getVersionColumns, getUDTs and "
                  "getTypeInfo, then statements prepared%s, on the server, %s, print what they print on PostgreSQL 16.15 (%d lines)"
                  % (" with values written into the text" if mode == "simple" else "", "stringtype=unspecified" if mode == "unspecified" else "preferQueryMode=" + mode,
                     len(want.splitlines())))
        if major:
            db = os.environ.get("E2E_DB", "cdb_e2e") + "_jdbcmeta_j"
            fresh_pg(db)
            rc, out = java(PG, db, mode)
            drop_pg(db)
            out = out.replace(db, "main")
            if rc != 0 or out != want:
                if major == 16:
                    fails += 1
                    print("FAIL 6ei pgJDBC's metadata against PostgreSQL 16, preferQueryMode=%s, is not what is recorded (%d)" % (mode, rc))
                else:
                    print("     6ei pgJDBC's metadata against PostgreSQL %d, preferQueryMode=%s, differs from 16.15's recorded" % (major, mode))
    return fails


def main():
    S = statements()
    major = pg_major()
    pg_db = None
    if major:
        pg_db = os.environ.get("E2E_DB", "cdb_e2e") + "_jdbcmeta"
        fresh_pg(pg_db)
    else:
        print("skip PostgreSQL's live answers: none on port %d" % PG)
    with tempfile.TemporaryDirectory() as d:
        srv = ew.Server(os.path.join(d, "m.db"))
        try:
            fails = compare(srv.port, pg_db, major, S)
        finally:
            srv.stop()
    if pg_db:
        drop_pg(pg_db)
    fails += jdbc(major)
    print("FAILED: %d" % fails if fails else "all jdbc metadata checks passed")
    sys.exit(1 if fails else 0)


if len(sys.argv) > 1 and sys.argv[1] == "--record":
    record()
else:
    ENGINE, HARNESS = sys.argv[1], sys.argv[2]
    sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import engine_wire as ew  # noqa: E402  (the server)
    main()
