#!/usr/bin/env python3
"""DBeaver's connect on the engine's server (docs/m3-engine.md 6fa).

    PG_E2E_PORT=5532 python3 tests/engine_dbeaver.py ENGINE_SERVER ENGINECHECK
    PG_E2E_PORT=5532 python3 tests/engine_dbeaver.py --record     (a PostgreSQL 16 on the port: writes tests/clients/dbeaver16.json)

  * The thirteen statements DBeaver 26.3.2 sends when it connects (tests/clients/dbeaver.sql, quoted from DBeaver's source), in its order, as pgJDBC
    sends each: Parse (a parameter declared `varchar`, as `setString` declares it), Bind, Describe of the portal, Execute, Sync. Each answer (its
    columns' names, types, sizes, modifiers and formats; its rows; its tag) is held, column by column, to PostgreSQL 16.15's recorded here, with a
    PostgreSQL 16 on the port to its live answer too; another major's live answers that differ are printed, not judged. The differences 6fa states are
    written into both sides before they are compared: a database's oid (1.6) and the server's version (1.9) are the engine's own, and `pg_type`'s rows
    (1.12) are PostgreSQL's of the types a column of the engine can be declared with, which is measured here too (a CREATE TABLE of each of
    PostgreSQL's 195 names on the engine: the eight it takes are the eight rows).
  * Beside them: a Describe of each statement prepared by name (as pgJDBC prepares one on the server), the statements by the simple protocol, white
    space other than DBeaver's, a parameter that names nothing and a null one, and 1.12 while the connection holds a temporary table.
  * Refused, with their tags, where PostgreSQL answers: a setting the engine keeps no row of, the schemas while a temporary table is held, 1.12 as
    DBeaver writes it with other settings, and binary results of the types whose binary form is not written.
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
       "create sequence part_no"]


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

    def extended(self, sql, params, types, binary=False):
        p = b"\0" + sql.encode() + b"\0" + struct.pack(">H", len(types)) + b"".join(struct.pack(">I", t) for t in types)
        b = b"\0\0" + struct.pack(">H", 0) + struct.pack(">H", len(params))
        for v in params:
            b += struct.pack(">i", -1) if v is None else struct.pack(">i", len(v.encode())) + v.encode()
        b += struct.pack(">HH", 1, 1) if binary else struct.pack(">H", 0)
        self.s.sendall(message(b"P", p) + message(b"B", b) + message(b"D", b"P\0") + message(b"E", b"\0\0\0\0\0") + message(b"S", b""))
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


def run_all(conn, db):
    """Every case's answer (label -> answer), the connect sequence first and in DBeaver's order; `db` the database the connection is to."""
    got, S = {}, statements()
    by = {sid: (sql, types) for sid, sql, types in S}
    for sid, sql, types in S:
        params = [db] if sid == "1.6" else ["standard_conforming_strings"] if sid == "1.7" else []
        got[sid] = answer(conn.extended(sql, params, types))
    for sid in ("1.3", "1.5", "1.10", "1.11", "1.12", "1.13"):
        got[sid + " by a Query"] = answer(conn.simple(by[sid][0]))
        got[sid + " respaced"] = answer(conn.extended(respaced(by[sid][0]), [], []))
    for sid in ("1.3", "1.5", "1.6", "1.7", "1.10", "1.11", "1.12", "1.13"):
        got[sid + ": Describe of the statement"] = described(conn.described(b"S_1", by[sid][0], by[sid][1]))
    got["1.6 of a database there is none of"] = answer(conn.extended(by["1.6"][0], ["nothere"], [VARCHAR]))
    got["1.6 of Main"] = answer(conn.extended(by["1.6"][0], ["Main"], [VARCHAR]))
    got["1.6 of a null"] = answer(conn.extended(by["1.6"][0], [None], [VARCHAR]))
    got["1.7 of a null"] = answer(conn.extended(by["1.7"][0], [None], [VARCHAR]))
    return got


# (label, text, parameters, declared types, tag): refused, PostgreSQL answering (or, `1.5 in binary`, refusing with 42883: an `aclitem` has no binary
# form)
def refused_cases():
    by = {sid: (sql, types) for sid, sql, types in statements()}
    twelve = by["1.12"][0]
    # (DBeaver's text with `readAllTypes`, its "show all data types" setting: no join to the element type, no condition on `relkind`)
    all_types = twelve.replace("LEFT OUTER JOIN pg_catalog.pg_type et ON et.oid=t.typelem \n", "").split("\nAND (c.relkind")[0]
    return [("1.7 of search_path", by["1.7"][0], ["search_path"], [VARCHAR], "catalog-system"),
            ("1.7 of a setting PostgreSQL has none of", by["1.7"][0], ["no_such_setting"], [VARCHAR], "catalog-system"),
            ("1.12 with readAllTypes", all_types, [], [], "catalog-relation"),
            ("1.12 with relkind 'r'", twelve.replace("c.relkind = 'c'", "c.relkind = 'r'"), [], [], "catalog-relation"),
            ("1.12 in binary", twelve, [], [], "binary-format"),
            ("1.6 in binary", by["1.6"][0], ["main"], [VARCHAR], "binary-format"),
            ("1.5 in binary", by["1.5"][0], [], [], "binary-format")]


def normal(label, r, db):
    """The differences 6fa states, written into an answer: the database's oid and name (1.6), the version (1.9), PostgreSQL's rows of `pg_type` of a
    type no column of the engine can be (1.12)."""
    if r[0] == "E" or not r[1]:
        return r
    r = json.loads(json.dumps(r))
    if label == "1.6" or label.startswith("1.6 of"):
        for v in r[1]:
            v[0] = v[1] = "OID"
            v[2] = "main" if v[2] == db else v[2]
    if label == "1.9":
        r[1] = [["VERSION"]]
    if label.startswith("1.12") and r[0] is not None and len(r[0]) == 36:
        r[1] = [v for v in r[1] if v[2] in STORABLE]
        r[2] = "SELECT %d" % len(r[1])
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
        r = answer(c.extended(sql, params, types, binary=label.endswith("in binary")))
        # (what PostgreSQL does with it: answers, or its error's code)
        got["refused: " + label] = r[:2] if r[0] == "E" else "answered"
    c.close()
    c = Conn(PG, db)
    answer(c.simple("create temporary table held as select 1 as x"))
    sql, types = {sid: (s, t) for sid, s, t in statements()}["1.12"]
    got["1.12 while a temporary table is held"] = answer(c.extended(sql, [], types))
    c.close()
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
    got = {k: normal(k, v, "main") for k, v in raw.items()}
    refused = refused_cases()
    for label, sql, params, types, tag in refused:
        r = answer(en.extended(sql, params, types, binary=label.endswith("in binary")))
        if tag_of(r) != tag:
            fails += 1
            print("FAIL 6fa %s: %r, not refused %s" % (label, r, tag))
        if want.get("refused: " + label) != (["E", "42883"] if label == "1.5 in binary" else "answered"):
            fails += 1
            print("FAIL 6fa %s: PostgreSQL's (recorded) is %r" % (label, want.get("refused: " + label)))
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
    en.close()
    n = 0
    for label in sorted(set(want) | set(got)):
        if label.startswith("refused: ") or label == TYPE_NAMES:
            # (held above, and to the live answers below)
            continue
        n += 1
        if got.get(label) != want.get(label):
            fails += 1
            print("FAIL 6fa %s: the engine answers %s\n     PostgreSQL 16.15's (recorded): %s" % (label, json.dumps(got.get(label))[:1500], json.dumps(want.get(label))[:1500]))
    # the rows of `pg_type` kept: the types of PostgreSQL's answer that a column of the engine can be declared with
    names = want[TYPE_NAMES][1][0]
    en = Conn(port, "main")
    taken = set()
    for i, name in enumerate(names):
        if answer(en.simple("create table probe_%d (k integer primary key, v %s)" % (i, name)))[0] != "E":
            taken.add(name)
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
                    print("FAIL 6fa %s: PostgreSQL 16 answers %s\n     recorded: %s" % (label, json.dumps(live.get(label))[:800], json.dumps(want.get(label))[:800]))
                else:
                    print("     6fa %s: PostgreSQL %d answers otherwise than 16.15 (recorded)" % (label, major))
    print("engine_dbeaver: %d answers of the server held to PostgreSQL 16.15's (DBeaver's 13 connect statements and %d beside them); %d refused with their "
          "tags, PostgreSQL answering each but 1.5 in binary (42883, aclitem has no binary form); of PostgreSQL's %d types, the %d a column of the engine takes are the rows of pg_type answered"
          % (n, n - 13, len(refused) + 1, len(names), len(taken)))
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
    print("FAILED: %d" % fails if fails else "all DBeaver connect checks passed")
    sys.exit(1 if fails else 0)


if len(sys.argv) > 1 and sys.argv[1] == "--record":
    record()
else:
    ENGINE, HARNESS = sys.argv[1], sys.argv[2]
    sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import engine_wire as ew  # noqa: E402  (the server)
    main()
