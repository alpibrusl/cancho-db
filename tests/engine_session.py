#!/usr/bin/env python3
"""What a driver asks of the session when it connects, on the engine's server and on PostgreSQL (docs/m3-engine.md 6eh).

    PG_E2E_PORT=5532 python3 tests/engine_session.py ENGINE_SERVER ENGINECHECK

  * Message by message, the bytes of each answer: every statement pgJDBC 42.7.15 sends on connecting (tests/clients/pgjdbc.sql: `SET application_name`,
    `SHOW` of nine settings and of the isolation level, `version()`, `current_schema()`, `current_database()`, `current_user`, `session_user`,
    `current_catalog`) and a few spellings beside them, by the simple protocol and by the extended one (Parse, Bind, Describe of the portal, Execute,
    Sync; and a Describe of the statement). Held to PostgreSQL 16.15's answers recorded here (`RECORDED`), and, with a PostgreSQL 16 on the port, to its
    live answers too; another major's live answers that differ are printed, not judged. The engine's version (`version()`, `SHOW server_version`) is its
    own: PostgreSQL's text names the build it was made from, and is replaced by the engine's in what the engine is held to.
  * Refused, with their tags, and what they do to a transaction: a SHOW or SET of what the engine does not hold, a value PostgreSQL would change, a SET in
    a transaction; in a transaction that has failed, 25P02.
  * What a client's setup sends (6fh): `client_min_messages` set, reset and shown, the NOTICE of `DROP ROLE IF EXISTS` sent or not as its level says, and
    PostgreSQL's error for `DROP ROLE` of a role that does not exist, by both protocols, held to PostgreSQL 16.15's answers recorded here (`SETUP`) and, on 16,
    to its live ones; a level the engine does not take, a role it holds, and the role statements it does not take, refused with their tags.
  * pgJDBC itself (`JDBC_JAR`: its jar, held to the SHA-1 tools/record_clients.sh holds it to; java): connect, `getMetaData().getCatalogs()`, a plain select.
"""
import hashlib
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_wire as ew  # noqa: E402  (the server, the checks)

check, Server = ew.check, ew.Server
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PG = int(os.environ.get("PG_E2E_PORT", "5532"))
JDBC_SHA1 = "b914f940d45e3a661e9faab38b0091f432b65c27"

ENGINE_SERVER_VERSION = b"16.0 (cancho-db engine)"
ENGINE_VERSION = b"PostgreSQL 16.0 (cancho-db engine)"


def message(t, body):
    return t + struct.pack(">I", len(body) + 4) + body


class Conn:
    """A login as pgJDBC makes one (its startup message's settings), then messages sent and the answer read to ReadyForQuery."""

    def __init__(self, port, db):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=20)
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

    def extended(self, sql):
        """Parse, Bind, Describe of the portal, Execute, Sync: as pgJDBC sends a statement."""
        self.s.sendall(message(b"P", b"\0" + sql.encode() + b"\0\0\0") + message(b"B", b"\0\0\0\0\0\0\0\0") + message(b"D", b"P\0")
                       + message(b"E", b"\0\0\0\0\0") + message(b"S", b""))
        return self.read()

    def executed(self, sql):
        """Parse, Bind, Execute, Sync: no description asked."""
        self.s.sendall(message(b"P", b"\0" + sql.encode() + b"\0\0\0") + message(b"B", b"\0\0\0\0\0\0\0\0") + message(b"E", b"\0\0\0\0\0")
                       + message(b"S", b""))
        return self.read()

    def described(self, sql):
        """Parse, Describe of the statement, Sync."""
        self.s.sendall(message(b"P", b"\0" + sql.encode() + b"\0\0\0") + message(b"D", b"S\0") + message(b"S", b""))
        return self.read()

    def close(self):
        try:
            self.s.sendall(message(b"X", b""))
            self.s.close()
        except OSError:
            pass


def plain(msgs):
    """An answer as (type, body) pairs, an error by its SQLSTATE alone."""
    out = []
    for t, b in msgs:
        if t == "E":
            fields = dict((f[:1], f[1:]) for f in b.split(b"\0") if f)
            out.append(("E", fields.get(b"C", b"")))
        else:
            out.append((t, b))
    return out


def engine_own(msgs, db):
    """PostgreSQL's answer with the engine's version in place of PostgreSQL's (the one value the engine answers with its own), and the branch's name, `main`,
    in place of the database's the test made."""
    out = []
    for t, b in msgs:
        if t == "D":
            n = struct.unpack(">h", b[:2])[0]
            at, vals = 2, []
            for _ in range(n):
                ln = struct.unpack(">i", b[at:at + 4])[0]
                v = b[at + 4:at + 4 + ln] if ln >= 0 else None
                at += 4 + max(ln, 0)
                if v is not None and v.startswith(b"PostgreSQL "):
                    v = ENGINE_VERSION
                elif v is not None and n == 1 and v[:1].isdigit() and b" (" in v:
                    v = ENGINE_SERVER_VERSION
                elif v == db.encode():
                    v = b"main"
                vals.append(v)
            b = row(*vals)
        out.append((t, b))
    return out


def text_col(name, oid=25, size=-1):
    return name.encode() + b"\0" + struct.pack(">IhIhih", 0, 0, oid, size, -1, 0)


def row(*vals):
    return struct.pack(">h", len(vals)) + b"".join(struct.pack(">I", len(v)) + v for v in vals)


def show(name, value):
    return [("T", b"\x00\x01" + text_col(name)), ("D", row(value)), ("C", b"SHOW\0")]


def names(*cols):
    return b"".join(text_col(c, 19, 64) for c in cols)


# PostgreSQL 16.15's answers (tools/record_clients.sh's cluster: `main` made UTF8, collation C; a login with pgJDBC's settings), the engine's version in place
# of its own. By the simple protocol, without the ReadyForQuery.
RECORDED = {
    "SET application_name = 'recorder'": [("C", b"SET\0"), ("S", b"application_name\0recorder\0")],
    "SHOW TRANSACTION ISOLATION LEVEL": show("transaction_isolation", b"read committed"),
    "select version()": [("T", b"\x00\x01" + text_col("version")), ("D", row(ENGINE_VERSION)), ("C", b"SELECT 1\0")],
    "select current_schema()": [("T", b"\x00\x01" + names("current_schema")), ("D", row(b"public")), ("C", b"SELECT 1\0")],
    "select current_database(), current_user, session_user": [("T", b"\x00\x03" + names("current_database", "current_user", "session_user")),
                                                              ("D", row(b"main", b"postgres", b"postgres")), ("C", b"SELECT 1\0")],
    "SHOW search_path": show("search_path", b'"$user", public'),
    "SHOW server_version": show("server_version", ENGINE_SERVER_VERSION),
    "SHOW server_encoding": show("server_encoding", b"UTF8"),
    "SHOW client_encoding": show("client_encoding", b"UTF8"),
    "SHOW TimeZone": show("TimeZone", b"Etc/UTC"),
    "SHOW DateStyle": show("DateStyle", b"ISO, MDY"),
    "SHOW standard_conforming_strings": show("standard_conforming_strings", b"on"),
    "SHOW transaction isolation level": show("transaction_isolation", b"read committed"),
    "SHOW max_identifier_length": show("max_identifier_length", b"63"),
    "select current_catalog": [("T", b"\x00\x01" + names("current_catalog")), ("D", row(b"main")), ("C", b"SELECT 1\0")],
    # beside them: other spellings
    "show timezone;": show("TimeZone", b"Etc/UTC"),
    "show integer_datetimes": show("integer_datetimes", b"on"),
    "set session application_name to 'it''s'": [("C", b"SET\0"), ("S", b"application_name\0it's\0")],
    "SELECT current_schema,session_user": [("T", b"\x00\x02" + names("current_schema", "session_user")), ("D", row(b"public", b"postgres")),
                                           ("C", b"SELECT 1\0")],
    'select current_database() as "Db", version() v, current_user AS u': [
        ("T", b"\x00\x03" + names("Db") + text_col("v") + names("u")), ("D", row(b"main", ENGINE_VERSION, b"postgres")), ("C", b"SELECT 1\0")],
    "select session_user AS Who": [("T", b"\x00\x01" + names("who")), ("D", row(b"postgres")), ("C", b"SELECT 1\0")],
}

# Refused by the engine (PostgreSQL answers each), with the tag
REFUSED = [
    ("SHOW work_mem", "session-setting"),
    ("SHOW ALL", "session-setting"),
    ("SHOW application_name", "session-setting"),
    ("SET search_path = public", "session-setting"),
    ("SET extra_float_digits = 3", "session-setting"),
    ("SET LOCAL application_name = 'x'", "session-setting"),
    ("SET application_name = DEFAULT", "session-setting"),
    ("SET application_name = 'café'", "session-setting"),
    ("SET application_name = '%s'" % ("x" * 64), "session-setting"),
    # longer than any statement answered here (1,024 bytes): read by its first word alone, past comments and blanks
    ("/* %s */ -- c\n  SeT application_name = 'x'" % ("y" * 1100), "session-setting"),
    ("show%sdatestyle" % (" " * 1100), "session-setting"),
]


def tag_of(msgs):
    for t, b in msgs:
        if t == "E":
            fields = dict((f[:1], f[1:]) for f in b.split(b"\0") if f)
            return fields.get(b"C", b"").decode(), fields.get(b"M", b"").decode()
    return None, None


def compare(srv_port, pg_db, major):
    fails = 0
    pg = Conn(PG, pg_db) if pg_db else None
    en = Conn(srv_port, "main")
    for sql, want in RECORDED.items():
        got = plain(en.simple(sql))
        if got != want + [("Z", b"I")]:
            fails += 1
            print("FAIL 6eh %r: the engine answers %r\n     PostgreSQL 16.15's (recorded): %r" % (sql, got, want))
        if pg:
            live = engine_own(plain(pg.simple(sql)), pg_db)
            if live != want + [("Z", b"I")]:
                if major == 16:
                    fails += 1
                    print("FAIL 6eh %r: PostgreSQL 16 answers %r, not what is recorded" % (sql, live))
                else:
                    print("     6eh %r: PostgreSQL %d answers %r (16.15's is recorded)" % (sql, major, live))
        # the extended protocol: a description, the row, the tag; and a Describe of the statement
        ext = plain(en.extended(sql))
        # (the same SET again: PostgreSQL reports a setting only when its value changes)
        want_ext = [("1", b""), ("2", b"")] + ([("n", b"")] if want[0][0] == "C" else want[:1]) + [m for m in want[1 if want[0][0] == "T" else 0:] if m[0] != "S"] + [("Z", b"I")]
        if ext != want_ext:
            fails += 1
            print("FAIL 6eh %r by Parse, Bind, Describe, Execute: the engine answers %r, not %r" % (sql, ext, want_ext))
        if pg and major == 16 and engine_own(plain(pg.extended(sql)), pg_db) != want_ext:
            fails += 1
            print("FAIL 6eh %r by Parse, Bind, Describe, Execute: PostgreSQL 16 answers %r, not %r" % (sql, engine_own(plain(pg.extended(sql)), pg_db), want_ext))
        # Parse, Bind, Execute with no Describe: the rows alone
        want_x = [("1", b""), ("2", b"")] + [m for m in want[1 if want[0][0] == "T" else 0:] if m[0] != "S"] + [("Z", b"I")]
        x = plain(en.executed(sql))
        if x != want_x:
            fails += 1
            print("FAIL 6eh %r by Parse, Bind, Execute: the engine answers %r, not %r" % (sql, x, want_x))
        if pg and major == 16 and engine_own(plain(pg.executed(sql)), pg_db) != want_x:
            fails += 1
            print("FAIL 6eh %r by Parse, Bind, Execute: PostgreSQL 16 answers %r" % (sql, engine_own(plain(pg.executed(sql)), pg_db)))
        if sql.lower().startswith("show"):
            want_d = [("1", b""), ("t", b"\x00\x00"), want[0], ("Z", b"I")]
            d = plain(en.described(sql))
            if d != want_d:
                fails += 1
                print("FAIL 6eh %r by a Describe of the statement: the engine answers %r, not %r" % (sql, d, want_d))
            if pg and major == 16 and plain(pg.described(sql)) != want_d:
                fails += 1
                print("FAIL 6eh %r by a Describe of the statement: PostgreSQL 16 answers %r" % (sql, plain(pg.described(sql))))
    print("engine_session: %d statements answered by the server as PostgreSQL 16.15 answers them, by the simple protocol and the extended one" % len(RECORDED))
    for sql, tag in REFUSED:
        code, msg = tag_of(en.simple(sql))
        if code != "0A000" or msg != "cancho-db: refused " + tag:
            fails += 1
            print("FAIL 6eh %r: refused %s, not %s %r" % (sql, tag, code, msg))
        if pg:
            r = plain(pg.simple(sql))
            if any(t == "E" for t, _ in r):
                fails += 1
                print("FAIL 6eh %r: PostgreSQL does not answer it: %r" % (sql, r))
    # a long statement whose first word only begins with `set` is not read as a SET
    code, msg = tag_of(en.simple("setx" + " " * 1100 + "= 1"))
    if msg == "cancho-db: refused session-setting":
        fails += 1
        print("FAIL 6eh a long statement beginning `setx` is refused as a SET")
    # in a transaction: a SET is refused and fails it; a SHOW is answered; in a failed one, 25P02, and the rollback ends it
    steps = [("begin", None, "T"), ("show datestyle", None, "T"), ("set application_name = 'x'", "session-in-transaction", "E"),
             ("show datestyle", "25P02", "E"), ("set application_name = 'x'", "25P02", "E"), ("rollback", None, "I"),
             ("set application_name = 'y'", None, "I")]
    for sql, want, state in steps:
        r = en.simple(sql)
        code, msg = tag_of(r)
        got = None if code is None else ("25P02" if code == "25P02" else msg.replace("cancho-db: refused ", ""))
        if got != want or r[-1] != ("Z", state.encode()):
            fails += 1
            print("FAIL 6eh in a transaction, %r: %r, the state %r; not %r, %s" % (sql, got, r[-1], want, state))
    # another value of the same length is reported
    r = plain(en.simple("set application_name = 'q'"))
    if r != [("C", b"SET\0"), ("S", b"application_name\0q\0"), ("Z", b"I")]:
        fails += 1
        print("FAIL 6eh a value of the length of the one before is not reported: %r" % r)
    # a SET in a Query of several (an implicit transaction: PostgreSQL reports the value at its end)
    code, msg = tag_of(en.simple("select 1; set application_name = 'z'"))
    if msg != "cancho-db: refused session-in-transaction":
        fails += 1
        print("FAIL 6eh a SET in a Query of several: %r %r" % (code, msg))
    print("engine_session: %d refused with their tags (PostgreSQL answers each), a SET in a transaction refused and the transaction failed, 25P02 after"
          % len(REFUSED))
    en.close()
    if pg:
        pg.close()
    return fails


# What a client's setup sends (docs/m3-engine.md 6fh): `client_min_messages` set, reset and shown, and `DROP ROLE` of a role that does not exist, by the simple
# protocol (S), by Parse, Bind, Describe of the portal, Execute (X), by Parse, Bind, Execute (E) and by a Describe of the statement (D), in this order on one
# connection, the answers PostgreSQL 16.15's (measured on `scripts/pg_throwaway.sh`'s cluster; its notices' and errors' fields S, V, C and M, the file, line
# and routine of PostgreSQL's source left out, which no answer of the engine carries).
def notice(msg):
    return ("N", (b"NOTICE", b"NOTICE", b"00000", msg.encode()))


def failure(code, msg):
    return ("E", (b"ERROR", b"ERROR", code.encode(), msg.encode()))


def skipping(name):
    return notice('role "%s" does not exist, skipping' % name)


def level(value):
    return show("client_min_messages", value.encode())


SETUP = [
    ("S", "show client_min_messages", level("notice")),
    ("S", "drop role if exists widget_reader", [skipping("widget_reader"), ("C", b"DROP ROLE\0")]),
    ("S", "set client_min_messages = warning", [("C", b"SET\0")]),
    ("S", "show client_min_messages", level("warning")),
    ("S", "drop role if exists widget_reader", [("C", b"DROP ROLE\0")]),
    ("S", "set client_min_messages to 'NOTICE'", [("C", b"SET\0")]),
    ("S", 'Drop Role If Exists Widget_Reader, "Widget ""Two""";', [skipping("widget_reader"), skipping('Widget "Two"'), ("C", b"DROP ROLE\0")]),
    ("S", "drop user if exists widget_reader", [skipping("widget_reader"), ("C", b"DROP ROLE\0")]),
    ("S", "drop group if exists widget_reader", [skipping("widget_reader"), ("C", b"DROP ROLE\0")]),
    ("S", "drop role widget_reader, widget_writer", [failure("42704", 'role "widget_reader" does not exist')]),
    ("S", 'set session client_min_messages = "error"', [("C", b"SET\0")]),
    ("S", "show client_min_messages", level("error")),
    ("S", "drop role if exists widget_reader", [("C", b"DROP ROLE\0")]),
    ("S", "reset client_min_messages", [("C", b"RESET\0")]),
    ("S", "show client_min_messages", level("notice")),
    ("S", "set client_min_messages = info", [("C", b"SET\0")]),
    ("S", "drop role if exists widget_reader", [skipping("widget_reader"), ("C", b"DROP ROLE\0")]),
    ("S", "set client_min_messages = LOG", [("C", b"SET\0")]),
    ("S", "show client_min_messages", level("log")),
    ("S", "drop role if exists widget_reader", [skipping("widget_reader"), ("C", b"DROP ROLE\0")]),
    ("S", "set client_min_messages to default", [("C", b"SET\0")]),
    ("S", "show client_min_messages", level("notice")),
    ("X", "set client_min_messages = warning", [("1", b""), ("2", b""), ("n", b""), ("C", b"SET\0")]),
    ("X", "show client_min_messages", [("1", b""), ("2", b"")] + level("warning")),
    ("D", "show client_min_messages", [("1", b""), ("t", b"\x00\x00")] + level("warning")[:1]),
    ("X", "drop role if exists widget_reader", [("1", b""), ("2", b""), ("n", b""), ("C", b"DROP ROLE\0")]),
    ("E", "reset client_min_messages", [("1", b""), ("2", b""), ("C", b"RESET\0")]),
    ("X", "drop role if exists widget_reader", [("1", b""), ("2", b""), ("n", b""), skipping("widget_reader"), ("C", b"DROP ROLE\0")]),
    ("E", "drop role if exists widget_reader", [("1", b""), ("2", b""), skipping("widget_reader"), ("C", b"DROP ROLE\0")]),
    ("D", "drop role if exists widget_reader", [("1", b""), ("t", b"\x00\x00"), ("n", b"")]),
    ("D", "set client_min_messages = error", [("1", b""), ("t", b"\x00\x00"), ("n", b"")]),
    ("S", "show client_min_messages", level("notice")),
    ("X", "drop role widget_reader", [("1", b""), ("2", b""), ("n", b""), failure("42704", 'role "widget_reader" does not exist')]),
    ("S", "select 1; drop role if exists widget_reader", [("T", b"\x00\x01?column?\x00" + struct.pack(">IhIhih", 0, 0, 23, 4, -1, 0)), ("D", row(b"1")),
                                                          ("C", b"SELECT 1\0"), skipping("widget_reader"), ("C", b"DROP ROLE\0")]),
    # in a transaction: answered; an error fails it; then 25P02
    ("S", "begin", [("C", b"BEGIN\0")]),
    ("S", "drop role if exists widget_reader", [skipping("widget_reader"), ("C", b"DROP ROLE\0")]),
    ("S", "drop role widget_reader", [failure("42704", 'role "widget_reader" does not exist')]),
    ("S", "drop role if exists widget_reader", [failure("25P02", "current transaction is aborted, commands ignored until end of transaction block")]),
    ("S", "show client_min_messages", [failure("25P02", "current transaction is aborted, commands ignored until end of transaction block")]),
    ("S", "rollback", [("C", b"ROLLBACK\0")]),
]

# Refused by the engine, with the tag; what PostgreSQL 16.15 answers instead (None: it is not run on PostgreSQL, whose roles it would change)
SETUP_REFUSED = [
    ("set client_min_messages = debug1", "session-setting", "SET"),
    ("set client_min_messages = debug", "session-setting", "SET"),
    ("set client_min_messages = bogus", "session-setting", "22023"),
    ("set client_min_messages = 'notice '", "session-setting", "22023"),
    ("set client_min_messages = notice, warning", "session-setting", "22023"),
    ("set local client_min_messages = error", "session-setting", "SET"),
    ("drop role if exists pg_monitor", "role-held", "2BP01"),
    ('drop role "pg_read_all_data"', "role-held", "2BP01"),
    ("drop role POSTGRES", "role-held", "55006"),
    ("drop role if exists widget_reader, pg_monitor", "role-held", "2BP01"),
    ("drop role if exists public", "unsupported-statement", "22023"),
    ("drop role if exists current_user", "unsupported-statement", "22023"),
    ("drop role if exists widget_reader cascade", "unsupported-statement", "42601"),
    ("drop role if exists", "unsupported-statement", "42601"),
    ("drop role if exists widget_reader,", "unsupported-statement", "42601"),
    ("drop role if exists widget_reader widget_writer widget_owner", "unsupported-statement", "42601"),
    ("reset all", "unsupported-statement", "RESET"),
    ("create role widget_reader", "unsupported-statement", None),
    ("grant select on widget to widget_reader", "unsupported-statement", None),
    ("revoke select on widget from widget_reader", "unsupported-statement", None),
]


def fields(msgs):
    """An answer with each notice and error as its fields S, V, C and M."""
    out = []
    for t, b in msgs:
        if t in ("N", "E"):
            f = dict((x[:1], x[1:]) for x in b.split(b"\0") if x)
            out.append((t, (f.get(b"S"), f.get(b"V"), f.get(b"C"), f.get(b"M"))))
        else:
            out.append((t, b))
    return out


def setup(srv_port, pg_db, major):
    fails = 0
    pg = Conn(PG, pg_db) if pg_db else None
    en = Conn(srv_port, "main")
    for mode, sql, want in SETUP:
        for name, c in (("the engine", en), ("PostgreSQL 16", pg)):
            if c is None or c is pg and major != 16:
                continue
            got = fields(c.simple(sql) if mode == "S" else c.extended(sql) if mode == "X" else c.executed(sql) if mode == "E" else c.described(sql))
            if got[:-1] != want:
                fails += 1
                print("FAIL 6fh %s %r: %s answers %r\n     not %r" % (mode, sql, name, got, want))
    print("engine_session: %d steps of a client's setup (client_min_messages, DROP ROLE) answered as PostgreSQL 16.15 answers them" % len(SETUP))
    for sql, tag, theirs in SETUP_REFUSED:
        code, msg = tag_of(en.simple(sql))
        if code != "0A000" or msg != "cancho-db: refused " + tag:
            fails += 1
            print("FAIL 6fh %r: refused %s, not %s %r" % (sql, tag, code, msg))
        if pg and major == 16 and theirs is not None:
            r = plain(pg.simple(sql))
            got = [b.decode() for t, b in r if t == "E"] or [b[:-1].decode() for t, b in r if t == "C"]
            if got != [theirs]:
                fails += 1
                print("FAIL 6fh %r: PostgreSQL 16 answers %r, not %s" % (sql, r, theirs))
            pg.simple("reset client_min_messages")
    # a refusal leaves the level as it was
    if fields(en.simple("show client_min_messages"))[:-1] != level("notice"):
        fails += 1
        print("FAIL 6fh a refused SET changed the level")
    # a SET in a transaction is refused and fails it, as 6eh's
    r = [tag_of(en.simple(q)) for q in ("begin", "set client_min_messages = warning", "rollback")]
    if r[1] != ("0A000", "cancho-db: refused session-in-transaction"):
        fails += 1
        print("FAIL 6fh a SET of client_min_messages in a transaction: %r" % (r,))
    # a new connection's level is notice, whatever another's
    en.simple("set client_min_messages = error")
    other = Conn(srv_port, "main")
    if fields(other.simple("drop role if exists widget_reader"))[:-1] != [skipping("widget_reader"), ("C", b"DROP ROLE\0")]:
        fails += 1
        print("FAIL 6fh a new connection does not have the level notice")
    other.close()
    print("engine_session: %d of a client's setup refused with their tags (PostgreSQL's answers beside them), a SET in a transaction refused" % len(SETUP_REFUSED))
    en.close()
    if pg:
        pg.close()
    return fails


def jdbc(srv_port):
    jar = os.environ.get("JDBC_JAR", "")
    if not jar or shutil.which("java") is None:
        print("skip pgJDBC against the server: no JDBC_JAR, or no java")
        return 0
    with open(jar, "rb") as f:
        if hashlib.sha1(f.read()).hexdigest() != JDBC_SHA1:
            print("FAIL 6eh: the pgJDBC jar is not the one recorded (tools/record_clients.sh)")
            return 1
    r = subprocess.run(["java", "-cp", jar, os.path.join(ROOT, "tests", "clients", "JdbcConnect.java"), str(srv_port), "main"], capture_output=True, text=True,
                       timeout=120)
    want = "connected\ncatalog main\nselect 2\n"
    if r.returncode != 0 or r.stdout != want:
        print("FAIL 6eh pgJDBC against the server: %s %r\n%s" % (r.returncode, r.stdout, r.stderr[-1500:]))
        return 1
    print("engine_session: pgJDBC 42.7.15 connects to the server, lists its catalogs and runs a select")
    return 0


def main():
    major = 0
    pg_db = None
    if subprocess.run(["pg_isready", "-h", "127.0.0.1", "-p", str(PG)], capture_output=True).returncode == 0:
        pg_db = os.environ.get("E2E_DB", "cdb_e2e") + "_session"
        q = ["psql", "-X", "-q", "-h", "127.0.0.1", "-p", str(PG), "-U", "postgres", "-d", "postgres"]
        subprocess.run(q + ["-c", "drop database if exists %s" % pg_db, "-c", "create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0"
                            % pg_db], capture_output=True)
        major = int(subprocess.run(q + ["-Atc", "show server_version_num"], capture_output=True, text=True).stdout.strip() or "0") // 10000
    else:
        print("skip PostgreSQL's live answers: none on port %d" % PG)
    with tempfile.TemporaryDirectory() as d:
        srv = Server(os.path.join(d, "s.db"))
        try:
            fails = compare(srv.port, pg_db, major)
            fails += setup(srv.port, pg_db, major)
            fails += jdbc(srv.port)
        finally:
            srv.stop()
    if pg_db:
        subprocess.run(["psql", "-X", "-q", "-h", "127.0.0.1", "-p", str(PG), "-U", "postgres", "-d", "postgres", "-c", "drop database if exists %s" % pg_db],
                       capture_output=True)
    print("FAILED: %d" % fails if fails else "all session checks passed")
    sys.exit(1 if fails else 0)


main()
