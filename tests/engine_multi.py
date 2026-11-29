#!/usr/bin/env python3
"""A Query message of several statements (docs/m3-engine.md 6cm): the engine's server against PostgreSQL, message by message.

    python3 tests/engine_multi.py ENGINE_SERVER [anything else, ignored: a mutant runner's arguments]

Each message below is sent, as one simple Query, to a server of the engine's and to PostgreSQL (PG_E2E_PORT, default 5532), each on a database of its own that both
begin empty, in the same order on one connection each. What comes back must be the same: which messages, in which order; every command's tag; every error's SQLSTATE;
the names of the columns and every row's text; and the transaction's state in the ReadyForQuery. Notices are not compared: the engine sends none (PostgreSQL warns of a
COMMIT outside a transaction, and of a BEGIN inside one). After each message a SELECT on its own reads every table back, on both: what an implicit transaction rolled back
is not there, what it committed is.

Then what only the engine answers: a statement the engine refuses is refused with its own tag when it is one of several, the same as when it is alone, and a `;` inside a
dollar quote does not cut it (the engine's lexer refuses dollar quotes: a statement cut in two would be refused for another reason), and an escape string is refused.

Without a PostgreSQL the test fails: it has nothing to hold the server to.
"""
import os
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
]


def pg(*args):
    return subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(PG), "-U", "postgres", "-d", "postgres", "-q", "-X"] + [x for a in args for x in ("-c", a)], capture_output=True, text=True)


def main():
    if shutil.which("psql") is None or subprocess.run(["pg_isready", "-h", "127.0.0.1", "-p", str(PG)], capture_output=True).returncode != 0:
        print("FAIL no PostgreSQL on port %d: nothing to hold the server to" % PG)
        return 1
    pg("drop database if exists %s" % DB, "create database %s" % DB)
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
            escaped = ours.query("insert into mq values (54, E'x\\';y'); insert into mq values (55, 'z')")
            check("an escape string among others is refused as it is alone", [x[0] for x in escaped] == ["E", "Z"] and "escape" in escaped[0][2], escaped)
            # `start transaction` makes an implicit one the client's too (the engine's tag for it is BEGIN, PostgreSQL's START TRANSACTION: it is not compared above)
            started = ours.query("insert into mq values (56, 'a'); start transaction; insert into mq values (57, 'b')")
            check("a START TRANSACTION makes an implicit transaction the client's", [x[0] for x in started] == ["C", "C", "C", "Z"] and started[-1] == ("Z", "T"), started)
            check("and its ROLLBACK takes back what was before it", ours.query("rollback")[-1] == ("Z", "I"))
            # between an error of the extended protocol (a Parse with a type, which the engine refuses) and its Sync: the Query is answered (as one statement alone always was), and what follows it is still skipped
            ours.s.sendall(message(b"P", b"\0select k from mq\0" + struct.pack(">HI", 1, 23)))
            ours.s.sendall(message(b"Q", b"insert into mq values (58, 'a'); insert into mq values (59, 'b')\0"))
            ours.s.sendall(message(b"B", b"\0\0" + struct.pack(">HHH", 0, 0, 0)) + message(b"E", b"\0" + struct.pack(">I", 0)) + message(b"S", b""))
            got = ours.ready() + ours.ready()
            check("a Query of several between an error and the Sync leaves what follows it skipped", [x[0] for x in got] == ["E", "C", "C", "Z", "Z"], got)
            ours.query("delete from mq where k >= 58")
            rest = ours.query("select k from mq where k >= 50 order by k")
            check("and nothing of either message is there", [x for x in rest if x[0] == "D"] == [], rest)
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
