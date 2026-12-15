#!/usr/bin/env python3
"""A Query message of several statements (docs/m3-engine.md 6cm): the engine's server against PostgreSQL, message by message.

    python3 tests/engine_multi.py ENGINE_SERVER [anything else, ignored: a mutant runner's arguments]

Each message below is sent, as one simple Query, to a server of the engine's and to PostgreSQL (PG_E2E_PORT, default 5532), each on a database of its own that both
begin empty, in the same order on one connection each. What comes back must be the same: which messages, in which order; every command's tag; every error's SQLSTATE;
the names of the columns and every row's text; and the transaction's state in the ReadyForQuery. Notices are not compared: the engine sends none (PostgreSQL warns of a
COMMIT outside a transaction, and of a BEGIN inside one). After each message a SELECT on its own reads every table back, on both: what an implicit transaction rolled back
is not there, what it committed is.

Then what only the engine answers: a statement the engine refuses is refused with its own tag when it is one of several, the same as when it is alone, and a `;` inside a
dollar quote does not cut it (the engine's lexer refuses dollar quotes: a statement cut in two would be refused for another reason).

Then escape strings, `E'...'` (docs/m3-engine.md 6eu): the errors PostgreSQL's lexer raises for one, and a text that is not UTF-8, each field of the error
compared (its severity, SQLSTATE, message, hint and position), by a Query and by a Parse, alone, after another statement, in a transaction; and random strings
(a seed, 1 unless a second argument is a number) of escapes, valid and not, quotes, backslashes and bytes past 0x7f, each sent to both and the answers
compared byte for byte, value or error.

Without a PostgreSQL the test fails: it has nothing to hold the server to. Its database is UTF8 (collation C), as the engine is.
"""
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import tempfile

SERVER = sys.argv[1]
PG = int(os.environ.get("PG_E2E_PORT", "5532"))
DB = os.environ.get("E2E_DB", "cdb_e2e") + "_multi"
FAILED = []


def check(name, ok, detail=""):
    print("%-4s %s%s" % ("ok" if ok else "FAIL", name, ("   " + str(detail)[:900]) if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


def message(t, body):
    return t + struct.pack(">I", len(body) + 4) + body


class Client:
    def __init__(self, port, database):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=20)
        self.buf = b""
        body = struct.pack(">I", 196608) + b"user\0postgres\0database\0" + database.encode() + b"\0\0"
        self.s.sendall(struct.pack(">I", len(body) + 4) + body)
        self.ready()

    def msg(self):
        while len(self.buf) < 5 or len(self.buf) < 1 + struct.unpack(">I", self.buf[1:5])[0]:
            got = self.s.recv(65536)
            if not got:
                raise EOFError
            self.buf += got
        n = struct.unpack(">I", self.buf[1:5])[0]
        t, body, self.buf = self.buf[0:1], self.buf[5:1 + n], self.buf[1 + n:]
        return t, body

    def ready(self):
        """What was answered, up to the ReadyForQuery: (type, what of it is compared), notices and the startup's parameters left out."""
        out = []
        while True:
            t, body = self.msg()
            if t == b"E":
                fields = {f[:1]: f[1:] for f in body.split(b"\0") if f}
                out.append(("E", fields[b"C"].decode(), fields[b"M"].decode()))
            elif t == b"C":
                out.append(("C", body[:-1].decode()))
            elif t == b"T":
                n, at, names = struct.unpack(">H", body[:2])[0], 2, []
                for _ in range(n):
                    end = body.index(b"\0", at)
                    names.append(body[at:end].decode())
                    at = end + 19
                out.append(("T", names))
            elif t == b"D":
                n, at, row = struct.unpack(">H", body[:2])[0], 2, []
                for _ in range(n):
                    ln = struct.unpack(">i", body[at:at + 4])[0]
                    at += 4
                    row.append(None if ln < 0 else body[at:at + ln].decode())
                    at += max(ln, 0)
                out.append(("D", row))
            elif t == b"I":
                out.append(("I",))
            elif t == b"Z":
                out.append(("Z", body.decode()))
                return out
            elif t not in (b"N", b"S", b"R", b"K"):
                out.append((t.decode(),))

    def query(self, sql):
        self.s.sendall(message(b"Q", sql.encode() + b"\0"))
        return self.ready()

    def raw(self, payload):
        """The answer to the messages `payload`, up to the ReadyForQuery, each message's bytes as they are, an error's fields but where in the server's
        source it was raised (F, L, R); notices and parameters left out."""
        self.s.sendall(payload)
        out = []
        while True:
            t, body = self.msg()
            if t == b"E":
                out.append((t, sorted(f for f in body.split(b"\0") if f and f[:1] in b"SVCMHP")))
            elif t not in (b"N", b"S"):
                out.append((t, body))
            if t == b"Z":
                return out


def compared(answer):
    """An error's message is the server's own: its SQLSTATE is what is compared."""
    return [a[:2] if a[0] == "E" else a for a in answer]


SETUP = ["create table mq (k integer primary key, v text not null)", "create table mr (k integer primary key, n bigint)"]
READ = "select 'mq' as t, k, v from mq union all select 'mr', k, cast(n as text) from mr order by 1, 2"
READS = ["select k, v from mq order by k", "select k, n from mr order by k"]

CASES = [
    # in order, each answered, one ReadyForQuery
    "insert into mq values (1, 'a'); insert into mq values (2, 'b')",
    "insert into mr values (1, 10); select k, v from mq order by k; update mr set n = n + 1 where k = 1 returning k, n",
    # an error ends the message, and the implicit transaction is rolled back: the first insert is not there
    "insert into mq values (3, 'c'); insert into mq values (3, 'd'); insert into mq values (4, 'e')",
    "insert into mq values (5, 'f'); insert into mq values (6, null); insert into mq values (6, 'g')",
    "update mr set n = 99 where k = 1; update mq set k = 2 where k = 1; update mr set n = 98 where k = 1",
    # the client's own transaction
    "begin; insert into mq values (7, 'h'); commit;",
    "begin; insert into mq values (8, 'i'); insert into mq values (8, 'j'); commit;",
    "select k from mq",
    "rollback",
    "begin; insert into mq values (9, 'k')",
    "insert into mq values (10, 'l'); commit",
    "begin; insert into mq values (11, 'm'); rollback; insert into mq values (12, 'n')",
    # a BEGIN in an implicit transaction makes it the client's; a COMMIT or ROLLBACK ends it, and what is after is in another
    "insert into mq values (13, 'o'); begin; insert into mq values (14, 'p'); commit; insert into mq values (15, 'q')",
    "insert into mq values (16, 'r'); begin; insert into mq values (17, 's')",
    "rollback",
    "insert into mq values (18, 't'); commit; insert into mq values (18, 'u')",
    "insert into mq values (19, 'v'); rollback; insert into mq values (20, 'w')",
    "insert into mq values (21, 'x'); begin; begin; commit",
    "insert into mr values (2, 1); begin isolation level serializable; insert into mr values (3, 1)",
    "insert into mr values (4, 1); begin isolation level repeatable read; commit",
    "begin isolation level repeatable read; insert into mr values (5, 1); commit",
    "insert into mr values (6, 1); commit; begin isolation level repeatable read; insert into mr values (7, 1); commit",
    # definitions among them
    "create table ms (a integer primary key); insert into ms values (1); select a from ms; drop table ms",
    "create table ms (a integer primary key); insert into ms values (1); insert into ms values (1)",
    "select count(*) from mq where k > 100",
    # the cut: a semicolon in a string, a quoted name, a comment, a nested comment is not one; a backslash in a string escapes nothing
    "insert into mq values (22, 'a;b'); insert into mq values (23, 'it''s;')",
    "insert into mq values (24, 'a\\'); insert into mq values (25, '\\;')",
    "select k as \"a;b\" from mq where k = 1; select v from mq where k = 22",
    "insert into mq values (26, 'c') -- a comment; with a semicolon\n; select k from mq where k = 26",
    "insert into mq values (27, 'd') /* one /* nested; */ still; */; select k from mq where k = 27",
    "/* only a comment */; select v from mq where k = 23;",
    # empty statements are dropped; none at all is the empty query
    "select k from mq where k = 1;;select k from mq where k = 2; -- the end",
    ";;",
    ";  ; -- nothing\n",
    "  select k from mq where k = 2 ;  ",
    "select k from mq where k = 1; /* nothing after */",
    # escape strings (6eu): a quote and a semicolon in one; an error of one, after a statement and before one, ends the message before anything is run
    "insert into mq values (28, E'x\\';y'); insert into mq values (29, 'z')",
    "insert into mq values (30, 'a'); insert into mq values (31, E'\\u0000'); insert into mq values (32, 'b')",
    "insert into mq values (33, E'\\xe9')",
    "begin; insert into mq values (34, 'a')",
    "insert into mq values (35, E'\\U00110000')",
    "rollback",
]

# (6eu) escape strings and text that is not UTF-8, each error's every field compared: errors of each kind, where they are, at or near what; a string's
# next piece after a newline (a comment, a carriage return before it); what is passed over as no escape string (comments, nested ones, a plain string and
# a quoted name that hold one, an `e` that ends a word); bytes that are not UTF-8, whole or cut short, made by escapes or written as they are
ESCAPES = [b"select E'\\u0000'", b"select 1; select E'\\u12' as v", b"select E'\\ud83d\\u0041'", b"select E'\\ud83d'", b"select E'ab",
           b"select E'\\U0000D83D\\uDE00x\\400'", b"select E'\\xc3\\x28'", b"select E'\\303\\251', E'\\ude00'", b"select '\xff', E'\\u0000'",
           b"select E'a\xc3'", b"select k from mq where v = E'\\Uffffffff'", b"select E'a'\n'\\u0000'", b"select E'a' -- c\n  '\\u0000'",
           b"select E'a'\r'\\u0000'", b"select E'\\u0000\\'', 1", b"select E'\\300\\200'", b"select E'\\340\\200\\200'",
           b"select E'\\355\\240\\200'", b"select E'\\364\\220\\200\\200'", b"select E'\\360\\200\\200\\200'", b"select E'\\0'",
           b"select E'\\ud83d\\udc00', E'\\ud83d\\U0000de00'", b"select E'\\xg\\303'", b"select 1 -- E'\\u0000'\n", b"select 1 /* E'\\u0000' */",
           b"select 1 /* /* */ E'\\u0000' */", b"select ' E''\\u0000'", b"select 1 as \" E'\\u0000\"", b"select $1::int, E'\\u0000'",
           b"select 'abc' like'a%' as v", b"select 1 as v -- \xc3", b"select E'\\ud83d", b"select '\xc3\xa9', E'\\u0000'",
           b"select E'\\U00110000', E'\\U0010ffff\\u00e9\\u0800\\u07ff\\b\\f\\n\\r\\t\\v'"]

# (6eu) what only the engine answers: refused as the plain strings they are written as (two strings, one after the other on a line or across one, which
# the engine does not join), a number's junk, an escape string in a dollar quote
ENGINE_ONLY = [(b"select 'a'E'b'", "syntax"), (b"select E'a'\n'b'", "syntax"), (b"select 1.E'x'", "number-junk"), (b"select $$ E'\\u0000' $$", "dollar-quote")]


def escape_piece(rd):
    """A piece of a random escape string's body."""
    r = rd.random()
    if r < 0.12:
        return rd.choice([b"a", b"Z", b" ", b";", b"%", b"\xc3\xa9", b"\xf0\x9f\x98\x80", b"''", b"\\'", b"\\\\"])
    if r < 0.2:
        return b"\\" + rd.choice(b"bfnrtvaz0'\"xXuU8\n").to_bytes(1, "big")
    if r < 0.32:
        return b"\\" + "".join(rd.choice("01234567") for _ in range(rd.randint(1, 3))).encode()
    if r < 0.44:
        return b"\\x" + "".join(rd.choice("0123456789abcdefABCDEF") for _ in range(rd.randint(1, 2))).encode()
    if r < 0.6:
        v = rd.choice([rd.randint(0, 0x7f), rd.randint(0x80, 0xffff), rd.randint(0xd800, 0xdfff), rd.choice([0, 0xd83d, 0xde00, 0xdbff, 0xdc00, 0xfffe])])
        d = "%04x" % v if rd.random() < 0.85 else "%x" % (v & 0xfff)
        return b"\\u" + d.encode()
    if r < 0.72:
        v = rd.choice([rd.randint(0, 0x10ffff), rd.randint(0x110000, 0xffffffff), rd.randint(0xd800, 0xdfff), 0x1f600, 0x10ffff, 0x110000])
        d = "%08x" % v if rd.random() < 0.85 else "%x" % (v & 0xfffff)
        return b"\\U" + d.encode()
    if r < 0.76:
        return rd.choice([b"\xff", b"\xc3", b"\x80", b"\xe2\x82", b"\xed\xa0\x80"])
    return rd.choice([b"x", b"yz", b"0", b"Q"])


def escape_case(rd):
    body = b"".join(escape_piece(rd) for _ in range(rd.randint(0, 6)))
    r = rd.random()
    if r < 0.06:
        return b"select E'" + body
    if r < 0.15:
        return b"select 1 as a; select e'" + body + b"' as v"
    if r < 0.22:
        return b"select E'" + body + b"' || 'k'"
    return b"select E'" + body + b"' as v"


MAJOR = []


def major():
    """The live PostgreSQL's major version."""
    if not MAJOR:
        q = ["psql", "-X", "-h", "127.0.0.1", "-p", str(PG), "-U", "postgres", "-d", "postgres", "-Atc", "show server_version_num"]
        MAJOR.append(int(subprocess.run(q, capture_output=True, text=True).stdout.strip() or "0") // 10000)
    return MAJOR[0]


def v_differs(sql):
    """The engine reads E'...' as 16 does; PostgreSQL 18 reads `\\v` as a vertical tab where 16 reads a v. On a major other than 16, an answer to a
    text with a `\\v` that differs is printed, not judged (tests/engine_session.py's rule); on 16 every answer is judged."""
    return major() != 16 and b"\\v" in sql


def escapes(ours, theirs, seed):
    """6eu: what only the engine answers; the fixed cases, by a Query and by a Parse; then random strings by a Query. Every answer compared byte for byte."""
    for sql, tag in ENGINE_ONLY:
        a = ours.raw(message(b"Q", sql + b"\0"))
        check("refused %s: %r" % (tag, sql), [t for t, _ in a] == [b"E", b"Z"] and b"Mcancho-db: refused " + tag.encode() in a[0][1], a)
    for sql in ESCAPES:
        a, b = ours.raw(message(b"Q", sql + b"\0")), theirs.raw(message(b"Q", sql + b"\0"))
        check("an escape string answered as PostgreSQL answers it, every field of an error: %r" % sql, a == b or v_differs(sql), "\n    engine:   %s\n    postgres: %s" % (a, b))
        ext = message(b"P", b"\0" + sql + b"\0\0\0") + message(b"B", b"\0\0\0\0\0\0\0\0") + message(b"E", b"\0\0\0\0\0") + message(b"S", b"")
        a, b = ours.raw(ext), theirs.raw(ext)
        check("   and by a Parse, what follows it skipped up to the Sync", a == b or v_differs(sql), "\n    engine:   %s\n    postgres: %s" % (a, b))
    # in a transaction: the error fails it, as PostgreSQL's does (the failed transaction's message is the server's own: its SQLSTATE is compared)
    def own(answer):
        return [(t, [f for f in body if not f.startswith(b"M")] if t == b"E" and b"C25P02" in body else body) for t, body in answer]
    a = [own(ours.raw(message(b"Q", q + b"\0"))) for q in (b"begin", b"select E'\\u0000'", b"select 1", b"rollback")]
    b = [own(theirs.raw(message(b"Q", q + b"\0"))) for q in (b"begin", b"select E'\\u0000'", b"select 1", b"rollback")]
    check("an escape string's error in a transaction fails it", a == b, "\n    engine:   %s\n    postgres: %s" % (a, b))
    rd = random.Random(seed)
    n = same = errors = other = 0
    for _ in range(600):
        sql = escape_case(rd)
        a, b = ours.raw(message(b"Q", sql + b"\0")), theirs.raw(message(b"Q", sql + b"\0"))
        n += 1
        same += a == b
        errors += b[0][0] == b"E"
        if a != b and v_differs(sql):
            other += 1
        elif a != b:
            check("a random escape string answered as PostgreSQL answers it: %r" % sql, False, "\n    engine:   %s\n    postgres: %s" % (a, b))
    if other:
        print("     PostgreSQL %d answers %d of them otherwise, each with a \\v (a vertical tab since 18, a v in 16, as the engine reads it): printed, not judged" % (major(), other))
    check("%d random escape strings (seed %d) answered as PostgreSQL answers them, %d of them its error" % (n, seed, errors), same + other == n)



def pg(*args):
    return subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(PG), "-U", "postgres", "-d", "postgres", "-q", "-X"] + [x for a in args for x in ("-c", a)], capture_output=True, text=True)


def main():
    if shutil.which("psql") is None or subprocess.run(["pg_isready", "-h", "127.0.0.1", "-p", str(PG)], capture_output=True).returncode != 0:
        print("FAIL no PostgreSQL on port %d: nothing to hold the server to" % PG)
        return 1
    pg("drop database if exists %s" % DB, "create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" % DB)
    with tempfile.TemporaryDirectory() as d:
        port = socket.socket()
        port.bind(("127.0.0.1", 0))
        p = port.getsockname()[1]
        port.close()
        srv = subprocess.Popen([SERVER, os.path.join(d, "multi.db"), str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            if srv.stderr.readline() != b"listening\n":
                print("FAIL the server did not start")
                return 1
            ours, theirs = Client(p, DB), Client(PG, DB)
            for s in SETUP:
                check("set up: %s" % s, compared(ours.query(s)) == compared(theirs.query(s)))
            for case in CASES:
                a, b = compared(ours.query(case)), compared(theirs.query(case))
                check("answered as PostgreSQL does: %r" % case, a == b, "\n    engine:   %s\n    postgres: %s" % (a, b))
                for r in READS:
                    a, b = compared(ours.query(r)), compared(theirs.query(r))
                    check("   and then %r" % r, a == b, "\n    engine:   %s\n    postgres: %s" % (a, b))
            # what only the engine answers: its refusals are its own, alone or among others
            alone = ours.query("select k from mq where k = 1 for update")
            among = ours.query("insert into mr values (40, 1); select k from mq where k = 1 for update; insert into mr values (41, 1)")
            check("a refusal among several is the one it is alone, and the message ends there",
                  [x for x in alone if x[0] == "E"] == [x for x in among if x[0] == "E"] and len([x for x in alone if x[0] == "E"]) == 1 and [x[0] for x in among] == ["C", "E", "Z"],
                  (alone, among))
            dollar = ours.query("insert into mq values (50, $$a;b$$); insert into mq values (51, 'z')")
            check("a semicolon in a dollar quote does not cut it: the statement is refused for its dollar quote, whole",
                  [x[0] for x in dollar] == ["E", "Z"] and "dollar" in dollar[0][2], dollar)
            tagged = ours.query("insert into mq values (52, $q$x;$q$); insert into mq values (53, 'z')")
            check("nor in a dollar quote with a tag", [x[0] for x in tagged] == ["E", "Z"] and "dollar" in tagged[0][2], tagged)
            # `start transaction` makes an implicit one the client's too (the engine's tag for it is BEGIN, PostgreSQL's START TRANSACTION: it is not compared above)
            started = ours.query("insert into mq values (56, 'a'); start transaction; insert into mq values (57, 'b')")
            check("a START TRANSACTION makes an implicit transaction the client's", [x[0] for x in started] == ["C", "C", "C", "Z"] and started[-1] == ("Z", "T"), started)
            check("and its ROLLBACK takes back what was before it", ours.query("rollback")[-1] == ("Z", "I"))
            # between an error of the extended protocol (a Parse with a type the engine has not, 6cz) and its Sync: the Query is answered (as one statement alone always was), and what follows it is still skipped
            ours.s.sendall(message(b"P", b"\0select k from mq\0" + struct.pack(">HI", 1, 1700)))
            ours.s.sendall(message(b"Q", b"insert into mq values (58, 'a'); insert into mq values (59, 'b')\0"))
            ours.s.sendall(message(b"B", b"\0\0" + struct.pack(">HHH", 0, 0, 0)) + message(b"E", b"\0" + struct.pack(">I", 0)) + message(b"S", b""))
            got = ours.ready() + ours.ready()
            check("a Query of several between an error and the Sync leaves what follows it skipped", [x[0] for x in got] == ["E", "C", "C", "Z", "Z"], got)
            ours.query("delete from mq where k >= 58")
            rest = ours.query("select k from mq where k >= 50 order by k")
            check("and nothing of either message is there", [x for x in rest if x[0] == "D"] == [], rest)
            escapes(ours, theirs, int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 1)
            ours.s.close()
            theirs.s.close()
        finally:
            srv.kill()
            srv.wait()
    pg("drop database if exists %s" % DB)
    print("%d failed" % len(FAILED) if FAILED else "all as PostgreSQL")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
