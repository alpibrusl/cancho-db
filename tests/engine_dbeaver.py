#!/usr/bin/env python3
"""DBeaver's connect, its navigator's lists, a table opened and its indexes and sequences, its run's folders and a table's data, and a table's
properties and its data editor's writes, on the engine's server (docs/m3-engine.md 6fa to 6ff).

    PG_E2E_PORT=5532 python3 tests/engine_dbeaver.py ENGINE_SERVER ENGINECHECK
    PG_E2E_PORT=5532 python3 tests/engine_dbeaver.py --record     (a PostgreSQL 16 on the port: writes tests/clients/dbeaver16.json)

  * The thirteen statements DBeaver 26.3.2 sends when it connects, those of its navigator answered (6fb: every database, a database's comment, a
    schema's relations), and those it sends when it opens a table (6fc: its columns, constraints, parents, children, references, triggers, rules,
    policies and each constraint's definition; 6fd: its indexes, the access methods, each index's definition and a sequence's properties;
    tests/clients/dbeaver.sql, quoted from DBeaver's source), in its order, as pgJDBC sends each: Parse (a parameter declared
    `varchar`, as `setString` declares it, or `int8`, as `setLong` does, its value bound in binary), Bind, Describe of the portal, Execute, Sync. Each answer (its
    columns' names, types, sizes, modifiers and formats; its rows; its tag) is held, column by column, to PostgreSQL 16.15's recorded here, with a
    PostgreSQL 16 on the port to its live answer too; another major's live answers that differ are printed, not judged. The differences 6fa states are
    written into both sides before they are compared: a database's oid (1.6, 1.14) and the server's version (1.9) are the engine's own, and `pg_type`'s rows
    (1.12) are PostgreSQL's of the types a column of the engine can be declared with, which is measured here too (a CREATE TABLE of each of
    PostgreSQL's 195 names on the engine: the eight it takes are the eight rows); 1.14 is PostgreSQL's row of the database the connection is to;
    a relation's oid (4.1) is written as its name on both sides, and PostgreSQL's `reltype`, `reltoastrelid` and `relfrozenxid` as the engine's 0. The
    engine's oids are held to its own `pg_class`'s, and its 1.14 to its branches, in order. 6fc: a relation's and a constraint's oid (as 5.2 and 5.9
    answer it) written as its name on both sides, PostgreSQL's `conbin` as the engine's null, and a column added with a default PostgreSQL's
    `atthasmissing` and `attmissingval` as the engine's false and null. 6fd: an index's oid (as 5.5 answers it, and in `conindid`) written as its name
    on both sides, and PostgreSQL's `indpred`, `index_rel_size` and `index_num_scans` as the engine's null.
  * Beside them: a Describe of each statement prepared by name (as pgJDBC prepares one on the server), the statements by the simple protocol, white
    space other than DBeaver's, a parameter that names nothing and a null one, and 1.12 while the connection holds a temporary table.
  * Refused, with their tags, where PostgreSQL answers: a setting the engine keeps no row of, the schemas while a temporary table is held, 1.12 as
    DBeaver writes it with other settings, binary results of the types whose binary form is not written, the sizes (1.15, 4.2), PostgreSQL's own
    schemas' relations, and an oid no schema of a new database has while a temporary table is held; 6fc: PostgreSQL's own relations' columns and
    constraints, a constraint's definition and the rules of a relation of its own, and a relation's columns and constraints and a constraint's definition
    of an oid that is none of the branch's while a temporary table is held; 6fd: PostgreSQL's own relations' and schemas' indexes and an index's
    definition of its own, the indexes asked in binary (`int2vector`, `oidvector`), the properties of a sequence the schema made that has given a value
    (its start is not kept), and the indexes, an index's definition and a sequence's properties of an oid or a schema that may be a temporary table's;
    6ff: a table's dependencies (`pg_depend`).
  * 6ff: the roles (9.1), tablespaces (9.2) and extensions (R8) a table's properties and the database's folders ask, and the insert, update and delete
    DBeaver's data editor sends into `public.depot`, with `public.t` in a column's name, with and without a temporary table of the name held.
"""
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIENTS = os.path.join(ROOT, "tests", "clients")
RECORDING = os.path.join(CLIENTS, "dbeaver16.json")
PG = int(os.environ.get("PG_E2E_PORT", "5532"))
VARCHAR = 1043
# the types a column of the engine can be declared with (6fa 2)
STORABLE = {"bool", "int2", "int4", "int8", "text", "json", "timestamp", "timestamptz"}
# (recorded beside the answers: the names of the 195 rows PostgreSQL 16.15 answers 1.12 with, the engine's rows being some of them)
TYPE_NAMES = "1.12: the name of each type PostgreSQL answers"
DDL = ["create table depot (id bigserial primary key, label text not null, qty integer default 0)",
       "create table crate (k integer generated always as identity primary key, depot_id bigint references depot (id), made timestamptz, body json)",
       "create sequence part_no",
       "create table plain (k integer primary key, n integer check (n > 0))",
       "alter table plain add column m smallint",
       # 6fc: a table's constraints of each kind, defaults of each kind, an identity by default, and a column added with a default
       "create table pair (a integer, b text, c integer default 7, d integer references plain (k) on delete cascade, e bigint references depot (id) on delete set null, "
       "primary key (a, b), unique (c), constraint pos check (c > 0 and a < 100 and b <> ''))",
       "create table tag (t text primary key, w integer generated by default as identity, x boolean default true, y timestamp default now(), f boolean, "
       "constraint either check (f or not x))",
       "create table span (a integer primary key, c text check (c <> '' and (a > 0 and length(c) < 5)), b integer check (b between 1 and 9), d integer)",
       "alter table span add column e integer default 5",
       # (a unique index that is no constraint)
       "create unique index span_d on span (d)",
       # 6fd: indexes of each type a column of the engine is indexed in, a partial one
       "create index tag_part on tag (x, y, w) where f",
       "create index crate_made on crate (made, depot_id)",
       "create index plain_m on plain (m)",
       # (a sequence with a greatest value, a smallint's identity)
       "create sequence ranged minvalue 3 maxvalue 99",
       "create table wee (k smallint generated always as identity primary key)"]
# 6fc: the statements of a table opened asked of `pair` (10.4: its oid written in the text, for the survey's), and the relations each is asked of beside
OPENED = ("5.1", "5.2", "5.4", "5.5", "5.7", "5.8", "5.10")
TABLES = ("depot", "crate", "plain", "tag", "span", "wee")
SEQUENCES = ("part_no", "crate_k_seq", "depot_id_seq")
# (6fd: the sequences 7.2 is asked of: two the schema made, a `bigserial`'s, three identity columns')
SEQUENCE_NAMES = SEQUENCES + ("tag_w_seq", "ranged", "wee_k_seq")
# (PostgreSQL 16's oid of `pg_class`'s index of its oids, an index of its own: 6fd)
PG_CLASS_INDEX = 2662
# (an oid that is no relation's or constraint's of either: past PostgreSQL's in a new database, and among the engine's of its sequences')
NONE_OID = 1999999999
# (PostgreSQL 16's oids of `pg_class`'s key, a constraint, and of `pg_settings`, a view with two rules: measured, 6fc 4)
PG_CLASS_KEY = 10121
PG_SETTINGS = 12104
INT8 = 20
# (6fe: the collations every PostgreSQL 16 initdb makes, whatever the machine: default, C, POSIX, ucs_basic)
INITDB_COLLATIONS = ("100", "950", "951", "962")
# the statements of the survey the server refuses (6fb: the sizes), held among the refused cases below
REFUSED = ("1.15", "4.2", "R9")
# the types pgJDBC 42.7.15 reads in binary once a statement is prepared on the server (its `PgConnection.getSupportedBinaryOids`, read from the jar's
# bytecode): a column of one of them is asked in binary, the others in text
PGJDBC_BINARY = {17, 21, 23, 20, 700, 701, 1700, 1083, 1082, 1266, 1114, 1184, 1001, 1005, 1007, 1016, 1028, 1021, 1022, 1015, 1009, 600, 603, 2950}


def message(t, body):
    return t + struct.pack(">I", len(body) + 4) + body


def statements():
    """tests/clients/dbeaver.sql: (id, text, declared types), in DBeaver's order."""
    out, cur = [], None
    for line in open(os.path.join(CLIENTS, "dbeaver.sql")).read().split("\n"):
        m = re.match(r"-- statement (\S+) ", line)
        if m:
            cur = [m.group(1), [], []]
        elif line.startswith("-- params: ") and cur is not None:
            cur[2] = [] if line.endswith("none") else [int(x) for x in line[len("-- params: "):].split(",")]
        elif line == ";" and cur is not None:
            out.append((cur[0], "\n".join(cur[1]), cur[2]))
            cur = None
        elif cur is not None and not line.startswith("-- "):
            cur[1].append(line)
    return out


class Conn:
    def __init__(self, port, db):
        self.port, self.db = port, db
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

    def extended(self, sql, params, types, binary=False, limits=(0,)):
        """`binary`: every column's result in binary (True), or a format code for each. An `int` parameter is bound in binary, as pgJDBC binds an `int8`.
        `limits`: an Execute with each row limit (6fe: pgJDBC sends its `maxRows`)."""
        p = b"\0" + sql.encode() + b"\0" + struct.pack(">H", len(types)) + b"".join(struct.pack(">I", t) for t in types)
        b = b"\0\0" + struct.pack(">H", len(params)) + b"".join(struct.pack(">H", 1 if isinstance(v, int) else 0) for v in params) + struct.pack(">H", len(params))
        for v in params:
            v = struct.pack(">q", v) if isinstance(v, int) else v if v is None else v.encode()
            b += struct.pack(">i", -1) if v is None else struct.pack(">i", len(v)) + v
        if isinstance(binary, list):
            b += struct.pack(">H", len(binary)) + b"".join(struct.pack(">H", f) for f in binary)
        else:
            b += struct.pack(">HH", 1, 1) if binary else struct.pack(">H", 0)
        ex = b"".join(message(b"E", b"\0" + struct.pack(">I", n)) for n in limits)
        self.s.sendall(message(b"P", p) + message(b"B", b) + message(b"D", b"P\0") + ex + message(b"S", b""))
        return self.read()

    def described(self, name, sql, types):
        p = name + b"\0" + sql.encode() + b"\0" + struct.pack(">H", len(types)) + b"".join(struct.pack(">I", t) for t in types)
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


def answer(msgs):
    """[description, rows, tag] (each column's name, type, size, modifier and format), or ["E", code, message]."""
    desc, rows, tag = None, [], None
    for t, b in msgs:
        if t == "E":
            fields = dict((f[:1], f[1:]) for f in b.split(b"\0") if f)
            return ["E", fields.get(b"C", b"").decode(), fields.get(b"M", b"").decode()]
        if t == "T":
            n, at, desc = struct.unpack(">H", b[:2])[0], 2, []
            for _ in range(n):
                e = b.index(b"\0", at)
                _, _, oid, size, mod, fmt = struct.unpack(">IhIhih", b[e + 1:e + 19])
                desc.append([b[at:e].decode(), oid, size, mod, fmt])
                at = e + 19
        elif t == "D":
            n, at, vals = struct.unpack(">H", b[:2])[0], 2, []
            for _ in range(n):
                ln = struct.unpack(">i", b[at:at + 4])[0]
                vals.append(text_of(b[at + 4:at + 4 + ln]) if ln >= 0 else None)
                at += 4 + max(ln, 0)
            rows.append(vals)
        elif t == "C":
            tag = b.rstrip(b"\0").decode()
        elif t == "s":
            # (6fe: the portal suspended at its row limit)
            tag = "PortalSuspended"
    return [desc, rows, tag]


def text_of(v):
    """A value as text: a binary one that is not UTF-8 as its bytes in hexadecimal."""
    try:
        return v.decode()
    except UnicodeDecodeError:
        return "\\x" + v.hex()


def described(msgs):
    """A Describe of a statement: its ParameterDescription's types and its RowDescription, or the error."""
    for t, b in msgs:
        if t == "E":
            return answer(msgs)
    params = [list(struct.unpack(">%dI" % struct.unpack(">H", b[:2])[0], b[2:])) for t, b in msgs if t == "t"]
    return [params, answer(msgs)[0]]


def respaced(sql):
    """The text over more lines and wider gaps than DBeaver writes it: each run of white space a newline and two blanks."""
    return re.sub(r"\s+", "\n  ", sql)


def pgjdbc_formats(r):
    """The result formats pgJDBC asks of a statement prepared on the server whose answer in text was `r`: binary for each column of a type it reads so
    (PGJDBC_BINARY)."""
    return [1 if c[1] in PGJDBC_BINARY else 0 for c in (r[0] if r[0] not in ("E", None) else [])]


def run_all(conn, db):
    """Every case's answer (label -> answer), the connect sequence first and in DBeaver's order, then the navigator's lists; `db` the database the
    connection is to."""
    got, S = {}, statements()
    by = {sid: (sql, types) for sid, sql, types in S}
    rels = relations_of(conn)
    oid = {name: int(o) for o, name in rels.items()}
    for sid, sql, types in S:
        if sid in REFUSED:
            continue
        params = [db] if sid in ("1.6", "1.14", "2.1") else ["standard_conforming_strings"] if sid == "1.7" else [2200] if sid in ("4.1", "5.9", "R1", "R2", "R3") else []
        if sid == "R7":
            # (DBeaver's database's oid: none has a subscription)
            params = [16384]
        if sid in OPENED:
            params = [oid["pair"]]
        elif sid == "10.1":
            params = [int(got["5.2"][1][0][0])]
        elif sid == "10.3":
            # (an index that is no key's, as DBeaver asks it: `PostgreIndex.java:286`)
            params = [next((int(v[0]) for v in got["5.5"][1] if v[6] == "f"), 0) if got["5.5"][0] != "E" else 0]
        elif sid == "7.2":
            params = ["public", "crate_k_seq"]
        elif sid == "10.5":
            params = ["public", "pair"]
        got[sid] = answer(conn.extended(sql, params, types))
    for sid in ("1.3", "1.5", "1.10", "1.11", "1.12", "1.13"):
        got[sid + " by a Query"] = answer(conn.simple(by[sid][0]))
        got[sid + " respaced"] = answer(conn.extended(respaced(by[sid][0]), [], []))
    for sid in ("1.3", "1.5", "1.6", "1.7", "1.10", "1.11", "1.12", "1.13", "1.14", "2.1", "4.1"):
        got[sid + ": Describe of the statement"] = described(conn.described(b"S_1", by[sid][0], by[sid][1]))
    got["1.6 of a database there is none of"] = answer(conn.extended(by["1.6"][0], ["nothere"], [VARCHAR]))
    got["1.6 of Main"] = answer(conn.extended(by["1.6"][0], ["Main"], [VARCHAR]))
    got["1.6 of a null"] = answer(conn.extended(by["1.6"][0], [None], [VARCHAR]))
    got["1.7 of a null"] = answer(conn.extended(by["1.7"][0], [None], [VARCHAR]))
    # 6fb: the navigator's lists, beside DBeaver's own forms
    fourteen, one = by["1.14"][0], by["4.1"][0]
    got["1.14 of a database there is none of"] = answer(conn.extended(fourteen, ["nothere"], [VARCHAR]))
    got["1.14 of a null"] = answer(conn.extended(fourteen, [None], [VARCHAR]))
    # (DBeaver's text when the connection names no database)
    got["1.14 with no database named"] = answer(conn.extended(fourteen.replace("OR db.datname =$1", ""), [], []))
    got["1.14 respaced"] = answer(conn.extended(respaced(fourteen), [db], [VARCHAR]))
    got["1.14 as pgJDBC asks it in binary"] = answer(conn.extended(fourteen, [db], [VARCHAR], binary=pgjdbc_formats(got["1.14"])))
    got["2.1 of a null"] = answer(conn.extended(by["2.1"][0], [None], [VARCHAR]))
    got["4.1 respaced"] = answer(conn.extended(respaced(one), [2200], [INT8]))
    got["4.1 with its value in text"] = answer(conn.extended(one, ["2200"], [INT8]))
    got["4.1 of an oid no schema has"] = answer(conn.extended(one, [16384], [INT8]))
    got["4.1 of a null"] = answer(conn.extended(one, [None], [INT8]))
    got["4.1 as pgJDBC asks it in binary"] = answer(conn.extended(one, [2200], [INT8], binary=pgjdbc_formats(got["4.1"])))
    # (DBeaver's text when it reads one relation again, by its name: `PostgreSchema.java:967`)
    named = one + " AND relname=$2"
    for name in ("crate", "part_no", "crate_k_seq", "nothere", None):
        got["4.1 of the relation named %s" % name if name else "4.1 of a relation by a null name"] = answer(conn.extended(named, [2200, name], [INT8, VARCHAR]))
    got["4.1 of a relation by name: Describe of the statement"] = described(conn.described(b"S_1", named, [INT8, VARCHAR]))
    opened(conn, got, by, oid)
    indexed(conn, got, by, oid)
    folders(conn, got, by)
    cons = {v[0]: v[2] for v in got["5.9"][1]} if got["5.9"][0] != "E" else {}
    # (6fd: each index's oid, as 5.5 answers it of each table)
    idx = {}
    for r in [got.get("5.5")] + [got.get("5.5 of %s" % name) for name in TABLES]:
        if r and r[0] != "E":
            idx.update({v[0]: v[22] for v in r[1]})
    for k in got:
        if k.split(" ")[0].rstrip(":") in OPENED + ("5.9", "10.1", "10.3", "10.4", "10.5"):
            got[k] = oids_named(got[k], rels, cons, idx)
    data(conn, got)
    return got


def relations_of(conn):
    """The oid of each relation of `public` (its text) -> its name, from the server's own `pg_class`."""
    r = answer(conn.simple("select c.oid, c.relname from pg_catalog.pg_class c where c.relnamespace = 2200 and c.relkind in ('r', 'S')"))
    return {} if r[0] == "E" else {o: name for o, name in r[1]}


def oids_named(r, rels, cons, idx):
    """6fc: a relation's oid and a constraint's (`cons`: 5.9's, oid -> name) written as its name; 6fd: an index's (`idx`: 5.5's)."""
    if r[0] == "E" or not r[1]:
        return r
    r = json.loads(json.dumps(r))
    for v in r[1]:
        for i, x in enumerate(v):
            v[i] = "OID of " + rels[x] if x in rels else "OID of " + cons[x] if x in cons else "OID of index " + idx[x] if x in idx else x
    return r


def opened(conn, got, by, oid):
    """6fc: the statements of a table opened, beside DBeaver's own forms: each relation's columns, each table's constraints and references, each
    constraint's definition (5.9's), in binary as pgJDBC asks once it prepares them, of a null, of an oid that is nothing's, and Described."""
    one, cons, ref = by["5.1"][0], by["5.2"][0], by["5.8"][0]
    for name in TABLES + SEQUENCES:
        got["5.1 of %s" % name] = answer(conn.extended(one, [oid[name]], [INT8]))
    for name in TABLES:
        got["5.2 of %s" % name] = answer(conn.extended(cons, [oid[name]], [INT8]))
        got["5.8 of %s" % name] = answer(conn.extended(ref, [oid[name]], [INT8]))
    for sid in ("5.1", "5.2", "5.8", "5.9", "10.1"):
        got[sid + " of a null"] = answer(conn.extended(by[sid][0], [None], [INT8]))
        got[sid + " of an oid that is nothing's"] = answer(conn.extended(by[sid][0], [NONE_OID], [INT8]))
    got["5.9 of pg_toast"] = answer(conn.extended(by["5.9"][0], [99], [INT8]))
    got["5.9 of information_schema"] = answer(conn.extended(by["5.9"][0], [13256], [INT8]))
    got["5.1 respaced"] = answer(conn.extended(respaced(one), [oid["pair"]], [INT8]))
    got["5.1 with its value in text"] = answer(conn.extended(one, [str(oid["pair"])], [INT8]))
    got["5.1 as pgJDBC asks it in binary"] = answer(conn.extended(one, [oid["pair"]], [INT8], binary=pgjdbc_formats(got["5.1"])))
    got["5.2 as pgJDBC asks it in binary"] = answer(conn.extended(cons, [oid["pair"]], [INT8], binary=pgjdbc_formats(got["5.2"])))
    got["5.9 as pgJDBC asks it in binary"] = answer(conn.extended(by["5.9"][0], [2200], [INT8], binary=pgjdbc_formats(got["5.9"])))
    if got["5.9"][0] != "E":
        for v in got["5.9"][1]:
            got["10.1 of %s" % v[2]] = answer(conn.extended(by["10.1"][0], [int(v[0])], [INT8]))
    got["10.4 of pair"] = answer(conn.extended(by["10.4"][0].replace("16671", str(oid["pair"])), [], []))
    got["10.5 of a table there is none of"] = answer(conn.extended(by["10.5"][0], ["public", "nothere"], [VARCHAR, VARCHAR]))
    for sid in OPENED + ("5.9", "10.1", "10.4", "10.5"):
        got[sid + ": Describe of the statement"] = described(conn.described(b"S_1", by[sid][0], by[sid][1]))


def indexed(conn, got, by, oid):
    """6fd: a table's indexes (5.5) of each table, of a sequence, by the schema, of a null, of an oid that is nothing's, beside DBeaver's own forms; the
    access methods (5.6); each index's definition (10.3); a sequence's properties (7.2) of each sequence and of names that are none."""
    five, schema, ten, seven = by["5.5"][0], schema_text(by["5.5"][0]), by["10.3"][0], by["7.2"][0]
    for name in TABLES + ("part_no", "crate_k_seq"):
        got["5.5 of %s" % name] = answer(conn.extended(five, [oid[name]], [INT8]))
    for sid, sql in (("5.5", five), ("5.5 by a schema", schema), ("10.3", ten)):
        got[sid + " of a null"] = answer(conn.extended(sql, [None], [INT8]))
        got[sid + " of an oid that is nothing's"] = answer(conn.extended(sql, [NONE_OID], [INT8]))
    got["5.5 by a schema"] = answer(conn.extended(schema, [2200], [INT8]))
    got["5.5 by a schema of information_schema"] = answer(conn.extended(schema, [13256], [INT8]))
    got["5.5 respaced"] = answer(conn.extended(respaced(five), [oid["tag"]], [INT8]))
    got["5.5 with its value in text"] = answer(conn.extended(five, [str(oid["tag"])], [INT8]))
    got["5.5 as pgJDBC asks it in binary"] = answer(conn.extended(five, [oid["tag"]], [INT8], binary=pgjdbc_formats(got["5.5 of tag"])))
    got["5.6 respaced"] = answer(conn.extended(respaced(by["5.6"][0]), [], []))
    got["5.6 by a Query"] = answer(conn.simple(by["5.6"][0]))
    for name in TABLES:
        r = got["5.5 of %s" % name]
        for v in (r[1] if r[0] != "E" else []):
            got["10.3 of %s" % v[22]] = answer(conn.extended(ten, [int(v[0])], [INT8]))
    got["10.3 of a table"] = answer(conn.extended(ten, [oid["pair"]], [INT8]))
    for name in SEQUENCE_NAMES + ("nothere",):
        got["7.2 of %s" % name] = answer(conn.extended(seven, ["public", name], [VARCHAR, VARCHAR]))
    got["7.2 of a null"] = answer(conn.extended(seven, ["public", None], [VARCHAR, VARCHAR]))
    got["7.2 of pg_catalog"] = answer(conn.extended(seven, ["pg_catalog", "part_no"], [VARCHAR, VARCHAR]))
    got["7.2 as pgJDBC asks it in binary"] = answer(conn.extended(seven, ["public", "depot_id_seq"], [VARCHAR, VARCHAR], binary=pgjdbc_formats(got["7.2"])))
    for sid, sql in (("5.5 by a schema", schema), ("5.6", by["5.6"][0]), ("7.2", seven), ("10.3", ten)):
        got[sid + ": Describe of the statement"] = described(conn.described(b"S_1", sql, by[sid.split(" ")[0]][1]))


def folders(conn, got, by):
    """6fe: the statements DBeaver's run sent that the server refused, now answered: 5.1 by a schema, a schema's data types (R1), functions (R2) and
    aggregates (R3) of each schema PostgreSQL answers none of, of a null and of an oid that is nothing's; the collations (R4), event triggers (R5),
    publications (R6) and subscriptions (R7); each respaced and Described."""
    cols = columns_text(by["5.1"][0])
    got["5.1 by a schema"] = answer(conn.extended(cols, [2200], [INT8]))
    got["5.1 by a schema respaced"] = answer(conn.extended(respaced(cols), [2200], [INT8]))
    for sid, sql in (("5.1 by a schema", cols), ("R1", by["R1"][0]), ("R2", by["R2"][0]), ("R3", by["R3"][0])):
        got[sid + " of a null"] = answer(conn.extended(sql, [None], [INT8]))
        got[sid + " of an oid that is nothing's"] = answer(conn.extended(sql, [NONE_OID], [INT8]))
        got[sid + ": Describe of the statement"] = described(conn.described(b"S_1", sql, [INT8]))
    got["R1 of pg_catalog"] = answer(conn.extended(by["R1"][0], [11], [INT8]))
    got["R1 of pg_toast"] = answer(conn.extended(by["R1"][0], [99], [INT8]))
    got["R1 as pgJDBC asks it in binary"] = answer(conn.extended(by["R1"][0], [11], [INT8], binary=pgjdbc_formats(got["R1 of pg_catalog"])))
    got["R2 of pg_toast"] = answer(conn.extended(by["R2"][0], [99], [INT8]))
    got["R3 of information_schema"] = answer(conn.extended(by["R3"][0], [13256], [INT8]))
    got["R3 of pg_toast"] = answer(conn.extended(by["R3"][0], [99], [INT8]))
    for sid in ("R1", "R2", "R3", "R4", "R5", "R6", "R7"):
        got[sid + " respaced"] = answer(conn.extended(respaced(by[sid][0]), [2200] if by[sid][1] else [], by[sid][1]))
    for sid in ("R4", "R5", "R6", "R7"):
        got[sid + ": Describe of the statement"] = described(conn.described(b"S_1", by[sid][0], by[sid][1]))
    got["R4 by a Query"] = answer(conn.simple(by["R4"][0]))
    got["R4 as pgJDBC asks it in binary"] = answer(conn.extended(by["R4"][0], [], [], binary=pgjdbc_formats(got["R4"])))
    # 6ff: the roles (9.1), tablespaces (9.2) and extensions (R8), which a table's properties and the database's folders ask
    for sid in ("9.1", "9.2", "R8"):
        got[sid + " respaced"] = answer(conn.extended(respaced(by[sid][0]), [], []))
        got[sid + " by a Query"] = answer(conn.simple(by[sid][0]))
        got[sid + ": Describe of the statement"] = described(conn.described(b"S_1", by[sid][0], []))
        got[sid + " as pgJDBC asks it in binary"] = answer(conn.extended(by[sid][0], [], [], binary=pgjdbc_formats(got[sid])))


def columns_text(one):
    """5.1 as DBeaver writes it for every relation of a schema, for its Indexes folder (`PostgreSchema.java:1012`)."""
    return one.replace("AND c.oid=$1", "AND c.relnamespace=$1")


# 6fe: a table's data as DBeaver's data editor reads it (`SELECT x.* FROM public.t AS x`), with pgJDBC's `maxRows` of 200 as the Execute's row limit
DATA = ["insert into plain (k, n, m) values (1, 5, 2), (2, 6, null), (3, 7, 4)",
        "insert into pair (a, b, c, d) values (1, 'x', 8, 1), (2, 'y', 9, 2), (3, 'z', 10, null)"]


def data(conn, got):
    """6fe: the Data tab of `plain` and `pair` (rows inserted last, after every other case), with DBeaver's limit of 200, with a limit of 2 and of 3 (the
    portal suspended at it), and a temporary table of the name beside it; a `returning` and an `insert` with a limit."""
    for d in DATA:
        answer(conn.simple(d))
    for t in ("plain", "pair"):
        sql = "SELECT x.* FROM public.%s AS x ORDER BY 1" % t
        got["9.4 of %s" % t] = answer(conn.extended(sql, [], [], limits=(200,)))
        got["9.4 of %s with a row limit of 2" % t] = answer(conn.extended(sql, [], [], limits=(2,)))
        got["9.4 of %s with a row limit of 3" % t] = answer(conn.extended(sql, [], [], limits=(3,)))
    got["9.4 of a join of two tables named with their schema"] = answer(conn.extended(
        "select p.a, q.n from public.pair p join public.plain q on q.k = p.d order by 1", [], [], limits=(200,)))
    got["a row limit of 1 on an insert ... returning of two rows"] = answer(conn.extended(
        "insert into plain (k, n) values (8, 1), (9, 1) returning k", [], [], limits=(1,)))
    got["... both rows inserted"] = answer(conn.simple("select count(*) from plain where k > 7"))
    got["a row limit of 1 on a delete of two rows"] = answer(conn.extended("delete from plain where k > 7", [], [], limits=(1,)))
    # (on a connection of its own, which ends with its temporary table)
    t = Conn(conn.port, conn.db)
    answer(t.simple("create temporary table plain as select 100 as k"))
    got["9.4 of plain beside a temporary table of its name"] = answer(t.extended("SELECT x.* FROM public.plain AS x ORDER BY 1", [], [], limits=(200,)))
    t.close()
    edited(conn, got)


# 6ff: what DBeaver 26.3.0's data editor sent when a cell of `depot` was edited and saved, a row added and saved, and a row deleted and saved (its run's
# log, against PostgreSQL 16.15 and the server alike; `RETURNING *` is pgJDBC's, for the generated keys DBeaver asks), and the row read again after
# each, as it reads it
UPDATE = "UPDATE public.depot\n\tSET \"label\"=$1\n\tWHERE id=$2"
INSERT = "INSERT INTO public.depot (\"label\")\n\tVALUES ($1)\nRETURNING *"
DELETE = "DELETE FROM public.depot\n\tWHERE id=$1"


def edited(conn, got):
    """6ff: DBeaver's insert, update and delete of `depot`'s rows, as pgJDBC sends them (a `varchar` and an `int8` in binary), each followed by the
    row read again; `public.t` in a column's name, in a `returning`, in an `insert`'s columns' list; and the same writes while a temporary table of the
    name is held, which write the permanent table (6dr)."""
    got["edit: insert"] = answer(conn.extended(INSERT, ["west"], [VARCHAR]))
    got["edit: insert of a second"] = answer(conn.extended(INSERT, ["north"], [VARCHAR]))
    got["edit: the row read again"] = answer(conn.extended("SELECT d.* FROM public.depot AS d\nWHERE id = 1", [], [], limits=(200,)))
    got["edit: update"] = answer(conn.extended(UPDATE, ["east", 1], [VARCHAR, INT8]))
    got["edit: the row read again after the update"] = answer(conn.extended("SELECT d.* FROM public.depot AS d\nWHERE id = 1", [], [], limits=(200,)))
    got["edit: update of a row there is none of"] = answer(conn.extended(UPDATE, ["east", 99], [VARCHAR, INT8]))
    got["edit: update by public.t.c, returning public.t.c"] = answer(conn.simple(
        "update public.depot set qty = public.depot.qty + 3 where public.depot.label = 'north' returning public.depot.id, public.depot.qty"))
    got["edit: insert into public.t with its columns, returning"] = answer(conn.simple("insert into public.depot (label, qty) values ('south', 9) returning id, label"))
    got["edit: insert into public.t with none"] = answer(conn.simple("insert into public.plain values (30, 4, 5)"))
    got["... the row inserted"] = answer(conn.simple("select * from plain where k = 30"))
    got["edit: select of public.t.c"] = answer(conn.simple("select public.depot.label, d2.qty from public.depot join depot d2 on d2.id = public.depot.id order by 1"))
    got["edit: delete"] = answer(conn.extended(DELETE, [2], [INT8]))
    got["edit: the rows left"] = answer(conn.simple("select * from public.depot order by id"))
    # (on a connection of its own, which ends with its temporary table)
    t = Conn(conn.port, conn.db)
    answer(t.simple("create temporary table depot as select 100 as id, 'temporary' as label"))
    got["edit: update beside a temporary table of its name"] = answer(t.extended(UPDATE, ["far", 1], [VARCHAR, INT8]))
    got["edit: insert beside a temporary table of its name"] = answer(t.extended(INSERT, ["near"], [VARCHAR]))
    got["edit: delete beside a temporary table of its name"] = answer(t.extended(DELETE, [3], [INT8]))
    got["edit: public.t.c beside a temporary table of its name"] = answer(t.simple("select public.depot.label from public.depot order by 1"))
    got["edit: the temporary table beside"] = answer(t.simple("select * from depot"))
    t.close()
    got["edit: the rows left after"] = answer(conn.simple("select * from public.depot order by id"))


def schema_text(five):
    """5.5 as DBeaver writes it for every table of a schema (`PostgreSchema.java:1277`)."""
    return five.replace("WHERE  i.indrelid=$1", "WHERE  c.relnamespace=$1")


def drawn(c, raw=False):
    """7.2 of sequences that have given values: an identity column's after two rows (answered), and one the schema made after a `nextval` (PostgreSQL
    answers; the engine refuses `catalog-column`: its start is not kept, 6fd)."""
    for d in ("create table drew (k integer generated always as identity primary key, v integer)", "insert into drew (v) values (1)",
              "insert into drew (v) values (2)", "create sequence given", "select nextval('given')"):
        answer(c.simple(d))
    seven = {sid: s for sid, s, t in statements()}["7.2"]
    got = {DREW: answer(c.extended(seven, ["public", "drew_k_seq"], [VARCHAR, VARCHAR]))}
    r = answer(c.extended(seven, ["public", "given"], [VARCHAR, VARCHAR]))
    got["refused: 7.2 of a sequence that has given one"] = r if raw else r[:2] if r[0] == "E" else "answered" if r[1] else r
    return got


DREW = "7.2 of an identity's sequence that has given two"


def slice_of(label):
    """The slice of docs/m3-engine.md a case is of, by its statement."""
    sid = label.split(" ")[0].rstrip(":")
    if sid in ("9.1", "9.2", "R8", "R9", "edit"):
        return "6ff"
    if sid.startswith(("R", "9.4", "a", "...")) or label.startswith("5.1 by a schema"):
        return "6fe"
    if sid in ("5.5", "5.6", "7.2", "10.3"):
        return "6fd"
    if sid.startswith(("5.", "10.")):
        return "6fc"
    if sid in ("1.14", "1.15", "2.1", "4.1", "4.2"):
        return "6fb"
    return "6fa"


# (label, text, parameters, declared types, tag): refused, PostgreSQL answering (or, `1.5 in binary`, refusing with 42883: an `aclitem` has no binary
# form)
def refused_cases():
    by = {sid: (sql, types) for sid, sql, types in statements()}
    twelve = by["1.12"][0]
    # (DBeaver's text with `readAllTypes`, its "show all data types" setting: no join to the element type, no condition on `relkind`)
    all_types = twelve.replace("LEFT OUTER JOIN pg_catalog.pg_type et ON et.oid=t.typelem \n", "").split("\nAND (c.relkind")[0]
    one = by["4.1"][0]
    return [("1.7 of search_path", by["1.7"][0], ["search_path"], [VARCHAR], "catalog-system"),
            # 6fb: the sizes, PostgreSQL's own schemas' relations, and binary results of `xid`
            ("1.15", by["1.15"][0], [4000000000], [INT8], "catalog-size"),
            ("4.2", by["4.2"][0], [2200], [INT8], "catalog-size"),
            ("4.1 of pg_catalog", one, [11], [INT8], "catalog-system"),
            ("4.1 of pg_toast", one, [99], [INT8], "catalog-system"),
            ("4.1 of information_schema", one, [13256], [INT8], "catalog-system"),
            ("4.1 in binary", one, [2200], [INT8], "binary-format"),
            ("1.14 in binary", by["1.14"][0], ["main"], [VARCHAR], "binary-format"),
            ("1.7 of a setting PostgreSQL has none of", by["1.7"][0], ["no_such_setting"], [VARCHAR], "catalog-system"),
            ("1.12 with readAllTypes", all_types, [], [], "catalog-relation"),
            ("1.12 with relkind 'r'", twelve.replace("c.relkind = 'c'", "c.relkind = 'r'"), [], [], "catalog-relation"),
            ("1.12 in binary", twelve, [], [], "binary-format"),
            ("1.6 in binary", by["1.6"][0], ["main"], [VARCHAR], "binary-format"),
            ("1.5 in binary", by["1.5"][0], [], [], "binary-format"),
            # 6fc: PostgreSQL's own relations' columns and constraints, its constraints' definitions, its relations' rules (pg_settings' two)
            ("5.1 of pg_class", by["5.1"][0], [1259], [INT8], "catalog-system"),
            ("5.2 of pg_class", by["5.2"][0], [1259], [INT8], "catalog-system"),
            ("5.9 of pg_catalog", by["5.9"][0], [11], [INT8], "catalog-system"),
            ("10.1 of pg_class's key", by["10.1"][0], [PG_CLASS_KEY], [INT8], "catalog-system"),
            ("10.4 of pg_settings", by["10.4"][0].replace("16671", str(PG_SETTINGS)), [], [], "catalog-system"),
            # 6fd: PostgreSQL's own relations' and schemas' indexes and its own index's definition; `int2vector` and `oidvector` in binary
            ("5.5 of pg_class", by["5.5"][0], [1259], [INT8], "catalog-system"),
            ("5.5 by a schema of pg_catalog", schema_text(by["5.5"][0]), [11], [INT8], "catalog-system"),
            ("5.5 by a schema of pg_toast", schema_text(by["5.5"][0]), [99], [INT8], "catalog-system"),
            ("10.3 of pg_class's index", by["10.3"][0], [PG_CLASS_INDEX], [INT8], "catalog-system"),
            ("5.5 in binary", by["5.5"][0], [16384], [INT8], "binary-format"),
            ("5.5 with its oidvectors in binary", by["5.5"][0], [16385], [INT8], "binary-format"),
            # 6fe: PostgreSQL's own schemas' columns, types, functions and aggregates
            ("5.1 by a schema of pg_catalog", columns_text(by["5.1"][0]), [11], [INT8], "catalog-system"),
            ("5.1 by a schema of pg_toast", columns_text(by["5.1"][0]), [99], [INT8], "catalog-system"),
            ("5.1 by a schema of information_schema", columns_text(by["5.1"][0]), [13256], [INT8], "catalog-system"),
            ("R1 of information_schema", by["R1"][0], [13256], [INT8], "catalog-system"),
            ("R2 of pg_catalog", by["R2"][0], [11], [INT8], "catalog-system"),
            ("R2 of information_schema", by["R2"][0], [13256], [INT8], "catalog-system"),
            ("R3 of pg_catalog", by["R3"][0], [11], [INT8], "catalog-system"),
            # 6ff: a table's dependencies (`pg_depend`)
            ("R9 of an oid that is nothing's", by["R9"][0], [NONE_OID], [INT8], "catalog-relation")]


def formats_of(label):
    """The result formats a refused case asks: every column binary (`... in binary`), or 5.5's `indcollation` and `indclass` alone (6fd 5)."""
    if label.endswith("its oidvectors in binary"):
        return [1 if i in (16, 17) else 0 for i in range(32)]
    return label.endswith("in binary")


def normal(label, r, db, pg=True):
    """The differences 6fa and 6fb state, written into an answer: the database's oid and name (1.6, 1.14: of PostgreSQL's databases, the one the
    connection is to), the version (1.9), PostgreSQL's rows of `pg_type` of a type no column of the engine can be (1.12); a relation's oid as its name,
    where `relfilenode` is the oid too, the rows by name, and PostgreSQL's (`pg`) `reltype`, `reltoastrelid` and `relfrozenxid` as the engine's 0 (4.1)."""
    if r[0] == "E" or not r[1]:
        return r
    r = json.loads(json.dumps(r))
    fourteen = label.startswith("1.14") and r[0] is not None and len(r[0]) == 18
    if fourteen:
        r[1] = [v for v in r[1] if v[2] == db]
        r[2] = "SELECT %d" % len(r[1])
    if label == "1.6" or label.startswith("1.6 of") or fourteen:
        for v in r[1]:
            v[0] = v[1] = "OID"
            v[2] = "main" if v[2] == db else v[2]
    if label.startswith("4.1") and r[0] is not None and len(r[0]) == 37:
        for v in r[1]:
            oid = v[0]
            for i in (0, 1, 8):
                v[i] = "OID of " + v[2] if v[i] == oid else v[i]
            if pg:
                v[4] = v[13] = v[29] = "0"
        r[1].sort(key=lambda v: v[2])
    if label == "1.9":
        r[1] = [["VERSION"]]
    if pg and label.split(" ")[0].rstrip(":") in ("5.2", "5.9") and r[0] is not None and len(r[0]) == 31:
        # (6fc: the engine keeps no node tree)
        for v in r[1]:
            v[26] = None
    if pg and label.split(" ")[0].rstrip(":") == "5.5" and r[0] is not None and len(r[0]) == 32:
        # (6fd: no node tree; no file's size, no count of scans)
        for v in r[1]:
            v[20] = v[30] = v[31] = None
    if pg and label.split(" ")[0].rstrip(":") == "5.1" and r[0] is not None and len(r[0]) == 30:
        # (6fc: the engine does not know which columns were added with a default)
        for v in r[1]:
            v[15] = "f"
            v[26] = None
    if label.startswith(("1.12", "R1")) and r[0] is not None and len(r[0]) == 36:
        r[1] = [v for v in r[1] if v[2] in STORABLE]
        r[2] = "SELECT %d" % len(r[1])
        if label.startswith("R1"):
            # (6fe: the text has no ORDER BY, and PostgreSQL's plan orders the rows of a schema otherwise than 1.12's)
            r[1].sort(key=lambda v: int(v[0]))
    if label.startswith("R4") and r[0] is not None and len(r[0]) == 13:
        # (6fe: the four collations every initdb makes, not the machine's locales or ICU's)
        r[1] = [v for v in r[1] if v[0] in INITDB_COLLATIONS]
        r[2] = "SELECT %d" % len(r[1])
    if label.startswith("5.1 by a schema") and "Describe" not in label and r[0] is not None:
        # (6fe: among rows of one attnum, PostgreSQL's order is its plan's)
        r[1].sort(key=lambda v: (int(v[5]), v[0]))
    return r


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


def ddl(conn):
    for d in DDL:
        r = answer(conn.simple(d))
        if r[0] == "E":
            raise SystemExit("engine_dbeaver: %r: %r" % (d, r))


def pg_answers(db):
    """PostgreSQL's answers, as recorded: every case, the refused ones' and 1.12's while a temporary table is held among them."""
    c = Conn(PG, db)
    ddl(c)
    got = run_all(c, db)
    got[TYPE_NAMES] = [None, [[v[2] for v in got["1.12"][1]]], None]
    for label, sql, params, types, tag in refused_cases():
        r = answer(c.extended(sql, params, types, binary=formats_of(label)))
        # (what PostgreSQL does with it: answers, or its error's code)
        got["refused: " + label] = r[:2] if r[0] == "E" else "answered"
    c.close()
    c = Conn(PG, db)
    answer(c.simple("create temporary table held as select 1 as x"))
    sql, types = {sid: (s, t) for sid, s, t in statements()}["1.12"]
    got["1.12 while a temporary table is held"] = answer(c.extended(sql, [], types))
    got["4.1 while a temporary table is held"] = answer(c.extended({sid: s for sid, s, t in statements()}["4.1"], [2200], [INT8]))
    c.close()
    c = Conn(PG, db)
    got["refused: 4.1 with a sequence PostgreSQL numbers"] = numbered(c)
    for label, r in limited(c).items():
        got[label] = r[:2] if r[0] == "E" else "answered"
    got.update(unprinted(c))
    got.update(drawn(c))
    c.close()
    return got


def limited(c):
    """6fe: a row limit where the engine refuses it, PostgreSQL answering: a second Execute of a portal suspended at its limit (PostgreSQL goes on with
    its rows), and a `with ... insert` (a form that may answer rows, writing none) given a limit."""
    return {"refused: 9.4 of plain continued at a second Execute": answer(c.extended("SELECT x.* FROM public.plain AS x ORDER BY 1", [], [], limits=(1, 1))),
            "refused: a with ... insert given a row limit": answer(c.extended("with a as (select 20 as k) insert into plain (k, n) select k, 1 from a", [], [], limits=(1,)))}


def numbered(c, raw=False):
    """4.1 with a `bigserial` whose sequence's name a table has: PostgreSQL numbers it (`bin_id_seq1`), the engine refuses (`catalog-system`, 6ee 5)."""
    for d in ("create table bin_id_seq (k integer primary key)", "create table bin (id bigserial primary key)"):
        answer(c.simple(d))
    r = answer(c.extended({sid: s for sid, s, t in statements()}["4.1"], [2200], [INT8]))
    if raw:
        return r
    return r[:2] if r[0] == "E" else "answered" if "bin_id_seq1" in [v[2] for v in r[1]] else r


def unprinted(c, raw=False):
    """5.1 of a table whose column's default the engine does not print as PostgreSQL does (6fc: a generated column's expression, a `bigint`'s small
    default, 6dt 3): PostgreSQL answers, the engine refuses (`catalog-column`)."""
    for d in ("create table made (k integer primary key, g integer generated always as (k * 2) stored)", "create table wide (k integer primary key, n bigint default 3)"):
        answer(c.simple(d))
    oid = {name: int(o) for o, name in relations_of(c).items()}
    one = {sid: s for sid, s, t in statements()}["5.1"]
    got = {}
    for name in ("made", "wide"):
        r = answer(c.extended(one, [oid.get(name, NONE_OID)], [INT8]))
        got["refused: 5.1 of %s" % name] = r if raw else r[:2] if r[0] == "E" else "answered" if r[1] else r
    return got


def record():
    if pg_major() != 16:
        raise SystemExit("engine_dbeaver --record: no PostgreSQL 16 on port %d" % PG)
    db = os.environ.get("E2E_DB", "cdb_e2e") + "_dbeaver"
    fresh_pg(db)
    got = pg_answers(db)
    drop_pg(db)
    for k in got:
        got[k] = normal(k, got[k], db)
    with open(RECORDING, "w") as f:
        f.write("{\n" + ",\n".join("%s: %s" % (json.dumps(k), json.dumps(got[k])) for k in sorted(got)) + "\n}\n")
    print("engine_dbeaver: %d answers of PostgreSQL 16 recorded in %s" % (len(got), RECORDING))


def tag_of(r):
    return r[2].replace("cancho-db: refused ", "") if r[0] == "E" and r[2].startswith("cancho-db: refused ") else None


def compare(port, major, pg_db):
    fails = 0
    want = json.load(open(RECORDING))
    en = Conn(port, "main")
    ddl(en)
    raw = run_all(en, "main")
    # (the branch's oid is the engine's, 6ee 4: `main`'s, the first branch, 4000000000)
    if [v[:2] for v in raw["1.6"][1]] != [["4000000000", "4000000000"]]:
        fails += 1
        print("FAIL 6fa 1.6: the oids %r, not main's 4000000000" % ([v[:2] for v in raw["1.6"][1]],))
    # (6fb: each relation's oid in 4.1 is the one the engine's own `pg_class` gives it, which its later statements are asked by; 1.14's is main's)
    own = answer(en.simple("select c.oid, c.relname from pg_catalog.pg_class c where c.relnamespace = 2200 and c.relkind in ('r', 'S')"))
    rows = raw["4.1"][1] if raw["4.1"][0] != "E" else []
    listed = sorted([v[0], v[2]] for v in rows) if rows else None
    if own[0] == "E" or listed != sorted(own[1]) or any(not (v[0] == v[1] == v[8]) for v in rows):
        fails += 1
        print("FAIL 6fb 4.1: the oids %r, not the engine's pg_class's %r" % (listed, own))
    if raw["1.14"][0] == "E" or [v[:3] for v in raw["1.14"][1]] != [["4000000000", "4000000000", "main"]]:
        fails += 1
        print("FAIL 6fb 1.14: %r, not main's 4000000000" % (raw["1.14"],))
    # (6fe: 5.1 by a schema is ordered by attnum, as its text orders it; among one attnum's rows the test orders both sides)
    nums = [int(v[5]) for v in raw["5.1 by a schema"][1]] if raw["5.1 by a schema"][0] != "E" else None
    if not nums or nums != sorted(nums):
        fails += 1
        print("FAIL 6fe 5.1 by a schema: not ordered by attnum: %r" % (nums,))
    got = {k: normal(k, v, "main", pg=False) for k, v in raw.items()}
    refused = refused_cases()
    for label, sql, params, types, tag in refused:
        r = answer(en.extended(sql, params, types, binary=formats_of(label)))
        if tag_of(r) != tag:
            fails += 1
            print("FAIL %s %s: %r, not refused %s" % (slice_of(label), label, r, tag))
        if want.get("refused: " + label) != (["E", "42883"] if label == "1.5 in binary" else "answered"):
            fails += 1
            print("FAIL %s %s: PostgreSQL's (recorded) is %r" % (slice_of(label), label, want.get("refused: " + label)))
    en.close()
    # (while the connection holds a temporary table: the types are as before, the schemas refused)
    en = Conn(port, "main")
    answer(en.simple("create temporary table held as select 1 as x"))
    sql, types = {sid: (s, t) for sid, s, t in statements()}["1.12"]
    got["1.12 while a temporary table is held"] = answer(en.extended(sql, [], types))
    r = answer(en.extended({sid: s for sid, s, t in statements()}["1.5"], [], []))
    if tag_of(r) != "catalog-temporary":
        fails += 1
        print("FAIL 6fa 1.5 while a temporary table is held: %r, not refused catalog-temporary" % r)
    one = {sid: s for sid, s, t in statements()}["4.1"]
    got["4.1 while a temporary table is held"] = normal("4.1", answer(en.extended(one, [2200], [INT8])), "main", pg=False)
    # (an oid that is no schema of a new database's may be the connection's `pg_temp_N`'s: 6fb)
    r = answer(en.extended(one, [16384], [INT8]))
    if tag_of(r) != "catalog-temporary":
        fails += 1
        print("FAIL 6fb 4.1 of an oid no schema has, while a temporary table is held: %r, not refused catalog-temporary" % r)
    # (6fc: an oid that is no relation's or constraint's of the branch may be one of the temporary table's)
    texts = {s: q for s, q, t in statements()}
    texts["5.5 by a schema"] = schema_text(texts["5.5"])
    texts["5.1 by a schema"] = columns_text(texts["5.1"])
    for sid in ("5.1", "5.2", "5.8", "5.9", "10.1", "5.5", "5.5 by a schema", "10.3", "5.1 by a schema"):
        r = answer(en.extended(texts[sid], [NONE_OID], [INT8]))
        if tag_of(r) != "catalog-temporary":
            fails += 1
            print("FAIL %s %s of an oid that is nothing's, while a temporary table is held: %r, not refused catalog-temporary" % (slice_of(sid), sid, r))
    # (6fd: a sequence's properties in a schema other than public, which may be the connection's `pg_temp_N`)
    r = answer(en.extended(texts["7.2"], ["pg_temp_3", "held_seq"], [VARCHAR, VARCHAR]))
    if tag_of(r) != "catalog-temporary":
        fails += 1
        print("FAIL 6fd 7.2 of a schema other than public, while a temporary table is held: %r, not refused catalog-temporary" % (r,))
    en.close()
    n = 0
    for label in sorted(set(want) | set(got)):
        if label.startswith("refused: ") or label == TYPE_NAMES or label == DREW:
            # (held above, and to the live answers below)
            continue
        n += 1
        if got.get(label) != want.get(label):
            fails += 1
            print("FAIL %s: the engine answers %s\n     PostgreSQL 16.15's (recorded): %s" % (label, json.dumps(got.get(label))[:1500], json.dumps(want.get(label))[:1500]))
    # the rows of `pg_type` kept: the types of PostgreSQL's answer that a column of the engine can be declared with
    names = want[TYPE_NAMES][1][0]
    en = Conn(port, "main")
    taken = set()
    for i, name in enumerate(names):
        if answer(en.simple("create table probe_%d (k integer primary key, v %s)" % (i, name)))[0] != "E":
            taken.add(name)
    # 1.14 with three branches (6fb): each branch a row, in the order of their names, its oid by its place, the rest main's
    forks = [answer(en.simple("select cancho_fork('%s')" % b))[1] for b in ("zed", "alpha")]
    r = answer(en.extended({sid: s for sid, s, t in statements()}["1.14"], ["main"], [VARCHAR]))
    three = [["4000000002", "4000000002", "alpha"], ["4000000000", "4000000000", "main"], ["4000000001", "4000000001", "zed"]]
    if forks != [[["zed"]], [["alpha"]]] or r[0] == "E" or [v[:3] for v in r[1]] != three or any(v[3:] != r[1][1][3:] for v in r[1]) or r[2] != "SELECT 3":
        fails += 1
        print("FAIL 6fb 1.14 with three branches: %r (forks %r)" % (r, forks))
    for label, r in list(unprinted(en, raw=True).items()) + list(drawn(en, raw=True).items()):
        if not label.startswith("refused: "):
            # (6fd: an identity's sequence that has given values, answered)
            n += 1
            if r != want.get(label):
                fails += 1
                print("FAIL 6fd %s: the engine answers %s\n     PostgreSQL 16.15's (recorded): %s" % (label, json.dumps(r), json.dumps(want.get(label))))
        elif tag_of(r) != "catalog-column" or want.get(label) != "answered":
            fails += 1
            print("FAIL %s %s: %r, not refused catalog-column; PostgreSQL's (recorded) %r" % (slice_of(label[9:]), label[9:], r, want.get(label)))
    for label, r in limited(en).items():
        if tag_of(r) != "row-limit" or want.get(label) != "answered":
            fails += 1
            print("FAIL 6fe %s: %r, not refused row-limit; PostgreSQL's (recorded) %r" % (label[9:], r, want.get(label)))
    pair = relations_of(en)
    r = numbered(en, raw=True)
    # (6fc: with a relation not named as PostgreSQL names it, a table's columns and constraints are refused as 4.1 is, 6fb)
    for sid in ("5.1", "5.2"):
        r2 = answer(en.extended({s: q for s, q, t in statements()}[sid], [int(min(o for o, n in pair.items() if n == "pair"))], [INT8]))
        if tag_of(r2) != "catalog-system":
            fails += 1
            print("FAIL 6fc %s with a sequence PostgreSQL numbers: %r, not refused catalog-system" % (sid, r2))
    if tag_of(r) != "catalog-system" or want.get("refused: 4.1 with a sequence PostgreSQL numbers") != "answered":
        fails += 1
        print("FAIL 6fb 4.1 with a sequence PostgreSQL numbers: %r, not refused catalog-system; PostgreSQL's (recorded) %r" % (r, want.get("refused: 4.1 with a sequence PostgreSQL numbers")))
    en.close()
    if taken != STORABLE:
        fails += 1
        print("FAIL 6fa a column of the engine can be declared with %s of PostgreSQL's types, not %s" % (sorted(taken), sorted(STORABLE)))
    if major:
        live = pg_answers(pg_db)
        for k in live:
            live[k] = normal(k, live[k], pg_db)
        for label in sorted(set(want) | set(live)):
            if live.get(label) != want.get(label):
                if major == 16:
                    fails += 1
                    print("FAIL %s %s: PostgreSQL 16 answers %s\n     recorded: %s" % (slice_of(label.replace("refused: ", "")), label, json.dumps(live.get(label))[:800], json.dumps(want.get(label))[:800]))
                else:
                    print("     %s %s: PostgreSQL %d answers otherwise than 16.15 (recorded)" % (slice_of(label.replace("refused: ", "")), label, major))
    k = len(statements()) - len(REFUSED)
    print("engine_dbeaver: %d answers of the server held to PostgreSQL 16.15's (DBeaver's %d statements answered, 13 of its connect and %d of its navigator and of a table opened, "
          "and %d beside them); %d refused with their tags, PostgreSQL answering each but 1.5 in binary (42883, aclitem has no binary form); of PostgreSQL's "
          "%d types, the %d a column of the engine takes are the rows of pg_type answered" % (n, k, k - 13, n - k, len(refused) + 17, len(names), len(taken)))
    return fails


def main():
    major = pg_major()
    pg_db = None
    if major:
        pg_db = os.environ.get("E2E_DB", "cdb_e2e") + "_dbeaver"
        fresh_pg(pg_db)
    else:
        print("skip PostgreSQL's live answers: none on port %d" % PG)
    with tempfile.TemporaryDirectory() as d:
        srv = ew.Server(os.path.join(d, "m.db"))
        try:
            fails = compare(srv.port, major, pg_db)
        finally:
            srv.stop()
    if pg_db:
        drop_pg(pg_db)
    print("FAILED: %d" % fails if fails else "all DBeaver checks passed")
    sys.exit(1 if fails else 0)


if len(sys.argv) > 1 and sys.argv[1] == "--record":
    record()
else:
    ENGINE, HARNESS = sys.argv[1], sys.argv[2]
    sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import engine_wire as ew  # noqa: E402  (the server)
    main()
