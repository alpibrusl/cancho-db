#!/usr/bin/env python3
"""The engine's statements against PostgreSQL (src/exec.cho, src/execw.cho; docs/m3-engine.md 6g, gate 4).

    PG_E2E_PORT=5532 python3 tests/engine_check.py build/enginecheck [STATEMENTS] [SEED]

A random history of statements (create table, insert, update, delete, select with where, order by, limit, offset and distinct; many of them wrong on purpose: a key that is there, a null where none is taken, a
value of another type, a division by zero in some row) is run by the engine over a page file, in two processes with a commit and a sweep between them, and then statement by statement by PostgreSQL 16 (a
database with the C locale). The rule (6g): the engine may REFUSE a statement, which then changes nothing (PostgreSQL runs it in a transaction that is rolled back, so the two stay in step); whenever it
answers, the answer is PostgreSQL's:

  * an error has the same SQLSTATE;
  * a SELECT has the same column types and the same rows (in order where the ORDER BY decides the order, as a set otherwise);
  * a statement that writes reports the same number of rows, and its `changes` (table, plain key, image before, image after) are exactly the difference between the table read from PostgreSQL before and
    after it: `jsonb_build_array(<key>)::text` and `to_jsonb(row)::text`.

A refusal `engine-ambiguous-error` is a claim too (PostgreSQL fails, with one of several codes) and is checked. A disagreement is a failure; so is an engine that refuses more than half of what PostgreSQL
answers.
"""
import hashlib
import os
import random
import re
import socket
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import state as refstate  # noqa: E402  (the reference for docs/spec/state.md: facts and `changes`)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_shapes  # noqa: E402  (the last shapes, docs/m3-engine.md 6dp)
import engine_hard  # noqa: E402  (hardening, docs/m3-engine.md 6dq)
import engine_sibling  # noqa: E402  (what the private sibling's checks found, docs/m3-engine.md 6dr)
import engine_nested  # noqa: E402  (what they found after 6dr, docs/m3-engine.md 6ds)
import engine_catalog  # noqa: E402  (a read-only catalogue, docs/m3-engine.md 6dt)
import engine_pgcat  # noqa: E402  (pg_catalog's relations that psql's commands read, docs/m3-engine.md 6ee)
import engine_insub  # noqa: E402  (an `in` subquery of more than a few dozen rows, docs/m3-engine.md 6dw)
import engine_keyjoin  # noqa: E402  (a joined table searched by its key, docs/m3-engine.md 6dx)
import engine_jcol  # noqa: E402  (a json column, docs/m3-engine.md 6ec)

EXE = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 1500
SEED = int(sys.argv[3]) if len(sys.argv) > 3 else 1
PORT = int(os.environ.get("PG_E2E_PORT", "5532"))
DB = os.environ.get("E2E_DB", "cdb_enginecheck")
OID = {20: 1, 23: 5, 21: 6, 16: 2, 25: 3, 17: 4}
INTS = {"smallint": 6, "integer": 5, "bigint": 1}
CODE = {"smallint": 6, "integer": 5, "bigint": 1, "boolean": 2, "text": 3}


class Pg:
    """The simple query protocol, enough of it: trust login, text results."""

    def __init__(self, db):
        self.s = socket.create_connection(("127.0.0.1", PORT))
        body = struct.pack(">I", 196608) + b"user\0postgres\0database\0" + db.encode() + b"\0client_encoding\0UTF8\0\0"
        self.s.sendall(struct.pack(">I", len(body) + 4) + body)
        self.buf = b""
        self.status = "I"
        self.names = []
        self.until_ready()

    def msg(self):
        while len(self.buf) < 5 or len(self.buf) < 1 + struct.unpack(">I", self.buf[1:5])[0]:
            got = self.s.recv(65536)
            if not got:
                raise SystemExit("engine_check: PostgreSQL closed the connection")
            self.buf += got
        n = struct.unpack(">I", self.buf[1:5])[0]
        t, body, self.buf = self.buf[0:1], self.buf[5:1 + n], self.buf[1 + n:]
        return t, body

    def until_ready(self):
        out = []
        while True:
            t, body = self.msg()
            out.append((t, body))
            if t == b"Z":
                return out

    def query(self, sql):
        """(error code or None, column type oids, rows, command tag); the column names of the last result are left in `self.names`.
        A statement with parameters (`P`) goes by the extended protocol, as cancho-pg sends it: Parse with no types given, Bind with the values as text, Describe, Execute, Sync."""
        params = getattr(sql, "params", None)
        if params is None:
            q = sql.encode() + b"\0"
            self.s.sendall(b"Q" + struct.pack(">I", len(q) + 4) + q)
        else:
            def m(t, body):
                return t + struct.pack(">I", len(body) + 4) + body
            bind = b"\0\0" + struct.pack(">HH", 0, len(params))
            for v in params:
                bind += struct.pack(">i", -1) if v is None else struct.pack(">i", len(v.encode())) + v.encode()
            bind += struct.pack(">H", 0)
            self.s.sendall(m(b"P", b"\0" + sql.encode() + b"\0" + struct.pack(">H", 0)) + m(b"B", bind) + m(b"D", b"P\0") + m(b"E", b"\0" + struct.pack(">I", 0)) + m(b"S", b""))
        err, oids, rows, tag = None, [], [], ""
        self.errmsg = None
        for t, body in self.until_ready():
            if t == b"E":
                for f in body.split(b"\0"):
                    if f[:1] == b"C":
                        err = f[1:].decode()
                    elif f[:1] == b"M":
                        # the primary message (6dr 3: the engine sends PostgreSQL's for a broken constraint)
                        self.errmsg = f[1:]
            elif t == b"T":
                n = struct.unpack(">H", body[:2])[0]
                at = 2
                self.names = []
                for _ in range(n):
                    end = body.index(b"\0", at)
                    self.names.append(body[at:end])
                    at = end + 1
                    oids.append(struct.unpack(">I", body[at + 6:at + 10])[0])
                    at += 18
            elif t == b"D":
                n = struct.unpack(">H", body[:2])[0]
                at, row = 2, []
                for _ in range(n):
                    ln = struct.unpack(">i", body[at:at + 4])[0]
                    at += 4
                    if ln < 0:
                        row.append(None)
                    else:
                        row.append(body[at:at + ln])
                        at += ln
                rows.append(row)
            elif t == b"C":
                tag = body.rstrip(b"\0").decode()
            elif t == b"Z":
                self.status = body.decode()
        return err, oids, rows, tag


def sequences(pg):
    """Where every sequence of the database is: [(name, last value or None)]."""
    return [(r[0].decode(), None if r[1] is None else r[1].decode()) for r in pg.query("select quote_ident(sequencename), last_value from pg_sequences where schemaname = 'public'")[2]]


def take_back(pg, sql):
    """Run `sql` and take it back, sequences included (PostgreSQL does not roll those back, and the engine, which refused the statement, drew nothing): the statement's error, or None."""
    seqs = sequences(pg)
    pg.query("begin")
    err = pg.query(sql)[0]
    pg.query("rollback")
    for name, last in seqs:
        if last is None:
            # never drawn from: back to its start
            pg.query("select setval('%s', (select start_value from pg_sequences where schemaname = 'public' and quote_ident(sequencename) = '%s'), false)" % (name, name))
        else:
            pg.query("select setval('%s', %s, true)" % (name, last))
    return err


def admin(sql):
    r = subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(PORT), "-U", "postgres", "-At", "-q", "-d", "postgres", "-c", sql], capture_output=True, text=True)
    return r


class P(str):
    """A statement and the values bound to its parameters (text, or None for a null)."""
    def __new__(cls, sql, *params):
        o = str.__new__(cls, sql)
        o.params = list(params)
        return o


def lines(stmts):
    """What the harness is fed for these statements: a `!params` line before one that has parameters."""
    out = []
    for st in stmts:
        params = getattr(st, "params", None)
        if params:
            out.append("!params " + " ".join("-" if v is None else "." if v == "" else v.encode().hex() for v in params))
        out.append(str(st))
    return out


LITERAL = re.compile(r"'(?:[^']|'')*'|(?<![\w$.])\d+\b")


def parametrise(rng, sql):
    """Some of the literals of `sql` as parameters: mostly each its own, bare or cast; now and then one parameter used twice (answered only if both uses are cast alike), a null, or text that is
    no number where a number is wanted."""
    # a number that is an item of ORDER BY or GROUP BY is a place in the select list; a parameter there would be a constant, and the order nobody's
    places = set()
    for clause in re.finditer(r"(?:order|group) by (.*?)(?= limit | offset | having | order by |$)", sql):
        for item in re.finditer(r"(?:^|, )(\d+)(?= asc| desc|,|$)", clause.group(1)):
            places.add(clause.start(1) + item.start(1))
    found = [m for m in LITERAL.finditer(sql) if m.start() not in places]
    if not found:
        return sql
    chosen = [m for m in found if rng.random() < 0.6] or [rng.choice(found)]
    params, out, at = [], [], 0
    for m in chosen:
        text = m.group(0)
        isstr = text[0] == "'"
        value = text[1:-1].replace("''", "'") if isstr else text
        r = rng.random()
        if r < 0.04:
            value = None
        elif r < 0.07:
            value = rng.choice(["x", "", " 3 ", "99999999999999999999", "t"])
        cast = ""
        r = rng.random()
        if r < 0.3:
            cast = "::" + (rng.choice(["text", "text", "integer"]) if isstr else rng.choice(["integer", "bigint", "bigint", "smallint", "text"]))
        if params and rng.random() < 0.12:
            # one already bound, used again
            n = rng.randrange(len(params)) + 1
            if rng.random() < 0.7:
                cast = casts[n - 1]
        else:
            params.append(value)
            n = len(params)
            if n == 1:
                casts = []
            casts.append(cast)
        out.append(sql[at:m.start()] + "$%d%s" % (n, cast))
        at = m.end()
    out.append(sql[at:])
    return P("".join(out), *params)


def q(s):
    return "'" + s.replace("'", "''") + "'"


class Table:
    def __init__(self, name, cols, pk):
        self.name, self.cols, self.pk = name, cols, pk   # cols: (name, sql type, not null, default sql or None)
        self.key2 = None     # a second column of the key: then the key is written for the table, `primary key (k, c)` or `(c, k)`
        self.key2_first = False
        self.checks = {}     # column -> (low, high): `check (c between low and high)`
        self.exprs = []      # checks that are expressions (docs/m3-engine.md 6bz): (the column it is written on or None for the table, its name or None, the expression)
        self.spoil = ""      # a table key that PostgreSQL refuses, now and then
        self.identity = None # a column whose values the table's counter gives (`generated always as identity`)
        self.bydefault = False   # declared `generated by default as identity` (docs/m3-engine.md 6es): a value may be given to it

    def key_cols(self):
        k = self.cols[self.pk][0]
        if self.key2 is None:
            return [k]
        return [self.key2, k] if self.key2_first else [k, self.key2]

    def of(self, kind):
        if kind == "int":
            return [c[0] for c in self.cols if c[1] in INTS]
        return [c[0] for c in self.cols if c[1] == kind]

    def ddl(self, ine=False):
        parts = []
        for i, (name, ty, nn, dflt) in enumerate(self.cols):
            s = "%s %s" % (name, ty)
            if name == self.identity:
                s += " generated by default as identity" if self.bydefault else " generated always as identity"
            if i == self.pk and (self.key2 is None or self.spoil == "two"):
                s += " primary key"
            if name in self.checks and i % 2 == 0:
                s += " check (%s between %d and %d)" % ((name,) + self.checks[name])
            if nn:
                s += " not null"
            if dflt is not None:
                s += " default " + dflt
            if name in self.checks and i % 2 == 1:
                s += " check (%s between %d and %d)" % ((name,) + self.checks[name])
            for on, cname, expr in self.exprs:
                if on == name:
                    s += "%s check (%s)" % (" constraint " + cname if cname else "", expr)
            parts.append(s)
        for on, cname, expr in self.exprs:
            if on is None:
                parts.append("%scheck (%s)" % ("constraint " + cname + " " if cname else "", expr))
        if self.key2 is not None:
            keys = self.key_cols()
            if self.spoil == "twice":
                keys.append(keys[0])
            elif self.spoil == "nope":
                keys.append("nope")
            parts.insert(len(parts) if len(parts) % 2 else 1, "primary key (%s)" % ", ".join(keys))
        return "create table %s%s (%s)" % ("if not exists " if ine else "", self.name, ", ".join(parts))


TEXTS = ["", "a", "b", "abc", "A", "12", " 7", "x%", "ñ", "a_c", "it's", "zz"]
SMALL = [0, 1, 2, 3, 5, 7, 10, 12, 100, -1, -3]
# times (docs/m3-engine.md 6bp): the two types, and texts of them in the ways the engine reads, one it leaves to PostgreSQL and one no date has
TIMETYPES = ("timestamp", "timestamptz")
TIMES = ["2026-11-27 10:00:00", "2026-11-27 10:00:00+02", "2026-11-27T08:00:00Z", "2025-01-01", "1999-12-31 23:59:59.999999", "2026-11-27 10:00:00.5-03:30", "2000-02-29 12:30",
         "0001-01-01 00:00:00", "9999-12-31 23:59:59", "2026-11-27 10:00:01", "2026-02-30 10:00:00", "Nov 27 2026"]
IGEN = ["1 day", "-1 month", "2 hours 30 minutes", "1 year", "00:00:01", "1 mon -1 days", "1 day ago", "36 hours", "-00:00:00.5", "13 months"]
EDGE = [32767, -32768, 2147483647, -2147483648, 9223372036854775807, 3000000000, 65536, 46341]


class Gen:
    def __init__(self, rng):
        self.r = rng
        self.t = None
        # the checks are drawn apart, so that the histories of the seeds are the statements they were before there were any
        self.rc = random.Random(SEED * 131 + 7)
        self.spoil_checks = True   # (the history's tables must be made: none of its checks is one PostgreSQL refuses)
        # (6es) drawn apart too: `generated by default`, a value given to it, DEFAULT
        self.rb = random.Random(SEED * 137 + 11)
        # (and the intervals of a condition on a time, docs/m3-engine.md 6di, drawn apart too)
        self.ri = random.Random(SEED * 977 + 3)
        # (and the SELECTs made derived tables, docs/m3-engine.md 6dj, drawn apart too)
        self.rd = random.Random(SEED * 613 + 11)

    def check_expr(self, t):
        """A check over the columns of `t` (docs/m3-engine.md 6bz): comparisons, arithmetic that can raise, patterns, lengths; now and then one PostgreSQL refuses."""
        rc = self.rc
        ints, texts, bools = t.of("int"), t.of("text"), t.of("boolean")
        if rc.random() < 0.04 and self.spoil_checks:
            return rc.choice(["nope > 1", "%s + 1" % (ints or ["k"])[0], "1", "'abc'", "%s > 'x'" % (bools or ["k"])[0]])
        parts = []
        for _ in range(rc.choice([1, 1, 1, 2, 2, 3])):
            kind = rc.choice((["int"] * 3 if ints else []) + (["text"] * 3 if texts else []) + (["bool"] if bools else []) or ["const"])
            if kind == "int":
                c, d = rc.choice(ints), rc.choice(ints)
                n = rc.choice([0, 1, 2, 5, 10, -1, 100])
                parts.append(rc.choice(["C > N", "C >= N", "C <> D", "C <= D", "C between N and 100", "C not between 3 and 5", "(C % 2) = 0", "N / C > 1", "10 / (C - D) <> 3", "C is null or C > N",
                                        "C in (0, 1, 2, 3, 5, 7)", "not (C < N)", "C is not null", "C + D < 20", "C * C <= 100", "coalesce(C, 0) >= 0", "C not in (7, 10)"])
                             .replace("C", c).replace("D", d).replace("N", str(n) if n >= 0 else "- %d" % -n))
            elif kind == "text":
                c = rc.choice(texts)
                parts.append(rc.choice(["C ~ '^[a-z]*$'", "C !~ '[0-9]'", "length(C) <= 2", "char_length(C) between 1 and 3", "octet_length(C) < 3", "C <> ''", "C in ('a', 'b', 'abc', 'zz')",
                                        "C like 'a%'", "C ~ '^.{0,2}$'", "C !~ '^[[:space:]]'", "C ~ '[a-zñ_]+'", "C is null or length(C) > 0", "C > 'a'", "C || 'x' <> 'ax'"]).replace("C", c))
            elif kind == "bool":
                c = rc.choice(bools)
                parts.append(rc.choice(["C", "not C", "C is not null", "C is null or C"]).replace("C", c))
            else:
                parts.append(rc.choice(["1 = 1", "2 > 1"]))
        out = parts[0]
        for more in parts[1:]:
            out = "%s %s %s" % (out, rc.choice(["and", "and", "or"]), more)
        return out

    def pick(self, xs):
        return xs[self.r.randrange(len(xs))]

    def lit_int(self):
        v = self.pick(EDGE) if self.r.random() < 0.12 else self.pick(SMALL)
        return str(v) if v >= 0 else "- %d" % -v

    def int_(self, d):
        r = self.r.random()
        cols = self.t.of("int")
        if d <= 0 or r < 0.3:
            if cols and self.r.random() < 0.65:
                return self.pick(cols)
            return self.lit_int()
        if r < 0.33 and d < 2:
            # a scalar subquery (docs/m3-engine.md 6ac): of this table or another one's name, now and then with more than one row, or naming a column of the statement around it
            c = self.pick(cols) if cols else "k"
            tn = self.pick([self.t.name, self.t.name, "ta", "tb"])
            return self.pick(["(select count(*) from T)", "(select count(*) from T)", "(select max(C) from T)", "(select min(C) from T where C is not null)", "(select C from T)"]).replace("T", tn).replace("C", c)
        if r < 0.37:
            # COALESCE, GREATEST, LEAST (docs/m3-engine.md 6ab)
            return "%s(%s)" % (self.pick(["coalesce", "coalesce", "greatest", "least"]), ", ".join(self.pick([self.int_(d - 1), self.int_(d - 1), "null"]) for _ in range(self.pick([1, 2, 2, 3]))))
        if r < 0.75:
            return "(%s %s %s)" % (self.int_(d - 1), self.pick(["+", "-", "*", "/", "%", "+", "-"]), self.int_(d - 1))
        if r < 0.8:
            return "(- %s)" % self.int_(d - 1)
        if r < 0.88:
            return "case when %s then %s else %s end" % (self.bool_(d - 1), self.int_(d - 1), self.int_(d - 1))
        if r < 0.95:
            return "cast(%s as %s)" % (self.int_(d - 1), self.pick(["smallint", "integer", "bigint"]))
        return "cast(%s as integer)" % self.text_(d - 1)

    def text_(self, d):
        r = self.r.random()
        cols = self.t.of("text")
        if d <= 0 or r < 0.45:
            if cols and self.r.random() < 0.6:
                return self.pick(cols)
            return q(self.pick(TEXTS))
        if r < 0.51:
            return "%s(%s)" % (self.pick(["coalesce", "coalesce", "greatest", "least"]), ", ".join(self.pick([self.text_(d - 1), self.text_(d - 1), "null"]) for _ in range(self.pick([1, 2, 2, 3]))))
        if r < 0.75:
            return "(%s || %s)" % (self.text_(d - 1), self.text_(d - 1))
        if r < 0.88:
            return "cast(%s as text)" % self.int_(d - 1)
        return "case when %s then %s else %s end" % (self.bool_(d - 1), self.text_(d - 1), self.text_(d - 1))

    def bool_(self, d):
        r = self.r.random()
        cols = self.t.of("boolean")
        if d <= 0 or r < 0.12:
            if cols and self.r.random() < 0.7:
                return self.pick(cols)
            return self.pick(["true", "false"])
        if r < 0.15:
            return "coalesce(%s, %s)" % (self.bool_(d - 1), self.bool_(d - 1))
        times = [c[0] for c in self.t.cols if c[1] in TIMETYPES]
        if times and r < 0.25:
            # a time beside a text of one, or another column of times
            other = q(self.pick(TIMES)) if self.r.random() < 0.75 or len(times) < 2 else self.pick(times)
            col = self.pick(times)
            op = self.pick(["=", "<>", "<", "<=", ">", ">="])
            ri = self.ri.random()
            if ri < 0.25:
                # a time moved by an interval, which the parameters of a statement may give (`$1::interval`), or read in UTC
                col = "(%s %s %s::interval)" % (col, self.ri.choice(["+", "-"]), q(self.ri.choice(IGEN)))
            elif ri < 0.32:
                col = "(%s at time zone %s)" % (col, q(self.ri.choice(["utc", "UTC", "Etc/UTC", "gmt"])))
            elif ri < 0.4 and len(times) > 1:
                # a difference of two times, against an interval
                return "((%s - %s) %s %s::interval)" % (col, self.ri.choice(times), op, q(self.ri.choice(IGEN)))
            return "(%s %s %s)" % (col, op, other)
        if r < 0.45:
            return "(%s %s %s)" % (self.int_(d - 1), self.pick(["=", "<>", "<", "<=", ">", ">="]), self.int_(d - 1))
        if r < 0.58:
            return "(%s %s %s)" % (self.text_(d - 1), self.pick(["=", "<>", "<", ">="]), self.text_(d - 1))
        if r < 0.72:
            return "(%s %s %s)" % (self.bool_(d - 1), self.pick(["and", "or"]), self.bool_(d - 1))
        if r < 0.77:
            return "(not %s)" % self.bool_(d - 1)
        if r < 0.86:
            return "(%s is %snull)" % (self.any_(d - 1), self.pick(["", "not "]))
        if r < 0.92:
            return "(%s in (%s))" % (self.int_(d - 1), ", ".join(self.int_(0) for _ in range(self.r.randrange(1, 4))))
        if r < 0.97:
            return "(%s like %s)" % (self.text_(d - 1), q(self.pick(["a%", "%", "_", "%b%", "a_c", "x\\%"])))
        return "(%s between %s and %s)" % (self.int_(d - 1), self.int_(0), self.int_(0))

    def any_(self, d):
        return self.pick([self.int_, self.text_, self.bool_])(d)

    def of(self, ty, d):
        if self.r.random() < 0.04:
            return self.any_(d)
        if ty in INTS:
            return self.int_(d)
        return self.text_(d) if ty == "text" else self.bool_(d)

    def key_lit(self, ty):
        if ty in INTS:
            return str(self.r.randrange(1, 25))
        if ty == "text":
            return q(self.pick(["k1", "k2", "k3", "k4", "k5", "k6", "k7", "k8", "a", "b", "", "ñ"]))
        if ty in TIMETYPES:
            return q(self.pick(TIMES[:6]))
        return self.pick(["true", "false"])

    def value(self, col, is_pk):
        name, ty, nn, dflt = col
        r = self.r.random()
        if r < 0.05:
            return self.pick(["'abc'", "true", "1", "'5'", "null", "100000", "3000000000", "'t'", "(1 + 1)", "('a' || 'b')", "cast('7' as integer)", "(1 / 0)", "''"])
        if ty in INTS and 0.05 <= r < 0.11:
            # a value drawn from a sequence (6ad), there or not
            return self.pick(["nextval('sq1')", "nextval('sq1')", "nextval('sq2')", "greatest(nextval('sq1'), 3)", "nextval('sq1') + 20", "nextval('nope')", "coalesce(nextval('sq1'), 1)"])
        if is_pk:
            return "null" if r < 0.07 else self.key_lit(ty)
        if r < 0.2:
            return "null"
        if ty in INTS:
            if r < 0.3:
                return self.lit_int()
            return str(self.pick(SMALL))
        if ty == "text":
            return q(self.pick(TEXTS))
        if ty in TIMETYPES:
            return q(self.pick(TIMES))
        return self.pick(["true", "false"])

    def where(self):
        r = self.r.random()
        pk = self.t.cols[self.t.pk]
        if r < 0.25:
            return "%s = %s" % (pk[0], self.key_lit(pk[1]))
        if r < 0.36:
            return "%s %s %s" % (pk[0], self.pick(["<", ">=", "<>", "<=", ">"]), self.key_lit(pk[1]))
        if r < 0.4:
            # the constant first, and a range
            return "%s %s %s and %s %s %s" % (self.key_lit(pk[1]), self.pick(["<", "<=", ">", ">=", "="]), pk[0], pk[0], self.pick(["<", "<=", ">", ">="]), self.key_lit(pk[1]))
        if r < 0.45:
            return "%s %s %s and %s" % (pk[0], self.pick(["=", "<", ">="]), self.key_lit(pk[1]), self.bool_(1))
        if r < 0.6:
            return "%s and %s" % (self.bool_(1), self.bool_(1))
        if r < 0.72:
            # a column that is not the key, and a constant: what an index on it is read by (docs/m3-engine.md 6bo, slice 2)
            c = self.pick(self.t.cols)
            lit = str(self.pick(SMALL)) if c[1] in INTS else q(self.pick(TEXTS)) if c[1] == "text" else self.pick(["true", "false"])
            sides = (c[0], lit) if self.r.random() < 0.8 else (lit, c[0])
            return "%s = %s%s" % (sides + (" and " + self.bool_(1) if self.r.random() < 0.3 else "",))
        return self.bool_(2)

    def table(self, name):
        kt = self.pick(["integer", "integer", "bigint", "smallint", "text", "text"])
        cols = [("k", kt, False, None)]
        for cname in ["a", "b", "c", "d", "e", "ff"][:self.r.randrange(2, 7)]:
            ty = self.pick(["smallint", "integer", "integer", "bigint", "text", "text", "boolean", "timestamptz", "timestamp"])
            nn = self.r.random() < 0.2
            dflt = None
            if self.r.random() < 0.3:
                if self.r.random() < 0.08:
                    dflt = self.pick(["'abc'", "true", "7", "null"])
                elif ty in INTS:
                    dflt = self.pick(["0", "7", "- 1", "null", "'12'"])
                elif ty == "text":
                    dflt = self.pick(["'x'", "''", "null"])
                elif ty in TIMETYPES:
                    dflt = self.pick(["'2020-01-01'", "null", "'2026-11-27 10:00:00+01'"])
                else:
                    dflt = self.pick(["true", "false", "'t'"])
            cols.append((cname, ty, nn, dflt))
        pk = 0
        if self.r.random() < 0.3:
            # the key is not always the first column
            pk = self.r.randrange(len(cols))
            if cols[pk][1] == "boolean":
                pk = 0
            cols[0], cols[pk] = cols[pk], cols[0]
            cols[pk] = ("k", cols[pk][1], False, None) if cols[pk][0] != "k" else cols[pk]
            pk = [c[0] for c in cols].index("k")
        t = Table(name, cols, pk)
        r = self.r.random()
        if r < 0.3:
            # a key of two columns (docs/m3-engine.md 6x)
            others = [c[0] for c in cols if c[0] != "k" and c[1] != "boolean"]
            if others:
                t.key2 = self.pick(others)
                t.key2_first = self.r.random() < 0.4
        for cname, ty, _, _ in cols:
            if ty in INTS and self.r.random() < 0.15:
                t.checks[cname] = self.pick([(0, 10), (-5, 100), (1, 65535), (0, 0), (5, 1)])
        if self.rc.random() < 0.3:
            # checks that are expressions (docs/m3-engine.md 6bz): on a column or on the table, named or not, one or several
            for _ in range(self.rc.choice([1, 1, 2, 3])):
                on = self.rc.choice([c[0] for c in cols] + [None, None])
                # (a name given may be one PostgreSQL made for an earlier check, or one given before: the table is then not made, which is a case too)
                cname = self.rc.choice([None, None, None, "chk_%s" % name, "%s_check" % name, "aa", "zz"])
                if not self.spoil_checks and (cname == "%s_check" % name or any(x[1] == cname for x in t.exprs)):
                    cname = None
                t.exprs.append((on, cname, self.check_expr(t)))
        if self.r.random() < 0.3:
            # an identity column (docs/m3-engine.md 6y): its values show what every insert drew, the failed and the rolled back too
            t.identity = "idn"
            t.bydefault = self.rb.random() < 0.5
            t.cols.insert(self.r.randrange(len(t.cols) + 1), ("idn", self.pick(["bigint", "bigint", "integer"]), False, None))
            t.pk = [c[0] for c in t.cols].index("k")
        return t

    def insert(self):
        t = self.t
        self.marked = False
        idx = list(range(len(t.cols)))
        listed = self.r.random() < 0.5 or (t.identity is not None and self.r.random() < 0.95)
        if listed:
            self.r.shuffle(idx)
            keep = [i for i in idx if i == t.pk or self.r.random() < 0.7]
            if self.r.random() < 0.05:
                keep = [i for i in keep if i != t.pk] or keep
            if self.r.random() < 0.95:
                # a value is not given to an identity column (PostgreSQL: 428C9), but now and then
                keep = [i for i in keep if t.cols[i][0] != t.identity] or keep
            if t.bydefault and self.rb.random() < 0.5 and all(t.cols[i][0] != t.identity for i in keep):
                # (6es) a value given to a `generated by default` identity: stored, the counter left where it is
                keep.append([c[0] for c in t.cols].index(t.identity))
                self.marked = True
            idx = keep
        rows = []
        for _ in range(self.pick([1, 1, 1, 2, 3, 4])):
            rows.append([self.value(t.cols[i], i == t.pk) for i in idx])
        # ON CONFLICT DO NOTHING (docs/m3-engine.md 6z): the rows whose key is there are left out, the others stored
        tail = " on conflict do nothing" if self.r.random() < 0.2 else ""
        tail += self.returning()
        if len(rows) == 1 and self.r.random() < 0.25:
            # the row as a SELECT with no table, and a condition now and then (6ac)
            cond = ""
            if self.r.random() < 0.6:
                cond = " where " + self.pick(["(select count(*) from %s) < %d" % (t.name, self.r.randrange(0, 12)), "true", "false", "null", "1 < 2", "(select count(*) from %s) > 3" % t.name, "k > 0", "1 / 0 > 1", "7"])
            return "insert into %s%s select %s%s%s" % (t.name, " (%s)" % ", ".join(t.cols[i][0] for i in idx) if listed else "", ", ".join(rows[0]), cond, tail)
        if idx and self.rb.random() < 0.15:
            # (6es) DEFAULT for a column, in every row: the identity draws, another column takes its default
            j = self.rb.randrange(len(idx))
            if t.identity is not None and self.rb.random() < 0.6 and t.cols[idx[j]][0] != t.identity and [c[0] for c in t.cols].index(t.identity) in idx:
                j = idx.index([c[0] for c in t.cols].index(t.identity))
            for row in rows:
                row[j] = "default"
            self.marked = True
        return "insert into %s%s values %s%s" % (t.name, " (%s)" % ", ".join(t.cols[i][0] for i in idx) if listed else "", ", ".join("(%s)" % ", ".join(r) for r in rows), tail)

    def update(self):
        t = self.t
        sets = []
        for i in self.r.sample(range(len(t.cols)), self.pick([1, 1, 2])):
            name, ty, nn, dflt = t.cols[i]
            if i == t.pk and self.r.random() < 0.8:
                continue
            r = self.r.random()
            if i == t.pk and ty in INTS:
                e = self.pick(["%s + 1" % name, "%s + 100" % name, "%s * 2" % name, "7", "- %s" % name, "%s + 30" % name])
            elif r < 0.15:
                e = self.value(t.cols[i], i == t.pk)
            else:
                e = self.of(ty, 2)
            sets.append("%s = %s" % (name, e))
        if not sets:
            other = [c for i, c in enumerate(t.cols) if i != t.pk]
            c = self.pick(other)
            sets.append("%s = %s" % (c[0], self.of(c[1], 2)))
        s = "update %s set %s" % (t.name, ", ".join(sets))
        if self.r.random() < 0.8:
            s += " where " + self.where()
        return s + self.returning()

    def delete(self):
        s = "delete from %s" % self.t.name
        if self.r.random() < 0.9:
            s += " where " + self.where()
        return s + self.returning()

    def returning(self):
        """RETURNING on two statements in ten (docs/m3-engine.md 6aa): columns, `*`, a comparison, a name; now and then something that is refused or wrong."""
        if self.r.random() > 0.2:
            return ""
        t = self.t
        items = []
        for _ in range(self.pick([1, 1, 2, 3])):
            r = self.r.random()
            c = self.pick(t.cols)[0]
            if r < 0.15:
                items.append("*")
            elif r < 0.7:
                items.append(c + (" as %s" % self.pick(["z1", "k", "\"Zed\""]) if self.r.random() < 0.2 else ""))
            elif r < 0.8:
                items.append("%s is null" % c)
            elif r < 0.88:
                items.append("%s.%s" % (t.name, c))
            elif r < 0.93:
                items.append(self.pick(["1", "'x'", "null", "true"]))
            elif r < 0.97:
                items.append(self.any_(1))
            else:
                items.append(self.pick(["nope", "count(*)", "%s / 0" % c]))
        return " returning " + ", ".join(items)

    def select(self):
        """(sql, how to compare: 'order', 'set' or 'count')"""
        t = self.t
        pk = t.cols[t.pk][0]
        distinct = self.r.random() < 0.15
        star = self.r.random() < 0.25
        items = ["*"] if star else [self.any_(2) + (" as %s" % self.pick(["z1", "z2", "k", "\"Zed\"", "count"]) if self.r.random() < 0.15 else "") for _ in range(self.r.randrange(1, 5))]
        nout = len(t.cols) if star else len(items)
        s = "select %s%s from %s" % ("distinct " if distinct else "", ", ".join(items), t.name)
        if self.r.random() < 0.7:
            s += " where " + self.where()
        how = "set"
        if self.r.random() < 0.55:
            keys = []
            total = False
            for _ in range(self.pick([1, 1, 2])):
                r = self.r.random()
                if distinct or r < 0.4:
                    k = str(self.r.randrange(1, nout + 1))
                elif r < 0.7:
                    k = self.pick(t.cols)[0]
                else:
                    k = self.any_(1)
                keys.append(k + self.pick(["", "", " asc", " desc"]))
            if not distinct and self.r.random() < 0.75:
                # with the table's name: a bare `k` may be an output column that a cast or a CASE named k, and then it decides nothing
                for kc in t.key_cols():
                    keys.append(t.name + "." + kc + self.pick(["", " desc"]))
                total = True
            if distinct and self.r.random() < 0.6:
                keys = ["%d%s" % (i + 1, self.pick(["", " desc"])) for i in range(nout)]
                total = True
            s += " order by " + ", ".join(keys)
            how = "order" if total else "set"
            if self.r.random() < 0.45:
                if self.r.random() < 0.85:
                    s += " limit " + self.pick(["0", "1", "2", "3", "5", "50", "null", "- 1", "1 + 1"])
                if self.r.random() < 0.5:
                    s += " offset " + self.pick(["0", "1", "2", "4", "- 1"])
                if not total:
                    how = "count"
        return s, how


def ddl_more(g, counter):
    """ALTER TABLE ... ADD COLUMN, CREATE INDEX or DROP INDEX on the generator's table (docs/m3-engine.md 6q). An added column that is sure to be taken joins the generator's idea of the table."""
    t = g.t
    r = g.r.random()
    if r < 0.5:
        counter[0] += 1
        name = "x%d" % counter[0]
        ty = g.pick(["smallint", "integer", "bigint", "text", "boolean"])
        q2 = g.r.random()
        if q2 < 0.08:
            return "alter table %s add column %s%s %s" % (t.name, g.pick(["", "if not exists "]), g.pick(t.cols)[0], ty)
        if q2 < 0.14:
            return "alter table %s add column %s %s primary key" % (t.name, name, ty)
        if q2 < 0.22:
            return "alter table %s add column %s %s not null" % (t.name, name, ty)
        if q2 < 0.28:
            return "alter table %s add %s %s default %s" % (t.name, name, ty, g.pick(["'abc'", "true", "100000", "'7'"]))
        dflt = None
        if g.r.random() < 0.6:
            dflt = {"smallint": "5", "integer": "- 2", "bigint": "7", "text": "'dd'", "boolean": "true"}[ty]
        nn = dflt is not None and g.r.random() < 0.3
        chk = ""
        if ty in INTS and g.r.random() < 0.25:
            # a range the default is in, or (now and then) is not: then only an empty table takes the column, and the generator does not count on it
            lo, hi = g.pick([(-5, 10), (0, 100), (0, 1), (6, 9)])
            chk = " check (%s between %d and %d)" % (name, lo, hi)
            if dflt is None or lo <= int(dflt.replace(" ", "")) <= hi:
                t.checks[name] = (lo, hi)
                t.cols.append((name, ty, nn, dflt))
        else:
            t.cols.append((name, ty, nn, dflt))
        return "alter table %s add column %s%s %s%s%s%s" % (t.name, g.pick(["", "", "if not exists "]), name, ty, " not null" if nn else "", " default " + dflt if dflt else "", chk)
    if r < 0.85:
        cols = [g.pick(t.cols)[0] for _ in range(g.pick([1, 1, 2]))]
        if g.r.random() < 0.08:
            cols.append("nope")
        cond = ""
        if g.r.random() < 0.2:
            cond = " where " + g.pick(t.cols + [("nope",)])[0]
        return "create %sindex %s%s on %s (%s)%s" % ("unique " if g.r.random() < 0.08 else "", "if not exists " if g.r.random() < 0.3 else "", g.pick(["ix1", "ix2", "ix3", "ta", "tb"]), t.name, ", ".join(cols), cond)
    if r < 0.9:
        # a change of a column's type: to the type it has, now and then
        c = g.pick(t.cols)
        return "alter table %s alter %s%s %stype %s" % (t.name, g.pick(["column ", ""]), g.pick([c[0], c[0], c[0], "nope"]), g.pick(["", "set data "]), c[1] if g.r.random() < 0.6 else g.pick(["smallint", "integer", "bigint", "text", "boolean"]))
    if r < 0.95:
        # a sequence (docs/m3-engine.md 6ad): its name among the tables' and the indexes'
        return "create sequence %s%s%s%s" % ("if not exists " if g.r.random() < 0.3 else "", g.pick(["sq1", "sq1", "sq2", "ix1", "ta"]), g.pick(["", "", " minvalue 0", " minvalue 5"]), g.pick(["", "", " start 0", " start 7", " start with 3"]))
    if r < 0.975:
        # every row of a table at once (docs/m3-engine.md 6ao)
        return "truncate %s%s" % (g.pick(["", "table "]), g.pick([t.name, t.name, t.name, "nope"]))
    return "drop index %s" % g.pick(["ix1", "ix2", "ix3"])


def _agg(g):
    t = g.t
    r = g.r.random()
    ints = [c[0] for c in t.cols if c[1] in ("smallint", "integer")]
    if r < 0.25:
        return "count(*)"
    if r < 0.4:
        return "count(%s)" % g.any_(1)
    if r < 0.62:
        if ints and g.r.random() < 0.85:
            return "sum(%s)" % g.pick(ints + ["%s + 1" % g.pick(ints), "cast(%s as smallint)" % g.int_(0)])
        return "sum(%s)" % g.any_(1)
    arg = g.int_(1) if g.r.random() < 0.55 else (g.text_(1) if g.r.random() < 0.85 else g.any_(1))
    return "%s(%s)" % (g.pick(["min", "max"]), arg)


def gselect(g):
    """A grouped SELECT: (sql, how to compare)"""
    t = g.t
    groups = []
    for _ in range(g.pick([0, 0, 1, 1, 1, 2])):
        r = g.r.random()
        if r < 0.6:
            groups.append(g.pick(t.cols)[0])
        elif r < 0.8 and t.of("int"):
            groups.append("(%s %% %s)" % (g.pick(t.of("int")), g.pick(["2", "3"])))
        else:
            groups.append(g.any_(1))
    items = []
    by = []
    for i, ge in enumerate(groups):
        if g.r.random() < 0.85:
            items.append(ge)
            by.append(str(len(items)) if g.r.random() < 0.3 else ge)
        else:
            by.append(ge)
    for _ in range(g.r.randrange(1, 4)):
        r = g.r.random()
        if r < 0.7:
            items.append(_agg(g))
        elif r < 0.85:
            items.append("(%s %s %s)" % (_agg(g), g.pick(["+", "-", "*", "/"]), g.pick([_agg(g), "1", "2", "0"])))
        elif r < 0.93:
            items.append(g.pick(t.cols)[0])   # often not grouped: 42803
        else:
            items.append("case when %s > 1 then %s else %s end" % (_agg(g), _agg(g), g.lit_int()))
    g.r.shuffle(items) if g.r.random() < 0.3 and not any(b.isdigit() for b in by) else None
    sql = "select %s%s from %s" % ("distinct " if g.r.random() < 0.08 else "", ", ".join(items), t.name)
    if g.r.random() < 0.5:
        sql += " where " + g.where()
    if by:
        sql += " group by " + ", ".join(by)
    if g.r.random() < 0.3:
        sql += " having " + g.pick(["count(*) > 1", "count(*) > 0", "%s is not null" % _agg(g), "%s > 2" % _agg(g), "(%s / (count(*) - 1)) >= 0" % _agg(g), g.bool_(1)])
    how = "set"
    if g.r.random() < 0.6:
        if g.r.random() < 0.8:
            keys = ["%d%s" % (i + 1, g.pick(["", " desc"])) for i in range(len(items))]
            g.r.shuffle(keys)
            how = "order"
        else:
            keys = [_agg(g) + g.pick(["", " desc"])]
        sql += " order by " + ", ".join(keys)
        if g.r.random() < 0.3:
            sql += " limit " + g.pick(["1", "2", "5"])
            if how != "order":
                how = "count"
    return sql, how


def jselect(g, tables):
    """A SELECT over two or three tables: (sql, how to compare, the first table's name)"""
    names = sorted(tables)
    g.r.shuffle(names)
    names = names[:g.pick([2, 2, 2, 3])]
    ts = [tables[n] for n in names]

    def col(kind=None):
        t = g.pick(ts)
        cs = [c for c in t.cols if kind is None or (c[1] in INTS if kind == "int" else c[1] == kind)]
        if not cs:
            return None
        return "%s.%s" % (t.name, g.pick(cs)[0])

    def cond(quiet):
        r = g.r.random()
        a, b = col(), col()
        if r < 0.45:
            return "%s %s %s" % (a, g.pick(["=", "=", "=", "<", ">=", "<>"]), b)
        if r < 0.65:
            c = col("int")
            return "%s %s %s" % (c or a, g.pick(["=", "<", ">"]), g.pick(SMALL))
        if r < 0.75:
            return "%s is %snull" % (a, g.pick(["", "not "]))
        if r < 0.85:
            return "(%s = %s or %s is null)" % (a, b, col())
        if quiet or r < 0.93:
            c = col("text")
            return "%s <> %s" % (c or a, q(g.pick(TEXTS)))
        c = col("int")
        return "(10 / %s) > 0" % (c or "1")

    sql_from = names[0]
    wheres = []
    for n in names[1:]:
        r = g.r.random()
        if r < 0.25:
            sql_from += ", " + n
            wheres.append(cond(True))
        else:
            sql_from += " %s %s on %s" % (g.pick(["join", "join", "left join"]), n, " and ".join(cond(g.r.random() < 0.95) for _ in range(g.pick([1, 1, 2]))))
    if g.r.random() < 0.4:
        wheres.append(cond(g.r.random() < 0.9))
    grouped = g.r.random() < 0.25
    items = []
    by = []
    if grouped:
        for _ in range(g.pick([0, 1, 1, 2])):
            c = col()
            by.append(c)
            items.append(c)
        for _ in range(g.pick([1, 2])):
            c = col("int") if g.r.random() < 0.7 else col()
            items.append(g.pick(["count(*)", "count(%s)" % c, "sum(%s)" % c, "min(%s)" % c, "max(%s)" % c]))
    else:
        for _ in range(g.r.randrange(1, 5)):
            r = g.r.random()
            a, b = col("int"), col("int")
            if r < 0.7 or not a or not b:
                items.append(col())
            elif r < 0.9:
                items.append("(%s %s %s)" % (a, g.pick(["+", "-", "*"]), b))
            else:
                items.append("(%s / %s)" % (a, b))
    sql = "select %s%s from %s" % ("distinct " if g.r.random() < 0.08 else "", ", ".join(items), sql_from)
    if wheres:
        sql += " where " + " and ".join(wheres)
    if by:
        sql += " group by " + ", ".join(by)
    how = "set"
    if g.r.random() < 0.6:
        keys = ["%d%s" % (i + 1, g.pick(["", " desc"])) for i in range(len(items))]
        g.r.shuffle(keys)
        sql += " order by " + ", ".join(keys)
        how = "order"
        if g.r.random() < 0.25:
            sql += " limit " + g.pick(["1", "3", "10"])
    return sql, how, names[0]


VIA = [0]


def run_engine(path, lines):
    # (a statement after a `!params` line is taken by the test program as the server's Parse and Bind take it: the types PostgreSQL infers written into it, a
    # `::` the text writes right after a `$k` set apart by a blank, src/pinfer.cho and `wire.typed`, docs/m3-engine.md 6et, 6ey)
    lines = list(lines)
    # Every run of the test program ends by holding each built index to its table's rows (docs/m3-engine.md 6bo): an index that has an entry too many or too few after
    # whatever the run did (statements that failed, transactions rolled back, a table dropped, a crash before it) ends the test.
    if os.environ.get("INDEX_EVERY"):
        # (to find the statement after which an index is wrong: the check after every line, and the line named)
        rr = subprocess.run([EXE, path + ".dbg"], input="\n".join(x for l in lines for x in (l, "!indexes")) + "\n", capture_output=True, text=True)
        seen = 0
        for o in rr.stdout.split("\n"):
            if o.startswith("indexes "):
                seen += 1
                if not o.endswith(" ok"):
                    raise SystemExit("engine_check: after line %d %r (before it %r): %s" % (seen, lines[seen - 1][:300], [x[:120] for x in lines[max(0, seen - 4):seen - 1]], o))
    r = subprocess.run([EXE, path], input="\n".join(list(lines) + ["!indexes", "!via"]) + "\n", capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("engine_check: enginecheck ended with %d: %s%s" % (r.returncode, r.stdout[-300:], r.stderr[-300:]))
    out, cur = [], []
    for line in r.stdout.split("\n"):
        if line.startswith("via "):
            # how many of the run's statements read by an index (6bo, slice 2)
            VIA[0] += int(line[4:])
        elif line.startswith("indexes "):
            if not line.endswith(" ok"):
                raise SystemExit("engine_check: %s" % line)
        elif line == ".":
            out.append(cur)
            cur = []
        elif line.startswith("committed ") or line.startswith("swept ") or line.startswith("err ") or line == "unseeded":
            if line.startswith("err "):
                raise SystemExit("engine_check: %s" % line)
        elif line:
            cur.append(line)
    return out


def unhex(s):
    return b"" if s == "." else bytes.fromhex(s)


# PostgreSQL's code for each statement `compare` was given, in order (None: answered; "skipped": not run), for a check that wants it (6dr)
ERRS = []


def compare(pg, stmts, eng, must, outside=False):
    """Run `stmts` on PostgreSQL and hold the engine's answers `eng` against its: (counts, failures, answered by PostgreSQL and refused by the engine, answered by PostgreSQL).
    `outside`: the rows were written before `stmts`, by statements not given here; the first write of each such row takes the salts it says the row had."""
    if len(eng) != len(stmts):
        raise SystemExit("engine_check: %d answers for %d statements" % (len(eng), len(stmts)))
    def snapshot(name):
        # (a table that is not there is asked about without an error: an error would fail the transaction this may be in)
        _, _, there, _ = pg.query("select to_regclass('%s') is not null" % name)
        if not there or there[0][0] != b"t":
            return None
        # the key's columns, in the key's order, as PostgreSQL has them
        _, _, kr, _ = pg.query("select a.attname from pg_index i join pg_attribute a on a.attrelid = i.indrelid and a.attnum = any(i.indkey) where i.indrelid = to_regclass('%s') and i.indisprimary "
                               "order by array_position(i.indkey, a.attnum)" % name)
        key = ", ".join(r[0].decode() for r in kr) or "k"
        err, _, rows, _ = pg.query("select jsonb_build_array(%s)::text, to_jsonb(x)::text from %s x" % (key, name))
        return None if err else {r[0]: r[1] for r in rows}

    def snapshots(names):
        """The rows of the statement's table, by (table, key); of several tables (`a+b`) where a statement may change rows of others, 6ca: None if the first is not there."""
        out = None
        for n, name in enumerate(names.split("+")):
            one = snapshot(name)
            if one is None and n == 0:
                return None
            out = out or {}
            for k, v in (one or {}).items():
                out[(name.encode(), k)] = v
        return out

    counts = {}
    fails = 0
    refused_answered = 0
    answered = 0

    def fail(i, why, extra=""):
        nonlocal fails
        fails += 1
        if fails <= 12:
            print("FAIL %d: %s\n     %s\n     engine: %s\n     %s" % (i, why, stmts[i][0], " | ".join(eng[i])[:400], extra))

    def count(k):
        counts[k] = counts.get(k, 0) + 1

    tx = []          # the changes of the open transaction, in order: (table, key, image before, image after, key salt, old salt, new salt)
    tx_ddl = [False]
    live = {}        # (table, key) -> (key salt, row salt) of every row there is, as the engine's changes gave them; None: no such row
    over = {}        # the same, for what the open transaction has changed
    given = set()    # every salt the engine has given

    def salts_follow(i, row):
        """One change's salts against the row's history (6ag): what it says the row had is what the write before gave; a key's salt stays while the row does; no salt is given twice."""
        t, k, o, nw, ks, osalt, nsalt = row
        had = over[(t, k)] if (t, k) in over else live.get((t, k))
        if outside and o is not None and (t, k) not in over and (t, k) not in live and ks not in given and osalt not in given:
            had = (ks, osalt)
            given.add(ks)
            given.add(osalt)
        if o is None:
            if had is not None or osalt is not None or ks in given:
                fail(i, "a new row's salts: the row was there, or its key's salt is not new")
            given.add(ks)
        elif had != (ks, osalt):
            fail(i, "the salts a write says the row had are not the ones the write before gave", "%s %s" % (k, had))
        if nw is None:
            if nsalt is not None:
                fail(i, "a row that is gone has a salt")
            over[(t, k)] = None
        else:
            if nsalt is None or len(nsalt) != 16 or len(ks) != 16 or nsalt in given:
                fail(i, "a row's new salt is missing, or was given before")
            given.add(nsalt)
            over[(t, k)] = (ks, nsalt)

    def facts_agree(i, body, rows):
        """The engine's `changes` for the commit (its F line) against the reference's (tools/state.py), over the net facts of `rows`."""
        line = [x for x in body if x.startswith("F ")]
        # version 2 (docs/spec/l3a.md section 9): the key is a commitment over the key's salt, a hash is over the row's salt and the image; netted by commitment
        per = {}
        for t, k, o, nw, ks, osalt, nsalt in rows:
            kc = hashlib.sha256(b"cancho-db/key/v1\x00" + ks + k).digest()
            oh = None if o is None else hashlib.sha256(b"cancho-db/row/v2\x00" + osalt + o).digest()
            nh = None if nw is None else hashlib.sha256(b"cancho-db/row/v2\x00" + nsalt + nw).digest()
            if (t, kc) in per:
                per[(t, kc)][1] = nh
            else:
                per[(t, kc)] = [oh, nh]
        facts = []
        for (t, kc), (oh, nh) in sorted(per.items()):
            if oh == nh:
                continue
            facts.append((0 if oh is None else 2 if nh is None else 1, t, kc, oh, nh))
        if not line:
            if rows:
                fail(i, "no facts for a commit that changed rows")
            return
        if not rows:
            # a statement or a transaction that changed no row is no commit
            fail(i, "facts for a commit that changed no row")
            return
        if line[0] == "F -":
            if must:
                fail(i, "the facts of this commit are not to be had")
            count("facts-refused")
            return
        ok, want = refstate.changes(facts)
        if ok != "ok" or line[0] != "F %d %s" % (len(facts), want.hex()):
            fail(i, "the facts differ", "reference: %d %s" % (len(facts), want.hex() if ok == "ok" else want))
        else:
            count("agree-facts")

    for i, (sql, how, tname) in enumerate(stmts):
        blk = eng[i]
        head = blk[0] if blk else "<nothing>"
        state = blk[-1].split()[1] if blk and blk[-1].startswith("S ") else "?"
        body = blk[1:-1]
        pre = pg.status
        if pre == "I" and (over or tx):
            # a transaction that ended without its commit took its changes with it
            over.clear()
            del tx[:]
            tx_ddl[0] = False
        if head.startswith("refused "):
            tag = head.split()[1]
            if must:
                fail(i, "refused, and this statement is one the engine answers")
            if pre == "I":
                # outside a transaction a refusal changes nothing: PostgreSQL runs the statement and takes it back
                err = take_back(pg, sql)
            elif pre == "T" and sequences(pg):
                # inside one, a refusal fails the transaction as an error does. PostgreSQL's is failed without running the statement, which might draw from a sequence that no rollback gives back
                err = "skipped"
                pg.query("select 1 / 0")
            else:
                err, _, _, _ = pg.query(sql)
                if pg.status == "T":
                    pg.query("select 1 / 0")
            ERRS.append(err)
            count("refused:" + tag)
            if err is None:
                refused_answered += 1
                if os.environ.get("ENGINE_CHECK_REFUSED") and not must:
                    # (what PostgreSQL answers and the engine refuses, a line each: the tag, where the statement came from, the statement; 6dq 3's breakdown)
                    with open(os.environ["ENGINE_CHECK_REFUSED"], "a") as rf:
                        rf.write("%s\t%s\t%s\n" % (tag, origin_of(i), " ".join(str(sql).split())))
            if tag == "engine-ambiguous-error" and err is None:
                fail(i, "refused as an error of several codes, and PostgreSQL has none")
            if pg.status != state:
                fail(i, "the transaction is %s, PostgreSQL's: %s" % (state, pg.status))
                raise SystemExit("engine_check: the two are out of step; stopping")
            continue
        # a column added, a table dropped and a table truncated change rows too (docs/m3-engine.md 6ai, 6ao): every row of the table is another row, or gone
        rowsddl = how == "ddl" and sql.startswith(("alter table ", "drop table ", "truncate "))
        if rowsddl:
            how = "write"
            tname = re.match(r"(?:(?:alter|drop) table (?:if exists )?|truncate (?:table )?)(\w+)", sql).group(1)
        before = snapshots(tname) if how in ("write", "with") and pre != "E" else None
        err, oids, rows, tag = pg.query(sql)
        ERRS.append(err)
        if err is None:
            answered += 1
        if pg.status != state:
            fail(i, "the transaction is %s, PostgreSQL's: %s (%s)" % (state, pg.status, err))
            raise SystemExit("engine_check: the two are out of step; stopping")
        if head.startswith("error "):
            code = head.split()[1]
            said = [unhex(x[2:]) for x in body if x.startswith("M ")]
            if said and said[0] != pg.errmsg:
                # the message, where the engine gives one (`!messages`, 6dr 3), is PostgreSQL's
                fail(i, "the message is %r, PostgreSQL's: %r" % (said[0], pg.errmsg))
            elif said:
                count("agree-message")
            if err == code:
                count("agree-error")
            else:
                fail(i, "error %s, PostgreSQL: %s" % (code, err or "no error"))
                if err is None:
                    raise SystemExit("engine_check: the two are out of step; stopping")
            continue
        if not head.startswith("ok "):
            fail(i, "no answer")
            continue
        if err is not None:
            fail(i, "answered, PostgreSQL: error %s" % err)
            raise SystemExit("engine_check: the two are out of step; stopping")
        kind = head.split()[1]
        # the command's tag, as a client is sent it
        if not body or body[0] != "G " + tag:
            fail(i, "the tag is %r, PostgreSQL's: %r" % (body[0][2:] if body else None, tag))
            continue
        if kind == "SELECT":
            names = [unhex(x) for x in body[1].split()[1:]]
            types = [int(x) for x in body[2].split()[1:]]
            if names != pg.names:
                fail(i, "the columns are named %s, PostgreSQL: %s" % (names, pg.names))
                continue
            # the values are the text a client is sent
            erows = [[None if v == "-" else unhex(v) for v in line.split()[1:]] for line in body[3:] if line.startswith("R ") or line == "R"]
            if how == "with":
                # a `with` that writes (6dk 3): its rows, in no order that is promised, and then its changes as a write's
                key = lambda r: [(x is None, x or b"") for x in r]
                if oids == types and sorted(erows, key=key) == sorted(rows, key=key):
                    count("agree-rows")
                    how = "write"
                else:
                    fail(i, "rows differ (with)", "postgres: %s %s" % (oids, rows[:14]))
                    continue
            elif how == "count":
                ok = len(erows) == len(rows)
            else:
                ok = oids == types
                if how == "set":
                    key = lambda r: [(x is None, x or b"") for x in r]
                    ok = ok and sorted(erows, key=key) == sorted(rows, key=key)
                else:
                    ok = ok and erows == rows
            if how != "write":
                if ok:
                    count("agree-rows")
                else:
                    fail(i, "rows differ (%s)" % how, "postgres: %s %s" % (oids, rows[:14]))
                continue
        returned = [line for line in body[1:] if line[:2] in ("N ", "T ", "R ") or line in ("N", "T")]
        if returned or oids:
            # RETURNING: the rows the statement wrote, in no order that is promised
            names = [unhex(x) for x in returned[0].split()[1:]] if returned else None
            types = [int(x) for x in returned[1].split()[1:]] if len(returned) > 1 else None
            erows = [[None if v == "-" else unhex(v) for v in line.split()[1:]] for line in returned[2:]]
            key = lambda r: [(x is None, x or b"") for x in r]
            if names != pg.names or types != oids or sorted(erows, key=key) != sorted(rows, key=key):
                fail(i, "the rows returned differ", "postgres: %s %s %s" % (pg.names, oids, rows[:10]))
                continue
            count("agree-returning")
        changes = [line for line in body[1:] if line.startswith("C ")]
        if rowsddl:
            count("agree-ddl")
        if how == "write" and before is not None:
            after = snapshots(tname) or {}
            want = set()
            for t, k in set(before) | set(after):
                if before.get((t, k)) != after.get((t, k)):
                    want.add((t, k, before.get((t, k)), after.get((t, k))))
            renamed = re.match(r"alter table \w+ rename to (\w+)$", sql)
            if renamed:
                # a table renamed (6ar): its rows left the table of the old name (above: it is not there any more) and are rows of the table of the new one
                for k, image in (snapshot(renamed.group(1)) or {}).items():
                    want.add((renamed.group(1).encode(), k, None, image))
            got = set()
            rows = []
            for line in changes:
                f = line.split()
                t, k = unhex(f[1]), unhex(f[2])
                o, nw = (None if f[3] == "-" else unhex(f[3])), (None if f[4] == "-" else unhex(f[4]))
                got.add((t, k, o, nw))
                rows.append((t, k, o, nw, bytes.fromhex(f[5]), None if f[6] == "-" else bytes.fromhex(f[6]), None if f[7] == "-" else bytes.fromhex(f[7])))
            if got == want and len(got) == len(changes):
                count("agree-changes")
                # the key and the images are PostgreSQL's: with the salts the engine gave them (docs/m3-engine.md 6ag) they are the facts of the commit (6af)
                for row in rows:
                    salts_follow(i, row)
                tx.extend(rows)
            else:
                fail(i, "changes differ", "only engine: %s\n     only postgres: %s" % (sorted(got - want, key=str)[:3], sorted(want - got, key=str)[:3]))
                tx_ddl[0] = True
            if pre == "I":
                if not tx_ddl[0]:
                    facts_agree(i, body, tx)
                live.update(over)
                over.clear()
                del tx[:]
                tx_ddl[0] = False
        else:
            count("agree-ddl")
            if sql == "commit" and pre == "T":
                if not tx_ddl[0]:
                    facts_agree(i, body, tx)
                # the transaction's rows are the branch's now
                live.update(over)
    return counts, fails, refused_answered, answered


# Statements the engine ANSWERS (a refusal of one is a failure): what stops a change that refuses more from passing as "never wrong".
FIXED = [
    ("create table fx (k integer primary key, a smallint, b text not null default 'd', c boolean, n bigint)", "ddl"),
    ("insert into fx values (1, 1, 'one', true, 10), (2, 2, 'two', false, 20), (3, null, 'three', null, 30)", "write"),
    ("insert into fx (k) values (4)", "write"),
    ("insert into fx (k, a) values (5, 'abc')", "write"),
    ("insert into fx (k, a) values (5, 100000)", "write"),
    ("insert into fx (k, b) values (5, null)", "write"),
    ("insert into fx (k, b) values (1, 'dup')", "write"),
    ("insert into fx (k, c) values (5, 1)", "write"),
    ("insert into fx (k, b) values (5, 12)", "write"),
    ("insert into fx (k, b) values (6, 'x'), (6, 'y')", "write"),
    ("insert into fx (k, b) values (7, 'x'), (8, null)", "write"),
    ("update fx set a = a + 1 where k < 3", "write"),
    ("update fx set a = 100000 where k = 99", "write"),
    ("update fx set a = 32767 * k where k = 1", "write"),
    ("update fx set a = 32767 * k where k = 2", "write"),
    ("update fx set b = k where k = 2", "write"),
    ("update fx set c = 1 where k = 99", "write"),
    ("update fx set k = k + 10 where k = 1", "write"),
    ("update fx set k = 2 where k = 3", "write"),
    ("update fx set k = 50 where k > 3", "write"),
    ("update fx set k = k + 100", "write"),
    ("update fx set b = null where k = 102", "write"),
    ("update fx set c = not c, n = n * 2", "write"),
    ("update fx set n = n where k = 102", "write"),
    ("select * from fx order by k", "order"),
    ("delete from fx where k = 103", "write"),
    ("delete from fx where c", "write"),
    ("select * from fx order by k", "order"),
    ("select k, 10 / (k - 104) from fx", "set"),
    ("select k from fx where 10 / (k - 104) > 0", "set"),
    ("select k from fx where k > 0 and 10 / (k - 104) > 0", "set"),
    ("select k from fx where k > 0 and 10 / (k - 104) > 0 and b <> 'zz'", "set"),
    ("select k from fx where k > 104 and 10 / (k - 105) > 0 and b <> 'zz'", "set"),
    ("update fx set n = 10 / (k - 104) where k > 0 and c is null", "write"),
    ("delete from fx where k > 0 and 10 / (k - 104) > 0", "write"),
    ("select k, a, n from fx order by n desc, k limit 2 offset 1", "order"),
    ("select k from fx order by a, k", "order"),
    ("select k from fx order by a desc, k", "order"),
    ("select distinct c from fx order by 1", "order"),
    ("select distinct b, c from fx", "set"),
    ("select b, k from fx order by b desc, 2", "order"),
    ("select cast(k as text) from fx order by k", "order"),
    ("select case when c then 1 else k end, 'lit', null from fx order by k desc", "order"),
    ("select k from fx order by k limit 0", "order"),
    ("select k from fx order by k limit null offset 2", "order"),
    ("select k from fx limit - 1", "set"),
    ("select k from fx offset - 1", "set"),
    ("select k + c from fx", "set"),
    ("select k from fx where b", "set"),
    ("select k from fx where b like 't%' or c is null", "set"),
    ("select k from fx where k in (102, 105, 1) and not (b = 'x')", "set"),
    ("select count(*), count(a), sum(a), min(a), max(b), min(n), max(k) from fx", "set"),
    ("select c, count(*) from fx group by c order by 1", "order"),
    ("select b, sum(a), count(a) from fx group by b having count(*) >= 1 order by b", "order"),
    ("select count(*), sum(a), min(b) from fx where k < 0", "set"),
    ("select count(*) from fx where k < 0 group by c", "set"),
    ("select a, count(*) from fx group by b", "set"),
    ("select count(*) from fx order by b", "set"),
    ("select count(*) from fx having b = 'x'", "set"),
    ("select min(c) from fx", "set"),
    ("select sum(b) from fx", "set"),
    ("select k % 2, count(*), sum(a) + min(k) from fx group by k % 2 order by 1", "order"),
    ("select 10 / (count(*) - count(*)) from fx", "set"),
    ("select count(*) from fx having count(*) / 0 > 1", "set"),
    ("select c from fx group by c having c", "set"),
    ("select distinct count(*) from fx group by c", "set"),
    ("select b from fx group by 1 order by count(*) desc, 1 limit 2", "order"),
    ("select b, c, max(n) from fx group by c, b order by 1, 2", "order"),
    ("select count(*) + 1, 'n', null from fx having min(a) > 30000", "set"),
    ("select max(a), min(a) from fx group by b order by max(a) desc, min(a)", "set"),
    ("select sum(a / (k - 104)) from fx", "set"),
    ("select count(*) from fx having count(*)", "set"),
    ("select k as kk, b as k, k + 1 as \"Sum\", cast(k as bigint), case when c then k end, case when c then 1 else k end, 'lit', - k from fx order by kk", "order"),
    ("select count(*) as n, max(k), min(b) as \"min b\", sum(a) + 1 from fx", "set"),
    ("select 1, 'x' from fx having count(*) > 0", "set"),
    ("select 1 from fx having false", "set"),
    ("select 2 from fx having true", "set"),
    ("select max(k), min(k), sum(k), count(*) from fx where n < 0", "set"),
    ("select b, min(k), max(k), sum(k - 200) from fx group by b order by 1", "order"),
    ("select 2, c, 1 + count(*) from fx group by 1, 2 order by 3, 2", "order"),
    ("select count(*) from fx group by 10 / (k - 104)", "set"),
    ("create table fx (k integer primary key)", "ddl"),
    ("create table fy (k integer primary key, k text)", "ddl"),
    ("create table fy (k integer primary key, j integer primary key)", "ddl"),
    ("create table fy (k integer primary key, a integer default 'abc')", "ddl"),
    ("create table fy (k integer primary key, a integer default true)", "ddl"),
    ("create table fy (j bigint, k text primary key, a integer default - 3, b boolean default 'yes', s smallint not null default '12')", "ddl"),
    ("insert into fy (k) values ('p'), ('')", "write"),
    ("insert into fy (k, j) values ('p', 1)", "write"),
    ("update fy set k = k || 'q'", "write"),
    ("select * from fy order by k", "order"),
    ("select fx.k, fy.k from fx, fy order by 1, 2", "order"),
    ("select fx.k, fy.j, fy.k from fx left join fy on fy.a = fx.a order by 1, 3", "order"),
    ("select fx.k, fy.k from fy left join fx on fy.a = fx.a order by 1, 2", "order"),
    ("select fx.b, fy.k from fx join fy on fx.b = fy.k or fy.k = 'q' order by 1, 2", "order"),
    ("select count(*), max(fy.k), count(fy.k), sum(fx.a) from fx left join fy on fx.k = fy.a", "set"),
    ("select fx.c, count(*), min(fy.s) from fx join fy on fy.s > fx.a group by fx.c order by 1", "order"),
    ("select fx.k / (fx.k - 102), fy.k from fx join fy on fy.s > fx.a", "set"),
    ("select fx.k from fx join fy on fx.k = fy.k", "set"),
    ("select fx.k from fx join fy on fx.k", "set"),
    ("select fx.k, fy.k from fx, fy where fx.k > 104 and fy.k <> '' and (fx.c is null or fy.j is null) order by 1, 2", "order"),
    ("select distinct fy.b from fx, fy", "set"),
    ("select fx.k from fx left join fy on fy.k = 'none' where fy.k is null order by 1 limit 2", "order"),
    ("create table fq (k integer primary key, v integer)", "ddl"),
    ("insert into fq values (1, 1), (2, 2), (105, 3)", "write"),
    ("alter table fq add column w text default 'dflt'", "ddl"),
    ("alter table fq add u integer", "ddl"),
    ("alter table fq add column v integer", "ddl"),
    ("alter table fq add column nn integer not null", "ddl"),
    ("alter table fq add column n2 smallint not null default 3", "ddl"),
    ("alter table fq add column pk2 integer primary key", "ddl"),
    ("alter table fq add column dn integer not null default null", "ddl"),
    ("alter table fq add column bad integer default 'abc'", "ddl"),
    ("select * from fq order by k", "order"),
    ("insert into fq (k, v) values (7, 7)", "write"),
    ("update fq set u = v + n2, w = w || 'x' where k < 100", "write"),
    ("select k, v, w, u, n2 from fq order by 1", "order"),
    ("delete from fq where k = 7", "write"),
    ("create index fqi on fq (v)", "ddl"),
    ("create index fqi on fq (k)", "ddl"),
    ("create index fq on fq (k)", "ddl"),
    ("create index fqj on fq (nope)", "ddl"),
    ("create table fqi (k integer primary key)", "ddl"),
    ("drop index fqi", "ddl"),
    ("create index fqi on fq (w, u)", "ddl"),
    ("select count(*) from fx, fy, fq", "set"),
    ("select fx.k, fy.k, fq.k from fx, fy, fq where fq.v > 1 order by 1, 2, 3", "order"),
    ("select fx.k, fy.k, fq.v from fx left join fy on fy.a = fx.a left join fq on fq.k = fx.k order by 1, 2, 3", "order"),
    ("select fx.k, fy.k, fq.v from fx join fq on fq.k < fx.k join fy on fy.j is null order by 1, 2, 3", "order"),
    ("select fx.k from fx, fq where fq.k = 1 order by 1", "order"),
    ("select fx.k, fq.k from fx, fq where fq.k >= 2 and fx.k > 0 order by 1, 2", "order"),
    # transactions: the statements between BEGIN and COMMIT build on one another; an error fails the transaction until it is ended
    ("begin", "ddl"),
    ("insert into fq (k, v) values (900, 1)", "write"),
    ("update fq set v = v + 1 where k = 900", "write"),
    ("update fq set v = v * 10 where k = 900", "write"),
    ("select k, v from fq where k = 900", "set"),
    ("commit", "ddl"),
    ("select v from fq where k = 900", "set"),
    ("begin", "ddl"),
    ("delete from fq", "write"),
    ("select count(*) from fq", "set"),
    ("rollback", "ddl"),
    ("select count(*) from fq", "set"),
    ("begin", "ddl"),
    ("update fq set v = 0 where k = 900", "write"),
    ("select 1 / (k - 900) from fq", "set"),
    ("select 1 from fq", "set"),
    ("update fq set v = 5", "write"),
    ("commit", "ddl"),
    ("select v from fq where k = 900", "set"),
    ("begin", "ddl"),
    ("begin", "ddl"),
    ("create table ftx (k integer primary key)", "ddl"),
    ("insert into ftx values (1)", "ddl"),
    ("rollback", "ddl"),
    ("commit", "ddl"),
    ("rollback", "ddl"),
    ("create table ftx (k integer primary key, z text)", "ddl"),
    ("drop table ftx", "ddl"),
    # a table of several leaves: a scan has to go from one to the next
    ("create table fwide (k integer primary key, a integer, s text)", "ddl"),
    ("insert into fwide values " + ", ".join("(%d, %d, 'row %d padded so that a leaf of the tree holds only some of them')" % (k * 37 % 601, k % 13, k) for k in range(1, 601)), "write"),
    ("select count(*), sum(k), sum(a), min(k), max(k) from fwide", "set"),
    ("select k, a from fwide where a = 5 order by k", "order"),
    ("select k from fwide where k >= 290 and k < 310 order by k desc", "order"),
    ("update fwide set a = a + 1 where k % 2 = 0", "write"),
    ("delete from fwide where k % 5 = 0", "write"),
    ("select a, count(*), max(k) from fwide group by a order by a", "order"),
    ("select * from fwide order by k", "order"),
    ("drop table fwide", "ddl"),
    ("drop table fq", "ddl"),
    ("drop table fx", "ddl"),
    ("drop table fy", "ddl"),
]


# Statements whose outcome in PostgreSQL depends on the order it works in (6g), which the engine REFUSES as `engine-order-dependent`, and what PostgreSQL 16 does with each here. The rows were stored 3, 2, 1.
FIXED += [
    ("create table fp (k integer primary key, a bigint, s text, f boolean)", "ddl"),
    (P("insert into fp values ($1, $2, $3, $4)", "1", "10", "one", "t"), "write"),
    (P("insert into fp values ($1, $2, $3, $4), ($5::integer, $6::bigint, $7::text, $8::boolean)", "2", None, "", "false", "3", "30", "it's", None), "write"),
    (P("insert into fp (k, s) values ($1, $2)", "1", "again"), "write"),
    (P("insert into fp (k, f) values ($1, $2)", "5", "maybe"), "write"),
    (P("insert into fp (k, a) values ($1, $2)", "99999999999", "1"), "write"),
    (P("select * from fp where k = $1", "2"), "order"),
    (P("select * from fp where k = $1", " 3 "), "order"),
    (P("select * from fp where k = $1", None), "order"),
    (P("select k, a + $1, s || $2, $3::bigint * 2, $4::text from fp order by k", "1", "x", "21", "t"), "order"),
    (P("select k from fp where s = $1 and f = $2 and a = $3", "one", "true", "10"), "order"),
    (P("select k from fp where k in ($1, $2) order by k", "1", "3"), "order"),
    (P("select k from fp where k between $1 and $2 order by k", "2", "3"), "order"),
    (P("select k from fp where s like $1 order by k", "o%"), "order"),
    (P("select k from fp order by k limit $1 offset $2", "2", "1"), "order"),
    (P("select k from fp order by k limit $1", None), "order"),
    (P("select k from fp order by k limit $1", "-1"), "order"),
    ("select k from fp order by k limit '-1'", "order"),                  # a string, read as the bigint a LIMIT is (since 6ey a parameter of no type is cast so)
    (P("select k from fp order by k offset $1::bigint", "-1"), "order"),
    (P("select $1::integer + k, case when $2::boolean then s else $3 end from fp order by k", "100", "f", "other"), "order"),
    (P("select $1::bigint, $1::bigint + 1 from fp where k = $2::integer or k = $2::integer + 1 order by k", "7", "1"), "order"),
    (P("select count(*), min(a + $1), max($2::integer) from fp where k > $3", "1", "5", "0"), "order"),
    (P("select f, count(*) from fp group by f having count(*) >= $1 order by 1", "1"), "order"),
    (P("select s, s || $1, min(s) || $2, count(*) from fp group by s having max(s) <> $3 order by 1", "-suffix", "!", "nothing"), "order"),
    (P("update fp set a = $1, s = $2 where k = $3", "11", "uno", "1"), "write"),
    (P("update fp set a = a + $1::bigint where k >= $2::integer and $1::bigint > 0", "5", "2"), "write"),
    (P("update fp set k = $1 where k = $2", "2", "1"), "write"),
    (P("update fp set s = $1 where s = $1 and k in (select k from fp)", "uno"), "write"),
    (P("update fp set a = $1 where a = $1 and k = '1'", "1"), "write"),   # in doubt (a string read as the column's type): no cast written, the value assigned meets a's type
    (P("delete from fp where k = $1 and s = $2", "3", "it's"), "write"),
    (P("delete from fp where a = $1::bigint / $2::bigint", "32", "2"), "write"),
    ("select * from fp order by k", "order"),
]

# the schema's forms (docs/m3-engine.md 6x): a key of several columns, a range, IF NOT EXISTS, a change of type to the same type, an index with a condition
FIXED += [
    ("create table fk (a integer, b bigint, c text, n smallint check (n between 0 and 9), primary key (a, b))", "ddl"),
    ("insert into fk values (1, 1, 'x', 0), (1, 2, 'y', 9), (2, 1, 'z', null)", "write"),
    ("insert into fk values (1, 2, 'again', 1)", "write"),
    ("insert into fk values (1, null, 'no', 1)", "write"),
    ("insert into fk values (null, 1, 'no', 1)", "write"),
    ("insert into fk values (3, 3, 'out', 10)", "write"),
    ("insert into fk values (3, 3, 'out', -1)", "write"),
    ("insert into fk (b, a) values (-5, 3), (5, -3)", "write"),
    ("select * from fk order by a, b", "order"),
    ("select * from fk where a = 1 and b = 2", "order"),
    ("select c from fk where b = 1 order by a desc", "order"),
    ("update fk set n = n + 5 where a = 1 and b = 1", "write"),
    ("update fk set n = n + 5 where a = 1 and b = 1", "write"),
    ("update fk set n = null where a = 1", "write"),
    ("update fk set b = 7 where a = 2", "write"),
    ("update fk set a = 1, b = 2 where a = 2", "write"),
    ("delete from fk where a = 3 and b = -5", "write"),
    ("select a, count(*) from fk group by a order by a", "order"),
    ("create table if not exists fk (zzz integer)", "ddl"),
    ("create table if not exists fk (zzz integer primary key, zzz text, nope integer default 'abc')", "ddl"),
    ("select * from fk order by a, b", "order"),
    ("create table if not exists fk2 (k integer primary key, v integer default 3 check (v between 1 and 5))", "ddl"),
    ("insert into fk2 (k) values (1)", "write"),
    ("insert into fk2 values (2, 0)", "write"),
    ("insert into fk2 values (2, 5), (3, 6)", "write"),
    ("alter table fk2 add column if not exists v text", "ddl"),
    ("alter table fk2 add column if not exists w integer check (w between 0 and 3) default 2", "ddl"),
    ("alter table fk2 add column z integer default 9 check (z between 0 and 3)", "ddl"),
    ("alter table fk2 add column y integer check (y between 0 and 3)", "ddl"),
    ("alter table fk2 alter column v type integer", "ddl"),
    ("alter table fk2 alter w set data type integer", "ddl"),
    ("alter table fk2 alter column nope type integer", "ddl"),
    ("update fk2 set w = w + 1", "write"),
    ("update fk2 set w = w + 1, y = 4", "write"),
    ("alter table fk2 add column flag boolean", "ddl"),
    ("create index if not exists fk on fk2 (nope)", "ddl"),
    ("create index if not exists fki on fk2 (nope)", "ddl"),
    ("create index if not exists fki on fk2 (v)", "ddl"),
    ("create index if not exists fki on fk2 (nope)", "ddl"),
    ("create index fki on fk2 (v)", "ddl"),
    ("create index fkp on fk2 (v, w) where flag", "ddl"),
    ("select * from fk2 order by k", "order"),
    ("create table fk3 (a integer primary key, b integer, primary key (a, b))", "ddl"),
    ("create table fk3 (a integer, b integer, primary key (a, a))", "ddl"),
    ("create table fk3 (a integer, b integer, primary key (a, nope))", "ddl"),
    ("create table fk3 (s text, t text, u integer, primary key (t, s))", "ddl"),
    ("insert into fk3 values ('a', 'b', 1), ('ab', '', 2), ('a', '', 3), ('', 'ab', 4), ('', '', 5)", "write"),
    ("insert into fk3 values ('ab', '', 6)", "write"),
    ("select * from fk3 order by t, s", "order"),
    ("select u from fk3 where t = '' and s = 'ab'", "order"),
    ("delete from fk3 where t = ''", "write"),
    ("select * from fk3 order by t, s", "order"),
    ("create table fk5 (k integer primary key, t integer check (t between -3 and -1))", "ddl"),
    ("insert into fk5 values (1, -2)", "write"),
    ("insert into fk5 values (2, 0)", "write"),
    ("insert into fk5 values (3, -4)", "write"),
    ("insert into fk5 values (4, -3), (5, -1), (6, null)", "write"),
    ("create index fkname on fk5 (t)", "ddl"),
    ("create table if not exists fkname (k integer primary key)", "ddl"),
    ("create table fkname (k integer primary key)", "ddl"),
    ("select * from fk5 order by k", "order"),
]

# an identity column (6y): the counter is drawn from by every row an insert reaches, and a failed statement and a rollback do not give the values back
# bigserial, serial, smallserial (docs/m3-engine.md 6bx): an integer of that size that the table's counter fills, from 1
FIXED += [
    ("create table srl (id bigserial primary key, e text)", "ddl"),
    ("insert into srl (e) values ('a'), ('b')", "write"),
    ("insert into srl (e) values ('c'), (null)", "write"),
    ("select * from srl order by id", "order"),
    ("begin", "ddl"),
    ("insert into srl (e) values ('gone')", "write"),
    ("rollback", "ddl"),
    ("insert into srl (e) values ('after a rollback')", "write"),
    ("select id, e from srl where id > 3 order by id", "order"),
    ("create table srl2 (k integer primary key, n serial)", "ddl"),
    ("insert into srl2 (k) values (5), (6)", "write"),
    ("select * from srl2 order by k", "order"),
    ("create table srl3 (n smallserial primary key, v integer)", "ddl"),
    ("insert into srl3 (v) values (10), (20), (30)", "write"),
    ("update srl3 set v = v + 1 where n = 2", "write"),
    ("select * from srl3 order by n", "order"),
]
FIXED += [
    ("create table fs (id bigint generated always as identity primary key, e text not null, n integer default 1 check (n between 0 and 5))", "ddl"),
    ("insert into fs (e) values ('a'), ('b')", "write"),
    ("insert into fs (e, n) values ('c', 2), (null, 3), ('d', 4)", "write"),
    ("insert into fs (e, n) values ('e', 2), ('f', 9), ('g', 4)", "write"),
    ("insert into fs (n, e) values (0, 'h')", "write"),
    ("begin", "ddl"),
    ("insert into fs (e) values ('i'), ('j'), ('k')", "write"),
    ("select * from fs order by id", "order"),
    ("rollback", "ddl"),
    ("insert into fs (e) values ('l')", "write"),
    ("begin", "ddl"),
    ("insert into fs (e) values ('m')", "write"),
    ("insert into fs (e) values (null)", "write"),
    ("commit", "ddl"),
    ("begin", "ddl"),
    ("insert into fs (e) values ('n')", "write"),
    ("commit", "ddl"),
    ("insert into fs (e) values ('o')", "write"),
    ("select * from fs order by id", "order"),
    ("select id, e from fs where id = 13", "order"),
    ("update fs set e = e || '!' where id < 3", "write"),
    ("delete from fs where id = 2", "write"),
    ("insert into fs (e) values ('p')", "write"),
    ("select * from fs order by id", "order"),
    ("create table fs2 (k integer primary key, c integer generated always as identity, s smallint)", "ddl"),
    ("insert into fs2 (k) values (5), (5)", "write"),
    ("insert into fs2 (k, s) values (6, 1), (7, 100000)", "write"),
    ("insert into fs2 (k, s) values (8, 'abc')", "write"),
    ("insert into fs2 (k) values (9)", "write"),
    ("select * from fs2 order by k", "order"),
    ("drop table fs2", "ddl"),
    ("create table fs2 (k integer primary key, c integer generated always as identity)", "ddl"),
    ("insert into fs2 (k) values (1)", "write"),
    ("select * from fs2 order by k", "order"),
    ("begin", "ddl"),
    ("create table fs3 (k integer primary key, c bigint generated always as identity)", "ddl"),
    ("insert into fs3 (k) values (1), (2)", "write"),
    ("rollback", "ddl"),
    ("create table fs3 (c bigint generated always as identity, k integer primary key)", "ddl"),
    ("insert into fs3 (k) values (1), (2)", "write"),
    ("select * from fs3 order by k", "order"),
]

# `generated by default as identity` (docs/m3-engine.md 6es): a value given is stored as given and the counter does not move, so that a later draw may meet it;
# DEFAULT draws, in every row; OVERRIDING SYSTEM VALUE changes nothing the engine does; a null given is 23502; a rollback gives no draw back
FIXED += [
    ("create table fbd (id bigint generated by default as identity primary key, v text)", "ddl"),
    ("insert into fbd (v) values ('a')", "write"),
    ("insert into fbd (id, v) values (5, 'b')", "write"),
    ("insert into fbd (v) values ('c'), ('d')", "write"),
    ("insert into fbd (id, v) values (default, 'e')", "write"),
    ("insert into fbd values (default, 'f'), (default, 'g')", "write"),
    ("insert into fbd (id, v) values (2, 'h')", "write"),
    ("insert into fbd (v) values ('i')", "write"),
    ("insert into fbd (v) values ('j')", "write"),
    ("insert into fbd (id, v) overriding system value values (100, 'k')", "write"),
    ("insert into fbd (v) overriding system value values ('l')", "write"),
    ("insert into fbd (id, v) values (null, 'n')", "write"),
    ("insert into fbd (v, id) values ('o', -3), ('p', 40) returning id, v", "write"),
    ("insert into fbd (id, v) values (40, 'q') on conflict do nothing", "write"),
    ("insert into fbd (v) values ('q2') on conflict do nothing returning id", "write"),
    ("insert into fbd (id, v) select 41, 'r'", "write"),
    ("insert into fbd (id, v) select 43, 'r2' where false", "write"),
    ("insert into fbd (id, v) values (42, 's') on conflict (id) do update set v = excluded.v", "write"),
    ("insert into fbd (id, v) values (42, 't') on conflict (id) do update set v = excluded.v", "write"),
    ("insert into fbd (id, v) values (9223372036854775807, 'u')", "write"),
    ("begin", "ddl"),
    ("insert into fbd (v) values ('v')", "write"),
    ("insert into fbd (id, v) values (60, 'w')", "write"),
    ("rollback", "ddl"),
    ("insert into fbd (v) values ('x')", "write"),
    ("select * from fbd order by id", "order"),
    ("delete from fbd where id > 9", "write"),
    ("insert into fbd (v) values ('y'), ('z')", "write"),
    ("select * from fbd order by id", "order"),
    ("create table fbd2 (k integer primary key, n smallint generated by default as identity, s text default 'x')", "ddl"),
    ("insert into fbd2 (k, n) values (1, 32767), (2, -32768)", "write"),
    ("insert into fbd2 (k, n) values (3, 40000)", "write"),
    ("insert into fbd2 (k) values (4)", "write"),
    ("insert into fbd2 values (5, default, default)", "write"),
    ("insert into fbd2 (k, s) values (6, default)", "write"),
    ("insert into fbd2 (n, k) values (default, 7)", "write"),
    ("insert into fbd2 (k, n) values (8, 1)", "write"),
    ("update fbd2 set s = 'y' where n = 1", "write"),
    ("select * from fbd2 order by k", "order"),
    ("create table fbd3 (id integer generated always as identity primary key, v text)", "ddl"),
    ("insert into fbd3 (v) overriding system value values ('a')", "write"),
    ("insert into fbd3 (id, v) values (default, 'b')", "write"),
    ("insert into fbd3 values (default, 'c'), (default, 'd')", "write"),
    ("insert into fbd3 values (default)", "write"),
    ("select * from fbd3 order by id", "order"),
    ("create table fbd4 (k integer primary key, a integer not null generated by default as identity unique, b text)", "ddl"),
    ("insert into fbd4 (k, a) values (1, 2)", "write"),
    ("insert into fbd4 (k) values (2)", "write"),
    ("insert into fbd4 (k) values (3)", "write"),
    ("insert into fbd4 (k) values (4)", "write"),
    ("select * from fbd4 order by k", "order"),
]

# ON CONFLICT DO NOTHING (6z)
FIXED += [
    ("create table fo (k integer primary key, v text not null, n integer check (n between 0 and 9), c bigint generated always as identity)", "ddl"),
    ("insert into fo (k, v) values (1, 'a'), (2, 'b') on conflict do nothing", "write"),
    ("insert into fo (k, v) values (2, 'again'), (3, 'c'), (3, 'twice'), (4, 'd') on conflict do nothing", "write"),
    ("insert into fo (k, v) values (1, 'x'), (2, 'y') on conflict do nothing", "write"),
    ("insert into fo (k, v) values (1, null) on conflict do nothing", "write"),
    ("insert into fo (k, v, n) values (5, 'e', 1), (1, 'out', 10) on conflict do nothing", "write"),
    ("insert into fo (k, v) values (null, 'nokey') on conflict do nothing", "write"),
    ("insert into fo (k, v) values (6, 'f') on conflict do nothing", "write"),
    ("insert into fo (k, v) values (6, 'f')", "write"),
    ("select * from fo order by k", "order"),
    (P("insert into fo (k, v, n) values ($1, $2, $3) on conflict do nothing", "7", "g", "3"), "write"),
    (P("insert into fo (k, v, n) values ($1, $2, $3) on conflict do nothing", "7", "h", "4"), "write"),
    ("select * from fo order by k", "order"),
]

# fewer than five digits and then something else: the text is wrong, whatever the type
FIXED += [
    ("create table fn (k integer primary key, s text)", "ddl"),
    ("insert into fn values (1, '1234z'), (2, ' 12 3'), (3, '9999abc')", "write"),
    ("select cast(s as smallint) from fn", "order"),
    ("select cast(s as integer) from fn where k = 2", "order"),
    ("select cast(s as bigint) from fn where k > 2", "order"),
    ("update fn set s = '77 '", "write"),
    ("select cast(s as smallint), cast(s as bigint) from fn order by k", "order"),
    # the least and the greatest of texts that begin alike (a mutant of the comparison lived when the random history stopped meeting them)
    ("create table fm (k integer primary key, s text)", "ddl"),
    ("insert into fm values (1, 'ab'), (2, 'a'), (3, 'abc'), (4, 'ab'), (5, '')", "write"),
    ("select min(s), max(s) from fm", "order"),
    ("select min(s), max(s) from fm where k > 1 and k < 5", "order"),
    ("select k / 3, min(s), max(s) from fm group by k / 3 order by 1", "order"),
    # COALESCE, GREATEST, LEAST (6ab)
    ("create table fc (k integer primary key, a smallint, b bigint, s text, f boolean)", "ddl"),
    ("insert into fc values (1, 5, null, 'x', true), (2, null, 7, null, null), (3, null, null, 'abc', false), (4, -2, -9, '', null)", "write"),
    ("select k, coalesce(a, b), coalesce(a, b, 0), greatest(a, b, k), least(a, b, k), coalesce(s, 'none'), greatest(s, 'b'), least(s, 'b'), coalesce(f, false) from fc order by k", "order"),
    ("select coalesce(a, k / (k - 1)) from fc order by k", "order"),
    ("select greatest(a, k / (k - 1)) from fc where k > 1 order by k", "order"),
    ("select greatest(a, k / (k - 1)) from fc order by k", "order"),
    ("select coalesce(null, null), greatest(null, null), coalesce('a', 'b'), least(3, 2, 1), greatest('a', 'ab'), coalesce(null, 7) from fc where k = 1", "order"),
    ("select max(coalesce(a, 0)), coalesce(max(b), 0), least(count(*), 2), coalesce(sum(a), min(k)) from fc", "order"),
    ("select coalesce(a, 0), count(*) from fc group by coalesce(a, 0) order by 1", "order"),
    ("select coalesce(a, s) from fc", "order"),
    ("select greatest(f, true), least(f, false) from fc order by k", "order"),
    ("select k from fc where coalesce(b, a, 0) > 0 order by k", "order"),
    ("update fc set a = coalesce(a, 9) + 1, s = coalesce(s, 'was null') where k < 4", "write"),
    ("update fc set b = greatest(b, k), a = least(a, 3)", "write"),
    ("select * from fc order by k", "order"),
    # COALESCE of a constant is that constant, and an error made of it is raised whatever the rows
    ("update fc set k = - coalesce(null, 3000000000, k) where k < 0", "write"),
    ("update fc set k = - coalesce(k, 3000000000) where k < 0", "write"),
    (P("update fc set s = coalesce($1::text, s), a = coalesce($2::smallint, a) where k = $3::integer", None, "7", "1"), "write"),
    (P("update fc set s = coalesce($1::text, s), a = coalesce($2::smallint, a) where k = $3::integer", "new", None, "2"), "write"),
    (P("select case when $1::text is not null then coalesce($2::bigint, 0) else greatest(b, $2::bigint) end from fc order by k", None, "3"), "order"),
    ("select * from fc order by k", "order"),
]

# RETURNING (6aa)
FIXED += [
    ("create table fr (id bigint generated always as identity primary key, e text not null, n integer default 1 check (n between 0 and 9))", "ddl"),
    ("insert into fr (e) values ('a'), ('b') returning id, e", "write"),
    ("insert into fr (e, n) values ('c', 5) returning *", "write"),
    ("insert into fr (e, n) values ('d', 5), (null, 1) returning id", "write"),
    ("insert into fr (e, n) values ('e', 50) returning id", "write"),
    ("insert into fr (e) values ('f') returning id, n, e, fr.id as again, n is null, 7, 'x'", "write"),
    ("update fr set n = n + 1 where id < 3 returning id, n", "write"),
    ("update fr set n = n where id = 3 returning n as \"N\", id", "write"),
    ("update fr set n = n + 4 where id = 3 returning n", "write"),
    ("update fr set n = n + 4 where id = 3 returning n", "write"),
    ("update fr set e = 'none' where id = 99 returning *", "write"),
    ("delete from fr where id = 2 returning id, e, n", "write"),
    ("delete from fr where id = 2 returning id", "write"),
    ("insert into fr (e) values ('g') on conflict do nothing returning id", "write"),
    (P("insert into fr (e, n) values ($1, $2) returning id, e", "h", "3"), "write"),
    (P("update fr set e = $2::text where id = $1::bigint returning id", "1", "one"), "write"),
    (P("update fr set e = $2::text where id = $1::bigint returning id", "77", "none"), "write"),
    (P("delete from fr where id = $1::bigint returning id", "1"), "write"),
    ("select * from fr order by id", "order"),
    ("create table fr2 (a integer, b integer, v text, primary key (a, b))", "ddl"),
    ("insert into fr2 values (1, 1, 'x'), (1, 2, 'y'), (2, 1, 'z') returning b, a", "write"),
    ("insert into fr2 values (1, 1, 'dup'), (3, 3, 'new') on conflict do nothing returning a, b, v", "write"),
    ("update fr2 set b = b + 10 where a = 1 returning a, b, v", "write"),
    ("update fr2 set v = v where a > 0 returning v", "write"),
    ("delete from fr2 returning *", "write"),
    ("select * from fr2", "order"),
]

# a scalar subquery, and INSERT ... SELECT with no table (6ac)
FIXED += [
    ("create table fq2 (id bigint generated always as identity primary key, e text not null, n bigint)", "ddl"),
    ("insert into fq2 (e, n) select 'a', 5", "write"),
    ("insert into fq2 (e, n) select 'b', 6 where 1 < 2", "write"),
    ("insert into fq2 (e, n) select 'c', 7 where (select count(*) from fq2) < 2", "write"),
    ("insert into fq2 (e, n) select 'd', 8 where (select count(*) from fq2) < 64 returning id, e", "write"),
    ("insert into fq2 (e, n) select 'e', 9 where null", "write"),
    ("insert into fq2 (e, n) select null, 9 where false", "write"),
    ("insert into fq2 (e, n) select null, 9 where true", "write"),
    ("insert into fq2 (e, n) select 'f', 'abc' where false", "write"),
    ("insert into fq2 (e, n) select 'g', (select max(n) from fq2) + 1", "write"),
    (P("insert into fq2 (e, n) select $1::text, $2::bigint where (select count(*) from fq2) < $3::bigint returning id, e, n", "h", "20", "64"), "write"),
    (P("insert into fq2 (e, n) select $1::text, $2::bigint where (select count(*) from fq2) < $3::bigint returning id, e, n", "i", "21", "2"), "write"),
    ("select * from fq2 order by id", "order"),
    ("select id from fq2 where n = (select max(n) from fq2)", "order"),
    ("select id from fq2 where n > (select min(n) from fq2) and (select count(*) from fq2) > 1 order by id", "order"),
    ("select id from fq2 where n = (select n from fq2 where id = 99)", "order"),
    ("select id from fq2 where e = (select e from fq2 where id = 1) or n is null", "order"),
    ("update fq2 set n = (select max(n) from fq2) + id where n is not null", "write"),
    ("delete from fq2 where n = (select max(n) from fq2)", "write"),
    # a subquery's value is no constant of the plan: an error made of it in an assignment is a row's, and here no row is reached
    ("update fq2 set n = cast((select e from fq2 where id = 1) as bigint) where id = 99", "write"),
    ("select * from fq2 order by id", "order"),
]

# a sequence (6ad)
FIXED += [
    ("create sequence fseq minvalue 0 start 0", "ddl"),
    ("create sequence fseq", "ddl"),
    ("create sequence if not exists fseq start 100", "ddl"),
    ("create sequence fseq2", "ddl"),
    ("create sequence fseq3 start with 7", "ddl"),
    ("create sequence fq2", "ddl"),
    ("create table fseq (k integer primary key)", "ddl"),
    ("create table fe (id integer primary key, h text not null)", "ddl"),
    ("create index fseq2 on fe (h)", "ddl"),
    ("create index if not exists fseq2 on fe (h)", "ddl"),
    ("insert into fe (id, h) select nextval('fseq'), 'a'", "write"),
    ("insert into fe (id, h) select greatest(nextval('fseq'), 5), 'b'", "write"),
    ("insert into fe (id, h) select greatest(nextval('fseq'), coalesce((select max(id) from fe), -1) + 1), 'd' returning id", "write"),
    ("insert into fe (id, h) values (nextval('fseq'), 'v')", "write"),
    ("insert into fe (id, h) values (nextval('fseq'), null)", "write"),
    ("begin", "ddl"),
    ("insert into fe (id, h) values (nextval('fseq'), 'dup')", "write"),
    ("rollback", "ddl"),
    ("begin", "ddl"),
    ("insert into fe (id, h) values (nextval('fseq2') + 100, 'r')", "write"),
    ("rollback", "ddl"),
    ("insert into fe (id, h) values (nextval('fseq') + 10, 'z')", "write"),
    ("insert into fe (id, h) values (nextval('fseq') + 200, 'm1'), (500, 'm2')", "write"),
    ("insert into fe (id, h) values (nextval('fseq') + 300, 'm3'), (500, 'again')", "write"),
    ("insert into fe (id, h) values (nextval('fseq2'), 'two')", "write"),
    ("insert into fe (id, h) values (nextval('fseq3'), 'seven')", "write"),
    ("insert into fe (id, h) values (nextval('fseq3'), 'eight') on conflict do nothing returning id, h", "write"),
    (P("insert into fe (id, h) select greatest(nextval('fseq'), coalesce((select max(id) from fe), -1) + 1), $1::text returning id", "param"), "write"),
    ("select * from fe order by id", "order"),
]

# the facts of a commit (6af): what a transaction did to a row is one fact, from what the row was to what it is
FIXED += [
    ("create table ff (k integer primary key, v text)", "ddl"),
    ("create table ff2 (a text, b integer, v integer, primary key (a, b))", "ddl"),
    ("insert into ff values (1, 'one'), (2, 'two'), (3, 'three')", "write"),
    ("begin", "ddl"),
    ("insert into ff values (4, 'four')", "write"),
    ("update ff set v = 'FOUR' where k = 4", "write"),
    ("update ff set v = 'x' where k = 1", "write"),
    ("update ff set v = 'one' where k = 1", "write"),
    ("delete from ff where k = 2", "write"),
    ("insert into ff values (9, 'gone')", "write"),
    ("delete from ff where k = 9", "write"),
    ("update ff set v = 'y' where k = 3", "write"),
    ("delete from ff where k = 3", "write"),
    ("insert into ff2 values ('b', 2, 1), ('a', 10, 2), ('a', 9, 3), ('', 1, 4)", "write"),
    ("update ff2 set v = v + 1 where a = 'a'", "write"),
    ("commit", "ddl"),
    ("begin", "ddl"),
    ("insert into ff values (2, 'again')", "write"),
    ("delete from ff where k = 2", "write"),
    ("commit", "ddl"),
    ("begin", "ddl"),
    ("delete from ff where k = 1", "write"),
    ("insert into ff values (1, 'one')", "write"),
    ("commit", "ddl"),
    ("begin", "ddl"),
    ("update ff2 set b = b + 100 where a = 'a'", "write"),
    ("rollback", "ddl"),
    ("update ff2 set b = b + 100 where a = 'a'", "write"),
    ("select * from ff order by k", "order"),
    ("select * from ff2 order by a, b", "order"),
]

FIXED += [
    # BEGIN in a transaction that has failed is the error every statement there gets
    ("begin", "ddl"),
    ("select 1 / (k - k) from ff", "set"),
    ("begin", "ddl"),
    ("select 1 from ff", "set"),
    ("rollback", "ddl"),
    # a transaction that writes nothing, after one that wrote, is no commit
    ("create table fid (k integer primary key, v integer)", "ddl"),
    ("begin", "ddl"),
    ("insert into fid values (1, 1), (2, 2)", "write"),
    ("commit", "ddl"),
    ("begin", "ddl"),
    ("select count(*) from fid", "set"),
    ("commit", "ddl"),
    ("drop table fid", "ddl"),
]
# more counters drawn from, with no failure between, than a session remembers at once (32): what was drawn is forgotten whenever nothing is left to roll back
FIXED += [("create table fid%d (k integer generated always as identity primary key, v integer)" % i, "ddl") for i in range(34)]
FIXED += [("insert into fid%d (v) values (%d)" % (i, i), "write") for i in range(34)]
FIXED += [("drop table fid%d" % i, "ddl") for i in range(34)]

FIXED += [
    # truncate (6ao): every row goes, the table and its counter stay; it is taken back by a rollback like any write
    ("create table ftr (k integer generated always as identity primary key, v text)", "ddl"),
    ("insert into ftr (v) values ('a'), ('b'), ('c')", "write"),
    ("truncate ftr", "ddl"),
    ("select count(*) from ftr", "set"),
    ("truncate table ftr", "ddl"),
    ("insert into ftr (v) values ('d') returning k", "write"),
    ("begin", "ddl"),
    ("insert into ftr (v) values ('e')", "write"),
    ("truncate ftr", "ddl"),
    ("select count(*) from ftr", "set"),
    ("rollback", "ddl"),
    ("select k, v from ftr order by k", "order"),
    ("begin", "ddl"),
    ("truncate ftr", "ddl"),
    ("insert into ftr (v) values ('f')", "write"),
    ("commit", "ddl"),
    ("select k, v from ftr order by k", "order"),
    ("truncate nosuchtable", "ddl"),
    ("drop table ftr", "ddl"),
]

FIXED += [
    # an insert that lists no columns and has fewer values than the table has columns: the values are for its first columns (6ap)
    ("create table ffv (k integer primary key, a text not null, b integer not null default 7, c text)", "ddl"),
    ("insert into ffv values (1, 'one')", "write"),
    ("insert into ffv values (2, 'two', 2), (3, 'three', 3)", "write"),
    ("insert into ffv values (4)", "write"),
    ("insert into ffv values (5, 'five', 5, 'c')", "write"),
    ("insert into ffv values (6, 'six') returning k, b, c", "write"),
    ("insert into ffv values (1, 'dup') on conflict do nothing", "write"),
    ("select * from ffv order by k", "order"),
    ("drop table ffv", "ddl"),
]

FIXED += [
    # a table renamed (6ar): the same rows under another name, its counter and its indexes with it
    ("create table frn (k integer generated always as identity primary key, v text)", "ddl"),
    ("insert into frn (v) values ('x'), ('y')", "write"),
    ("create index frni on frn (v)", "ddl"),
    ("create table frno (k integer primary key)", "ddl"),
    ("alter table frn rename to frno", "ddl"),
    ("alter table frn rename to frni", "ddl"),
    ("alter table frnope rename to frnz", "ddl"),
    ("alter table frn rename to frn2", "ddl"),
    ("select * from frn2 order by k", "order"),
    ("insert into frn2 (v) values ('z') returning k", "write"),
    ("update frn2 set v = v || '!' where k = 1", "write"),
    ("create index frni on frno (k)", "ddl"),
    ("begin", "ddl"),
    ("alter table frn2 rename to frn3", "ddl"),
    ("insert into frn3 (v) values ('t')", "write"),
    ("rollback", "ddl"),
    ("select count(*) from frn2", "set"),
    ("begin", "ddl"),
    ("alter table frn2 rename to frn", "ddl"),
    ("delete from frn where k = 2", "write"),
    ("commit", "ddl"),
    ("select * from frn order by k", "order"),
    ("drop table frn", "ddl"),
    ("create index frni on frno (k)", "ddl"),
    # an index goes with its table under whatever name the table has when it is dropped
    ("create table frn4 (k integer primary key, v text)", "ddl"),
    ("create index frnx on frn4 (k)", "ddl"),
    ("alter table frn4 rename to frn5", "ddl"),
    ("insert into frn5 values (1, 'a'), (2, 'a')", "write"),
    ("drop table frn5", "ddl"),
    ("create index frnx on frno (k)", "ddl"),
    ("drop table frno", "ddl"),
]

DEP_SETUP = ["create table fz (k integer primary key, n integer)", "insert into fz values (3, 30)", "insert into fz values (2, 20)", "insert into fz values (1, 10)",
             "create table fw (wk integer primary key, m integer)", "insert into fw values (1, 5), (9, 0)",
             "create table fi (k integer primary key, c bigint generated always as identity)", "insert into fi (k) values (1)",
             "create table ft (k integer primary key, s text)", "insert into ft values (1, '3000000000 7abc')", "create sequence fzs",
             "create table fu (k integer primary key, u integer)", "insert into fu values (1, 1), (2, 2), (3, 3), (4, 40)", "create unique index fuu on fu (u)",
             "create table fuc (k integer primary key, u integer unique)", "create sequence fue_u_key",
             "create table fts (k integer primary key, at timestamptz, d timestamp)", "insert into fts values (1, '2026-11-27 10:00:00+00', '2026-11-27 10:00:00')",
             "create table fsr (id bigserial primary key, e text)", "insert into fsr (e) values ('a')",
             "create table fzk (k integer primary key, n integer check (n between 0 and 9) check (n <> 5), m integer check (10 / m > 0))", "insert into fzk values (1, 1, 1)",
             "create table fzpa (id integer primary key)", "insert into fzpa values (1), (2), (3)",
             "create table fzqa (k integer primary key, a integer references fzpa (id) on delete cascade, b integer references fzpa (id) on delete set null)", "insert into fzqa values (1, 1, 2)",
             "create table fzra (k integer primary key, a integer references fzpa (id) on delete cascade, b integer references fzpa (id))", "insert into fzra values (1, 3, 3)",
             "create table fzg (k integer primary key, a text, h text generated always as (a || '!') stored)", "insert into fzg (k, a) values (1, 'a')",
             "create table fbx (id bigint generated by default as identity primary key, v text)", "insert into fbx (v) values ('a')"]
DEP = [
    # the cheaper condition is computed first, wherever it is written: the row with k = 2 never reaches the division
    ("select k from fz where k > 2 and 10 / (k - 2) > 0", None),
    ("select k from fz where 10 / (k - 2) > 0 and k > 2", None),
    # the key is looked up and the other rows are never read: an engine that did the same would also answer, by luck (the lookup is only safe when no condition can raise)
    ("select k from fz where k = 3 and 10 / (k - 2) > 0", None),
    # the limit is reached before the row that divides by zero
    ("select 10 / (k - 2) from fz order by k limit 1", None),
    # the row with 3 is moved first, then 2, then 1: no key is ever taken twice
    ("update fz set k = k + 1", None),
    # the same rows the other way: 3 becomes 2, which is there
    ("update fz set k = k - 1", "23505"),
    # a unique index (6bo): each row takes the value the next one has, and PostgreSQL meets the next one still holding it
    ("update fu set u = u + 1 where k < 4", "23505"),
    # the other way no row takes a value that is still held when PostgreSQL gets to it
    ("update fu set u = u - 1 where k < 4", None),
    # two rows change places: an error in either order, and the engine does not reason that far
    ("update fu set u = 3 - u where k < 3", "23505"),
    # every row of a DISTINCT over a constant is the same row, so one is enough: PostgreSQL stops there
    ("select distinct 'x' from fz where 10 / (k - 2) > 0", None),
    # and under an aggregation too: the group whose HAVING divides by zero is not reached
    ("select distinct 'x' from fz group by n having 10 / (max(k) - 2) < 100", None),
    # a HAVING condition with no aggregate in it is applied to the rows before they are grouped: the row with k = 2 is never summed
    ("select k, sum(10 / (k - 2)) from fz group by k having k > 2", None),
    # and one that is false for certain means nothing is read at all, not even the WHERE
    ("select count(*) from fz where 10 / (k - 2) > 0 having false", None),
]


# Statements the engine REFUSES as `engine-unsupported` on purpose, and what PostgreSQL 16 does with each: answers PostgreSQL has rules for that the engine does not reproduce. A change that starts
# answering one of them has to show that the answer is PostgreSQL's.
# a check that is an expression (docs/m3-engine.md 6bz)
FIXED += [
    ("create table fc1 (k integer primary key, a integer check (10 / a > 1), b integer check (b > 0), s text check (s ~ '^[a-z]+$' and length(s) <= 5), check (a is null or b is null or a <> b), "
     "constraint named check (k > 0))", "ddl"),
    ("insert into fc1 values (1, 2, 3, 'abc')", "write"),
    ("insert into fc1 values (2, 0, 0, 'abc')", "write"),               # fc1_a_check raises before fc1_b_check is false: the order of the names
    ("insert into fc1 values (3, 2, 0, 'abc')", "write"),
    ("insert into fc1 values (4, 2, 3, 'ABC')", "write"),
    ("insert into fc1 values (5, 2, 3, 'abcdef')", "write"),
    ("insert into fc1 values (6, 2, 2, 'abc')", "write"),               # the check of the table
    ("insert into fc1 values (7, null, null, null)", "write"),          # a check that is null passes
    ("insert into fc1 values (0, 2, 3, 'abc')", "write"),               # the one with a name
    ("insert into fc1 values (1, 2, 0, 'abc')", "write"),               # the check before the key
    ("insert into fc1 values (8, 2, 3, 'ok'), (9, 2, 0, 'ok'), (10, 2, 3, 'ok')", "write"),
    ("insert into fc1 values (1, 2, 0, 'abc') on conflict do nothing", "write"),
    ("insert into fc1 values (1, 2, 3, 'abc') on conflict do nothing", "write"),
    ("insert into fc1 (k, s) values (11, 'q')", "write"),
    ("update fc1 set b = 0 where k = 1", "write"),
    ("update fc1 set a = 0 where k = 1", "write"),
    ("update fc1 set s = 'zz', b = 9 where k = 1", "write"),
    ("update fc1 set b = b - 9", "write"),
    ("update fc1 set k = k - 1 where k = 1", "write"),
    ("update fc1 set a = 5 where k = 7 returning k, a, b", "write"),
    ("update fc1 set a = 4, b = 4 where k = 7", "write"),
    ("update fc1 set s = s || 'x' where k < 8", "write"),
    ("update fc1 set k = 7, b = 0 where k = 8", "write"),              # a key that is taken and a check that fails: the check is the error
    ("update fc1 set k = 7 where k = 8", "write"),
    ("select k, a, b, s from fc1 order by k", "order"),
    ("begin", "t"), ("insert into fc1 values (20, 2, 3, 'ok')", "write"), ("insert into fc1 values (21, 2, 0, 'ok')", "write"), ("rollback", "t"),
    ("select count(*) from fc1", "order"),
    # an update reads its table's checks itself: the statement before it wrote a table with none (6dl: the checks left from a statement on the same table hid it)
    ("create table fc91 (k integer primary key, b integer check (b > 0))", "ddl"),
    ("create table fc90 (k integer primary key)", "ddl"),
    ("insert into fc91 values (1, 3)", "write"),
    ("insert into fc90 values (1)", "write"),
    ("update fc91 set b = 0 where k = 1", "write"),
    ("update fc90 set k = 2", "write"),
    ("update fc91 set b = b - 3", "write"),
    ("select k, b from fc91 order by k", "order"),
    # the names in the other order: the check that is false comes before the one that would raise
    ("create table fc2 (k integer primary key, b integer check (10 / b > 1), a integer check (a > 0))", "ddl"),
    ("insert into fc2 values (1, 0, 0)", "write"),
    ("insert into fc2 values (1, 0, 5)", "write"),
    ("insert into fc2 values (1, 5, 5)", "write"),
    # a check is named for the column it names, not the one it is written on: fc3_a_check is `10 / a > 5`, and comes first
    ("create table fc3 (k integer primary key, a integer check (10 / b > 1), b integer check (10 / a > 5))", "ddl"),
    ("insert into fc3 values (1, 5, 0)", "write"),
    ("insert into fc3 values (2, 0, 20)", "write"),
    ("insert into fc3 values (3, 1, 5)", "write"),
    # five checks that would have one name: each is kept (the second has a 1, the third a 2 ...; the last was given the name the fourth would have had next)
    ("create table fc4 (k integer primary key, a integer check (b <> 7), b integer check (b <> 8) check (b <> 9), check (b <> 10), constraint fc4_b_check4 check (b <> 11), check (b <> 12))", "ddl"),
    ("insert into fc4 values (7, 1, 7)", "write"), ("insert into fc4 values (8, 1, 8)", "write"), ("insert into fc4 values (9, 1, 9)", "write"), ("insert into fc4 values (10, 1, 10)", "write"),
    ("insert into fc4 values (11, 1, 11)", "write"), ("insert into fc4 values (12, 1, 12)", "write"), ("insert into fc4 values (13, 1, 13)", "write"),
    ("select k from fc4 order by k", "order"),
    # names that are given, in each order
    ("create table fc5 (k integer primary key, a integer constraint zz check (10 / a > 1), b integer constraint aa check (b > 0))", "ddl"),
    ("insert into fc5 values (1, 0, 0)", "write"),
    ("create table fc6 (k integer primary key, a integer constraint aa check (10 / a > 1), b integer constraint zz check (b > 0))", "ddl"),
    ("insert into fc6 values (1, 0, 0)", "write"),
    # a name is compared as bytes: an upper-case letter in quotes comes before the lower-case ones
    ("create table fc7 (k integer primary key, a integer constraint \"Zz\" check (10 / a > 1), b integer constraint aa check (b > 0))", "ddl"),
    ("insert into fc7 values (1, 0, 0)", "write"),
    # a range beside a check: each is held
    ("create table fc8 (k integer primary key, n integer check (n between 0 and 9) check (n <> 5), m integer check (10 / m > 0))", "ddl"),
    ("insert into fc8 values (1, 5, 1)", "write"), ("insert into fc8 values (2, 20, 1)", "write"), ("insert into fc8 values (3, 4, 0)", "write"), ("insert into fc8 values (4, 4, 4)", "write"),
    ("update fc8 set n = n + 1", "write"), ("update fc8 set n = 30", "write"), ("update fc8 set m = 0", "write"),
    # what looks like a range and is none: of another column, and `not between`
    ("create table fc12 (k integer primary key, n integer check (n not between 0 and 3), m integer check (n between 5 and 9))", "ddl"),
    ("insert into fc12 values (1, 1, 1)", "write"), ("insert into fc12 values (2, 4, 6)", "write"), ("insert into fc12 values (3, 6, 1)", "write"), ("insert into fc12 values (4, 6, 100)", "write"),
    ("select k from fc12 order by k", "order"),
    # what PostgreSQL refuses when the table is made
    ("create table fc9 (k integer primary key, a integer check (zz > 1))", "ddl"),
    ("create table fc9 (k integer primary key, a integer check (a + 1))", "ddl"),
    ("create table fc9 (k integer primary key, a text check (a))", "ddl"),
    ("create table fc9 (k integer primary key, s text check (s between 1 and 2))", "ddl"),          # (no range: a range is of an integer column)
    # checks of every operator the sibling's have
    ("create table fc9 (k integer primary key, a text check (char_length(a) between 1 and 6 and a !~ '[\"[:cntrl:]]'), n integer check (n % 2 = 0 or n in (1, 3)), b boolean, c boolean, "
     "constraint fc9_owner check ((b and c is null) or (not b and (c is null) <> (n is null))), check (octet_length(a) <= 5))", "ddl"),
    ("insert into fc9 values (1, 'abc', 2, true, null)", "write"),
    ("insert into fc9 values (2, 'ab\"c', 2, true, null)", "write"),
    ("insert into fc9 values (3, 'ñandú', 2, true, null)", "write"),
    ("insert into fc9 values (4, 'ñand', 5, true, null)", "write"),
    ("insert into fc9 values (5, 'x', 3, true, false)", "write"),
    ("insert into fc9 values (6, 'x', 3, false, false)", "write"),
    ("insert into fc9 values (7, 'x', null, false, null)", "write"),
    ("insert into fc9 values (8, '', 1, false, null)", "write"),
    ("select k, a, n, b, c from fc9 order by k", "order"),
    # a check of two columns is named for neither (fc10_check, which comes after fc10_b_check); a name given to a check of the table is its name
    ("create table fc10 (k integer primary key, a integer, b integer check (10 / b > 1), check (a <> b))", "ddl"),
    ("insert into fc10 values (1, 0, 0)", "write"),
    ("create table fc11 (k integer primary key, a integer check (10 / a > 1), constraint aa check (k > 0))", "ddl"),
    ("insert into fc11 values (0, 0)", "write"),
    ("insert into fc11 values (1, 5) returning k", "write"),
    # a table that is dropped takes its checks with it: one made again under the name has none of them
    ("drop table fc2", "ddl"),
    ("create table fc2 (k integer primary key, b integer, a integer)", "ddl"),
    ("insert into fc2 values (1, 0, 0)", "write"),
    ("alter table fc3 add column c integer", "ddl"),
    ("insert into fc3 values (4, 1, 5, 9)", "write"),
    ("insert into fc3 values (5, 0, 5, 9)", "write"),
]

# a column that references another table's key (docs/m3-engine.md 6ca)
FIXED += [
    ("create table fp1 (id integer primary key, u integer unique, n integer)", "ddl"),
    ("create table fq1 (k integer primary key, r integer references fp1 (id), s integer references fp1 on delete no action on update no action)", "ddl"),
    ("create table fq7 (r integer primary key references fp1 (id) on delete no action, v text)", "ddl"),
    ("create table fq8 (k integer primary key, r integer references nope (id))", "ddl"),             # 42P01
    ("create table fq8 (k integer primary key, r integer references fp1 (zz))", "ddl"),              # 42703
    ("insert into fp1 values (1, 1, 1), (2, 2, 2), (3, 3, 3), (4, 4, 4)", "write"),
    ("insert into fq1 values (1, 9, null)", "write"),                    # no such key
    ("insert into fq1 values (1, null, null), (2, 1, 2), (3, 2, 2)", "write"),   # a null references nothing
    ("insert into fq1 values (4, 1, 9)", "write"),                       # the second reference
    ("insert into fq1 values (1, 1, 1), (5, 9, 1)", "write"),            # a key that is taken comes first, whichever row it is
    ("insert into fq1 values (6, 9, 1), (1, 1, 1)", "write"),
    ("insert into fq1 values (7, 9, 1), (8, 1, 1)", "write"),            # the reference of the first row is the statement's error, at its end
    ("insert into fq1 values (9, 9, 1) on conflict do nothing", "write"),
    ("insert into fq1 values (1, 9, 1) on conflict do nothing", "write"),    # a row left out references nothing
    ("update fq1 set r = 7 where k = 2", "write"),
    ("update fq1 set r = 3 where k = 2", "write"),
    ("update fq1 set r = null, s = 3 where k = 3", "write"),
    ("update fq1 set s = s + 10", "write"),
    ("update fq1 set k = k + 100 where k = 1", "write"),
    ("insert into fq7 values (4, 'four')", "write"),
    ("insert into fq7 values (5, 'five')", "write"),
    ("select k, r, s from fq1 order by k", "order"),
    # a row that is referenced stays, and keeps its key
    ("delete from fp1 where id = 3", "write"),
    ("delete from fp1 where id = 4", "write"),
    ("delete from fp1 where id = 1", "write"),                           # nothing references it
    ("delete from fp1", "write"),
    ("update fp1 set id = 30 where id = 3", "write"),
    ("update fp1 set id = id + 10", "write"),
    ("update fp1 set n = n + 1", "write"),                               # (no key changed)
    ("update fp1 set id = 1 where id = 1", "write"),
    ("begin", "t"), ("delete from fq1 where k = 2", "write"), ("delete from fp1 where id = 3", "write"), ("delete from fp1 where id = 2", "write"), ("rollback", "t"),
    ("begin", "t"), ("insert into fp1 values (9, 9, 9)", "write"), ("insert into fq1 values (20, 9, 9)", "write"), ("commit", "t"),
    ("select id from fp1 order by id", "order"), ("select k, r, s from fq1 order by k", "order"),
    # once what references it is gone, so may it be
    ("delete from fq1 where r = 3 or s = 3", "write"),
    ("delete from fp1 where id = 3", "write"),
    ("delete from fq7", "write"), ("drop table fq7", "ddl"),
    ("delete from fp1 where id = 4", "write"),
    ("delete from fq1", "write"), ("drop table fq1", "ddl"),
    ("delete from fp1", "write"),
    ("drop table fp1", "ddl"),
    # with no column named, the key is referenced, wherever it is among the columns
    ("create table fp3 (n integer, id integer primary key)", "ddl"),
    ("create table fq9 (k integer primary key, r integer references fp3)", "ddl"),
    ("insert into fp3 values (7, 1)", "write"),
    ("insert into fq9 values (1, 7)", "write"), ("insert into fq9 values (2, 1)", "write"),
    # `on delete` says nothing of a key that changes
    ("create table fp2 (id text primary key)", "ddl"),
    ("create table fq4 (k integer primary key, r text references fp2 (id) on delete cascade, s text references fp2 (id) on delete set null)", "ddl"),
    ("insert into fp2 values ('a'), ('b'), ('c')", "write"),
    ("insert into fq4 values (1, 'a', 'b'), (2, 'zz', 'a')", "write"),
    ("insert into fq4 values (1, 'a', 'b')", "write"),
    ("delete from fp2 where id = 'c'", "write"),
    ("update fp2 set id = 'x' where id = 'a'", "write"),
    ("select * from fp2 order by id", "order"),
    # `cascade` and `set null` (the second piece): the rows that reference a row that goes go with it, and the rows that reference those; or their column is made null
    ("create table fp5 (id integer primary key, v integer)", "ddl"),
    ("create table fq5 (k integer primary key, r integer references fp5 (id) on delete cascade, n integer references fp5 on delete set null, s integer references fp5 (id), "
     "check (n is not null or k < 100))", "ddl"),
    ("create table fq6 (k integer primary key, r integer references fq5 (k) on delete cascade, w text)", "ddl"),
    ("create table fq0 (r integer primary key references fp5 (id) on delete set null, t integer not null references fp5 (id) on delete set null, u integer unique references fp5 on delete set null)", "ddl"),
    ("create index fq5n on fq5 (n)", "ddl"),
    ("insert into fp5 values (1, 1), (2, 2), (3, 3), (4, 4), (5, 5), (6, 6), (7, 7), (8, 8), (9, 9)", "write"),
    ("insert into fq5 values (10, 1, 2, null), (11, 1, null, null), (12, 2, 1, null), (13, null, 4, null), (150, 6, 7, null), (16, 8, 8, null), (17, null, null, 3)", "write"),
    ("insert into fq6 values (100, 10, 'a'), (101, 11, 'b'), (102, 12, 'c'), (103, null, 'd'), (104, 16, 'e')", "write"),
    ("delete from fp5 where id = 1", "write"),                           # two rows go, and the rows that reference them; another's column is null
    ("select * from fq5 order by k", "order"), ("select * from fq6 order by k", "order"),
    ("select k from fq5 where n is null order by k", "order"), ("select k from fq5 where n = 2", "order"),
    ("delete from fp5 where id = 3", "write"),                           # still referenced, by one that says nothing
    ("delete from fp5 where id = 4 returning id, v", "write"),
    ("delete from fp5 where id = 7", "write"),                           # the row with its column null fails its table's check
    ("delete from fp5 where id = 6", "write"),
    ("delete from fp5 where id > 7 returning id", "write"),
    ("insert into fq0 values (2, 2, 2)", "write"),
    ("insert into fp5 values (20, 20), (21, 21), (22, 22)", "write"),
    ("insert into fq0 values (20, 21, 22), (21, 21, null)", "write"),
    ("delete from fp5 where id = 22", "write"),                          # a unique column made null
    ("delete from fp5 where id = 20", "write"),                          # a key cannot be null
    ("delete from fp5 where id = 21", "write"),                          # nor a column that may not be
    # a column that may not be null, and nothing else of the row references the one that goes
    ("create table fq11 (k integer primary key, t integer not null references fp5 (id) on delete set null)", "ddl"),
    ("insert into fp5 values (23, 23)", "write"), ("insert into fq11 values (1, 23)", "write"),
    ("delete from fp5 where id = 23", "write"),
    ("delete from fq11", "write"), ("delete from fp5 where id = 23", "write"),
    # a row that goes with the one it references is referenced in turn by a reference that says nothing
    ("create table fq12 (k integer primary key, r integer references fq5 (k))", "ddl"),
    ("insert into fp5 values (24, 24)", "write"), ("insert into fq5 values (24, 24, null, null)", "write"), ("insert into fq12 values (1, 24)", "write"),
    ("delete from fp5 where id = 24", "write"),
    ("delete from fq12", "write"), ("delete from fp5 where id = 24", "write"),
    ("begin", "t"), ("delete from fq0", "write"), ("delete from fp5 where id > 19", "write"), ("rollback", "t"),
    ("delete from fp5", "write"),
    ("select * from fp5 order by id", "order"), ("select * from fq5 order by k", "order"), ("select * from fq6 order by k", "order"), ("select * from fq0 order by r", "order"),
]

# a check added to a table, and one dropped by its name (docs/m3-engine.md 6cb)
FIXED += [
    ("create table fc20 (k integer primary key, n integer, check (k > 0))", "ddl"),
    ("alter table fc20 add check (n > 1)", "ddl"),                       # fc20_n_check
    ("alter table fc20 add check (k < 100)", "ddl"),                     # fc20_k_check1, after the one the table was made with
    ("alter table fc20 add constraint fc20_check2 check (n <> 3)", "ddl"),
    ("insert into fc20 values (1, 5), (2, 7)", "write"),
    ("insert into fc20 values (3, 0)", "write"),                         # fc20_n_check
    ("insert into fc20 values (100, 5)", "write"),                       # fc20_k_check1
    ("insert into fc20 values (4, 3)", "write"),                         # the one with a name
    # every row the table has is held to a check added: one fails, one raises
    ("alter table fc20 add constraint z check (n > 6)", "ddl"),
    ("alter table fc20 add constraint z check (10 / (n - 5) > 0)", "ddl"),
    ("alter table fc20 add constraint z check (n > 4)", "ddl"),
    ("insert into fc20 values (5, 4)", "write"),
    # dropped by the name PostgreSQL made, the rows it held are taken
    ("alter table fc20 drop constraint fc20_n_check", "ddl"),
    ("insert into fc20 values (6, 0)", "write"),                         # z holds it now
    ("alter table fc20 drop constraint z", "ddl"),
    ("insert into fc20 values (6, 0)", "write"),
    ("alter table fc20 add check (n > 1)", "ddl"),                       # a name made again: fc20_n_check is free, and a row fails it
    ("delete from fc20 where n < 2", "write"),
    ("alter table fc20 add check (n > 1)", "ddl"),
    ("insert into fc20 values (7, 1)", "write"),
    ("select k, n from fc20 order by k", "order"),
    # in a transaction rolled back, the check is not there after
    ("begin", "t"), ("alter table fc20 drop constraint fc20_check2", "ddl"), ("insert into fc20 values (8, 3)", "write"), ("rollback", "t"),
    ("insert into fc20 values (8, 3)", "write"),
    # a second check on the same column, with no name: fc20_n_check1, as the table has fc20_n_check (which is not the first of its names); both hold
    ("alter table fc20 add check (n <> 99)", "ddl"),
    ("insert into fc20 values (9, 0)", "write"),
    ("insert into fc20 values (9, 99)", "write"),
    ("alter table fc20 drop constraint fc20_n_check1", "ddl"),
    ("insert into fc20 values (9, 99)", "write"),
    # what the sibling's schema does: a check of the table with no name, dropped by the name it was given, and another added under a name of its own
    ("create table fc21 (id integer primary key, a integer, g text, p boolean not null default false, check ((a is null) <> (g is null)))", "ddl"),
    ("insert into fc21 values (1, 1, null, false), (2, null, 'x', false)", "write"),
    ("alter table fc21 drop constraint fc21_check", "ddl"),
    ("alter table fc21 add constraint fc21_owner_check check ((p and a is null and g is null) or (not p and (a is null) <> (g is null)))", "ddl"),
    ("insert into fc21 values (3, null, null, true)", "write"),
    ("insert into fc21 values (4, null, null, false)", "write"),
    ("insert into fc21 values (5, 1, 'x', false)", "write"),
    ("update fc21 set p = true where id = 1", "write"),
    ("select id from fc21 order by id", "order"),
    # what PostgreSQL refuses: a column that is not there, an expression that is no boolean
    ("alter table fc21 add check (zz > 0)", "ddl"),
    ("alter table fc21 add check (a + 1)", "ddl"),
]

# a generated column (docs/m3-engine.md 6cc)
FIXED += [
    ("create table fg1 (k integer primary key, a text not null default 'x', h text generated always as (a || '!') stored, n integer check (n > 0))", "ddl"),
    ("insert into fg1 (k) values (1)", "write"),                         # after the default
    ("insert into fg1 (k, a, n) values (2, 'b', 5)", "write"),
    ("insert into fg1 (k, a, n) values (3, 'c', 0)", "write"),           # the check after it
    ("update fg1 set a = 'yy' where k = 1", "write"),                    # computed again
    ("update fg1 set n = 7 where k = 2", "write"),
    ("update fg1 set a = a || a", "write"),
    ("select * from fg1 order by k", "order"),
    ("select k from fg1 where h = 'bb!'", "order"),
    ("delete from fg1 where h like 'y%'", "write"),
    ("begin", "t"), ("insert into fg1 (k, a) values (4, 'q')", "write"), ("rollback", "t"),
    ("select * from fg1 order by k", "order"),
    # its value's errors: of the expression, of its type, of the column's not null and checks
    ("create table fg2 (k integer primary key, a integer, b smallint generated always as (a * 1000) stored)", "ddl"),
    ("insert into fg2 (k, a) values (1, 100)", "write"),
    ("insert into fg2 (k, a) values (1, 10), (2, null)", "write"),
    ("update fg2 set a = a * 10", "write"),
    ("update fg2 set a = 5 where k = 1", "write"),
    ("select * from fg2 order by k", "order"),
    ("create table fg3 (k integer primary key, a integer, b integer not null generated always as (10 / a) stored check (b > 1))", "ddl"),
    ("insert into fg3 (k) values (1)", "write"),
    ("insert into fg3 values (1, 0)", "write"),
    ("insert into fg3 values (1, 20)", "write"),
    ("insert into fg3 values (1, 5), (2, 2)", "write"),
    ("update fg3 set a = 0", "write"),
    ("update fg3 set a = 50", "write"),
    ("update fg3 set a = null", "write"),
    ("update fg3 set a = 4", "write"),
    ("select * from fg3 order by k", "order"),
    # an expression whose type is not assigned to the column's: 42804
    ("create table fg6 (k integer primary key, a text, b integer generated always as (a) stored)", "ddl"),
    ("create table fg6 (k integer primary key, a boolean, b integer generated always as (a) stored)", "ddl"),
    # an integer's value into a text column, as an assignment
    ("create table fg4 (k integer primary key, a integer, t text generated always as (a * 2) stored)", "ddl"),
    ("insert into fg4 (k, a) values (1, 21), (2, null)", "write"),
    ("select * from fg4 order by k", "order"),
    # a column of the four functions over a base64 text
    ("create table fg5 (k bigint primary key, c text not null default '' check (c = '' or c ~ '^[A-Za-z0-9+/]*={0,2}$'), "
     "h text generated always as (substr(encode(sha256(decode(c, 'base64')), 'hex'), 1, 10 * (c <> '')::int)) stored)", "ddl"),
    ("insert into fg5 (k, c) values (1, 'aGk='), (2, ''), (3, 'aGVsbG8gd29ybGQ=')", "write"),
    ("insert into fg5 (k) values (4)", "write"),
    ("insert into fg5 (k, c) values (5, 'aGk')", "write"),     # decode raises: 22023
    ("update fg5 set c = 'YWJj' where k = 2", "write"),
    ("select k, h from fg5 where k = 1", "order"),
    ("update fg5 set c = '' where k = 1", "write"),
    ("select k, h from fg5 order by k", "order"),
    ("select k from fg5 where h = 'ba7816bf8f'", "order"),
    # a table with one is dropped and made again
    ("drop table fg5", "ddl"),
    ("create table fg5 (k bigint primary key, h text)", "ddl"),
    ("insert into fg5 values (1, 'x')", "write"),
]

# a cast to text is quiet: in a RETURNING, an ON, an ORDER BY with a LIMIT (docs/m3-engine.md 6cd)
FIXED += [
    ("create table fc30 (k integer primary key, a bigint, b boolean, t timestamptz, s text)", "ddl"),
    ("insert into fc30 values (1, 10, true, '2026-11-28 10:00:00+00', 'x'), (2, null, false, null, null) returning k::text, a::text, b::text, t::text, s::text", "write"),
    ("update fc30 set a = a + 1 returning k::text, a::text", "write"),
    ("update fc30 set s = 'y' where k = 1 returning s::text, (k::text)::text", "write"),
    ("delete from fc30 where k = 2 returning k::text, b::text", "write"),
    ("create table fc31 (k integer primary key, r text)", "ddl"),
    ("insert into fc31 values (1, '1'), (2, '3')", "write"),
    ("select fc31.k, fc30.k from fc31 join fc30 on fc31.r = fc30.k::text order by fc31.k", "order"),
    ("select k::text from fc31 order by k limit 1", "order"),
    # ON CONFLICT with a target, and DO UPDATE (6ce)
    ("create table fc32 (k integer primary key, u integer, v text, n bigint default 7, t timestamptz)", "ddl"),
    ("create unique index fc32u on fc32 (u)", "ddl"),
    ("insert into fc32 (k, u, v) values (1, 1, 'a'), (2, 2, 'b')", "write"),
    ("insert into fc32 (k, u, v) values (1, 9, 'x') on conflict (k) do nothing returning k", "write"),
    ("insert into fc32 (k, u, v) values (3, 1, 'x') on conflict (u) do nothing returning k", "write"),
    ("insert into fc32 (k, u, v) values (3, 1, 'x') on conflict (k) do nothing", "write"),          # another index: 23505
    ("insert into fc32 (k, u, v) values (1, 5, 'x') on conflict (u) do nothing", "write"),          # the key, not the target: 23505
    ("insert into fc32 (k, u, v) values (1, 5, 'x') on conflict (k) do update set v = excluded.v returning k, u, v, n", "write"),
    ("insert into fc32 (k, u, v, n) values (2, 6, 'y', 3) on conflict (k) do update set v = excluded.v, n = excluded.n returning v, n", "write"),
    ("insert into fc32 (k, u) values (2, 6) on conflict (k) do update set n = excluded.n returning n, v", "write"),   # an omitted column's default
    ("insert into fc32 (k, u, v) values (4, 4, 'new') on conflict (k) do update set v = excluded.v returning k, v", "write"),
    ("insert into fc32 (k, u, v) values (4, 1, 'z') on conflict (k) do update set u = excluded.u", "write"),        # the updated row takes another's u: 23505
    ("insert into fc32 (k, u, v) values (4, 4, 'z') on conflict (k) do update set u = excluded.u, v = excluded.v returning u, v", "write"),
    ("select k, u, v, n from fc32 order by k", "order"),
    ("create table fc33 (k integer primary key, v text not null, n integer check (n > 0), g text generated always as (substr(v, 1, 1)) stored, r integer references fc32 (k))", "ddl"),
    ("insert into fc33 (k, v, n, r) values (1, 'ab', 1, 1)", "write"),
    ("insert into fc33 (k, v, n) values (1, 'b', 0) on conflict (k) do update set n = excluded.n", "write"),             # the check, on the row made: 23514
    ("insert into fc33 (k, v, n) values (1, 'b', 2) on conflict (k) do update set r = excluded.r returning r", "write"),   # an omitted column: null
    ("insert into fc33 (k, v, n, r) values (1, 'b', 2, 9) on conflict (k) do update set r = excluded.r", "write"),         # a reference: 23503
    ("insert into fc33 (k, v, n, r) values (1, 'bc', 2, 2) on conflict (k) do update set v = excluded.v, r = excluded.r returning g, r", "write"),
    ("insert into fc33 (k, v) values (1, 'c') on conflict (k) do update set n = excluded.n", "write"),                    # null passes a check
    ("delete from fc32 where k = 2", "write"),                                                                            # referenced: 23503
    ("select k, v, n, g, r from fc33 order by k", "order"),
    ("create table fc34 (k integer primary key, n integer, m integer, check (n < m))", "ddl"),
    ("insert into fc34 values (1, 1, 2)", "write"),
    ("insert into fc34 values (1, 5, 9) on conflict (k) do update set n = excluded.n", "write"),                       # the row proposed passes, the row made does not: 23514
    ("insert into fc34 values (1, 0, 9) on conflict (k) do update set n = excluded.n returning n, m", "write"),
    # EXISTS with nothing of the statement around it (6cf)
    ("create table fc35 (k integer primary key, s text)", "ddl"),
    ("create table fc36 (k integer primary key, v text, n integer)", "ddl"),
    ("insert into fc35 values (1, 'a'), (2, 'b')", "write"),
    ("insert into fc36 (k, v) select 1, 'x' where exists (select 1 from fc35 where k = 1)", "write"),
    ("insert into fc36 (k, v) select 2, 'y' where exists (select 1 from fc35 where k = 7)", "write"),
    ("insert into fc36 (k, v) select 3, 'z' where not exists (select 1 from fc35 where k = 7) returning k, v", "write"),
    (P("insert into fc36 (k, v) select $1::integer, $2 where exists (select 1 from fc35 where k = $1::integer)", "2", "w"), "write"),
    (P("insert into fc36 (k, v) select $1::integer, $2 where exists (select 1 from fc35 where k = $1::integer)", "9", "w"), "write"),
    (P("insert into fc36 (k, v) select $1::integer, $2 where exists (select 1 from fc35 where k = $1::integer) on conflict (k) do update set v = excluded.v returning k, v", "1", "again"), "write"),
    ("select k, v from fc36 where exists (select k from fc35 where s = 'b') and k > 1 order by k", "order"),
    ("select k from fc36 where not exists (select 1 from fc35) order by k", "order"),
    ("select k from fc36 where n is null or exists (select 1 from fc35 where k > 1) order by k", "order"),
    ("update fc36 set n = 5 where exists (select 1 from fc35 where s = 'a') and k = 1", "write"),
    ("delete from fc36 where k = 3 and exists (select 1 from fc35 where s = 'nothing')", "write"),
    ("select k, v from fc36 where case when exists (select 1 from fc35 where k = 2) then n is null else false end order by k", "order"),
    (P("select k from fc36 where exists (select 1 from fc35 where s = $1) order by k", "b"), "order"),
    ("select k, n from fc36 order by k", "order"),
    # a parameter used twice with no cast (6cg): each use meets one type from a column
    ("create table fc37 (k bigint primary key, n integer, e text, v text)", "ddl"),
    ("insert into fc37 values (1, 1, 'a', 'a'), (2, 5, 'b', 'bb')", "write"),
    (P("update fc37 set e = $1 where k = $2 and e <> $1", "y", "1"), "write"),
    (P("update fc37 set e = $1 where k = $2 and e <> $1", "y", "1"), "write"),
    (P("insert into fc37 (k, e) select $1, $2 where not exists (select 1 from fc37 where k = $1 and e = $2)", "3", "c"), "write"),
    (P("insert into fc37 (k, e) select $1, $2 where not exists (select 1 from fc37 where k = $1 and e = $2)", "3", "c"), "write"),
    (P("insert into fc37 (k, e) select $1, $2 where exists (select 1 from fc37 where k = $1)", "9", "z"), "write"),
    (P("insert into fc37 (k, e) values ($1, 'x'), ($1, 'y')", "4"), "write"),                        # the same key twice: 23505
    (P("select k from fc37 where k = $1 or k = $1 order by k", "2"), "order"),
    (P("select k from fc37 where k between $1 and $1 order by k", "2"), "order"),
    (P("select k from fc37 where $1 between k and k order by k", "3"), "order"),
    (P("select k from fc37 where e = $1 or v = $1 order by k", "bb"), "order"),                    # two columns of one type
    (P("select k from fc37 where v = $1 or e = $1 order by k", "y"), "order"),
    (P("select k from fc37 where k = $1 and e = $2 or k = $1 and v = $2 order by k", "2", "bb"), "order"),
    (P("delete from fc37 where k = $1 and k <> $1", "1"), "write"),
    (P("select k from fc37 where k = $1 or k = $1 order by k", None), "order"),                     # a null
    ("select k, n, e, v from fc37 order by k", "order"),
    # NULLIF (6ch): CASE WHEN a = b THEN NULL ELSE a END
    ("create table fc38 (k integer primary key, n integer, b bigint, s text, f boolean, m smallint)", "ddl"),
    ("insert into fc38 values (1, 1, 1, 'a', true, 1), (2, 5, -1, 'b', false, null), (3, null, 7, null, null, 3)", "write"),
    ("select k, nullif(n, 1), nullif(s, 'a'), nullif(f, true) from fc38 order by k", "order"),
    ("select k, nullif(b, -1), nullif(n, b), nullif(m, n) from fc38 order by k", "order"),
    ("select k from fc38 where nullif(n, 5) is null order by k", "order"),
    ("select k, nullif(n + 1, 2), nullif(s || 'x', 'bx') from fc38 order by k", "order"),
    ("select k, coalesce(nullif(s, 'a'), 'none') from fc38 order by k", "order"),
    ("select k, nullif(n, 1)::text, nullif(b, 7)::smallint from fc38 order by k", "order"),
    ("select k, nullif(n, s) from fc38 order by k", "order"),                                        # integer = text: 42883
    ("select k, nullif(n / 0, 1) from fc38 order by k", "order"),                                    # 22012
    (P("select k, nullif($1::integer, -1)::smallint from fc38 order by k", "-1"), "order"),
    (P("select k, nullif($1::integer, -1)::smallint from fc38 order by k", "4"), "order"),
    (P("insert into fc38 (k, m) select $1::integer, nullif($2::integer, -1)::smallint", "4", "-1"), "write"),
    ("update fc38 set m = nullif(m, 3) where k = 3 returning k, m", "write"),
    ("select k, m from fc38 order by k", "order"),
    ("select count(nullif(n, 1)), sum(nullif(n, 5)), max(nullif(s, 'b')) from fc38", "set"),
    # (6ex) a string, a parameter or a null first: of the type `=` makes it; a CASE written as a NULLIF is of its results' type; a simple CASE's operand of no
    # type is a text before it compares
    ("select k, nullif('a', s), nullif(null, n), nullif('5', n), nullif(null, s) from fc38 order by k", "order"),
    (P("select k, nullif($1, n) from fc38 order by k", "1"), "order"),
    (P("select k, nullif($1, s), nullif($2, 'b') from fc38 order by k", "a", "b"), "order"),
    ("select k, case when n = 5 then null else n end, nullif(n, 5) + 1 from fc38 order by k", "order"),
    ("select case '1' when 1 then 'a' end", "order"),                                                # text = integer: 42883
    ("select k, case null when n then 'a' else 'b' end from fc38 order by k", "order"),              # 42883
    ("select k, case 'b' when s then 1 else 2 end, case null when s then 1 else 2 end from fc38 order by k", "order"),
    (P("select k, case $1 when s then 1 else 2 end from fc38 order by k", "b"), "order"),
    # EXISTS that names the statement around it by one equality (6ci)
    ("create table fc39 (k integer primary key, y integer, s text, t timestamptz)", "ddl"),
    ("create table fc40 (k integer primary key, v integer, z integer, s text, b bigint, t timestamptz)", "ddl"),
    ("insert into fc39 values (1, 1, 'a', '2026-11-28 10:00:00+00'), (2, 2, 'it''s', null), (3, null, null, '2026-11-29 00:00:00+00'), (4, 4, 'd', null)", "write"),
    ("insert into fc40 values (1, 1, 0, 'a', 1, '2026-11-28 10:00:00+00'), (2, null, 0, null, null, null), (3, 4, 1, 'it''s', 4, null), (4, 4, 2, 'x', 2, null)", "write"),
    ("select k from fc39 where exists (select 1 from fc40 where fc40.v = fc39.y) order by k", "order"),
    ("select k from fc39 where not exists (select 1 from fc40 where fc40.v = fc39.y) order by k", "order"),
    ("select k from fc39 where not exists (select 1 from fc40 where fc40.v = fc39.y and fc40.z > 0) order by k", "order"),
    ("select k from fc39 a where exists (select 1 from fc40 b where a.y = b.v and b.z = 2) order by k", "order"),
    ("select k from fc39 a where exists (select 1 from fc40 b where b.z = 2 and b.v = a.y and b.k > 0) order by k", "order"),
    ("select k from fc39 where exists (select 1 from fc40 where fc40.s = fc39.s) order by k", "order"),          # text, a quote in it
    ("select k from fc39 where exists (select 1 from fc40 where fc40.b = fc39.y) order by k", "order"),          # bigint beside integer
    ("select k from fc39 where exists (select 1 from fc40 where fc40.t = fc39.t) order by k", "order"),          # a time
    ("select k from fc39 where exists (select 1 from fc40 where fc40.v = 77 and fc40.v = fc39.y) order by k", "order"),   # no value
    ("select k from fc39 where y > 1 and not exists (select 1 from fc40 where fc40.z = fc39.y) order by k", "order"),
    ("select k from fc39 where exists (select 1 from fc40 where fc40.z between 1 and 2 and fc40.v = fc39.y) order by k", "order"),
    ("select k from fc39 where exists (select 1 from fc40 where fc40.v = fc39.y and fc40.z between 1 and 2) order by k", "order"),
    ("select k from fc39 where exists (select 1 from fc40 where fc40.v = fc39.y) or k = 2 order by k", "order"),
    (P("select k from fc39 where exists (select 1 from fc40 where fc40.v = fc39.y and fc40.z = $1::integer) order by k", "2"), "order"),
    ("update fc39 set s = 'seen' where exists (select 1 from fc40 where fc40.v = fc39.y) returning k, s", "write"),
    ("delete from fc39 where not exists (select 1 from fc40 where fc40.v = fc39.y)", "write"),
    ("select k, s from fc39 order by k", "order"),
    # EXISTS of a disjunction, of two correlations, among the items (6ci)
    ("create table fc41 (k integer primary key, y integer, w integer, s text)", "ddl"),
    ("create table fc42 (k integer primary key, v integer, z integer, s text)", "ddl"),
    ("insert into fc41 values (1, 1, 0, 'a'), (2, 2, 5, 'b'), (3, null, 1, null), (4, 4, 2, 'd'), (5, 0, null, 'e')", "write"),
    ("insert into fc42 values (1, 1, 0, 'a'), (2, null, 0, 'x'), (3, 4, 1, null), (4, 4, 2, 'd'), (5, 0, 7, 'e')", "write"),
    ("select k from fc41 where exists (select 1 from fc42 where fc42.v = fc41.y or fc42.z = 9) order by k", "order"),
    ("select k from fc41 where exists (select 1 from fc42 where fc42.v = fc41.y or fc42.z = 2) order by k", "order"),
    ("select k from fc41 where exists (select 1 from fc42 where (fc42.v = fc41.y and fc42.z = 1) or (fc42.z = fc41.y and fc42.v is null)) order by k", "order"),
    ("select k from fc41 where not exists (select 1 from fc42 where fc42.k = fc41.y or fc42.v = fc41.y) order by k", "order"),
    (P("select k from fc41 a where exists (select 1 from fc42 b where (b.v = $1::integer and b.z = a.w) or (b.z = a.y and b.v = $1::integer)) order by k", "4"), "order"),
    ("select k from fc41 where exists (select 1 from fc42 where fc42.v = fc41.y and fc42.z = fc41.w) order by k", "order"),
    ("select k from fc41 where not exists (select 1 from fc42 where fc42.v = fc41.y and fc41.w = fc42.z) order by k", "order"),
    ("select k from fc41 where exists (select 1 from fc42 where fc42.v = fc41.y and fc42.z = fc41.w and fc42.k > 3) order by k", "order"),
    ("select k from fc41 where exists (select 1 from fc42 where fc42.v = fc42.k and fc42.z = fc41.w) order by k", "order"),   # an equality of its own beside the correlation
    ("select k from fc41 where exists (select 1 from fc42 where fc42.v = fc41.y and fc42.s = fc41.s) order by k", "order"),     # an integer and a text, a null in each
    ("select k from fc41 where exists (select 1 from fc42 where fc42.v = 77 and fc42.v = fc41.y and fc42.z = fc41.w) order by k", "order"),   # no value
    ("select k, exists (select 1 from fc42 where fc42.v = fc41.y) from fc41 order by k", "order"),
    ("select exists (select 1 from fc42 where fc42.v = fc41.y), k from fc41 order by k", "order"),
    ("select k, exists (select 1 from fc42 where fc42.v = fc41.y) as e from fc41 order by k", "order"),
    ("select k, not exists (select 1 from fc42 where fc42.v = fc41.y) from fc41 order by k", "order"),
    ("select k, exists (select 1 from fc42 where fc42.z = 7) from fc41 order by k", "order"),
    ("select distinct exists (select 1 from fc42 where fc42.v = fc41.y) from fc41", "set"),
    ("select k, exists (select 1 from fc42 where fc42.v = fc41.y) = true from fc41 order by k", "order"),
    # string_agg with an ORDER BY, and chr (6cj)
    ("create table fc43 (k integer primary key, g integer, s text, n integer, t timestamptz)", "ddl"),
    ("insert into fc43 values (1, 1, 'b', 2, '2026-11-28 10:00:00+00'), (2, 1, 'a', 1, null), (3, 2, 'c', null, '2026-11-27 10:00:00+00'), (4, 2, null, 5, null), (5, 3, null, null, null), (6, 4, 'it''s', 9, null)", "write"),
    ("select g, string_agg(s, ',' order by s) from fc43 group by g order by g", "order"),
    ("select g, string_agg(s, ',' order by n desc) from fc43 group by g order by g", "order"),
    ("select g, string_agg(s, null order by s) from fc43 group by g order by g", "order"),
    ("select string_agg(s, ',' order by s) from fc43 where k > 9", "set"),
    ("select string_agg(n::text, '-' order by n nulls first) from fc43", "set"),
    ("select string_agg(s, '/' order by n desc) from fc43", "set"),
    ("select string_agg(s, '/' order by n desc nulls last) from fc43", "set"),
    ("select string_agg(s, '/' order by n nulls first) from fc43", "set"),
    ("select string_agg(s, '/' order by n asc nulls last) from fc43", "set"),
    ("select string_agg(s, ', ' order by k) from fc43", "set"),
    ("select string_agg(s, ',' order by t) from fc43 where t is not null", "set"),
    ("select coalesce(string_agg(s, chr(10) order by s), '') from fc43 where g = 1", "set"),
    ("select coalesce(string_agg(s, chr(10) order by s), '') from fc43 where g = 9", "set"),
    ("select g, count(*), string_agg(k::text, ',' order by k desc), max(s) from fc43 group by g having count(*) > 1 order by g", "order"),
    ("select string_agg(s || '!', ',' order by s) from fc43", "set"),
    ("select chr(65), chr(233), chr(10) || 'x', chr(2047), chr(2048), chr(55295) from fc43 where k = 1", "set"),
    ("select k, chr(k + 64) from fc43 order by k", "order"),
    ("select k, chr(n) from fc43 where n is null order by k", "order"),
    ("select string_agg(k, ',' order by k) from fc43", "set"),                          # an integer: 42883
    # IN (SELECT ...) with nothing of the statement around it (6ck)
    ("create table fc44 (k integer primary key, y integer, s text)", "ddl"),
    ("create table fc45 (k integer primary key, v integer, s text)", "ddl"),
    ("insert into fc44 values (1, 1, 'a'), (2, 2, 'it''s'), (3, null, null), (4, 4, 'd')", "write"),
    ("insert into fc45 values (1, 1, 'a'), (2, null, 'it''s'), (3, 4, null)", "write"),
    ("select k, y in (select v from fc45) from fc44 order by k", "order"),
    ("select k, y not in (select v from fc45) from fc44 order by k", "order"),
    ("select k, y in (select v from fc45 where v is not null) from fc44 order by k", "order"),
    ("select k, y not in (select v from fc45 where v is not null) from fc44 order by k", "order"),
    ("select k, y in (select v from fc45 where k > 9) from fc44 order by k", "order"),
    ("select k, y not in (select v from fc45 where k > 9) from fc44 order by k", "order"),
    ("select k, fc44.y in (select v from fc45 where k > 9) from fc44 order by k", "order"),
    ("select k from fc44 where y in (select v from fc45) order by k", "order"),
    ("select k from fc44 where s in (select s from fc45) order by k", "order"),          # text, a quote in it
    ("select k from fc44 where y not in (select v from fc45 where v > 1) and k > 1 order by k", "order"),
    ("select k from fc44 where y in (select v + 1 from fc45 where v is not null) order by k", "order"),
    (P("select k from fc44 where y in (select v from fc45 where k = $1::integer) order by k", "3"), "order"),
    ("update fc44 set s = 'in' where y in (select v from fc45) returning k, s", "write"),
    ("delete from fc44 where y not in (select v from fc45 where v is not null)", "write"),
    ("select k, y, s from fc44 order by k", "order"),
    # a scalar subquery that names the statement around it, and subqueries among the items (6cl)
    ("create table fc46 (k integer primary key, y integer, w integer, s text)", "ddl"),
    ("create table fc47 (k integer primary key, v integer, z integer, s text)", "ddl"),
    ("insert into fc46 values (1, 1, 0, 'a'), (2, 2, 5, 'b'), (3, null, 1, null), (4, 4, 2, 'd')", "write"),
    ("insert into fc47 values (1, 1, 5, 'a'), (2, null, 6, 'x'), (3, 4, 7, null), (4, 4, 8, 'd')", "write"),
    ("select k, (select count(*) from fc47 where fc47.v = fc46.y), (select max(z) from fc47 where fc47.v = fc46.y), (select coalesce(max(z), -1) from fc47 where fc47.v = fc46.y) from fc46 order by k", "order"),
    ("select (select max(z) as m from fc47 where fc47.v = fc46.y), (select z from fc47 where fc47.k = fc46.k), coalesce((select max(z) from fc47 where fc47.v = fc46.y), 0), (select max(z) from fc47 where fc47.v = fc46.y) + 1, (select fc47.z from fc47 where fc47.k = fc46.k), (select z + 1 from fc47 where fc47.k = fc46.k) from fc46 order by k", "order"),
    ("select k, (select max(z) top from fc47 where fc47.v = fc46.y) from fc46 order by k", "order"),
    ("select k from fc46 where (select count(*) from fc47 where fc47.v = fc46.y) > 1 order by k", "order"),
    ("select k, (select count(*) from fc47 where fc47.v = fc46.y and fc47.z > 6) from fc46 order by k", "order"),
    ("select k, (select max(s) from fc47 where fc47.v = fc46.y and fc47.k = fc46.w) from fc46 order by k", "order"),     # two correlations
    ("select k, (select min(z) from fc47 where fc47.s = fc46.s) from fc46 order by k", "order"),       # a text key
    ("select k, (select count(*) from fc47 where fc47.v = fc46.y and fc47.v > 99) from fc46 order by k", "order"),   # no key
    ("select k, (select s from fc47 where fc47.k = fc46.w) from fc46 order by k", "order"),
    ("select k, (select max(z) from fc47) as top, (select count(*) from fc47), k - (select min(z) from fc47) from fc46 order by k", "order"),
    ("select (select max(z) from fc47), k from fc46 order by k", "order"),
    ("select (select max(z) from fc47) as top, k from fc46 order by k", "order"),
    ("select k, (select COUNT(*) from fc47 where fc47.v = fc46.y), (select Max(Z) from fc47) from fc46 order by k", "order"),   # names as PostgreSQL folds them
    ("select k from fc46 f1 where y = (select max(v) from fc47 where fc47.k = f1.k) order by k", "order"),
    ("update fc46 set w = (select count(*) from fc47 where fc47.v = fc46.y) returning k, w", "write"),
    ("select k, w from fc46 order by k", "order"),
    ("select chr(k::bigint) from fc43", "set"),                                           # 42883
]

FIXED += [
    # a SELECT with no FROM whose items are constants (6cn): one row, its types and names PostgreSQL's
    ("select 735162", "set"),
    ("select 1 as a, 'x' as b, null as c, true, 2 + 3, -7, 1::text, false, 'q'", "set"),
    ("select 9999999999, 2147483648, -2147483648, 'a' || 'b'", "set"),
    ("select 1 + null, null::integer, cast('5' as bigint), 3 % 2, 32767::smallint", "set"),
    ("select 'x' = 'x', 1 < 2, not true, 1 in (1, 2), 'a' like 'a%', 1 is null, null is null", "set"),
    ("select null", "set"),
    ("select 'it''s' as \"Odd Name\", 7 n, 'ñ'", "set"),
    ("select 1 between 0 and 2, 3 not in (1, 2), 'B' ilike 'b'", "set"),
    ("select distinct 1, 'a'", "set"),
    # in a transaction that commits: it is in no record, and the log of its commit verifies (tests/engine_wire.py runs the verifiers over it)
    ("create table fc48 (k integer primary key)", "ddl"),
    ("begin", "ddl"),
    ("select 41", "set"),
    ("insert into fc48 values (1)", "write"),
    ("select 'x', 2", "set"),
    ("commit", "ddl"),
    # pg_advisory_xact_lock (6cp): a plain transaction has the database to itself, so the lock is held; one row, a void, null for a null key
    ("select pg_advisory_xact_lock(5)", "set"),
    ("select pg_advisory_xact_lock(hashtext('a'))", "set"),
    ("select pg_advisory_xact_lock(null)", "set"),
    ("select pg_advisory_xact_lock(hashtext(null))", "set"),
    ("select pg_advisory_xact_lock(1, 2)", "set"),
    ("select pg_advisory_xact_lock(9999999999)", "set"),
    ("begin", "ddl"),
    (P("select pg_advisory_xact_lock(hashtext($1))", "a key"), "set"),
    (P("select pg_advisory_xact_lock($1)", "12"), "set"),
    ("insert into fc48 values (2)", "write"),
    ("commit", "ddl"),
    # the session's advisory locks (6cx): what the test program answers alone (it keeps no table of keys: unlock's answer is the server's, tests/engine_sidebyside.py)
    ("select pg_advisory_lock(5)", "set"),
    ("select pg_advisory_lock(1, 2)", "set"),
    ("select pg_advisory_lock(hashtext('a'))", "set"),
    ("select pg_advisory_lock(null)", "set"),
    (P("select pg_advisory_lock($1)", "12"), "set"),
    ("select pg_advisory_unlock(null)", "set"),
    ("select pg_advisory_unlock(hashtext(null))", "set"),
    ("select pg_advisory_unlock_all()", "set"),
    # a join in a subquery, a UNION in an `in`, a subquery in a join's WHERE (6cy)
    ("create table fc58 (k bigint primary key, g text, v bigint)", "ddl"),
    ("insert into fc58 values (1, 'p', 10), (2, 'p', 20), (3, 'q', null), (4, null, 40), (5, 'r', 50), (6, 'q', 60)", "write"),
    ("create table fc59 (k bigint primary key, nm text)", "ddl"),
    ("insert into fc59 values (1, 'a'), (2, 'b'), (3, 'c'), (4, 'd'), (5, 'e'), (6, 'f'), (7, 'g')", "write"),
    ("create table fc60 (k bigint primary key, tone integer, s text)", "ddl"),
    ("insert into fc60 values (1, 5, 'x'), (3, 7, null), (6, null, 'z')", "write"),
    ("create table fc61 (a bigint, b bigint, primary key (a, b))", "ddl"),
    ("insert into fc61 values (1, 2), (3, 1), (5, 6)", "write"),
    # (c) a table joined with itself in an `in`
    ("select k from fc59 where k in (select b.k from fc58 a join fc58 b on a.g = b.g where a.k = 1) order by k", "order"),
    ("select k from fc59 where k in (select b.k from fc58 a join fc58 b on b.g = a.g where a.k = 3 and b.v is not null) order by k", "order"),
    (P("select k from fc59 where k in (select b.k from fc58 a join fc58 b on a.g = b.g where a.k = $1) order by k", "6"), "order"),
    ("select k from fc59 where k in (select b.k from fc58 a inner join fc58 b on a.g = b.g where a.k = 4) order by k", "order"),
    ("select k from fc59 where k not in (select b.k from fc58 a join fc58 b on a.g = b.g where a.k = 2) order by k", "order"),
    ("select k from fc59 where k in (select a.v from fc58 a join fc58 b on a.k = b.k where b.g = 'q') order by k", "order"),
    ("select k from fc59 where k in (select b.k from fc58 a join fc58 b on a.g = b.g where a.k = 99) order by k", "order"),
    ("select k from fc59 where k in (select a.k from fc58 a join fc61 b on a.k = b.a where b.b > 1) order by k", "order"),
    # (b) an `in` of SELECTs joined by UNION
    ("select k from fc59 where k in (select k from fc58 where g = 'p' union select a from fc61) order by k", "order"),
    ("select k from fc59 where k in (select k from fc58 where g = 'p' union all select k from fc58 where g = 'p') order by k", "order"),
    ("select k from fc59 where k in (select v from fc58 union select b from fc61) order by k", "order"),
    ("select k from fc59 where k not in (select v from fc58 union select b from fc61) order by k", "order"),
    ("select k from fc59 where k in (select k from fc58 where k > 99 union select a from fc61 where a = 5) order by k", "order"),
    ("select k from fc59 where k in (select k from fc58 where k > 99 union select a from fc61 where a > 99) order by k", "order"),
    (P("select k from fc59 where k in (select b.k from fc58 a join fc58 b on a.g = b.g where a.k = $1 union select a2.b from fc61 a1 join fc61 a2 on a1.a = a2.a where a1.b = $1) order by k", "2"), "order"),
    # (a) a cast of constants is quiet: an EXISTS among a RETURNING's items, which the driver writes as a cast parameter
    ("insert into fc59 values (8, 'h') returning k, exists (select 1 from fc61)", "returning"),
    ("insert into fc59 values (9, 'i') returning k, exists (select 1 from fc61 where a > 99), nm", "returning"),
    ("delete from fc59 where k = 9 returning k, (select count(*) from fc59)", "returning"),
    # (a) a subquery in a join's WHERE
    ("select p.k, a.tone from fc59 p join fc60 a on a.k = p.k where p.k in (select k from fc58 where g = 'q') order by p.k", "order"),
    ("select p.k, coalesce(a.tone, -1), coalesce(a.s, '') from fc59 p left join fc60 a on a.k = p.k where p.k in (select k from fc58 where g = 'p' or g = 'q') order by p.k", "order"),
    ("select p.k from fc59 p left join fc60 a on a.k = p.k where not exists (select 1 from fc61 b where (b.a = 1 and b.b = p.k) or (b.a = p.k and b.b = 1)) order by p.k", "order"),
    ("select p.k from fc59 p left join fc60 a on a.k = p.k where p.k = 7 or p.k in (select k from fc58 where g = 'r') order by p.k", "order"),
    # the three in one statement
    (P("select p.k, p.nm, coalesce(a.tone, -1), coalesce(a.s, '') from fc59 p left join fc60 a on a.k = p.k where (p.k = $1 or (p.k in (select b.k from fc58 a1 join fc58 b on a1.g = b.g where a1.k = $1 union select a2.b from fc61 a1 join fc61 a2 on a1.a = a2.a where a1.b = $1) and not exists (select 1 from fc61 c where (c.a = $1 and c.b = p.k) or (c.a = p.k and c.b = $1)))) order by p.k limit 200", "1"), "order"),
    (P("select p.k, p.nm, coalesce(a.tone, -1), coalesce(a.s, '') from fc59 p left join fc60 a on a.k = p.k where (p.k = $1 or (p.k in (select b.k from fc58 a1 join fc58 b on a1.g = b.g where a1.k = $1 union select a2.b from fc61 a1 join fc61 a2 on a1.a = a2.a where a1.b = $1) and not exists (select 1 from fc61 c where (c.a = $1 and c.b = p.k) or (c.a = p.k and c.b = $1)))) order by p.k limit 2", "3"), "order"),
    # split_part (6cq): a field from the left, from the right, beyond the last, of an empty text, with an empty delimiter, of several bytes, not overlapping;
    # nulls; a field of no number is 22023 at the row
    ("create table fc49 (k integer primary key, s text, d text, n integer)", "ddl"),
    ("insert into fc49 values (1, 'a b c', ' ', 2), (2, 'a b c', ' ', 4), (3, 'a b c', ' ', -1), (4, 'a b c', ' ', -4), (5, '', ',', 1), (6, 'abc', '', 1), "
     "(7, 'abc', '', -1), (8, 'abc', '', 2), (9, 'a,,b', ',', 2), (10, 'aXYbXYc', 'XY', 3), (11, 'aaa', 'aa', 2), (12, null, ',', 1), (13, 'ñaña', 'a', 2), "
     "(14, 'x', null, 1), (15, 'x', ',', null), (16, '12 345 use', ' ', 2), (17, 'aaaa', 'aa', -1), (18, 'a b', ' ', -2)", "write"),
    ("select k, split_part(s, d, n), split_part(s, d, n) is null from fc49 order by k", "order"),
    ("select split_part(s, ' ', 2)::bigint + 1 from fc49 where k = 16", "set"),
    ("select k from fc49 where split_part(s, d, n) = 'c' order by k", "order"),
    ("select split_part(s, d, 0) from fc49 where k = 1", "set"),
    ("select split_part(s, ',', 2::bigint) from fc49", "set"),
    # an EXISTS whose WHERE has a disjunction among its conjuncts (6cr): `k and (d1 or d2)` spread to `(k and d1) or (k and d2)`
    ("create table fc50 (k integer primary key, a integer, b integer)", "ddl"),
    ("create table fc51 (k integer primary key, a integer, c integer, r integer)", "ddl"),
    ("create table fc52 (k integer primary key, g integer)", "ddl"),
    ("insert into fc50 values (1, 10, 5), (2, 10, 6), (3, 20, null), (4, null, 5), (5, 30, 7)", "write"),
    ("insert into fc51 values (1, 10, 1, 1), (2, 10, 2, 6), (3, 20, 1, 9), (4, 20, 2, 3), (5, null, 1, 4), (6, 30, 3, 5), (7, 30, null, 7)", "write"),
    ("insert into fc52 values (1, 3), (3, 3), (5, 7)", "write"),
    ("select k from fc50 o where exists (select 1 from fc51 i where i.a = o.a and (i.c = 1 and i.r = o.k or i.c = 2 and i.r = o.b)) order by k", "order"),
    ("select o.k, exists (select 1 from fc51 i where i.a = o.a and (i.r = o.k or i.r = o.b)) from fc50 o order by o.k", "order"),
    ("select o.k, j.g, exists (select 1 from fc51 i where i.a = o.a and ((i.c = 1 and i.r = o.k) or (i.c = 2 and i.r = j.g))) from fc50 o left join fc52 j on j.k = o.k order by o.k", "order"),
    ("select k from fc50 o where not exists (select 1 from fc51 i where i.a = o.a and (i.r = o.k or i.c = 3)) order by k", "order"),
    ("select k from fc50 o where exists (select 1 from fc51 i where i.c = 1 and (i.c = 2 or i.r = o.k)) order by k", "order"),
    ("select k from fc50 o where exists (select 1 from fc51 i where i.c = 1 and (i.a = 10 or i.r = o.k)) order by k", "order"),
    ("select k from fc50 o where exists (select 1 from fc51 i where (i.r = o.b or i.r = o.k) and i.a = o.a and i.c is not null) order by k", "order"),
    ("update fc50 o set b = 0 where exists (select 1 from fc51 i where i.a = o.a and (i.r = o.k or i.r = 7))", "write"),
    ("select k, b from fc50 order by k", "order"),
    # a parameter in a join's WHERE and ON (6cs): its value is the same for every row, and computed over no row first
    (P("select o.k, j.g from fc50 o join fc52 j on j.k = o.k where o.a = $1 order by o.k", "10"), "order"),
    (P("select o.k, j.g from fc50 o left join fc52 j on j.k = o.k and j.g = $1 order by o.k", "3"), "order"),
    (P("select o.k from fc50 o, fc51 i where i.a = o.a and i.c = $1 and o.b is not null order by o.k, i.k", "1"), "order"),
    (P("select o.k, j.g from fc50 o left join fc52 j on j.k = o.k where j.g = $1 or o.a = $2 order by o.k", "7", "20"), "order"),
    (P("select count(*) from fc50 o join fc51 i on i.a = o.a where i.r > $1", None), "set"),
    (P("select o.k, exists (select 1 from fc51 i where i.a = o.a and ((i.c = 1 and i.r = o.k) or (i.c = 2 and i.r = j.g))) from fc50 o left join fc52 j on j.k = o.k where o.a = $1 order by o.k", "10"), "order"),
    # UNION and UNION ALL (6ct): each SELECT run alone, the rows put together from the left, one of each after a UNION
    ("create table fc53 (k integer primary key, n bigint, s text)", "ddl"),
    ("insert into fc53 values (1, 10, 'x'), (2, null, 'y'), (3, 10, 'x'), (4, 9999999999, null)", "write"),
    ("select a from fc50 union select a from fc51", "set"),
    ("select a, b from fc50 union all select a, c from fc51", "set"),
    ("select k from fc50 union select k from fc52 union all select k from fc51", "set"),
    ("select k from fc50 union all select k from fc52 union select k from fc51", "set"),
    ("select a from fc50 union select n from fc53", "set"),
    ("select n from fc53 union select a from fc50", "set"),
    ("select n, s from fc53 union select n, s from fc53", "set"),
    ("select s as x from fc53 union select 'q' from fc50", "set"),
    ("select count(*) from fc50 union all select count(*) from fc51 union all select count(*) from fc53", "set"),
    ("select o.k from fc50 o join fc52 j on j.k = o.k union select k from fc53 where s is null", "set"),
    (P("select k from fc50 where a = $1 union select k from fc51 where a = $1", "10"), "set"),
    ("select k from fc50 where k in (select k from fc52) union select k from fc53 where k > 3", "set"),
    ("begin", "ddl"),
    ("select k from fc50 union select k from fc53", "set"),
    ("insert into fc53 values (5, 1, 'z')", "write"),
    ("commit", "ddl"),
    # a key of several columns read by its first (6cu): only the keys that begin with the value, or within the range, are read
    ("create table fc56 (a text not null, b integer not null, v integer, primary key (a, b))", "ddl"),
    ("insert into fc56 values ('a', 2, 1), ('a', 1, 2), ('ab', 1, 3), ('a b', 1, 4), ('b', 5, 5), ('', 1, 6), ('b', 1, 7), ('ba', 0, 8), ('a', 3, null)", "write"),
    ("create table fc57 (b integer not null, a text not null, v integer, primary key (b, a))", "ddl"),
    ("insert into fc57 values (1, 'x', 1), (1, 'w', 2), (2, 'x', 3), (-1, 'y', 4), (10, '', 5), (2, 'a', 6)", "write"),
    ("select a, b, v from fc56 where a = 'a' order by b", "order"),
    ("select a, b from fc56 where a = '' order by b", "order"),
    ("select a, b from fc56 where a = 'b' and b = 1", "set"),
    ("select a, b from fc56 where a < 'b' order by a, b", "order"),
    ("select a, b from fc56 where a <= 'b' order by a, b", "order"),
    ("select a, b from fc56 where a > 'a' order by a, b", "order"),
    ("select a, b from fc56 where a >= 'a b' and a < 'b' order by a, b", "order"),
    ("select a, b from fc56 where a = 'zz'", "set"),
    (P("select b, v from fc56 where a = $1 order by b", "a"), "order"),
    ("select b, a, v from fc57 where b = 2 order by a", "order"),
    ("select b, a from fc57 where b < 2 order by b, a", "order"),
    ("select b, a from fc57 where b >= 2 order by b, a", "order"),
    ("update fc56 set v = 0 where a = 'a'", "write"),
    ("delete from fc57 where b = 1", "write"),
    ("select a, b, v from fc56 order by a, b", "order"),
    ("select b, a from fc57 order by b, a", "order"),
    ("select k from fc50 o where exists (select 1 from fc51 i where i.k = o.k and (i.c = o.b or i.c = 2)) order by k", "order"),     # as 6ci refused
    # a SELECT with no FROM of subqueries, a WHERE, a parameter (refused by 6cn, answered by 6dk 2)
    ("select (select 1)", "order"),
    ("select (select count(*) from fc50)", "order"),
    ("select exists (select 1 from fc50)", "order"),
    ("select exists (select 1 from fc50 where k = 1), 2", "order"),
    ("select 1 where false", "order"),
    (P("select 1 + $1", "2"), "order"),
]

UNSUP = [
    ("select k, (select m from fw where fw.m >= 0 and fw.wk = fz.k + 0) from fz", None),     # an expression of the outer row
    ("select k, (select wk from fw where fw.m = 5 or fw.wk = fz.k + 8) from fz", "21000"),   # the correlation under an OR
    ("select case when k > 9 then 1 else (select max(wk) from fw) end from fz", None),      # and as a CASE's ELSE
    ("select k, (select n from fz f2 where f2.k = fz.k limit 1) from fz", None),            # a LIMIT
    ("select k, (select distinct n from fz f2 where f2.k = fz.k) from fz", None),           # DISTINCT
    ("select k, (select f2.k from fz f2, fw where fw.wk = fz.k) from fz", "21000"),        # a key that two rows have
    ("select k from fz where k + 0 in (select wk from fw where wk > 99)", None),        # empty, and the left side not a column
    ("select k from fz where k in (select wk, m from fw)", "42601"),                   # two columns
    ("select k from ft where k in (select s from ft)", "42883"),                       # integer = text
    ("select k from fz where k in (select (select max(wk) from fw))", None),           # a subquery in it
    ("select string_agg(s, ',') from ft", None),                              # no ORDER BY: the order is PostgreSQL's to choose
    ("select string_agg(n::text, ',' order by k / k) from fz", None),         # equal keys of different values
    (P("select string_agg(s, $1 order by k) from ft", "+"), None),           # a parameter among its arguments
    ("select chr(k - 3) from fz order by k", "22023"),                        # at a row
    ("select max(s order by s) from ft", None),                               # another aggregate's ORDER BY
    ("select chr(0) from fz", "54000"),
    ("select chr(55296) from fz", "54000"),
    ("select chr(57344) from fz", None),
    # a SELECT with no FROM (6cn): an error of constants alone (PostgreSQL raises it when it plans), a call, a clause, a number that is no integer (its subqueries, its
    # WHERE and its parameters are answered since 6dk: in FIXED)
    ("select 1 / 0", "22012"),
    ("select 2147483647 + 1", "22003"),
    ("select 'x' + 1", "22P02"),
    ("select initcap('A')", None),
    ("select now()", None),
    ("select -32768::smallint", "22003"),
    ("select *", "42601"),
    ("select 1 order by 1", None),
    ("select 1 limit 1", None),
    ("select 1.5", None),
    # an advisory lock (6cp): a key that is no number, a call of no such function, the other locks
    ("select pg_advisory_xact_lock('x')", "22P02"),
    (P("select pg_advisory_xact_lock($1)", "x"), "22P02"),
    ("select pg_advisory_xact_lock(1.5)", "42883"),
    ("select pg_advisory_xact_lock(1, 2, 3)", "42883"),
    ("select pg_advisory_xact_lock(9999999999, 1)", "42883"),
    ("select pg_advisory_xact_lock('a'::text)", "42883"),
    ("select pg_advisory_lock('x')", "22P02"),
    ("select pg_advisory_unlock(1.5)", "42883"),
    ("select pg_advisory_unlock_all(1)", "42883"),
    ("select pg_try_advisory_lock(1)", None),
    ("select pg_advisory_lock(k) from fz", None),
    # a join in an `in`, and a UNION there (6cy): what is not computed in two steps or put together
    ("select k from fz where k in (select k, n from fz union select k, n from fz)", "42601"),
    ("select k from fz where k in (select k from fz union select s from ft)", "42804"),
    ("select p.k from fz p join fw q on q.wk = p.k where cast(p.n as smallint) > 0", None),          # a cast of a column is not quiet in a join (6k, 6cy)
    ("insert into fz values (9, 9) returning cast(count(1) as text)", "42803"),                         # an aggregate under a cast is no constant
    ("select k from fz where k in (select a.k from fz a join fu b on a.k = b.u where a.n > k)", "42702"),   # a column both tables have, its table not said
    ("insert into fz values (9, 9) returning cast(count(*) as text)", "42803"),
    ("select pg_try_advisory_xact_lock(1)", None),
    ("select pg_advisory_xact_lock(k) from fz", None),
    # split_part (6cq): an error of constants alone (PostgreSQL raises it when it plans), a position of no such type
    ("select split_part('a', ',', 0) from fz", "22023"),
    # UNION (6ct): columns that do not match (an ORDER BY or a LIMIT over the whole is answered since 6dp 1: UNSUPNOW); SELECTs of no table; the other set operations
    ("select k from fz union select k, n from fz", "42601"),
    ("select k from fz union select 'x'::text from fz", "42804"),
    ("select 1 union select 2", None),
    ("select k from fz except select n from fz", None),
    # a disjunction deeper down, inside a disjunct (6cr): not spread, and the disjunct that holds it does not lower
    # an EXISTS with two disjunctions among its conjuncts (6cr): the last is spread, and the other, which names the statement around, does not lower (answered since 6ds 1: UNSUPNOW)
    ("select split_part(s, ',') from ft", "42883"),                                     # beyond U+D7FF: PostgreSQL has it (in UTF8), the engine does not write it
    ("select k from ft where exists (select 1 from fz where fz.k = ft.s)", "42883"),                 # integer = text
    ("select k from ft where exists (select 1 from fz where fz.k = ft.s and fz.k > 99)", "42883"),   # and over no value
    ("select k from fz where exists (select 1 from fw join fz z2 on z2.k = fz.k where fw.wk = fz.k)", None),   # in a join's ON
    ("select nullif(k) from fz", "42601"),                   # one argument: PostgreSQL's grammar has two
    ("select k, nullif(n, 'x') from fz", "22P02"),           # 'x' read as an integer, before any row
    (P("insert into fz (k, n) select $1::integer, nullif($2::integer, -1)::smallint", "5", "70000"), "22003"),   # out of range for smallint
    (P("select k from ft where k = $1 or s = $1", "1"), "42883"),           # two types: integer = text
    (P("select k from fz where k = $1 and length($1) > 0", "1"), "42883"),  # a function's argument
    (P("select k from fz where k = $1 and $1 like '1%'", "1"), "42883"),   # PostgreSQL reads the second as an integer, the evaluator as a text
    (P("select k from fz where $1 between k and n or $1 like '1%'", "1"), "42883"),   # BETWEEN's two typed uses beside one with none
    (P("select k from ft where $1 between k and s", "1"), "42883"),         # BETWEEN's two uses, of two types
    # a parameter of no type cast two ways, here in two arms of a UNION, which the engine refuses:
    # PostgreSQL reads the second use as a value of the first's type (`1`), the evaluator would read the text sent (`01`)
    (P("select $1::bigint, $1::text from fz union all select 2, $1::text from fz", "01"), None),
    ("select k from fz where n in ('3000000000', k::bigint)", "22003"),    # a string among integers of two widths: PostgreSQL reads it at the tested value's, not the widest
    # a parameter in a statement in doubt (a string read as the column's type), so not cast, that meets no type (42P18), and one tested by IN (PostgreSQL's
    # 42P08, integer versus text); the evaluator would read each as a literal: the first not null, the second an integer
    (P("select k from fz where $1 is null and n = '10'", "1"), "42P18"),
    (P("select k from fz where $1 in (k, '1') and n = '10'", "1"), "42P08"),
    (P("select k from fz where k = $2 and n = '10'", "1", "2"), "42P18"),     # and one the statement does not name (6ez raises the 42P18 at the Parse beside no doubt)
    ("select k from fz where exists (select 1 / m from fw)", None),             # PostgreSQL computes no item of an EXISTS; the engine would (1 / 0 at a row), and refuses
    ("insert into fz values (1, 1) on conflict (n) do nothing", "42P10"),                       # no unique index on it
    ("insert into fz values (1, 1) on conflict (k) do update set k = excluded.k", None),           # the key, assigned
    ("insert into fz values (1, 1) on conflict (k) do update set n = 5", None),                   # a value that is not the proposed row's
    ("insert into fz values (1, 1) on conflict (k) do update set n = excluded.n where fz.n > 0", None),
    ("insert into fz values (1, 1), (2, 2) on conflict (k) do update set n = excluded.n", None),   # several rows
    ("insert into fz values (1, 1) on conflict (k) do update set n = excluded.n, n = excluded.n", "42601"),
    ("insert into fi (k) values (1) on conflict (k) do update set c = excluded.c", "428C9"),       # an identity column
    ("insert into ft values (1, 'a') on conflict (k) do update set s = excluded.k", None),         # a value of another type
    ("insert into fsr (id, e) values (9, 'z')", None),                   # a value given to a serial column: PostgreSQL takes it (and its counter does not move); the engine's is an identity column
    ("create table fsr2 (a serial, b bigserial, k integer primary key)", None),   # two counters in a table
    ("select sum(cast(n as bigint)) from fz", None),                    # a numeric
    ("select k, count(*) from fz group by cast(k as integer)", None),   # the cast is nothing, so k is grouped
    ("select k, n from fz group by k", None),                           # n depends on the key
    ("select count(*) from fz group by - 1", "42P10"),                  # a place that does not exist
    ("select sum(count(*)) from fz", "42803"),
    ("select k from fz where count(*) > 0", "42803"),
    ("select initcap('a') from fz", None),
    ("select k from fz order by - 1", "42P10"),
    ("select k from fz order by - - 1", None),                           # the minus signs fold into the constant: the first item
    ("select count(*) from fz group by - - 9", "42P10"),
    ("select k from fz order by 'a'", "42601"),
    # joins (6k): a condition that can raise is refused, because PostgreSQL computes this one for the row (9, 0) of fw, which joins with nothing
    ("select fz.k from fz, fw where fz.k = fw.wk and 10 / fw.m > 0", "22012"),
    ("select fz.k from fz join fw on fz.k = fw.wk where 10 / fw.m > 0", "22012"),
    # and this one only for rows that join, so it answers
    ("select fz.k from fz join fw on fz.k = fw.wk and 10 / fw.m > fz.k", None),
    ("update fu set k = k + 10, u = u + 100", None),                      # a key that changes on a table with a unique index, and the indexed value with it (6bo)
    ("update fu set k = k + 10, u = 1 where k = 2", "23505"),
    # times (6bp): what PostgreSQL reads or computes and the engine does not
    ("insert into fts values (2, 'Nov 27 2026', null)", None),            # a date as it is said
    ("insert into fts values (2, '2026-11-27 24:00:00', null)", None),    # midnight at the end of the day
    ("insert into fts values (2, '2026-11-27 23:59:60', null)", None),    # a leap second
    ("insert into fts values (2, 'infinity', null)", None),
    ("insert into fts values (2, '2026-11-27 10:00:00 Europe/Madrid', null)", None),   # a zone by its name
    ("insert into fts values (2, '2026-11-27 10:00:00.1234567', null)", None),          # more digits than are kept: PostgreSQL rounds
    ("select k from fts where at = '2026-13-01'", "22008"),              # a constant that is no date: an error when PostgreSQL plans
    # (`at - d`, `d - d` and `at + 1` were here, refused: 6di answers them, INTFIXED)
    # (`at || 'x'` was here, refused: 6dr 4a answers a time beside a text, tests/engine_sibling.py)
    ("select case when k = 1 then at else d end from fts", None),         # the two types in one CASE: PostgreSQL makes them moments
    ("select coalesce(d, at) from fts", None),
    ("select cast(at as date) from fts", None),
    ("select date_trunc('day', at) from fts", None),
    ("create table ftq (k integer primary key, t date)", None),
    ("select now() from fts", None),
    ("insert into fts values (2, now(), null)", None),
    ("drop index fuc_u_key", "2BP01"),                                    # the index of a constraint: an error of its own, and another statement to drop it by
    ("alter table fuc add column v integer unique", None),               # a constraint added to a table that has rows
    ("create table fue (k integer primary key, u integer unique)", None), # the constraint's name is a sequence's: PostgreSQL takes another
    ("create table fuj (a integer, unique (a), b integer, primary key (b))", None),          # a constraint of the table written before a column
    ("create table fuj (a integer, b integer, unique (a, a), primary key (b))", "42701"),   # a column twice in one list
    ("create table fuj (k integer primary key, a integer, unique (a), unique (a))", None),    # the same constraint twice: PostgreSQL makes one
    ("create table fug (k integer primary key, %s)" % ", ".join("a%d integer unique" % i for i in range(9)), None),   # more unique columns than the engine takes
    ("create table fuf (k integer primary key, a_column_whose_name_is_not_too_long_but_is_with_the_tables integer unique)", None),
    ("select fw.m, count(*) from fz join fw on fz.k = fw.wk group by fw.wk", None),   # m depends on fw's key
    # digits that are out of range, then something that is no digit: PostgreSQL says out of range, having not read on
    ("select cast(s as integer) from ft", "22003"),
    ("select cast(s as smallint) from ft", "22003"),
    ("select cast(s as bigint) from ft", "22P02"),
    # an aggregate under an operator that PostgreSQL folds to null when it plans: the aggregate is never computed, nor its error raised
    ("select max(1 / (k - 1)) - null from fz", None),
    ("select count(*) from fz having max(1 / (k - 1)) > null", None),
    # the schema's forms (6x)
    # a check that is an expression (6bz): what the engine does not keep, PostgreSQL's outcome beside it
    ("create table fzc (k integer primary key, n integer check (1 / 0 > 0))", None),                 # a constant that raises: PostgreSQL keeps it, and raises at each row
    ("create table fzc (k integer primary key, n integer check (null))", None),
    ("create table fzc (k integer primary key, n integer check ('true'))", None),
    ("create table fzc (k integer primary key, t timestamptz check (t < now()))", None),
    ("create table fzc (k integer primary key, n integer check (n > (select 1)))", "0A000"),
    ("create table fzc (k integer primary key, n integer check (count(*) > 0))", "42803"),
    ("create table fzc (k integer primary key, n integer constraint x check (n > 0), constraint x check (k > 0))", "42710"),   # a name given twice
    ("create table fzc (k integer primary key, n integer check (n > 0), constraint fzc_n_check check (k > 0))", "42710"),     # a name given that was made already
    ("create table fzc_a_name_of_fifty_five_bytes_which_is_long_but_is_a_name (k integer primary key, nnnnnnnn integer check (nnnnnnnn > 0))", None),   # PostgreSQL cuts the check's name
    ("create table fzc (k integer primary key, n integer check (fz.k > 0))", "42P01"),
    ("alter table fz add column q integer check (q > 0)", None),                                      # each row there would have to be held to it
    ("alter table fz add column q integer check (q between 0 and 9) check (q <> 5)", None),
    ("alter table fz add column q integer constraint qq check (q between 0 and 9)", None),
    ("truncate fzs", "42809"), ("truncate fuu", "42809"),                                             # a name that is a sequence's, an index's: not a table for PostgreSQL either,
    ("alter table fuu rename to fuu2", None), ("alter table fzs rename to fzs2", None),               # which says so (42809) or renames the thing: neither is here
    # a reference (6ca): what the engine does not take or do, PostgreSQL's outcome beside it
    ("create table fzc (k integer primary key, r integer references fu (u))", None),                 # a column that is unique and not the key
    ("create table fzc (k integer primary key, r integer references fz (n))", "42830"),              # one that is neither
    ("create table fzc (k integer primary key, r bigint references fz (k))", None),                  # two types that compare
    ("create table fzc (k integer primary key, r text references fz (k))", "42804"),
    ("create table fzc (k integer primary key references fzc (k))", None),                           # itself
    ("create table fzc (k integer primary key, r integer references fz (k) references fw (wk))", None),
    ("create table fzc (k integer primary key, r integer references fz (k) on update cascade)", None),
    ("create table fzc (k integer primary key, r integer references fz (k) on delete restrict)", None),   # PostgreSQL 16 says 23503 of the row it holds, 18 says 23001
    ("create table fzc (k integer primary key, r integer references fz (k) on update restrict)", None),
    ("create table fzc (k integer primary key, r integer references fz (k) on delete set default)", None),
    ("create table fzc (k integer primary key, r integer, foreign key (r) references fz (k))", None),
    ("alter table fz add column q integer references fw (wk)", None),
    ("delete from fzpa where id = 3", None),                                                          # a row that goes with one reference and is held by another: PostgreSQL's answer is by which it comes to first
    ("drop table fzpa", "2BP01"),
    ("truncate fzpa", "0A000"),
    ("!erase delete from fzpa where id = 3", "42601"),                                                # an erase of a row of a table that is referenced (the test program's own line: no statement of PostgreSQL's)
    ("alter table fzpa rename to fzpa2", None),
    ("alter table fzqa rename to fzqa2", None),
    # a check added or dropped (6cb): what the engine does not do, PostgreSQL's outcome beside it
    ("alter table fz drop constraint nope", "42704"),
    ("alter table fz drop constraint if exists nope", None),                                          # a notice
    ("alter table fz drop constraint fz_pkey", None),                                                 # PostgreSQL drops the key
    ("alter table fzk drop constraint fzk_n_check", None),                                            # a range of 6x: no name is kept for it
    ("alter table fzk add check (m > 0)", None),                                                      # a table with a range: the name made could differ
    ("alter table fz add constraint fz_pkey check (k > 0)", "42710"),
    ("alter table fz add check (n > 0) not valid", None),
    ("alter table fz add constraint fzx check (10 / (k - 2) > 0 and n < 25)", "23514"),               # one row raises, another fails: PostgreSQL says what the row on its first page does
    ("alter table fz add primary key (n)", "42P16"),
    ("alter table fz drop constraint fzc cascade", "42704"),
    ("alter table fz add constraint fzu unique (n)", None),
    ("alter table fz add foreign key (n) references fw (wk)", "23503"),
    # a generated column (6cc): what the engine does not take, PostgreSQL's outcome beside it
    ("insert into fzg (k, h) values (3, 'z')", "428C9"),
    ("insert into fzg values (3, 'z', 'z')", "428C9"),
    ("update fzg set h = 'z'", "428C9"),
    ("create table fzc (k integer primary key, a integer, b integer generated always as (a * 2) stored, c integer generated always as (b + 1) stored)", "42P17"),
    ("create table fzc (k integer primary key, b integer generated always as (b + 1) stored)", "42P17"),
    ("create table fzc (k integer primary key, t timestamptz generated always as (now()) stored)", "42P17"),
    ("create table fzc (k integer generated always as (1) stored primary key)", None),
    ("create table fzc (k integer primary key, a integer default 1 generated always as (k) stored)", "42601"),
    ("create table fzc (k integer primary key, a integer generated always as (k))", "42601"),             # PostgreSQL 18's virtual column; a syntax error in 16
    ("alter table fz add column z integer generated always as (k) stored", None),
    ("alter table fzg rename to fzg2", None),
    # a cast to text in a RETURNING (6cd): what is still refused, as its operand may raise
    ("update fz set n = n returning (n / (k - 2))::text", "22012"),
    ("update fz set n = n returning n::smallint", None),                   # a cast to another type: refused, though this one fits
    ("update fz set n = n returning n::timestamptz", "42846"),
    ("alter table fzk rename to fzk2", None),                                                         # the expression names its table
    ("insert into fzk values (5, 20, 0)", "22012"),                                                   # outside its range, and a check raises: fzk_m_check is first for PostgreSQL
    ("update fzk set n = 20, m = 0", "22012"),
    ("create table fzc (k integer primary key, a integer check (a > 'x'))", "22P02"),                 # errors of a constant in the expression, and of a type the pattern operator has not
    ("create table fzc (k integer primary key, a text, check (length(a) > 'x'))", "22P02"),
    ("create table fzc (k integer primary key, a integer, check (a ~ 'x'))", "42883"),
    ("create table fzc (k integer primary key, a bigint generated always as identity, b bigint generated always as identity)", None),   # two identity columns
    ("create table fzc (k integer primary key, a text generated always as identity)", "22023"),
    ("alter table fz add column idn bigint generated always as identity", None),                     # the rows there would each draw a value
    ("insert into fz values (7, 7) returning n / 0", "22012"),                                        # an item that can raise an error for a row
    ("insert into fz values (7, 7) returning n + 1", None),
    ("delete from fz returning count(*)", "42803"),
    ("select coalesce(n, 1 / 0) from fz", "22012"),                                                    # a constant that is an error: raised when PostgreSQL plans, or never reached
    ("update fz set n = coalesce(n, 1 / 0)", "22012"),                                               # (and no row has a null there: the rows would not show it)
    ("select coalesce(n, 'abc') from fz", "22P02"),                                                   # a literal that is not of the type
    ("select coalesce() from fz", "42601"),
    ("select initcap('a') || coalesce('b', 'c') from fz", None),
    # a subquery that is not a value computed once (6ac)
    ("select k from fz where n > (select n from fz)", "21000"),                                       # more than one row
    ("select k from fz where n = (select k, n from fz where k = 1)", "42601"),                        # several columns
    ("select k from fz where n = (select nope from fz where k = 1)", "42703"),                        # it fails
    ("select k from fz where cast((select 'x' from fz where k = 1) as integer) = 1 and k > 99", "22P02"),  # a condition with no column in it is computed once, before any row
    ("select cast((select count(*) from fz) as text) from fz", None),
    ("select k from fz where n = (select 1 / (k - 1) from fz where k = 1)", "22012"),
    ("insert into fz select 9, 9 where n > 0", "42703"),
    ("insert into fz select 9, 9 where 1 / 0 > 1", "22012"),
    ("insert into fz select 9, 9 where 7", "42804"),
    ("insert into fz select 9, 'abc' where 7", "42804"),                                              # the condition's error, not the row's
    # a sequence (6ad): a nextval that is not drawn once for certain, or not in an insert
    ("insert into fz values (nextval('fzs'), 1), (nextval('fzs'), 2)", "23505"),
    ("insert into fz values (coalesce(nextval('fzs'), 1), 1)", "23505"),
    ("insert into fz select nextval('fzs'), 1 where true", "23505"),
    ("insert into fz values (nextval('nope'), 1)", "42P01"),
    ("insert into fz values (1, 1), (nextval('fzs'), 2)", "23505"),                                  # the first row fails: the second's value is not drawn
    ("insert into fz values (1, 1), (greatest(nextval('fzs'), 3), 2)", "23505"),
    ("insert into fz values (case when false then greatest(nextval('fzs'), 1) else 55 end, 1)", None),   # under a CASE: not computed
    ("insert into fz values (coalesce(56, greatest(nextval('fzs'), 1)), 1)", None),                  # after a COALESCE that is settled
    ("insert into fz values (57, 1) returning k > 0 or greatest(nextval('fzs'), 1) > 0", None),
    ("insert into fz values (nextval('fzs') + 60, nextval('fzs'))", None),                           # twice
    ("insert into fz values (nextval('fzs') + 3000000000, 1)", "22003"),                              # an error of the value drawn: after the draw, to PostgreSQL
    ("insert into fi (k) values ((select max(k) from fz) + 3000000000)", "22003"),                    # the same, for an identity column and a subquery's value
    ("select nextval('fzs') from fz", None),
    ("update fz set n = nextval('fzs')", None),
    ("create sequence fzt start 0", "22023"),
    ("create sequence fzt increment 2", None),
    ("insert into fz values (9, 9, 9)", "42601"),                                                     # more values than the table has columns
    ("insert into fz values (8, 8), (7)", "42601"),                                                  # rows of different lengths
    ("alter table fz rename column n to m", None),                                                   # the engine renames a table, not what is in it
    ("alter table fz rename to fzz cascade", "42601"),
    ("truncate fz restart identity", None),                                                          # the options of TRUNCATE are not the engine's
    ("truncate fz, fw", None),
    ("truncate fz cascade", None),
    ("update fi set c = 7", "428C9"),                                                                # an identity column is given no value
    ("insert into fi values (2, 9)", "428C9"),
    ("insert into fi (c, k) values (9, 2)", "428C9"),
    # `generated by default as identity` (6es): what PostgreSQL takes that the engine does not
    ("insert into fbx (id, v) values (default, 'x'), (9, 'y')", None),                               # DEFAULT in some rows only
    ("insert into fbx (id, v) values (9, 'x'), (default, 'y')", None),                               # and in a later row only
    ("insert into fbx (id, v) overriding user value values (9, 'x')", None),                          # the value given is not stored: the counter's is
    ("insert into fbx (id, v) overriding user value values ('x', 'x')", "22P02"),                     # though a literal is still read as the column's type
    ("update fbx set id = 7", None),                                                                 # PostgreSQL sets it
    ("update fbx set id = default", None),                                                           # and draws for it
    ("insert into fi (c, k) overriding system value values (9, 2)", None),                           # generated always, a value given and taken
    ("insert into fbx default values", None),
    ("create table fzc (k integer primary key, a bigint generated by default as identity (start with 5))", None),
    ("create table fzc (k integer primary key, a bigint generated by default as identity, b bigint generated by default as identity)", None),
    ("create table fzc (k integer primary key, a text generated by default as identity)", "22023"),
    ("create table fzc (k integer primary key, a bigint default 3 generated by default as identity)", "42601"),
    ("alter table fz add column idn bigint generated by default as identity", None),
    ("alter table fz alter column n type bigint", None),                                              # a change of type
    ("create index fzp on fz (n) where n > 1", None),                                                 # a condition that is no boolean column
    ("create index fzp on fz (n) where n", "42804"),
]
# Refused on purpose by UNSUP until 6dp, which answers them (docs/m3-engine.md 6dp): a cast of a scalar subquery (5), two sort keys (4), a UNION ordered or cut as a
# whole (1), and `||` quiet in a RETURNING (3: it raises nothing, so a RETURNING of it is answered as a column's). Each as PostgreSQL 16 answers it, over
# DEP_SETUP's tables; the writes last.
UNSUPNOW = [
    # (and by 6dp 8, found after the build: two unknowns are texts, a parameter among them typed so, as PostgreSQL types both)
    (P("select k from fz where $1 = $2", "1", "1"), "set"),
    ("select (select max(wk) from fw)::text from fz", "set"),
    ("select string_agg(s, ',' order by s, k) from ft", "set"),
    ("select k from fz union select n from fz order by 1", "order"),
    ("select k from fz union select n from fz order by 1 limit 1", "order"),
    # (and by 6ds 1: a correlation that is no equality of columns, computed for every pair of rows first, none raising)
    ("select k from fz where exists (select 1 from fw where fw.wk = fz.k and (fw.m = 1 or fw.m = fz.n) and (fw.m = 2 or fw.wk = fz.n)) order by k", "order"),
    ("select k from fz where exists (select 1 from fw where fw.wk = fz.k + 1) order by k", "order"),
    ("update fz set n = n returning k::text || 'z'", "write"),
    ("update fz set n = 1 returning k || 'x'", "write"),
    # (and by 6ey: an untyped parameter typed as PostgreSQL infers it, its text read as that type at Bind, 22P02 there; 42P08 and 42P18 at Parse, as PostgreSQL)
    # (and by 6ez: a parameter the statement does not name beside a subquery, 42P18 at the Parse as PostgreSQL's)
    (P("select k from fz where n = (select max(n) from fz) and k = $2", "1", "2"), "set"),
    (P("select fz.k from fz join fw on fw.wk = fz.k where fz.n = $1", "abc"), "set"),
    (P("select fz.k from fz join fw on fw.wk = fz.k and fw.m = $1", "abc"), "set"),
    (P("select fz.k from fz join fw on fw.wk = fz.k + 100 where fz.n = $1", "abc"), "set"),        # and no pair of rows to compute it at
    (P("select k from fz where n > $1 or k = $1 + 1", "1"), "set"),          # a use under an operator: no column gives it its type
    (P("select k from fz where k = $1 or n = $1", "abc"), "set"),         # its text no number: PostgreSQL's error is at Bind, before any row
    (P("select k from fz where k = $1 or $1 is null", "1"), "set"),          # a use that meets no type
    (P("select $1 from fz where k = $1", "1"), "set"),                    # among the items
    (P("select k from fz where k = $1 and $1 = 5", "1"), "set"),             # compared with a constant
    (P("select k from fz where n > $1 or k = $1::integer", "1"), "set"),     # one use bare, one cast
    (P("select $1::bigint, $1::text from fz", "1"), "set"),              # and with two casts
    (P("select $1::bigint, $1::text from fz", "01"), "set"),             # the second read as the first made it: PostgreSQL's '1', not the text sent
    (P("select k from fz where $1 in (k, 1)", "2"), "set"),               # and so does IN
    (P("select k from fz where n in ($1, k::bigint)", "2"), "set"),       # a parameter among integers of two widths
    (P("select k from fz where $1 is null", "1"), "set"),
    (P("select k from fz where k = $2", "1", "2"), "set"),             # a parameter the statement does not name
    # a parameter of no type cast two ways beside an aggregate, DISTINCT or GROUP BY, which 6ez types as the first cast (refused until 6ez)
    (P("select count(*), $1::bigint, $1::text from fz", "01"), "set"),
    (P("select distinct $1::bigint, $1::text from fz", "01"), "set"),
    (P("select $1::bigint, $1::text from fz group by k", "01"), "set"),
    # the same beside an aggregate: 6ez raises PostgreSQL's errors at the Parse (refused until 6ez)
    (P("select count(*) from fz where $1 is null", "1"), "set"),
    (P("select count(*) from fz where $1 in (k, '1')", "1"), "set"),
    (P("select k from ft where s = $1 or k = $1", "1"), "set"),           # typed text by its first use, then text = integer: PostgreSQL's 42883, the evaluator's
]


PGMAJOR = [0]


# Reads by an index (docs/m3-engine.md 6bo, slice 2). Each statement says whether it has to be read by one: the run's count of such reads has to be the number of
# those, so that an index read where it may not be, and one not read where it is there to be, both fail; PostgreSQL holds the answers.
LONG = "abcdefghijklmnopqrstuvwx"   # 24 bytes: what an entry keeps of a text
VIAFIXED = [
    ("create table fvi (k integer primary key, a integer, b text, c bigint not null, s smallint, f boolean)", "ddl", False),
    ("insert into fvi values (1, 5, 'x', 7, 3, true), (2, 5, '', 7, null, false), (3, 5, 'x', 8, 3, null), (4, 6, '%s-1', 7, -3, true), (5, null, '%s-2', 9, 3, true), (6, 5, null, 7, 4, false), "
     "(7, -5, '%s', 7, 3, true), (8, 0, 'xy', 8, 0, null), (9, 5, 'X', 8, 32767, true), (10, 2147483647, 'ñ', -7, -32768, false)" % (LONG, LONG, LONG), "write", False),
    ("select k from fvi where a = 5", "set", False),
    ("create index fvia on fvi (a)", "ddl", False),
    ("create index fvib on fvi (b)", "ddl", False),
    ("create index fvis on fvi (s)", "ddl", False),
    ("create index fvica on fvi (c, a)", "ddl", False),
    # (a partial index, named to be met before the whole one on the same column: it is not read, it has not every row)
    ("create index fvi0 on fvi (s) where f", "ddl", False),
    ("select k from fvi where a = 5", "set", True),
    ("select k, b from fvi where 5 = a", "set", True),
    ("select * from fvi where b = 'x'", "set", True),
    ("select * from fvi where b = ''", "set", True),
    ("select k from fvi where b = '%s-1'" % LONG, "set", True),
    ("select k from fvi where b = '%s'" % LONG, "set", True),
    ("select k from fvi where b = '%s-'" % LONG, "set", True),
    ("select k from fvi where b = 'ñ'", "set", True),
    ("select count(*), max(k), min(b) from fvi where a = 5", "set", True),
    ("select a, count(*) from fvi where c = 7 group by a", "set", True),
    ("select k from fvi where a = 5 and b = 'x'", "set", True),
    ("select k from fvi where a = 5 and (b = 'x' or c > 7)", "set", True),
    ("select k from fvi where a = 99", "set", True),
    ("select k from fvi where a = 2147483647", "set", True),
    ("select k from fvi where a = 3000000000", "set", True),
    ("select k from fvi where s = 3", "set", True),
    ("select k from fvi where s = 100000", "set", True),
    ("select k from fvi where a = 5 order by k desc limit 2", "order", True),
    ("select distinct b from fvi where a = 5", "set", True),
    (P("select k from fvi where a = $1", "5"), "set", True),
    (P("select k from fvi where b = $1 and a = $2", "x", "5"), "set", True),
    # not by an index: no constant, a null, the key bounds the scan, an OR, what can raise, a range, a partial index's column, an expression, a type that is not the column's (and, further down, a join)
    ("select k from fvi where a = c", "set", False),
    ("select k from fvi where a = null", "set", False),
    ("select k from fvi where a = 5 and k > 2", "set", False),
    ("select k from fvi where a = 5 or b = 'x'", "set", False),
    ("select k from fvi where a = 5 and 10 / (k - 3) > 0", "set", False),
    ("select k from fvi where a > 5", "set", False),
    ("select k from fvi where f = true", "set", False),
    ("select k from fvi where a + 0 = 5", "set", False),
    ("select k from fvi where not (a = 5)", "set", False),
    ("select k from fvi where b = 5", "set", False),
    ("select k from fvi where a = '5'", "set", True),
    ("select k from fvi where a = ' 5 '", "set", True),
    (P("select k from fvi where s = $1", "3"), "set", True),
    (P("select count(*) from fvi where a = $1", "5"), "set", True),          # an aggregate, the parameter cast as an integer (6ez)
    (P("select k from fvi where a = $1 and f = 't'", "5"), "set", True),     # in doubt (a string read as the column's type): no cast written, and the parameter is still a constant to read by
    (P("select k from fvi where a = $1 and k > $2", "5", "2"), "set", False),
    (P("select k from fvi where a = $1", None), "set", False),
    ("select k from fvi where b = null", "set", False),
    (P("select k from fvi where b = $1", None), "set", False),
    # a negative number as it is written is a constant; a minus over anything else is not (it can overflow, and an error of the WHERE has to be found on every row: 6g)
    ("select k from fvi where a = -5", "set", True),
    ("select k from fvi where s = -32768", "set", True),
    ("select k from fvi where -7 = c", "set", True),
    ("select k from fvi where a = -2147483649", "set", True),
    ("select k from fvi where a = - -5", "set", False),
    ("select k from fvi where a = -s", "set", False),
    ("select k from fvi where a = -5 and c = -(-7)", "set", False),
    # after writes: a value changed, a row removed, a key moved, a transaction rolled back and one kept
    ("update fvi set a = 6 where k = 1", "write", False),
    ("select k from fvi where a = 5", "set", True),
    ("select k from fvi where a = 6", "set", True),
    ("update fvi set c = c + 1, b = b || '!' where a = 5", "write", True),
    ("select k, c from fvi where b = 'x!'", "set", True),
    ("select k from fvi where b = 'x'", "set", True),
    ("select k from fvi where c = 8", "set", True),
    ("delete from fvi where k = 2", "write", False),
    ("delete from fvi where a = 6", "write", True),
    ("select k from fvi where a = 5", "set", True),
    ("select k from fvi where a = 6", "set", True),
    ("update fvi set k = k + 100 where k = 3", "write", False),
    ("select k from fvi where a = 5", "set", True),
    ("begin", "ddl", False),
    ("insert into fvi values (20, 5, 'new', 1, 1, true), (21, 5, 'x', 1, 1, true)", "write", False),
    ("select k from fvi where a = 5", "set", True),
    ("select k from fvi where b = 'new'", "set", True),
    ("rollback", "ddl", False),
    ("select k from fvi where a = 5", "set", True),
    ("select k from fvi where b = 'new'", "set", True),
    ("begin", "ddl", False),
    ("insert into fvi values (22, 5, 'kept', 1, 1, true)", "write", False),
    ("commit", "ddl", False),
    ("select k from fvi where b = 'kept'", "set", True),
    ("insert into fvi values (23, 5, 'r', 1, 1, true) returning k, a", "write", False),
    # an index dropped is not read; made again it is
    ("drop index fvia", "ddl", False),
    ("select k from fvi where a = 5", "set", False),
    ("create index fvia on fvi (a)", "ddl", False),
    ("select k from fvi where a = 5", "set", True),
    # a key of two columns, one a text
    ("create table fvj (g text, h integer, v text, primary key (g, h))", "ddl", False),
    ("insert into fvj values ('a', 1, 'p'), ('a', 2, 'q'), ('', 1, 'p'), ('b', -1, null), ('ab', 1, 'p')", "write", False),
    ("create index fvjv on fvj (v)", "ddl", False),
    ("select * from fvj where v = 'p'", "set", True),
    ("select * from fvj where v = 'q' and g = 'a'", "set", False),     # the key's first column is fixed: read by the key (6cu), as a key of one column is (6bo)
    ("select fvi.k, fvj.g from fvi join fvj on fvj.h = fvi.k where fvi.a = 5", "set", False),
    ("update fvj set h = h + 10 where g = 'a'", "write", False),
    ("select * from fvj where v = 'p'", "set", True),
    ("alter table fvj rename to fvk", "ddl", False),
    ("select * from fvk where v = 'p'", "set", True),
    # more rows of one value than a leaf of the tree has entries
    ("create table fvl (k integer primary key, a integer)", "ddl", False),
    ("create index fvla on fvl (a)", "ddl", False),
    ("insert into fvl values " + ", ".join("(%d, %d)" % (i, i % 3) for i in range(1200)), "write", False),
    ("select k from fvl where a = 1", "set", True),
    # a range of an indexed column (slice 4): by the index when the range is at most a quarter of it, by the table when it is more
    ("create table fvr (k integer primary key, a integer, b text, c text, f boolean)", "ddl", False),
    ("insert into fvr values " + ", ".join("(%d, %d, 'v%03d', '%s%03d', %s)" % (i, i, i % 50, LONG, i, "true" if i % 2 else "false") for i in range(400)), "write", False),
    ("insert into fvr values " + ", ".join("(%d, null, null, null, null)" % i for i in range(400, 410)), "write", False),
    ("create index fvra on fvr (a)", "ddl", False),
    ("create index fvrb on fvr (b)", "ddl", False),
    ("create index fvrc on fvr (c)", "ddl", False),
    ("create index fvr0 on fvr (k) where f", "ddl", False),
    ("select k from fvr where a >= 10 and a < 20", "set", True),
    ("select k from fvr where a > 10 and a < 12", "set", True),
    ("select k from fvr where a > 390", "set", True),
    ("select k from fvr where a < 5", "set", True),
    ("select k from fvr where 395 <= a", "set", True),
    ("select k from fvr where 3 > a", "set", True),
    ("select k from fvr where a between 100 and 110", "set", True),
    ("select count(*), min(a), max(b) from fvr where a between 100 and 110", "set", True),
    ("select k from fvr where a > -5 and a < 5", "set", True),
    ("select k from fvr where a > 1000", "set", True),
    ("select k from fvr where a < 20 and a > 30", "set", True),
    ("select k from fvr where a >= 20 and a <= 20", "set", True),
    ("select k from fvr where a > 3000000000", "set", True),
    ("select k from fvr where b >= 'v010' and b <= 'v011'", "set", True),
    ("select k from fvr where b > 'v048'", "set", True),
    ("select k from fvr where b < 'v001'", "set", True),
    (P("select k from fvr where a >= $1 and a < $2", "50", "60"), "set", True),
    ("select k from fvr where a >= 0 and a < 100", "set", True),
    # (with no lower bound the read begins after the nulls, and they are counted with the rest of the index)
    ("select k from fvr where a < 100", "set", True),
    # an equality is taken before a range
    ("select k from fvr where b > 'v000' and a = 5", "set", True),
    ("select k from fvr where a > 1 and b = 'v005'", "set", True),
    # more than a quarter: the table
    ("select k from fvr where a >= 0 and a < 104", "set", False),
    ("select k from fvr where a < 119", "set", False),
    ("select k from fvr where a > 100", "set", False),
    ("select k from fvr where a >= 0", "set", False),
    ("select k from fvr where a < 300", "set", False),
    ("select k from fvr where b >= 'v010'", "set", False),
    # (the first index with a bound is the one asked about, and its range is too much of it)
    ("select k from fvr where b > 'v01' and b < 'v02' and a < 300", "set", False),
    # texts that begin alike are all one entry's value: the range is all of them, and the table is read
    ("select k from fvr where c >= '%s010' and c <= '%s012'" % (LONG, LONG), "set", False),
    # not by an index: the key bounds the scan, an OR, what can raise, a column on both sides, the past is elsewhere
    ("select k from fvr where a > 390 and k > 5", "set", False),
    ("select k from fvr where a > 390 or a < 3", "set", False),
    ("select k from fvr where a > 390 and 10 / (k - 395) > 0", "set", False),
    ("select k from fvr where a > k + 390", "set", False),
    ("select k from fvr where a <> 5 and a is not null and k < 0", "set", False),
    # ORDER BY an indexed integer column with a LIMIT and no WHERE (slice 4, second part): the first rows of the index, forwards or backwards.
    # (the ten nulls tie: where they are at the edge of the limit the answer is held by its number of rows, as PostgreSQL's choice among them is its own)
    ("select k, a from fvr order by a limit 5", "order", True),
    ("select k, a from fvr order by a asc limit 3 offset 7", "order", True),
    ("select k, a from fvr order by a desc limit 5 offset 12", "order", True),
    ("select a, k from fvr order by a desc limit 30 offset 10", "order", True),
    ("select k from fvr order by a desc limit 4", "count", True),
    ("select k, a from fvr order by a limit 3 offset 398", "count", True),
    ("select k, a from fvr order by a limit 1024", "set", True),
    ("select k, a from fvr order by a desc limit 1024", "set", True),
    ("select a from fvr order by a limit 0", "set", True),
    ("select a is null, k, 7 from fvr order by a limit 2", "order", True),
    (P("select k, a from fvr order by a limit $1", "3"), "order", True),
    (P("select k, a from fvr order by a desc limit $1 offset $2", "3", "10"), "order", True),
    # not by an index: more rows than are read one by one, no limit, a text, two items, an expression, DISTINCT, a WHERE, a partial index, an item that can raise
    ("select k, a from fvr order by a limit 1025", "set", False),
    ("select k, a from fvr order by a", "set", False),
    ("select k, b from fvr order by b limit 3", "count", False),
    ("select k from fvr order by a, k limit 3", "order", False),
    ("select k from fvr order by a + 0 limit 3", "order", False),
    ("select distinct a from fvr order by a limit 3", "order", False),
    ("select k from fvr where k > 3 order by a limit 3", "order", False),
    ("select k from fvr where f order by a limit 3", "order", False),
    ("select k from fvr order by k limit 3", "order", False),
    ("select 10 / (k - 500), a from fvr order by a limit 2", "order", False),
    # (`||` raises nothing since 6dp 3, so an item of it is as quiet as a column, and the rows are read by the index: True, False before)
    ("select b || 'x', a from fvr order by a limit 2", "order", True),
    # UPDATE and DELETE find their rows as a SELECT does: by a value, by a small range, and by the table when the range is wide or the key bounds the scan
    ("update fvr set b = b || '+' where a = 77", "write", True),
    ("update fvr set a = a + 5000 where a >= 200 and a < 210", "write", True),
    ("update fvr set a = a - 5000 where a >= 5200", "write", True),
    ("update fvr set c = 'same' where b = 'v010'", "write", True),
    (P("update fvr set c = $1 where a = $2", "by a parameter", "78"), "write", True),
    ("update fvr set a = a where a > 100", "write", False),
    ("update fvr set f = not f where k = 77 and a = 77", "write", False),
    ("update fvr set b = 'x' where a = 77 or a = 78", "write", False),
    ("update fvr set k = k + 1000 where a = 79", "write", True),
    ("update fvr set k = k - 1000 where a = 79 returning k, a", "write", True),
    ("delete from fvr where a = 80", "write", True),
    ("delete from fvr where a >= 81 and a <= 83 returning k", "write", True),
    ("delete from fvr where b = 'v010' and a > 300", "write", True),
    ("delete from fvr where a < 300 and c = 'nothing'", "write", True),
    ("delete from fvr where a < 300 and f is null", "write", False),
    ("insert into fvr values (80, 80, 'v030', 'back', true), (81, 81, 'v031', 'back', false), (82, 82, 'v032', 'back', true), (83, 83, 'v033', 'back', false)", "write", False),
    ("begin", "ddl", False),
    ("delete from fvr where a = 84", "write", True),
    ("update fvr set a = 84 where a = 85", "write", True),
    ("select k from fvr where a = 84", "set", True),
    ("rollback", "ddl", False),
    ("select k, a from fvr where a >= 84 and a <= 85", "set", True),
    ("select count(*), sum(a) from fvr", "set", False),
    # after writes
    ("update fvr set a = a + 1000 where k < 5", "write", False),
    ("delete from fvr where k = 398", "write", False),
    ("select k from fvr where a < 8", "set", True),
    ("select k from fvr where a > 395", "set", True),
    ("select k, a from fvr where a >= 1000 and a <= 1002", "set", True),
    ("select k, a from fvr order by a desc limit 12 offset 10", "order", True),
    ("select k, a from fvr order by a limit 6", "order", True),
    ("begin", "ddl", False),
    ("insert into fvr values (500, -1, 'new', 'new', true), (501, 5000, 'new', 'new', true)", "write", False),
    ("select k, a from fvr order by a limit 2", "order", True),
    ("select k, a from fvr order by a desc limit 2 offset 10", "order", True),
    ("rollback", "ddl", False),
    ("select k, a from fvr order by a limit 2", "order", True),
    # an index on a time (6bp): a value, a small range, the first and the last rows
    ("create table fvt (k integer primary key, at timestamptz, d timestamp)", "ddl", False),
    ("insert into fvt values " + ", ".join("(%d, '2026-01-%02d %02d:00:00+00', '2025-%02d-01 00:00:00')" % (i, 1 + i % 28, i % 24, 1 + i % 12) for i in range(60)), "write", False),
    ("insert into fvt values (60, null, null), (61, null, '2025-03-01')", "write", False),
    ("create index fvtat on fvt (at)", "ddl", False),
    ("create index fvtd on fvt (d)", "ddl", False),
    ("select k from fvt where at = '2026-01-05 04:00:00+00'", "set", True),
    ("select k from fvt where at = '2026-01-05 06:00:00+02'", "set", True),
    ("select k from fvt where d = '2025-03-01'", "set", True),
    (P("select k from fvt where at = $1", "2026-01-07T06:00:00Z"), "set", True),
    ("select k from fvt where at >= '2026-01-10' and at < '2026-01-12'", "set", True),
    ("select k from fvt where at > '2026-01-27 12:00:00+00'", "set", True),
    ("select k from fvt where at > '2026-01-05'", "set", False),
    ("select k, at from fvt order by at limit 3", "order", True),
    ("select k from fvt order by at desc limit 3", "count", True),
    ("select k, at from fvt order by at desc limit 3 offset 2", "order", True),
    ("truncate fvi", "ddl", False),
    ("select k from fvi where a = 5", "set", True),
    ("insert into fvi values (1, 5, 'x', 7, 3, true)", "write", False),
    ("select k from fvi where a = 5", "set", True),
]


# Unique indexes (docs/m3-engine.md 6bo, slice 3): every statement is answered, and as PostgreSQL answers it.
UNIQFIXED = [
    ("create table fua (k integer primary key, u integer, s text, f boolean, a integer, b integer, c integer)", "ddl"),
    ("insert into fua values (1, 1, 'a', true, 1, 1, 1), (2, 2, 'b', true, 1, 2, 2), (3, null, 'c', false, 2, 1, 2), (4, null, '%s-1', true, null, 1, 3), (5, 5, '%s-2', false, null, 1, 3)" % (LONG, LONG), "write"),
    # an index over rows that are not unique is not made, and its name stays free
    ("create unique index fuax on fua (a)", "ddl"),
    ("create index fuax on fua (a)", "ddl"),
    ("create unique index fuau on fua (u)", "ddl"),
    ("create unique index fuas on fua (s)", "ddl"),
    ("create unique index fuaab on fua (a, b)", "ddl"),
    ("create unique index fuac on fua (c) where f", "ddl"),
    # insert: a value that is held, in each index; a null is equal to nothing; a text that differs after what an entry keeps of it
    ("insert into fua values (10, 2, 'n1', false, 9, 9, 9)", "write"),
    ("insert into fua values (10, 9, 'b', false, 9, 9, 9)", "write"),
    ("insert into fua values (10, 9, '%s-1', false, 9, 9, 9)" % LONG, "write"),
    ("insert into fua values (10, 9, '%s-3', false, 9, 9, 9)" % LONG, "write"),
    ("insert into fua values (11, null, null, null, 9, null, null)", "write"),
    ("insert into fua values (12, null, null, null, 9, null, null)", "write"),
    ("insert into fua values (13, 13, 'n13', false, 1, 2, 9)", "write"),
    ("insert into fua values (13, 13, 'n13', false, null, 2, 9)", "write"),
    # a partial one holds only the rows its condition is true for
    ("insert into fua values (14, 14, 'n14', false, 14, 14, 1)", "write"),
    ("insert into fua values (15, 15, 'n15', true, 15, 15, 1)", "write"),
    ("insert into fua values (15, 15, 'n15', null, 15, 15, 1)", "write"),
    # two rows of one statement
    ("insert into fua values (16, 16, 'n16', false, 16, 16, 16), (17, 16, 'n17', false, 17, 17, 17)", "write"),
    ("insert into fua values (16, 16, 'n16', false, 16, 16, 16), (17, 17, 'n16', false, 17, 17, 17)", "write"),
    ("insert into fua values (16, 16, 'n16', false, 16, 16, 16), (17, 17, 'n17', false, 17, 17, 17)", "write"),
    # ON CONFLICT DO NOTHING leaves the row out, whichever index it is
    ("insert into fua values (18, 16, 'n18', false, 18, 18, 18) on conflict do nothing", "write"),
    ("insert into fua values (18, 18, 'n18', false, 18, 18, 18), (19, 18, 'n19', false, 19, 19, 19), (20, 20, 'n18', false, 20, 20, 20), (21, 21, 'n21', false, 21, 21, 21) on conflict do nothing returning k", "write"),
    ("select * from fua order by k", "order"),
    # a read by a unique index
    ("select k from fua where u = 16", "set"),
    ("select k from fua where s = '%s-3'" % LONG, "set"),
    # update: a value a row that stays holds; one two rows take; one a row keeps; and what conflicts with nothing
    ("update fua set u = 2 where k = 1", "write"),
    ("update fua set u = 5 where k = 1", "write"),
    # (texts that begin alike: their entries are the same bytes, and they are not the same value)
    ("update fua set s = '%s-2' where k = 4" % LONG, "write"),
    ("update fua set s = '%s-1' where k = 10" % LONG, "write"),
    ("update fua set s = '%s-5' where k = 10" % LONG, "write"),
    ("update fua set s = '%s-3' where k = 10" % LONG, "write"),
    ("update fua set u = 5 where k < 3", "write"),
    ("update fua set u = 100 where k < 3", "write"),
    ("update fua set u = 2 where k < 3", "write"),
    ("update fua set u = 100 where k = 1", "write"),
    ("update fua set u = 101 where k = 1 or k = 3", "write"),
    ("update fua set u = u + 1000", "write"),
    ("update fua set u = u - 1000, s = s || '!' where u > 1001", "write"),
    ("update fua set s = 'c' where k = 1", "write"),
    ("update fua set s = '%s-2' where k = 4" % LONG, "write"),
    ("update fua set s = '%s-4' where k = 4" % LONG, "write"),
    ("update fua set a = 1, b = 2 where k = 3", "write"),
    ("update fua set a = 2, b = 2 where k = 3", "write"),
    ("update fua set b = null where a = 1", "write"),
    ("update fua set f = true where k = 5", "write"),
    ("update fua set f = true where k = 3", "write"),
    ("update fua set c = 1 where k = 14", "write"),
    ("update fua set u = null", "write"),
    ("update fua set u = k", "write"),
    ("update fua set u = 1 where k = 1", "write"),
    ("select * from fua order by k", "order"),
    # a row that takes another key keeps its values in the unique indexes: it is moved, and its entries with it
    ("update fua set k = k + 200 where k = 1", "write"),
    ("select k from fua where u = 1", "set"),
    ("insert into fua values (1, 1, 'again', false, 77, 77, 77)", "write"),
    ("update fua set k = k - 200, c = c where k > 200", "write"),
    ("update fua set k = k + 1000", "write"),
    ("update fua set k = k - 1000, s = s where k > 1000", "write"),
    ("update fua set k = 2 where k = 1", "write"),
    ("select * from fua order by k", "order"),
    # a delete frees the value; a rollback frees what the transaction took
    ("delete from fua where k = 2", "write"),
    ("insert into fua values (30, 2, 'n30', false, 30, 30, 30)", "write"),
    ("begin", "ddl"),
    ("insert into fua values (31, 31, 'n31', false, 31, 31, 31)", "write"),
    ("insert into fua values (32, 31, 'n32', false, 32, 32, 32)", "write"),
    ("rollback", "ddl"),
    ("insert into fua values (32, 31, 'n31', false, 32, 32, 32)", "write"),
    ("begin", "ddl"),
    ("delete from fua where k = 32", "write"),
    ("insert into fua values (33, 31, 'n31', false, 33, 33, 33)", "write"),
    ("commit", "ddl"),
    # the index dropped, the value may be taken twice; and then no unique index can be made
    ("drop index fuau", "ddl"),
    ("insert into fua values (34, 31, 'n34', false, 34, 34, 34)", "write"),
    ("create unique index fuau on fua (u)", "ddl"),
    ("truncate fua", "ddl"),
    ("insert into fua values (1, 1, 'a', true, 1, 1, 1)", "write"),
    ("insert into fua values (2, 1, 'b', true, 1, 2, 2)", "write"),
    ("insert into fua values (2, 2, 'a', true, 1, 2, 2)", "write"),
    ("select * from fua order by k", "order"),
    # `unique` on a column of CREATE TABLE: an index of the constraint's name, made with the table
    ("create table fub (k integer primary key, u integer unique, s text not null unique, n integer unique default 7)", "ddl"),
    ("insert into fub values (1, 1, 'a', 1), (2, null, 'b', null)", "write"),
    ("insert into fub values (3, 1, 'c', 3)", "write"),
    ("insert into fub values (3, 3, 'a', 3)", "write"),
    ("insert into fub values (3, 3, 'c', 1)", "write"),
    ("insert into fub (k, s) values (3, 'c')", "write"),
    ("insert into fub (k, s) values (4, 'd')", "write"),
    ("insert into fub values (5, null, 'e', null), (6, 6, 'e', 6) on conflict do nothing", "write"),
    ("update fub set u = 1 where k = 2", "write"),
    ("update fub set u = 2 where k = 2", "write"),
    ("select k from fub where u = 2", "set"),
    ("select * from fub order by k", "order"),
    # the constraint's name is taken, as an index's is; and free again when the table is dropped
    ("create index fub_u_key on fub (n)", "ddl"),
    ("create table fub_s_key (k integer primary key)", "ddl"),
    ("create sequence fub_n_key", "ddl"),
    ("drop table fub", "ddl"),
    ("create index fub_u_key on fua (n)", "ddl"),
    ("create table fub (k integer primary key unique, u bigint unique)", "ddl"),
    ("insert into fub values (1, 1), (2, 1)", "write"),
    ("insert into fub values (1, 1), (2, 2)", "write"),
    ("alter table fub rename to fubr", "ddl"),
    ("insert into fubr values (3, 2)", "write"),
    ("select * from fubr order by k", "order"),
    # UNIQUE (column, ...) as a constraint of the table: of two columns, of one, beside a column's own
    ("create table fuh (k integer primary key, a integer, b text, c integer unique, unique (a, b), unique (b))", "ddl"),
    ("insert into fuh values (1, 1, 'x', 1), (2, 1, 'y', 2), (3, null, 'z', 3)", "write"),
    ("insert into fuh values (4, 1, 'w', 1)", "write"),
    ("insert into fuh values (4, 1, 'y', 4)", "write"),
    ("insert into fuh values (4, 2, 'x', 4)", "write"),
    ("insert into fuh values (4, null, 'z', 4)", "write"),
    ("insert into fuh values (4, null, null, 4), (5, null, null, 5)", "write"),
    ("update fuh set a = 1, b = 'x' where k = 2", "write"),
    ("update fuh set a = 2 where k = 2", "write"),
    ("create index fuh_a_b_key on fuh (a)", "ddl"),
    ("create index fuh_b_key on fuh (a)", "ddl"),
    ("select * from fuh order by k", "order"),
    # a column of the list that the table has not; the lists after the key, and one over the key's column
    ("create table fui (a integer, b integer, unique (a, nope), primary key (b))", "ddl"),
    ("create table fui (a integer, b integer, primary key (b), unique (a), unique (b, a))", "ddl"),
    ("insert into fui values (1, 1), (1, 2)", "write"),
    ("insert into fui values (1, 1), (2, 2)", "write"),
    ("select * from fui order by b", "order"),
]


# Times (docs/m3-engine.md 6bp, slice 1): every statement is answered, and as PostgreSQL answers it in a session whose zone is UTC.
TIMEFIXED = [
    ("create table ft1 (k integer primary key, at timestamptz not null, d timestamp, n text, e timestamptz default '2020-01-01 00:00:00+00')", "ddl"),
    ("insert into ft1 values (1, '2026-11-27 10:00:00+02', '2026-11-27 10:00:00.5', 'a'), (2, '2025-01-01T00:00:00Z', null, 'b'), (3, '2026-11-27 08:00:00', '1999-12-31 23:59:59', 'c')", "write"),
    ("insert into ft1 (k, at, d) values (4, '2026-11-27 10:00:00.123456-03:30', '2026-11-27 10:00:00+05'), (5, ' 2000-02-29 12:30 ', '0001-01-01'), (6, '9999-12-31 23:59:59.999999', '9999-12-31T23:59:59')", "write"),
    ("insert into ft1 (k, at, d, e) values (7, '2026-01-01 00:00:00 +00', '2026-01-01 00:00:00.100000', null), (8, '2026-01-01 00:00:00-0030', '2026-01-01', '2026-01-01 00:00:00z')", "write"),
    ("select * from ft1 order by k", "order"),
    # a text of the form with a field no date has is an error; a null where none is taken; a time where a text is wanted and the other way
    ("insert into ft1 (k, at) values (9, '2026-13-01')", "write"),
    ("insert into ft1 (k, at) values (9, '2026-02-30 10:00:00')", "write"),
    ("insert into ft1 (k, at) values (9, '2025-02-29')", "write"),
    ("insert into ft1 (k, at) values (9, '2026-01-01 25:00:00')", "write"),
    ("insert into ft1 (k, at) values (9, '2026-01-01 10:61:00')", "write"),
    ("insert into ft1 (k, at) values (9, '2026-00-01')", "write"),
    ("insert into ft1 (k, at) values (9, null)", "write"),
    ("insert into ft1 (k, at) values (9, 5)", "write"),
    ("insert into ft1 (k, at) values (9, true)", "write"),
    ("insert into ft1 (k, at, n) values (9, '2024-02-29', '2024-02-29')", "write"),
    ("update ft1 set n = at where k = 9", "write"),
    ("update ft1 set at = n where k = 9", "write"),
    ("update ft1 set d = at, e = d where k = 1", "write"),
    ("select k, d, e from ft1 where k = 1", "order"),
    # compared: with a text, the text first, one type with the other, each operator
    ("select k from ft1 where at = '2026-11-27 08:00:00+00'", "set"),
    ("select k from ft1 where '2026-11-27 10:00:00+02' = at", "set"),
    ("select k from ft1 where at <> '2026-11-27 08:00:00'", "set"),
    ("select k from ft1 where at > '2026-01-01' and at <= '2026-11-27 08:00:00'", "set"),
    ("select k from ft1 where d < '2000-01-01'", "set"),
    ("select k from ft1 where d >= '2026-11-27 10:00:00.5'", "set"),
    ("select k from ft1 where at between '2025-01-01' and '2026-06-01'", "set"),
    ("select k from ft1 where at in ('2025-01-01', '2000-02-29 12:30:00+00', '1990-01-01')", "set"),
    ("select k from ft1 where d is null", "set"),
    ("select k from ft1 where at = d", "set"),
    ("select k from ft1 where d < at", "set"),
    ("select k from ft1 where e is not null and e < at", "set"),
    ("select k from ft1 where at = 5", "set"),
    ("select k from ft1 where at = n", "set"),
    ("select k from ft1 where at = true", "set"),
    (P("select k from ft1 where at = $1", "2025-01-01 00:00:00+00"), "set"),
    (P("select k from ft1 where d > $1 and at < $2", "2000-01-01", "2026-06-01T00:00:00Z"), "set"),
    (P("insert into ft1 (k, at, d) values ($1, $2, $3)", "10", "2026-05-05 05:05:05+05", "2026-05-05 05:05:05"), "write"),
    # ordered, grouped, the least and the greatest
    ("select k, at from ft1 order by at, k", "order"),
    ("select k, d from ft1 order by d desc, k", "order"),
    ("select min(at), max(at), min(d), max(d), count(d), count(*) from ft1", "set"),
    ("select at, count(*) from ft1 group by at", "set"),
    ("select distinct d from ft1", "set"),
    ("select sum(at) from ft1", "set"),
    # cast: between the two, from a text, to a text
    ("select k, cast(at as text), cast(d as text), cast(at as timestamp), cast(d as timestamptz) from ft1 order by k", "order"),
    ("select cast('2026-01-02 03:04:05.6' as timestamp), cast('2026-01-02 03:04:05+01' as timestamptz), cast('2026-01-02 03:04:05+01' as timestamp) from ft1 where k = 1", "set"),
    ("select k, cast(n as timestamp) from ft1 where k = 9", "set"),
    ("select k from ft1 where cast(at as text) = '2025-01-01 00:00:00+00'", "set"),
    ("select cast(at as integer) from ft1", "set"),
    ("select cast(k as timestamp) from ft1", "set"),
    # a choice among times
    ("select k, coalesce(d, '2000-01-01') from ft1 order by k", "order"),
    ("select k, case when d is null then '1970-01-01' else d end from ft1 order by k", "order"),
    ("select k, greatest(at, e), least(at, e) from ft1 order by k", "order"),
    ("select k, coalesce(d, n) from ft1", "set"),
    # a time is a key, alone and with another column
    ("create table ft2 (t timestamp primary key, v integer)", "ddl"),
    ("insert into ft2 values ('2026-01-01 00:00:00', 1), ('2025-06-01', 2), ('1999-01-01 12:00:00', 3)", "write"),
    ("insert into ft2 values ('2025-06-01 00:00:00.000', 4)", "write"),
    ("insert into ft2 values (null, 4)", "write"),
    ("select * from ft2 where t = '2025-06-01'", "set"),
    ("select * from ft2 where t > '2000-01-01' and t < '2026-01-01'", "set"),
    ("select * from ft2 order by t", "order"),
    ("update ft2 set v = v + 1 where t = '1999-01-01 12:00:00'", "write"),
    ("update ft2 set t = '2030-01-01' where v = 1", "write"),
    ("delete from ft2 where t < '2000-01-01'", "write"),
    ("select * from ft2 order by t desc", "order"),
    ("create table ft3 (m timestamptz, k integer, v text, primary key (m, k))", "ddl"),
    ("insert into ft3 values ('2026-01-01 00:00:00+00', 1, 'a'), ('2026-01-01 01:00:00+01', 2, 'b'), ('2025-12-31 23:00:00-01', 3, 'c'), ('2026-01-02', 1, 'd')", "write"),
    ("insert into ft3 values ('2026-01-01 02:00:00+02', 1, 'dup')", "write"),
    ("select * from ft3 order by m, k", "order"),
    # an index on a time, a unique one, and what is read by them
    ("create index ft1at on ft1 (at)", "ddl"),
    ("create unique index ft1d on ft1 (d)", "ddl"),
    ("select k from ft1 where at = '2025-01-01 00:00:00+00'", "set"),
    ("select k from ft1 where at >= '2025-01-01' and at < '2025-01-02'", "set"),
    ("select k, at from ft1 order by at limit 2", "order"),
    ("select k, at from ft1 order by at desc limit 2", "order"),
    ("insert into ft1 (k, at, d) values (11, '2026-01-01', '1999-12-31 23:59:59')", "write"),
    ("insert into ft1 (k, at, d) values (11, '2026-01-01', '1999-12-31 23:59:59.000001')", "write"),
    ("delete from ft1 where at < '2001-01-01'", "write"),
    ("select * from ft1 order by k", "order"),
]


# Intervals, `at time zone` and `to_char` (docs/m3-engine.md 6di), held to PostgreSQL in UTC and none refused: each literal form and unit, the errors of a text
# that is no interval (from a column: a constant's error is refused, as 6bp's are), each arithmetic pair, a month's end, each comparison, each spelling of UTC,
# and every pattern of `to_char` on times of several kinds.
IVALS = ["1 microsecond", "2 microseconds", "3 us", "4 usec", "5 usecs", "6 usecond", "7 useconds", "1 millisecond", "2 milliseconds", "3 ms", "4 msec", "5 msecs",
         "6 msecond", "7 mseconds", "1 second", "2 seconds", "3 sec", "4 secs", "5 s", "1 minute", "2 minutes", "3 min", "4 mins", "5 m", "1 hour", "2 hours", "3 hr",
         "4 hrs", "5 h", "1 day", "2 days", "3 d", "1 week", "2 weeks", "3 w", "1 month", "2 months", "3 mon", "4 mons", "1 year", "2 years", "3 yr", "4 yrs", "5 y",
         "1 DAY", "1 Days", "1day", "  1 day  ", "01:02", "01:02:03", "01:02:03.5", "-01:02", "+01:02:03.000001", "100:00:00", "1:2", "00:00:60", "1 day -1:00",
         "1 day ago", "1 day 2 hours ago", "-1 day ago", "0 days", "-0 days", "1.5 seconds", "-1.5 seconds", "0.000001 s", "1.000 s 1 ms", "1 year -1 mon",
         "-1 mon +1 day -00:00:01", "1 year 2 mons 3 days 04:05:06.789", "2 weeks 1 d", "1 s 1 ms 1 us", "2147483647 days", "-2147483648 days", "178956970 years",
         "-178956970 years -8 mons", "9223372036854775807 microseconds", "-9223372036854775808 microseconds", "2562047788 hours", "1 mon 1 day 01:00", "25 hours",
         "-24 hours", "1 hour 2 minutes 3 seconds 4 milliseconds 5 microseconds", "3 days 1 week", "13 months", "-13 months", "+1 day", "1 day +2 hours", "01:02 1 day"]
# texts of a column, each the only row its statement reads: PostgreSQL's errors
IBAD = ["foo", "1 day 1 day", "2147483648 days", "25:61", "178956971 years", "", "-2147483648 days ago", "1 hour 01:00", "1 day foo", "9223372036854775808 us", "-25:61",
        "   ", "1 s 1.5 s", "1:60:00", "2562047789 hours", "1 week 1 week", "foo 99999999999 days", "1 year 2147483647 years", "1.5 s 1 ms"]
TOCHAR = ["YYYY", "YYY", "YY", "Y", "yyyy", "yyy", "yy", "y", "MM", "mm", "DD", "dd", "DDD", "ddd", "HH24", "hh24", "HH12", "hh12", "HH", "hh", "MI", "mi", "SS", "ss",
          "MS", "ms", "US", "us", "AM", "PM", "am", "pm", "A.M.", "P.M.", "a.m.", "p.m.", "Mon", "MON", "mon", "Month", "MONTH", "month", "Dy", "DY", "dy", "Day", "DAY",
          "day", "TZ", "tz", "OF", "of", "FMYYYY", "FMYYY", "FMYY", "FMY", "FMMM", "FMDD", "FMDDD", "FMHH24", "FMHH12", "FMHH", "FMMI", "FMSS", "FMMS", "FMUS",
          "FMMonth", "FMMONTH", "fmmonth", "FMDay", "FMDAY", "FMday", "FMOF", "FMTZ", "FMam", "YYYY-MM-DD HH24:MI:SS.US", "YYYYMMDD", 'YYYY-MM-DD"T"HH24:MI:SS',
          "HH12:MI am", "Mon DD, YYYY", "Day, DD Month YYYY", "Hh24 yYyy", "mOn", "Am aM", "FMFMYYYY", "FMxyz", "FM", "\\YYYY", "a\\b", '"a\\"b"', '\\"YYYY\\"',
          '"YYYY MM" YYYY', '"unterminated', "MONTHMonth", "ñ YYYY ñ", "HH24:MI:SS.MS", "DDD/YYYY", " . , - / : ; ", "xx", "YYYYYYYY", "MMMM", "HH24HH12", "S", "M",
          "Fm", "fM", "f", "PMam", "A.M", "ddMM", "Today", "TODAY", "MIMS", "USMS", "  "]
ITIMES = ["2024-01-31 00:00:00", "2023-01-31 12:00:00", "2024-02-29 12:34:56.789", "0005-12-31 23:59:59", "9999-12-31 00:00:00", "2026-11-27 12:00:00",
          "0999-06-15 06:07:08.000001", "2000-01-01 00:00:00", "2023-03-31 23:59:59.999999", "1999-12-31 13:00:00"]
INTFIXED = [
    ("create table tiv (k integer primary key, t timestamp, z timestamptz, n text, i integer, b bigint, f text)", "ddl"),
    ("insert into tiv values " + ", ".join("(%d, '%s', '%s+00', %s, %s, %s, %s)" % (j + 1, ITIMES[j], ITIMES[(j + 3) % len(ITIMES)],
                                                                             q(["1 day 02:00:00", "-1 mons +1 day -00:00:01", "1 year 2 mons 3 days 04:05:06.789", "00:10:00", "", "100:00:00", "-3 days",
                                                                                "1 mon", "2 hours ago", "-1 days +02:00:00"][j]) if j != 4 else "null",
                                                                             [3, -2, 0, 1000000, "null", 7, 1, -1, 2, 6][j], [9007199254740993, -5, 0, 2, "null", 1, 3, 4, 100, -1][j],
                                                                             q(["YYYY-MM-DD", "utc", "HH12:MI am", "Etc/GMT", "", "Month", "Z", "FMDD", "gmt", "Dy"][j]))
                                       for j in range(10)), "write"),
    ("create table tiw (k integer primary key, n text)", "ddl"),
    ("insert into tiw values " + ", ".join("(%d, %s)" % (j + 1, q(x)) for j, x in enumerate(IBAD)), "write"),
] + [("select k, interval %s from tiv where k = 1" % q(x), "set") for x in IVALS] + [
    ("select k, %s::interval, cast(%s as interval) from tiv where k = 1" % (q(x), q(x)), "set") for x in IVALS[::7]] + [
    ("select k, n::interval from tiw where k = %d" % (j + 1), "set") for j in range(len(IBAD))] + [
    # an interval sent, its text written into a text column, and back; one that goes through a scalar subquery
    ("select k, n, n::interval, cast(n as interval)::text from tiv order by k", "order"),
    ("select k, n::interval, i, b from tiv where i > 0 order by k", "order"),
    ("update tiv set f = interval '1 day 02:00' + interval '3 mons' where k = 5", "write"),
    ("select k, f from tiv where k = 5", "set"),
    ("insert into tiw values (100, interval '-1 days +02:00:00')", "write"),
    ("select k, n, n::interval = interval '-1 days +02:00:00' from tiw where k = 100", "set"),
    ("delete from tiw where k = 100", "write"),
    ("select interval '1 day 02:00', '1 mon'::interval, cast('00:00:01' as interval)", "set"),
    # a time plus or minus an interval: the month by the calendar and its last day, then the days, then the time
    ("select k, t, t + interval '1 month', t - interval '1 month', t + interval '1 year', t - interval '1 year', interval '1 mon' + t from tiv where k <> 5 order by k", "order"),
    ("select k, z, z + interval '1 month', z - interval '1 month', z + interval '13 months', z - interval '25 months', interval '1 year' + z from tiv where k not in (2, 7) order by k", "order"),
    ("select k, t + interval '4 years', t - interval '4 years', t + interval '-1 mon', t - interval '-11 mons', t + interval '1 mon 1 day 01:00' from tiv where k in (1, 2, 3, 6, 9) order by k", "order"),
    ("select k, t + interval '1 day 2 hours', t - interval '36 hours', t + interval '1 day -24 hours', t + interval '0.000001 s', t - interval '1 mon -31 days' from tiv where k <> 5 order by k", "order"),
    ("select k, t + n::interval, z - n::interval, n::interval + t from tiv where k not in (2, 5) order by k", "order"),
    ("select k, t - interval '1 day', t + interval '1 day -24 hours' from tiv where k = 5", "set"),
    ("select k, z + interval '2 days ago', z at time zone 'utc' + interval '1 hour' from tiv order by k", "order"),
    # a difference of times: days and microseconds of one sign
    ("select k, t - '2024-01-01 06:00'::timestamp, '2024-01-01 06:00'::timestamp - t, z - '2000-01-01'::timestamptz, t - '2000-01-01'::timestamptz, '9999-12-31'::timestamptz - t, '0001-01-01'::timestamp - z from tiv order by k", "order"),
    ("select k, t - z, (t - z) + interval '1 day', - (t - z) from tiv order by k", "order"),
    # intervals together, negated, multiplied and divided
    ("select k, n::interval + interval '1 day', n::interval - interval '1 mon', - n::interval, n::interval - n::interval from tiv where k <> 5 order by k", "order"),
    ("select k, i * interval '1 hour', interval '1 mon 1 day 01:00' * i, i * n::interval from tiv where k in (1, 2, 3, 6, 7, 8, 9, 10) order by k", "order"),
    ("select k, b * interval '1 day', interval '1 minute' * b, i::smallint * interval '2 hours', i::bigint * interval '1 week' from tiv where k in (2, 3, 6, 7, 8, 9, 10) order by k", "order"),
    ("select k, interval '6 days 06:00' / i, interval '12 mons' / i from tiv where k in (1, 2, 7, 8, 9, 10) order by k", "order"),
    ("select k, n::interval / i from tiv where k = 7", "set"),
    ("select k, interval '6 days' / i from tiv where k = 3", "set"),
    # out of range: PostgreSQL's 22008, from a row
    ("select k, n::interval + interval '2147483647 days' from tiv where k = 1", "set"),
    ("select k, - (n::interval + interval '-2147483647 days') from tiv where k = 7", "set"),
    ("select k, i * interval '100000 years' from tiv where k = 4", "set"),
    ("select k, b * interval '1 day' from tiv where k = 1", "set"),
    ("select k, t + interval '300000 years' from tiv where k = 1", "set"),
    ("select k, t + interval '200000000 days' from tiv where k = 1", "set"),
    ("select k, t + interval '2562047788 hours' from tiv where k = 1", "set"),
    ("select k, t - interval '-178956970 years' from tiv where k = 1", "set"),
    ("select k, n::interval * 2147483647 from tiv where k = 8", "set"),
    ("select k, t - interval '45000000 hours' from tiv where k = 4", "set"),
    # compared: a month of 30 days, a day of 24 hours
    ("select k from tiv where n::interval > interval '1 day'", "set"),
    ("select k from tiv where n::interval <= interval '00:10' or n::interval is null", "set"),
    ("select k from tiv where n::interval between interval '-1 mon' and interval '1 mon'", "set"),
    ("select k from tiv where n::interval in (interval '30 days', interval '10 minutes', '1 day 02:00:00')", "set"),
    ("select k from tiv where n::interval <> '1 mon'", "set"),
    ("select k, n::interval < interval '1 year', n::interval >= '2 days' from tiv order by k", "order"),
    ("select interval '1 day' = interval '24 hours', interval '1 mon' = interval '30 days', interval '1 mon' > interval '29 days 23:59:59', interval '-1 day' < interval '-23 hours', interval '1 year' = interval '360 days', interval '2147483647 days' > interval '178956970 years'", "set"),
    ("select k, greatest(n::interval, interval '1 day'), least(n::interval, interval '1 day'), coalesce(n::interval, interval '0 s'), case when k > 3 then n::interval else interval '1 hour' end from tiv order by k", "order"),
    ("select k from tiv where t - interval '1 month' > '2023-12-31' and z - interval '1 day' < '2030-01-01'", "set"),
    ("select k from tiv where t - interval '1 day' >= '2023-01-30 12:00:00'", "set"),
    ("select k from tiv where z - t > interval '1 day'", "set"),
    ("select interval '1 day -21:00' < interval '20:00', interval '-1 day 21:00' > interval '-20:00', interval '1 mon -29 days -23:00' < interval '2:00' from tiw where k = 1", "set"),
    ("select k from tiv where n::interval in (select n::interval from tiv where k in (1, 3))", "set"),
    # `at time zone`, and `timezone`: a moment in UTC is a time of no zone, and the other way
    ("select k, z at time zone 'utc', t at time zone 'UTC', timezone('GMT', z), timezone('zulu', t), z at time zone 'Z', t at time zone 'uct', z at time zone 'etc/gmt', z at time zone 'Etc/UTC', t at time zone 'Zulu', z at time zone 'gMt' from tiv order by k", "order"),
    ("select k, z at time zone f from tiv where k in (2, 4, 7, 9)", "set"),
    ("select k, z at time zone null, timezone(null, t), (z at time zone 'utc') at time zone 'utc', - interval '1 day' + t at time zone 'utc' from tiv order by k", "order"),
    ("select k from tiv where z at time zone 'utc' = t", "set"),
    ("select k, z at time zone 'utc' + interval '1 hour', (t + interval '1 hour') at time zone 'utc' from tiv order by k", "order"),
    # to_char: a time and a moment, in UTC
    ("select k, to_char(t, f), to_char(z, f) from tiv order by k", "order"),
    ("select k, to_char(t, null), to_char(null::timestamp, 'YYYY'), to_char(t, ''), to_char(t, 'YYYY') is null from tiv where k = 1", "set"),
] + [("select k, to_char(t, %s), to_char(z, %s) from tiv order by k" % (q(x), q(x)), "order") for x in TOCHAR] + [
    (P("select k, to_char(t, $1) from tiv order by k", "YYYY-MM-DD HH24:MI:SS"), "order"),
    (P("select k, z at time zone $1 from tiv where k = 1", "UTC"), "set"),
    (P("select k, t + $1::interval from tiv where k = 1", "1 mon 2 days"), "set"),
    (P("select k from tiv where t > $1::timestamp - ($2::int * interval '1 minute')", "2024-02-29 12:40:00", "10"), "set"),
    # the operators there are not, and the casts: PostgreSQL's errors
    ("select t + t from tiv", "set"),
    ("select t * 2 from tiv", "set"),
    ("select z + 1 from tiv", "set"),
    ("select - t from tiv", "set"),
    ("select interval '1 day' + 1 from tiv", "set"),
    ("select n::interval * n::interval from tiv", "set"),
    ("select t < interval '1 day' from tiv", "set"),
    ("select interval '1 day'::integer from tiv", "set"),
    ("select cast(t as interval) from tiv", "set"),
    ("select 5::interval from tiv", "set"),
    ("insert into tiv (k, t) values (50, interval '1 day')", "write"),
    ("select case when k > 1 then interval '1 day' else t end from tiv", "set"),
    # a scalar subquery of an interval, bound back as one (docs/m3-engine.md 6dj, 4; refused by 6di)
    ("select k from tiv where n::interval = (select n::interval from tiv where k = 3)", "set"), ("select k, (select n::interval from tiv where k = 1) as x from tiw where k = 1", "set"),
    # (as a whole item whose item is a cast it was refused by 6cl's naming, as any such was; 6dm names it as the column cast)
    ("select k, (select n::interval from tiv where k = 1) from tiw where k = 1", "set"),
]
# What PostgreSQL answers and the engine refuses on purpose (docs/m3-engine.md 6di), each beside what PostgreSQL 16 says (None: an answer).
INTUNSUP = [
    ("select interval 'P1D' from tiv", None), ("select interval '1-2' from tiv", None), ("select interval '1' day from tiv", None), ("select '1'::interval day from tiv", None),
    ("select interval '1' from tiv", None), ("select interval '@ 1 day' from tiv", None), ("select interval '1 day,2 hours' from tiv", None), ("select interval '- 1 day' from tiv", None),
    ("select interval '1.5 days' from tiv", None), ("select interval '1.5 ms' from tiv", None), ("select interval '1 decade' from tiv", None), ("select interval '1 century' from tiv", None),
    ("select interval '1 millennium' from tiv", None), ("select interval '1 microsecondsxyz' from tiv", None), ("select interval '1 day ago 2 hours' from tiv", None),
    ("select interval '1:02.5' from tiv", None), ("select interval '1 01:00' from tiv", None), ("select interval '1 qtr' from tiv", "22007"), ("select interval '1 day hours' from tiv", None),
    ("select interval '01:02:03.1234567' from tiv", None), ("select interval 'infinity' from tiv", "22007"), ("select interval 'foo' from tiv", "22007"),
    ("select interval '1 day 1 day' from tiv", "22007"), ("select k from tiw where k > 1000 and n::interval = 'foo'", "22007"), ("select interval '1 day' + interval '2147483647 days' from tiv", "22008"),
    ("select t + '1 day' from tiv", None), ("select t - '1 day' from tiv", "22007"), ("select interval '1 mon' / 2 from tiv", None), ("select interval '1 day' / 0 from tiv", "22012"),
    ("select interval '1 day' * 1.5 from tiv", None), ("select t + interval '10000 years' from tiv", None), ("select t - interval '3000 years' from tiv", None),
    ("select interval '1 microsecond' * 9223372036854775807 from tiv", "22008"), ("select k, interval '1 microsecond' * b from tiv where k = 1", None),
    ("select k from tiv order by n::interval", None), ("select n::interval from tiv order by 1", None), ("select k, interval '100:00:00' * i from tiv where k = 4", None),
    ("select t + interval '1 hour' at time zone 'utc' from tiv", "42883"), ("select distinct n::interval from tiv", None), ("select max(n::interval) from tiv", None),
    ("select sum(n::interval) from tiv", None), ("select n::interval, count(*) from tiv group by n::interval", None),
    ("select k, n::interval from tiv union select 1, interval '2 days' from tiv", None), ("create table tix (k integer primary key, d interval)", None),
    ("create table tix (k integer primary key, t timestamp, s text generated always as (to_char(t, 'YYYY')) stored)", "42P17"),
    ("create table tix (k integer primary key, a timestamp, b timestamp, s text generated always as ((a - b)::text) stored)", "42P17"),
    ("select z at time zone 'Universal' from tiv", "22023"), ("select z at time zone 'Europe/Madrid' from tiv", None), ("select z at time zone '+02' from tiv", None),
    ("select z at time zone 'UTC+2' from tiv", None), ("select z at time zone 'Etc/UCT' from tiv", None), ("select z at time zone 'Etc/Zulu' from tiv", None),
    ("select z at time zone 'EST' from tiv", None), ("select z at time zone 'foo' from tiv", "22023"), ("select z at time zone ' UTC' from tiv", "22023"),
    ("select z at time zone '' from tiv", "22023"), ("select '2026-01-01' at time zone 'utc' from tiv", None), ("select z at time zone interval '0' from tiv", None),
] + [("select to_char(t, %s) from tiv" % q(x), None) for x in ["Q", "WW", "IYYY", "J", "D", "CC", "RM", "SSSS", "SSSSS", "TZH", "TZM", "FX YYYY", "YYYYth", "DDSP", "TMMonth",
                                                               "Y,YYY", "AD", "BC", "IW", "W", "FF3", "ID", "I", "IY", "ww", "j", "d", "atmosphere", "date"]] + [
    ("select to_char(5, '999') from tiv", None), ("select to_char(interval '1 day', 'HH24') from tiv", None), ("select to_char('2026-01-01', 'YYYY') from tiv", "42725"),
    ("select to_char(n, 'x') from tiv", "42883"), ("select to_char(i, 'x') from tiv", None), ("select to_char(t, 'a.d') from tiv", None),
]


def order_dependent(pg):
    notes = []
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "dep.db"), DEP_SETUP + [x[0] for x in DEP])
    for sql in DEP_SETUP:
        err, _, _, _ = pg.query(sql)
        if err is not None:
            raise SystemExit("engine_check: %s: %s" % (sql, err))
    for (sql, want), ans in zip(DEP, eng[len(DEP_SETUP):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if ans[:1] != ["refused engine-order-dependent"]:
            raise SystemExit("engine_check: %s: the engine says %s, and the answer depends on PostgreSQL's order" % (sql, ans))
        if err != want:
            # what PostgreSQL 16 does is written down beside each statement; another version may plan otherwise, which is the point of refusing
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "unsup.db"), DEP_SETUP + lines(x[0] for x in UNSUP))
    for (sql, want), ans in zip(UNSUP, eng[len(DEP_SETUP):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if ans[:1] not in (["refused engine-unsupported"], ["refused subquery"], ["refused insert-select"], ["refused nondeterministic"], ["refused unsupported-statement"], ["refused syntax"], ["refused engine-ambiguous-error"], ["refused on-conflict"], ["refused reserved-word"], ["refused cannot-lower"], ["refused engine-order-dependent"], ["refused set-operation"]):
            raise SystemExit("engine_check: %s: the engine says %s, and this is one it does not answer" % (sql, ans))
        if err != want:
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "unsupnow.db"), DEP_SETUP + lines(x[0] for x in UNSUPNOW))
    _, ufails, _, _ = compare(pg, [(sql, how, "fz") for sql, how in UNSUPNOW], eng[len(DEP_SETUP):], True, outside=True)
    if ufails:
        raise SystemExit("engine_check: %d of the statements answered since 6dp (UNSUPNOW) not answered as PostgreSQL answers them" % ufails)
    pg.query("drop table fz")
    pg.query("drop table fw")
    pg.query("drop table fi")
    pg.query("drop table ft")
    pg.query("drop sequence fzs")
    return notes



def interval_refusals(pg):
    """INTUNSUP (docs/m3-engine.md 6di): each refused with a tag, and PostgreSQL 16's answer the one written beside it."""
    notes = []
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "iunsup.db"), lines(x[0] for x in INTFIXED[:4]) + lines(x[0] for x in INTUNSUP))
    for (sql, want), ans in zip(INTUNSUP, eng[4:]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if ans[:1] not in (["refused engine-unsupported"], ["refused unknown-construct"]):
            raise SystemExit("engine_check: %s: the engine says %s, and this is one it does not answer" % (sql, ans))
        if err != want:
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    return notes


def intervals(pg):
    """INTFIXED, none refused and each answer PostgreSQL's; then INTUNSUP."""
    with tempfile.TemporaryDirectory() as d:
        ieng = run_engine(os.path.join(d, "interval.db"), lines(t[0] for t in INTFIXED))
    icounts, ifails, _, _ = compare(pg, [(sql, how, "tiw" if " tiw" in str(sql) else "tiv") for sql, how in INTFIXED], ieng, True)
    print("engine_check: %d statements of intervals, at time zone and to_char, none refused: %s" % (len(INTFIXED), ", ".join("%s=%d" % kv for kv in sorted(icounts.items()))))
    notes = interval_refusals(pg)
    print("engine_check: %d of them refused on purpose, each beside PostgreSQL's answer" % len(INTUNSUP))
    pg.query("drop table tiv")
    pg.query("drop table tiw")
    return ifails, notes


# Subqueries in FROM, within each other, and a scalar one with ORDER BY ... LIMIT (docs/m3-engine.md 6dj): answered, each held to PostgreSQL 16's answer. On tables
# with nulls, repeated values, an empty one, and times.
SUBFIXED = [
    ("create table dq1 (k integer primary key, g integer, s text, n bigint)", "ddl"),
    ("insert into dq1 values (1, 1, 'a', 10), (2, 1, 'b', 20), (3, 2, null, 30), (4, null, 'd', null), (5, 2, 'e', 50), (6, 3, 'a', 60)", "write"),
    ("create table dq2 (k integer primary key, a integer, t text)", "ddl"),
    ("insert into dq2 values (1, 10, 'x'), (2, 20, 'y'), (3, null, 'x'), (7, 70, null)", "write"),
    ("create table dq0 (k integer primary key, v integer)", "ddl"),
    ("create table dqt (k integer primary key, z timestamptz, d timestamp)", "ddl"),
    ("insert into dqt values (1, '2026-01-01 00:00:00+00', '2025-06-01 12:00'), (2, '2026-03-01 10:00:00+00', null), (3, '2024-02-29 23:59:59.5+00', '2024-01-01')", "write"),
    # long texts: a derived table's rows are more than a row of the tree holds, together more than a bound row's room
    ("create table dqb (k integer primary key, s text)", "ddl"),
] + [("insert into dqb values (%d, '%s')" % (j, chr(97 + j % 26) * (1500 + 37 * j)), "write") for j in range(40)] + [
    # a derived table, with an alias and with none (PostgreSQL 16 takes either), its columns as PostgreSQL names them and as a column list renames them
    ("select * from (select k, g from dq1) d", "set"),
    ("select * from (select k, g from dq1)", "set"),
    ("select k from (select k, g from dq1) as d where g = 1", "set"),
    ("select d.k, d.g from (select k, g from dq1 where k > 1) d where d.g is not null order by d.k", "order"),
    ("select x, y from (select k, s from dq1) as d(x, y) order by x", "order"),
    ("select x, s from (select k, s from dq1) d(x) order by x", "order"),
    ("select * from (select k, s, g from dq1) d (a) order by a", "order"),
    ("select * from (select k::text, 'x', n * 2 as m, s as \"Q\" from dq1) d order by 1", "order"),
    ("select count(*) from (select k + 1, g + 1 from dq1 where k > 2) d", "set"),
    ("select \"Q\" from (select s as \"Q\" from dq1 where k < 3) d order by 1", "order"),
    ("select * from (select count(*) from dq1) d", "set"),
    ("select * from (select max(n), min(s), count(g) from dq1) d", "set"),
    ("select count(*) from (select k + 1, g + 1 from dq1) d", "set"),
    ("select \"D\".k from (select k from dq1) \"D\" order by 1", "order"),
    ("select * from (select k from dq1) as dq2 order by k", "order"),
    # WHERE, GROUP BY, HAVING, aggregates, ORDER BY, LIMIT and OFFSET inside and outside
    ("select g, count(*), min(n), max(s) from (select g, n, s from dq1) d group by g order by g", "order"),
    ("select g, count(*) from (select g from dq1 where k > 1) d group by g having count(*) > 1 order by g", "order"),
    ("select count(*), count(g), min(n), min(s), max(k) from (select * from dq1) d", "set"),
    ("select * from (select k, n from dq1 where n is not null order by n desc limit 3) d order by k", "order"),
    ("select * from (select k from dq1 order by k limit 2 offset 1) d", "set"),
    ("select k from (select k from dq1) d order by k desc limit 2", "order"),
    ("select k from (select k from dq1) d order by k limit 2 offset 3", "order"),
    ("select g, c from (select g, count(*) as c from dq1 group by g) d where c > 1 order by g", "order"),
    ("select d.k * 2, length(d.s) from (select k, s from dq1 where s like 'a%') d order by 1", "order"),
    # joins: with a table (the table the derived one reads, too), with another derived table, left, inner, a comma
    ("select d.k, dq2.t from (select k, g from dq1) d join dq2 on d.k = dq2.k order by d.k", "order"),
    ("select d.k, e.t from (select k, g from dq1) d left join (select k, t from dq2) e on d.k = e.k order by d.k", "order"),
    ("select d.k, e.a from (select k from dq1) d, (select k, a from dq2) e where d.k = e.k order by d.k", "order"),
    ("select d.k, dq1.s from (select k from dq1 where g = 1) d join dq1 on dq1.k = d.k order by d.k", "order"),
    ("select dq2.k, d.c from dq2 join (select g, count(*) as c from dq1 group by g) d on d.g = dq2.k order by dq2.k", "order"),
    ("select dq2.k, d.m from dq2, (select max(k) as m from dq1) d order by dq2.k", "order"),
    ("select dq2.k, d.k from dq2 left join (select k from dq1 where k > 2) d on d.k = dq2.k order by dq2.k", "order"),
    ("select e.t, count(*) from (select k, g from dq1) d join (select k, t from dq2) e on d.k = e.k group by e.t order by e.t", "order"),
    # empty: a table, a WHERE no row meets, a join with nothing
    ("select * from (select k, v from dq0) d", "set"),
    ("select k, length(s), substr(s, 1, 3) from (select k, s from dqb where k > 3) d order by k", "order"),
    ("select count(*), max(length(s)) from (select s from dqb union all select s from dqb) d", "set"),
    ("select count(*), max(v) from (select k, v from dq0) d", "set"),
    ("select d.k from (select k from dq1) d join (select k from dq0) e on d.k = e.k", "set"),
    ("select * from (select k from dq1 where k > 99) d", "set"),
    # UNION and UNION ALL inside: one of each, nulls equal; integers of two widths widened; text
    ("select * from (select k from dq1 union select a from dq2) d order by k", "order"),
    ("select k, count(*) from (select k from dq1 union all select k from dq2) d group by k order by k", "order"),
    ("select * from (select g from dq1 union select k from dq0) d order by g", "order"),
    ("select * from (select k from dq1 union all select n from dq1) d order by 1", "order"),
    ("select * from (select s from dq1 union select t from dq2) d order by s", "order"),
    ("select count(*) from (select g from dq1 union select g from dq1 union all select g from dq1) d", "set"),
    ("select x from (select k, s from dq1 union select k, t from dq2) d(x) order by x", "order"),
    ("select k from (select k from dq1) d union select k from dq2", "set"),
    # DISTINCT ON: its ORDER BY first, positions, a table's name, ties broken, nulls a group of their own, LIMIT and OFFSET; inside a derived table and as the statement
    ("select distinct on (g) g, k from dq1 order by g, k", "order"),
    ("select distinct on (g) g, k from dq1 order by g desc, k", "order"),
    ("select distinct on (g) k, g from dq1 order by g, k desc", "order"),
    ("select distinct on (g, s) g, s, k from dq1 order by g, s, k", "order"),
    ("select distinct on (s) s, k from dq1 order by s, k limit 2", "order"),
    ("select distinct on (s) s, k from dq1 order by s, k offset 1", "order"),
    ("select distinct on (s) s, k from dq1 order by 1, 2", "order"),
    ("select distinct on (g) k, g from dq1 order by dq1.g, k", "order"),
    ("select distinct on (g, k) k, g from dq1 order by k, g", "order"),
    ("select distinct on (g, k) k, g from dq1 order by g", "order"),
    ("select distinct on (g) g from dq1", "set"),
    ("select distinct on (k) k, g from dq1", "set"),
    ("select distinct on (v) v from dq0 order by v", "order"),
    ("select distinct on (g) g, k from dq1 where k > 2 order by g, k", "order"),
    ("select distinct on (g) g, count(*) from dq1 group by g order by g", "order"),
    ("select * from (select distinct on (g) g, k, s from dq1 order by g, k desc) d order by k", "order"),
    ("select g, k from (select distinct on (g) g, k from dq1 order by g, k limit 2 offset 1) d order by g", "order"),
    ("select count(*) from (select distinct on (s) s from dq1 order by s) d", "set"),
    ("select distinct on (g) k, g from dq1 order by k, g", "set"),
    ("select distinct on (g + 0) k, g from dq1 order by g, k", "set"),
    ("select * from (select distinct on (g) k, g from dq1 order by k, g) d", "set"),
    # nested: a derived table in one, at each depth to 4; a scalar subquery in a derived table, in a subquery's WHERE; a derived table in an IN, a scalar
    # subquery, an EXISTS
    ("select * from (select * from (select k, g from dq1) a where g > 0) b order by k", "order"),
    ("select count(*) from (select * from (select * from (select k from dq1) a) b) c", "set"),
    ("select max(k) from (select k from (select k from (select k from (select k from dq1) a) b) c) d", "set"),
    ("select k from dq1 where k in (select k from (select k from (select k from (select k from dq1 where g = 2) a) b) c) order by k", "order"),
    ("select * from (select k, (select max(a) from dq2) as m from dq1) d order by k", "order"),
    ("select * from (select k, (select max(a) from dq2) from dq1 where k < 3) d order by k", "order"),
    ("select k from dq1 where g in (select g from dq1 where k < (select max(k) from dq2 where a < 50)) order by k", "order"),
    ("select k from dq2 where k in (select k from (select k from dq1 where g = 1) d) order by k", "order"),
    ("select k, (select count(*) from (select g from dq1 where g is not null) d) from dq2 order by k", "order"),
    ("select k from dq2 where exists (select 1 from (select k from dq1 where k = 6) d) order by k", "order"),
    ("select k from dq1 where n > (select count(*) from dq1 where n > (select 5 from dq1 where k = 1)) order by k", "order"),
    ("select k + (select max(k) from (select k from dq1 where g = 1) d) from dq2 order by 1", "order"),
    # correlated subqueries keep what the engine does (6ci, 6cl), now inside a derived table too
    ("select * from (select k, (select count(*) from dq2 where dq2.k = dq1.k) as c from dq1) d order by k", "order"),
    ("select * from (select k from dq1 where exists (select 1 from dq2 where dq2.k = dq1.k)) d order by k", "order"),
    ("select * from (select k, (select t from dq2 where dq2.k = dq1.k) as t from dq1) d order by k", "order"),
    ("select k, (select (select max(a) from dq2) from dq1 where k = 1) from dq2 order by k", "order"),
    # a scalar subquery with ORDER BY ... LIMIT: one row, none (a null), two among the items (21000 where a row computes it, the answer where none does), OFFSET;
    # a time and an interval
    ("select k, (select n from dq1 where n is not null order by n desc limit 1) from dq2 order by k", "order"),
    ("select k, (select s from dq1 order by k desc limit 1 offset 1) from dq2 order by k", "order"),
    ("select k, (select n from dq1 where k > 99 order by n limit 1) from dq2 order by k", "order"),
    ("select k, (select n from dq1 order by n limit 2) from dq2 order by k", "order"),
    ("select k, (select n from dq1 order by n limit 2) from dq2 where k > 99", "order"),
    ("select count(*), (select n from dq1 order by n limit 2) from dq0", "set"),
    ("select k, (select n from dq1 order by n limit 2) as two from dq2 limit 0", "set"),
    ("select (select k from dq1 order by k limit 1 offset 2) as third, k from dq2 order by k", "order"),
    ("select k from dq1 where n = (select n from dq1 where n is not null order by n desc limit 1)", "set"),
    ("select k, (select z from dqt order by z desc limit 1) from dq2 order by k", "order"),
    ("select k from dqt where d < (select d from dqt where d is not null order by d desc limit 1) order by k", "order"),
    ("select k from dqt where z > (select z from dqt order by z limit 1) order by k", "order"),
    # parameters inside a derived table and a nested subquery
    (P("select * from (select k, g from dq1 where g = $1) d order by k", "1"), "order"),
    (P("select k, (select n from dq1 where k = $1 order by n limit 1) from dq2 order by k", "3"), "order"),
    (P("select count(*) from (select k from (select k, g from dq1 where k > $1) a where g = $2) b", "1", "2"), "set"),
    (P("select * from (select k, g from dq1) d where g = $1 or k = $1 order by k", "2"), "order"),
    # what writes with them, read first
    ("insert into dq2 values (100, (select max(k) from (select k from dq1) d), 'w')", "write"),
    ("update dq2 set a = (select count(*) from (select k from dq1 where g = 1) d) where k = 1", "write"),
    ("update dq2 set t = 'z' where k in (select k from (select k from dq1 where g = 2) d)", "write"),
    ("delete from dq2 where k in (select k + 1 from (select k from dq1 where k = 6) d)", "write"),
    ("select * from dq2 order by k", "order"),
]
# What PostgreSQL answers or raises and the engine refuses on purpose (docs/m3-engine.md 6dj), each beside what PostgreSQL 16 says (None: an answer).
SUBUNSUP = [
    ("select * from dq1, lateral (select dq1.k) d", None),
    ("select count(*) from (select k from (select k from (select k from (select k from (select k from dq1) a) b) c) d) e", None),
    ("select * from (select k, g from dq1) d(x, y, z)", "42P10"),
    ("select k from (select k, k from dq1) d", "42702"),
    ("select * from (select k, k from dq1) d", None),
    ("select * from (select k + 1, g + 1 from dq1) d", None),
    ("select * from (select k::text, 'x', k + 1, n * 2, s as \"Q\" from dq1) d order by 3", None),
    ("select * from (select k, g from dq1) d(g) where g = 1", "42702"),
    ("select * from (select k, s as \"a b\" from dq1) d", None),
    ("select * from (select interval '1 day' as i from dq1) d", None),
    ("select distinct on (g) g, s from dq1 order by g", None),
    ("select distinct on (g) k from dq1", None),
    ("select distinct on (g) g, k from dq1 order by g nulls first, k", None),
    ("select distinct on (g) g, k from dq1 order by g, k limit $1", "42P02"),
    ("select * from (select k, 10 / (k - 3) from dq1) d where k = 1", None),
    ("select k from dq1 where n = (select n from dq1 order by n limit 2)", "21000"),
    ("select case when k > 99 then (select n from dq1 order by n limit 2) end from dq1", None),
    ("select k, 1 / (k - 1), (select n from dq1 order by n limit 2) from dq1", "22012"),
    ("update dq2 set a = 1 from (select k from dq1) d where dq2.k = d.k", None),
    ("select k from dq2 where exists (select 1 from (select k from dq1 where dq1.k = dq2.k) d)", None),
    ("select k, (select max(d.a) from (select a from dq2 where dq2.k = dq1.k) d) from dq1", None),
    ("select \"#d1\".k from (select k from dq1)", "42P01"),
    ("select * from (select k from dq1 union select k from dq2 order by 1) d", None),
    ("select dq1.k, d.a from dq1, lateral (select a from dq2 where k = 1) d", None),
    ("select * from (select k from dq1 union select s from dq1) d", "42804"),
    ("select cast((select count(*) from dq1) as text) from dq2", None),
]


def subquery_refusals(pg):
    """SUBUNSUP (docs/m3-engine.md 6dj): each refused with a tag, and PostgreSQL 16's answer the one written beside it."""
    notes = []
    setup = [x[0] for x in SUBFIXED[:7]]   # (the tables with their rows, before the long texts)
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "sunsup.db"), lines(setup) + lines(x[0] for x in SUBUNSUP))
    for (sql, want), ans in zip(SUBUNSUP, eng[len(setup):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or not ans[0].startswith("refused ") or ans[0] == "refused effect-denied":
            raise SystemExit("engine_check: %s: the engine says %s, and this is one it does not answer" % (sql, ans))
        if err != want:
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    return notes


def subqueries(pg):
    """SUBFIXED, none refused and each answer PostgreSQL's; then SUBUNSUP."""
    with tempfile.TemporaryDirectory() as d:
        seng = run_engine(os.path.join(d, "subquery.db"), lines(t[0] for t in SUBFIXED))
    def table(sql):
        m = re.match(r"(?:insert into|update|delete from) (dq\w+)", sql)
        return m.group(1) if m else "dq1"
    scounts, sfails, _, _ = compare(pg, [(sql, how, table(sql)) for sql, how in SUBFIXED], seng, True)
    print("engine_check: %d statements of subqueries in FROM, within each other and with ORDER BY ... LIMIT, none refused: %s" % (len(SUBFIXED), ", ".join("%s=%d" % kv for kv in sorted(scounts.items()))))
    notes = subquery_refusals(pg)
    print("engine_check: %d of them refused on purpose, each beside PostgreSQL's answer" % len(SUBUNSUP))
    for t in ("dq1", "dq2", "dq0", "dqt", "dqb"):
        pg.query("drop table " + t)
    return sfails, notes


# Statements (docs/m3-engine.md 6dk): `insert ... select ... from`, a SELECT with no FROM, `with`. Answered, each held to PostgreSQL 16; a writing `with` ("with")
# by its rows and its changes. The tables: a composite key with nulls, an empty one, one with a check, a reference and a unique index.
STMTFIXED = [
    ("create table st1 (k bigint, n integer, v text, primary key (k, n))", "ddl"),
    ("create table st2 (id bigint primary key, w integer, y text)", "ddl"),
    ("insert into st2 values (1, 10, 'a'), (2, 20, 'b'), (3, null, 'c'), (4, 7, 'd'), (5, 7, null)", "write"),
    ("create table st0 (id bigint primary key, w integer)", "ddl"),
    ("create table st3 (id bigint primary key, q integer check (q > 0), r bigint references st2 (id), u text)", "ddl"),
    ("create unique index st3u on st3 (u)", "ddl"),
    # insert ... select: the next number of a key, the table read as it was
    ("insert into st1 (k, n, v) select 1, coalesce(max(n), 0) + 1, 'z' from st1 where k = 1", "write"),
    ("insert into st1 (k, n, v) select 1, coalesce(max(n), 0) + 1, 'z' from st1 where k = 1", "write"),
    (P("insert into st1 (k, n, v) select $1, coalesce(max(n), 0) + 1, $2 from st1 where k = $1", "1", "w"), "write"),
    (P("insert into st1 (k, n, v) select $1::bigint, coalesce(max(n), 0) + 1, $2::text from st1 where k = $1::bigint returning n::text, v", "2", "p"), "write"),
    (P("insert into st1 (k, n, v) select $1, coalesce(max(n), 0) + 1, $2 from st1 where k = $1 returning k, n", "2", None), "write"),
    ("insert into st1 select id, w, y from st2 where w is not null and id < 4", "write"),
    ("insert into st1 select id, w, y from st2 where w is not null", "write"),
    ("insert into st1 select id, w, y from st2 where w is not null on conflict do nothing", "write"),
    ("insert into st1 select id, w, y from st2 on conflict (k, n) do nothing returning k", "write"),
    ("insert into st1 select k + 10, n, v from st1 returning k, n::text, v", "write"),
    ("insert into st1 (v, k, n) select y, id, 99 from st2 order by id desc limit 2 returning *", "write"),
    ("insert into st1 (k, n) select id, 1 from st2 where false", "write"),
    ("insert into st1 (k, n) select id, 1 from st0", "write"),
    ("insert into st1 (k, n, v) select id, 1, 'a' from st2 where id = 9 returning k", "write"),
    ("insert into st1 (k, n, v) select st2.id, st3.q, st2.y || st3.u from st2 join st3 on st3.r = st2.id", "write"),
    ("insert into st1 (k, n, v) select w, count(*), 'g' from st2 group by w having w is not null and count(*) > 1", "write"),
    ("insert into st1 (k, n, v) select 100, 1, 'a' union select 100, 2, 'b'", "write"),
    ("insert into st1 (k, n, v) select 200, w, 'a' from st2 where w is not null union all select 200, w + 100, 'b' from st2 where w is not null", "write"),
    ("insert into st1 (k, n, v) select distinct 300, 1, y from st2 where id < 2", "write"),
    ("insert into st1 (k, n, v) select * from (select 400 as a, 1 as b, 'c' as c) d", "write"),
    ("insert into st1 (k, n, v) select id + 500, w, (select y from st2 where id = 1) from st2 where id = 2", "write"),
    ("insert into st1 (k, n, v) select id + 600, 1, null from st2", "write"),
    ("insert into st1 (k, n, v) select id + 700, 5000000000::bigint / 1000000000, '5' from st2 where id = 1", "write"),
    # a key met again on the first row comes before an integer out of range on the second: the rows before the one that raises are stored first
    ("insert into st1 (k, n, v) select case when id = 1 then 1 else id + 3000 end, case when id = 1 then 1 else 5000000000 end, 'e' from st2 order by id", "write"),
    ("insert into st1 (k, n, v) select id + 800, 1, w from st2 where id < 3", "write"),
    ("insert into st1 (k, n) select id + 900, (select count(*) from st2 where w > 5) from st2 where id in (select id from st2 where y is null)", "write"),
    ("insert into st1 (k, n, v) select 1000, 1, 'q' where (select count(*) from st2) > 2", "write"),
    ("insert into st1 (k, n, v) select 1001, 1, 'q' where (select count(*) from st2) > 200", "write"),
    # its errors, PostgreSQL's, in its order: a key met again, a null, a check, a reference, a unique index, a value out of range (of a row; of a constant, with no row), a type
    ("insert into st1 select id, w, y from st2 where id = 1", "write"),
    ("insert into st1 select id, w, y from st2 where id = 3", "write"),
    ("insert into st3 (id, q, r, u) select id, w, id, y from st2 where w is not null and id < 3", "write"),
    ("insert into st3 (id, q, r, u) select id + 10, w - 15, id, y || '!' from st2 where w is not null order by id", "write"),
    ("insert into st3 (id, q, r) select id + 20, 1, id + 2 from st2 order by id", "write"),
    ("insert into st3 (id, q, u) select id + 30, 1, 'a' from st2 where id = 4", "write"),
    ("insert into st3 (id, q, u) select id + 40, 1, 'k' from st2", "write"),
    ("insert into st1 (k, n, v) select id + 1100, w::bigint * 1000000000, 'a' from st2 where w is not null", "write"),
    ("insert into st1 (k, n) select id + 1200, 5000000000::bigint from st2 where false", "write"),
    ("insert into st1 (k, n, v) select id::text, 1, 'a' from st2", "write"),
    ("insert into st1 (k, n, v) select id, 1, true from st2", "write"),
    ("select count(*), sum(n) from st1", "order"),
    ("select count(*) from st3", "order"),
    # a SELECT with no FROM: constants, parameters, expressions, scalar subqueries, exists, casts; a WHERE true, false, null; the names PostgreSQL gives
    ("select 1", "order"),
    ("select 1 as a, 'w', null, 2 + 3 where true", "order"),
    ("select 1 where false", "order"),
    ("select 1 where null", "order"),
    ("select 1 where 1", "order"),
    ("select coalesce((select w from st2 order by id desc limit 1), -1)", "order"),
    ("select coalesce((select w from st2 where id = 99), -1)", "order"),
    ("select (select count(*) from st2)", "order"),
    ("select (select count(*) from st0), (select max(w) from st0)", "order"),
    ("select exists (select 1 from st2)", "order"),
    ("select exists (select 1 from st2 where id = 99) as e, not exists (select 1 from st0)", "order"),
    ("select 1 where exists (select 1 from st2 where w > 15)", "order"),
    ("select 1 where exists (select 1 from st0)", "order"),
    (P("select $1::bigint + 1", "5"), "order"),
    (P("select $1::text || 'w', $2::integer * 2", "a", "21"), "order"),
    (P("select 1 where (select count(*) from st2) < $1::bigint", "9"), "order"),
    (P("select 1 where (select count(*) from st2) < $1::bigint", "2"), "order"),
    ("select length('abc'), 'a' || 'b' where 2 > 1", "order"),
    ("select (select y from st2 where id = 1), cast(2 as bigint), (select w from st2 where id = 3) is null", "order"),
    ("select (select w from st2) where false", "order"),
    ("select (select w from st2)", "order"),
    ("select distinct 1, 2", "order"),
    # as a derived table, and in an `in`
    (P("select * from (select $1::bigint as k) p", "7"), "order"),
    (P("select st2.y from st2, (select $1::bigint as k) p where st2.id = p.k", "2"), "order"),
    ("select * from (select 1 as a, 'w' as b where true) d", "order"),
    ("select * from (select 1 as a where false) d", "order"),
    ("select id from st2 where id in (select 2)", "set"),
    ("select id from st2 where id in (select 2 where false)", "set"),
    ("select id from st2 where w in (select 7) order by id", "order"),
    # `with`: read-only (once, twice, a column list, one reading another)
    ("with a as (select id, w from st2 where w > 5) select * from a order by id", "order"),
    ("with a as (select id, w from st2 where w > 5) select p.id, q.w from a p join a q on p.id = q.id order by 1", "order"),
    ("with a (i, v) as (select id, w from st2) select i, v from a where v is null", "set"),
    ("with a as (select id from st2), b as (select id from a where id > 2) select count(*) from b", "order"),
    ("with a as materialized (select id from st2) select max(id) from a", "order"),
    ("with a as (select id from st0) select count(*) from a", "order"),
    # writing: update, delete, insert, each with RETURNING read by count(*), its columns, a WHERE, a join with the table it wrote (which shows the old rows)
    ("with u as (update st2 set w = 99 where id = 1 returning id) select count(*) from u", "with"),
    ("with u as (update st2 set w = 100 where id = 2 returning id, w) select st2.w, u.w from st2 join u on st2.id = u.id", "with"),
    ("with u as (update st2 set w = w + 1 returning id) select count(*) from u where id > 1", "with"),
    ("with u as (update st2 set w = 1 where id = 99 returning id) select count(*) from u", "with"),
    ("with d as (delete from st2 where id = 5 returning *) select id, y from d", "with"),
    ("with i as (insert into st0 values (1, 1), (2, 2) returning id) select count(*) from i", "with"),
    ("with i as (insert into st0 values (3, 3) returning id, w) select * from i where id > 2", "with"),
    ("with i (a, b) as (insert into st0 values (4, null) returning id, w) select b, a from i", "with"),
    ("with d as (delete from st0 where id = 1) select 1", "with"),
    ("with i as (insert into st0 values (1, 9) returning id) select count(*) from i", "with"),
    ("with i as (insert into st0 values (5, 1) returning id) select (select count(*) from st0), count(*) from i", "with"),
    ("with u as (update st0 set w = 0 where id = 2 returning id), r as (select id from st0 where id > 3) select (select count(*) from r), count(*) from u", "with"),
    ("select * from st0 order by id", "order"),
    ("select * from st2 order by id", "order"),
    # (refused until 6dn: a sequence that is not there, raised before anything is drawn)
    ("select nextval('st9')", "order"),
    # (refused until 6ey: a parameter of no type used twice, which PostgreSQL types `text`)
    (P("select coalesce($1, $1)", "a"), "order"),
    # (refused until 6ez: the same beside a subquery)
    (P("select coalesce($1, $1), (select 1)", "a"), "order"),
]

# Refused on purpose (docs/m3-engine.md 6dk), each beside PostgreSQL 16's answer.
STMTUNSUP = [
    ("with recursive a as (select 1 as n) select * from a", None),
    (P("select $1 = 1, $1 = 2, 1 + '2'", "5"), None),     # a parameter of no type used twice and in doubt (a string read as a number), so not cast, meeting no column (6cg)
    ("with recursive as (select 1 as n) select * from recursive", None),        # a CTE named `recursive`, to PostgreSQL
    ("with u as (update st2 set w = 0 returning id), v as (delete from st0 returning id) select 1", None),
    ("with u as (update st2 set w = 0 returning id) select * from st2 where id in (select id from u)", None),
    ("with d as (delete from st0 where id = 1) select count(*) from d", "0A000"),
    ("with a as (select 1 as n), a as (select 2 as n) select * from a", "42712"),
    ("with u as (update st2 set w = 5 where id = 1 returning id) update st0 set w = 1", None),
    ("with i as (insert into st0 select id, w from st2 returning id) select count(*) from i", "23505"),
    ("select $1", "42P02"),
    ("select initcap('abc'), 1", None),
    ("select now()", None),
    ("select 1 / 0", "22012"),
    ("insert into st1 (k, n) select id + 1300, 1 / 0 from st2 where false", "22012"),
    ("insert into st1 (k, n, v) select k, n, v from st1 on conflict (k, n) do update set v = 'u'", None),
    ("insert into st1 (k, n, v) select id, 1, 'a' from st2 order by id union select 9, 9, 'z'", "42601"),
    ("insert into st1 (k, n, v) select id + 2000, 1 / (id - 3), 'a' from st2 order by id", "22012"),
    # a name W returns twice (a derived table's `*` read the first twice, found by seed 2): refused after W ran, and the draws W made are given back
    ("with w as (update st2 set w = w where id = 1 returning id, w as id) select * from w", None),
]


def statement_refusals(pg):
    """STMTUNSUP (docs/m3-engine.md 6dk): each refused with a tag, and PostgreSQL 16's answer the one written beside it."""
    notes = []
    setup = [x[0] for x in STMTFIXED[:6]]
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "stunsup.db"), lines(setup) + lines(x[0] for x in STMTUNSUP))
    for (sql, want), ans in zip(STMTUNSUP, eng[len(setup):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or not ans[0].startswith("refused ") or ans[0] == "refused effect-denied":
            raise SystemExit("engine_check: %s: the engine says %s, and this is one it does not answer" % (sql, ans))
        if err != want:
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    return notes


def statements(pg):
    """STMTFIXED, none refused and each answer PostgreSQL's; then STMTUNSUP."""
    with tempfile.TemporaryDirectory() as d:
        seng = run_engine(os.path.join(d, "statements.db"), lines(t[0] for t in STMTFIXED))
    def table(sql):
        m = re.match(r"(?:insert into|update|delete from|with \w+(?: \([^)]*\))? as \((?:insert into|update|delete from)) (st\w+)", sql)
        return m.group(1) if m else "st1"
    scounts, sfails, _, _ = compare(pg, [(sql, how, table(sql)) for sql, how in STMTFIXED], seng, True)
    print("engine_check: %d statements of insert ... select, SELECTs with no FROM and with, none refused: %s" % (len(STMTFIXED), ", ".join("%s=%d" % kv for kv in sorted(scounts.items()))))
    notes = statement_refusals(pg)
    print("engine_check: %d of them refused on purpose, each beside PostgreSQL's answer" % len(STMTUNSUP))
    # a writing `with` refused after its write ran draws nothing (6dk 3), whatever refused it: one refused as its rows are made a derived table, and one whose
    # SELECT does not lower (6dl). The engine alone: PostgreSQL answers the first, and its draw stays.
    for sql in ("with w as (insert into stid (v) values ('a') returning id, id) select * from w",
                "with w as (insert into stid (v) values ('a') returning id) select * from w, w"):
        with tempfile.TemporaryDirectory() as d:
            ans = run_engine(os.path.join(d, "draws.db"), ["create table stid (id integer generated always as identity primary key, v text)", sql,
                                                           "insert into stid (v) values ('b') returning id"])
        if not ans[1][:1] or not ans[1][0].startswith("refused ") or "R 31" not in ans[2]:
            raise SystemExit("engine_check: %s: the engine says %s, and then %s: a refused statement drew from the identity" % (sql, ans[1], ans[2]))
    for t in ("st3", "st1", "st0", "st2"):
        pg.query("drop table " + t)
    return sfails, notes


# A SELECT with no FROM that draws from sequences (docs/m3-engine.md 6dn): answered, each held to PostgreSQL 16, the values drawn and what is not given back by
# a rollback or a failed statement seen in the draws after them.
SEQFIXED = [
    ("create sequence nq1", "ddl"),
    ("create sequence nq2 minvalue 0 start 0", "ddl"),
    ("create sequence nq3 start 999999999999999999", "ddl"),
    ("create sequence nq4 maxvalue 2", "ddl"),
    ("create sequence nq5 minvalue 5 start 7 maxvalue 8", "ddl"),
    ("create table nt1 (k bigint primary key, v text)", "ddl"),
    ("create sequence nq8", "ddl"),
    ("insert into nt1 values (10, 'a'), (20, 'b')", "write"),
    ("select nextval('nq1')", "order"),
    ("select nextval('nq2')", "order"),
    ("select nextval('nq3')", "order"),
    ("select nextval('nq3')", "order"),
    ("select nextval('nq1'), nextval('nq1')", "order"),
    ("select nextval('nq1'), nextval('nq2'), nextval('nq1')", "order"),
    ("select nextval('nq1') - nextval('nq1')", "order"),
    ("select nextval('nq1') + 1, 1 + nextval('nq1')", "order"),
    ("select -nextval('nq1')", "order"),
    ("select nextval('nq1')::int, nextval('nq1')::text, nextval('nq1') as x, greatest(nextval('nq1'), 2)", "order"),
    ("select (nextval('nq1'))", "order"),
    ("select ((nextval('nq1')))::bigint", "order"),
    ("select (nextval('nq1'))::text as t", "order"),
    ("select (nextval('nq1')::int)::text", "order"),
    ("select nextval('nq1') y", "order"),
    ("select 'a', nextval('nq1'), 2", "order"),
    ("select greatest(nextval('nq1'), (select max(k) from nt1) + 1)", "order"),
    ("select nextval('nq1'), (select v from nt1 where k = 10)", "order"),
    ("select (select count(*) from nt1), nextval('nq1')", "order"),
    ("select (nextval('nq1')), (select v from nt1 where k = 10)", "order"),
    ("select least(nextval('nq1'), nextval('nq2')) as low", "order"),
    ("select nextval('nq1') * 2 = 0", "order"),
    ("select nextval('nq1') % 3, nextval('nq2') > 1", "order"),
    (P("select nextval('nq1'), $1::int", "7"), "order"),
    (P("select $1::text as p, nextval('nq2')", "q"), "order"),
    ("begin", "ddl"),
    ("select nextval('nq1')", "order"),
    ("select nextval('nq2'), nextval('nq1')", "order"),
    ("commit", "ddl"),
    ("select nextval('nq1')", "order"),
    ("begin", "ddl"),
    ("select nextval('nq1')", "order"),
    ("rollback", "ddl"),
    ("select nextval('nq1')", "order"),
    ("begin", "ddl"),
    ("select nextval('nq2')", "order"),
    ("insert into nt1 values (10, 'dup')", "write"),
    ("select nextval('nq2')", "order"),
    ("rollback", "ddl"),
    ("select nextval('nq2')", "order"),
    ("insert into nt1 values (nextval('nq1'), 'i')", "write"),
    ("select nextval('nq1')", "order"),
    ("insert into nt1 values (nextval('nq1') + 1000, 'j')", "write"),
    ("insert into nt1 values (10, 'k') on conflict do nothing", "write"),
    ("select nextval('nq1')", "order"),
    ("select nextval('nq4')", "order"),
    ("select nextval('nq4')", "order"),
    ("select nextval('nq4')", "order"),
    ("select nextval('nq4') + 1, 'x'", "order"),
    ("select nextval('nq4') as v", "order"),
    ("select nextval('nq5')", "order"),
    ("select nextval('nq5')", "order"),
    ("select nextval('nq5')", "order"),
    ("select nextval('nope')", "order"),
    ("select nextval('nope'), 1", "order"),
    ("select nextval('nope') + 1 as z", "order"),
    ("select nextval('nope'), nextval('nq1')", "order"),
    ("select nextval('nope'), 1 + true", "order"),
    ("select nextval('nq1')", "order"),
    ("begin", "ddl"),
    ("select nextval('nq1')", "order"),
    ("select nextval('nope')", "order"),
    ("select nextval('nq1')", "order"),
    ("rollback", "ddl"),
    ("select nextval('nq1')", "order"),
    ("create sequence nq6 start 3 maxvalue 3", "ddl"),
    ("select nextval('nq6')", "order"),
    ("select nextval('nq6')", "order"),
    ("create sequence if not exists nq6 maxvalue 9", "ddl"),
    ("select nextval('nq6')", "order"),
    ("create sequence nq7 minvalue 5 maxvalue 6", "ddl"),
    ("select nextval('nq7')", "order"),
    ("select nextval('nq7')", "order"),
    ("select nextval('nq7')", "order"),
    ("select * from nt1 order by k", "order"),
]

# Refused on purpose (docs/m3-engine.md 6dn), each beside PostgreSQL 16's answer.
SEQUNSUP = [
    ("select nextval('nq1') from nt1", None),
    ("select nextval('nq1') where true", None),
    ("select nextval('nq1') where false", None),
    ("select greatest(abs(-1), nextval('nq1'))", None),
    ("select nextval('nq1'), (select k / 0 from nt1 where k = 10)", "22012"),
    ("select nextval('nope'), (select k / 0 from nt1 where k = 10)", "42P01"),
    ("select nextval('nq4'), 1 + true", "42883"),
    # (a type error beside a draw: PostgreSQL raises it before drawing, so answering it would be right; refused, as any error beside a draw is, 6dn 3)
    ("select nextval('nq1'), 1 + true", "42883"),
    # (a null before a comma of the item: the planner folds the strict `+` and draws nothing)
    ("select null::int + greatest(1, nextval('nq1'))", None),
    ("select nextval('nope'), 'a' + 1", "42P01"),
    ("select nextval('nq1') order by 1", None),
    ("select nextval('nq1') limit 1", None),
    ("select distinct nextval('nq1')", None),
    ("select nextval('nq1') union select 1", None),
    ("with c as (select 1) select nextval('nq1')", None),
    ("select (select nextval('nq1'))", None),
    ("select case when true then nextval('nq1') end", None),
    ("select coalesce(1, nextval('nq1'))", None),
    ("select nextval('nq1') + null", None),
    ("select nextval('nq1') + nullif(1, 1)", None),
    ("select nextval('nq1') is null", None),
    ("select nextval('nq1') in (1, 2)", None),
    ("select abs(nextval('nq1'))", None),
    ("select nextval('nq1') between 1 and 2", None),
    ("select nextval('nq1') > 0 and false", None),
    ("select nextval('nq1') > 0 or true", None),
    ("select nextval('NQ1')", None),
    ("select nextval('public.nq1')", None),
    ("select nextval('nq1'::regclass)", None),
    ("select nextval('\"nq1\"')", None),
    ("select nextval(nq1)", "42703"),
    ("select currval('nq8')", "55000"),
    ("select setval('nq1', 5)", None),
    ("select lastval()", None),
    ("select 1, nextval('nope')", "42P01"),
    ("select nextval('nq1'), nextval('nope')", "42P01"),
    ("select nextval('nope')::int", "42P01"),
    ("select nextval('nope'), 1 / 0", "42P01"),
    ("select nextval('nope') zz, zz", "42P01"),
    ("select nextval('nq1'), 1 / 0", "22012"),
    ("select nextval('nq1')::int + 2147483647", "22003"),
    ("select nextval('nq1'), zz", "42703"),
    ("select cast(nextval('nq1') as int)", None),
    ("select nextval('nq1')::varchar(5)", None),
    ("select nextval('nq1')::double precision", None),
    ("select nextval('nq1'), nextval('nq1'), nextval('nq1'), nextval('nq1'), nextval('nq1'), nextval('nq1'), nextval('nq1'), nextval('nq1'), nextval('nq1')", None),
    ("select 1, nextval('nq4')", "2200H"),
    ("select nextval('nq4'), nextval('nq1')", "2200H"),
    ("select nextval('nq4'), 1 / 0", "22012"),
    (P("select nextval('nq1') + $1", "3"), None),
    ("select nextval('nq1'), (select k from nt1)", "21000"),
    ("insert into nt1 values (nextval('nq4'), 'p')", "2200H"),
    ("select currval('nq1')", None),
    ("create sequence nq9 start 5 maxvalue 3", "22023"),
    ("create sequence nq9 minvalue 4 maxvalue 3", "22023"),
    ("create sequence nq9 minvalue 4 maxvalue 4", "22023"),
    ("create sequence nq9 increment 2", None),
    ("create sequence nq9 maxvalue 9999999999999999999", "22003"),
]


def seq_refusals(pg):
    """SEQUNSUP (docs/m3-engine.md 6dn): each refused with a tag, and PostgreSQL 16's answer the one written beside it (taken back, its draws too)."""
    notes = []
    setup = [x[0] for x in SEQFIXED if x[1] == "ddl" and x[0] not in ("begin", "commit", "rollback")] + ["insert into nt1 values (10, 'a'), (20, 'b')", "select nextval('nq4')", "select nextval('nq4')"]
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "squnsup.db"), lines(setup) + lines(x[0] for x in SEQUNSUP))
    for (sql, want), ans in zip(SEQUNSUP, eng[len(setup):]):
        if sql.startswith("select currval('nq1')"):
            # (this session has drawn from it: its value, and the engine keeps no session's last value)
            pg.query("select nextval('nq1')")
        err = take_back(pg, sql)
        if not ans[:1] or not ans[0].startswith("refused ") or ans[0] == "refused effect-denied":
            raise SystemExit("engine_check: %s: the engine says %s, and this is one it does not answer" % (sql, ans))
        if err != want:
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    return notes


def nextvals(pg):
    """SEQFIXED, none refused and each answer PostgreSQL's; then SEQUNSUP. And a SELECT that draws is a commit of the log, with the statement `Call nextval`."""
    with tempfile.TemporaryDirectory() as d:
        neng = run_engine(os.path.join(d, "nextval.db"), lines(t[0] for t in SEQFIXED))
    ncounts, nfails, _, _ = compare(pg, [(sql, how, "nt1") for sql, how in SEQFIXED], neng, True)
    print("engine_check: %d statements of SELECTs that draw from sequences, beside transactions, INSERTs and errors, none refused: %s" % (len(SEQFIXED), ", ".join("%s=%d" % kv for kv in sorted(ncounts.items()))))
    notes = seq_refusals(pg)
    print("engine_check: %d of them refused on purpose, each beside PostgreSQL's answer" % len(SEQUNSUP))
    for t in ("nt1",):
        pg.query("drop table " + t)
    for sq in ("nq1", "nq2", "nq3", "nq4", "nq5", "nq6", "nq7", "nq8"):
        pg.query("drop sequence " + sq)
    return nfails, notes


# Functions and aggregates (docs/m3-engine.md 6dl): a table joined with itself, `md5`, `left` and `right`, `count(distinct ...)`, and the ones already answered that a
# client writes beside them. Answered, each held to PostgreSQL 16. The tables: repeated values and nulls, an empty one, texts of several bytes a character.
FUNCFIXED = [
    ("create table fn1 (k bigint primary key, g integer, v text, s smallint)", "ddl"),
    ("create table fn2 (id bigint primary key, series integer, parent bigint)", "ddl"),
    ("create table fn0 (k bigint primary key, g integer, v text)", "ddl"),
    ("create table fn3 (k bigint primary key, n bigint, t text)", "ddl"),
    ("insert into fn1 values (1, 1, 'a', 2), (2, 1, 'b', null), (3, 2, 'c', 3), (4, null, 'd', 3), (5, 2, 'a', -1), (6, 3, null, 2), (7, 1, 'héllo', 4), (8, 3, '日本語', 0)", "write"),
    ("insert into fn2 values (1, 1, null), (2, 2, 1), (3, 1, 2), (4, 3, 3)", "write"),
    # a table joined with itself: inner, left, a comma, three times, with a third table, by the key and not, ORDER BY, LIMIT, GROUP BY, `*` and `a.*`
    ("select a1.k from fn1 a1 join fn1 a2 on a1.k = a2.k", "set"),
    ("select b.k from fn1 a join fn1 b on a.g = b.g where a.k = 1", "set"),
    ("select a.k, b.k from fn1 a join fn1 b on a.g = b.g and a.k <> b.k order by 1, 2", "order"),
    ("select a.k, b.k from fn1 a left join fn1 b on a.g = b.g and a.k < b.k order by 1, 2", "order"),
    ("select a.k, b.k from fn1 a, fn1 b where a.k = b.s order by 1, 2", "order"),
    ("select a.k, b.k, c.k from fn1 a, fn1 b, fn1 c where a.g = b.g and b.g = c.g and a.k < b.k and b.k < c.k order by 1, 2, 3", "order"),
    ("select a.k, b.k, c.id from fn1 a join fn1 b on a.g = b.g join fn2 c on c.series = b.g where a.k < b.k order by 1, 2, 3", "order"),
    ("select c.id, a.k, b.k from fn2 c join fn1 a on a.g = c.series join fn1 b on b.s = a.g order by 1, 2, 3", "order"),
    ("select o.id, p.id from fn2 o join fn2 p on p.id = o.parent order by 1", "order"),
    ("select o.id, p.id, q.id from fn2 o left join fn2 p on p.id = o.parent left join fn2 q on q.id = p.parent order by 1", "order"),
    ("select count(*) from fn1 a join fn1 b on a.g = b.g", "set"),
    ("select a.g, count(*), max(b.v) from fn1 a join fn1 b on a.g = b.g group by a.g order by 1", "order"),
    ("select a.k from fn1 a join fn1 b on a.g = b.g where a.k < b.k order by a.k desc limit 2", "order"),
    ("select a.* from fn1 a join fn1 b on a.k = b.k where b.g = 1 order by 1", "order"),
    ("select * from fn1 a join fn1 b on a.k = b.k order by 1", "order"),
    ("select a.v || b.v from fn1 a join fn1 b on a.s = b.k order by a.k, b.k", "order"),
    ("select a.k || ':' || b.k from fn1 a join fn1 b on a.g = b.s order by 1", "order"),
    ("select count(*) from fn0 a join fn0 b on a.k = b.k", "set"),
    ("select a.k from fn1 a join fn0 b on a.k = b.k", "set"),
    (P("select b.k from fn1 a join fn1 b on a.g = b.g where a.k = $1 order by 1", "3"), "order"),
    # inside a derived table, an exists, an in, a scalar subquery, a UNION, an insert ... select and a CTE
    ("select * from (select a.k, b.v from fn1 a join fn1 b on a.g = b.g) d order by 1, 2", "order"),
    ("select count(*) from (select a.k from fn1 a join fn1 b on a.g = b.g where a.k <> b.k) d", "set"),
    ("select k from fn1 where exists (select 1 from fn1 a join fn1 b on a.g = b.g where a.k <> b.k) order by k", "order"),
    ("select k from fn1 where k in (select b.k from fn1 a join fn1 b on a.g = b.g where a.k = 1) order by k", "order"),
    ("select (select count(*) from fn1 a join fn1 b on a.g = b.g)", "set"),
    ("select id, (select count(*) from fn1 a join fn1 b on a.g = b.g where a.g = 1) from fn2 order by id", "order"),
    ("select a.k from fn1 a join fn1 b on a.g = b.g where a.k < b.k union select id from fn2", "set"),
    ("insert into fn3 select a.k, count(*), 'p' from fn1 a join fn1 b on a.g = b.g group by a.k", "write"),
    ("with c as (select a.k, b.v from fn1 a join fn1 b on a.g = b.g) select count(*) from c", "set"),
    ("with c as (select k, g from fn1) select x.k, y.k from c x join c y on x.g = y.g order by 1, 2", "order"),
    ("with c as (select k, g from fn1) select c.k, y.k from c join c y on c.g = y.g order by 1, 2", "order"),
    ("with c as (select k, g from fn1) select y.k, c.k from c y join c on c.g = y.g where c.k < 4 order by 1, 2", "order"),
    ("select x.k, y.k from (select k, g from fn1) x join (select k, g from fn1) y on x.g = y.g order by 1, 2", "order"),
    ("select o.id, (select count(*) from fn2 i where i.series = o.series) from fn2 o order by 1", "order"),
    # md5: texts of 0 to 1,000 bytes (the padding's edges at 55, 56 and 64), several bytes a character, null, a bytea, a parameter, in a WHERE and a GROUP BY
    ("select md5('abc'), md5(''), md5('é'), md5('日本'), md5(null)", "set"),
    ("select md5('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'), md5('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'), md5('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'), md5('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')", "set"),
    ("select md5(decode('00ff', 'hex')), md5(decode('616263', 'hex')), md5(sha256('abc'))", "set"),
    ("select k, md5(v) from fn1 order by k", "order"),
    ("select k from fn1 where md5(v) = '0cc175b9c0f1b6a831c399e269772661' order by k", "order"),
    ("select md5(v), count(*) from fn1 group by md5(v) order by 1", "order"),
    ("select md5(k::text || ':' || coalesce(v, '')) from fn1 order by k", "order"),
    (P("select md5($1::text)", "abc"), "set"),
    # left and right: every edge, by characters, a null either side, a smallint and a literal as the count
    ("select left('abcdef', 2), left('abcdef', -2), left('abcdef', 10), left('abcdef', -10), left('abcdef', 0), left('héllo', 2), left('日本語', -1)", "set"),
    ("select right('abcdef', 2), right('abcdef', -2), right('abcdef', 10), right('abcdef', -10), right('abcdef', 0), right('héllo', 4), right('日本語', -1)", "set"),
    ("select left('abc', -2147483648), left('abc', 2147483647), right('abc', 2147483647), right('abc', -2147483647)", "set"),
    ("select left(null, 1), left('abc', null), right(null, 1), right('abc', null), left('', 3), right('', -3)", "set"),
    ("select left('abc', 2::smallint), left('abc', '2'), right('abc', 1::smallint), right('abc', '-1')", "set"),
    ("select k, left(v, 2), right(v, 2), left(v, g), right(v, s) from fn1 order by k", "order"),
    ("select k from fn1 where left(v, 1) = 'a' order by k", "order"),
    (P("select left($1::text, $2::integer), right($1::text, $2::integer)", "日本語x", "2"), "set"),
    # count(distinct ...) and sum, min, max: with and without GROUP BY, nulls, over no row, in HAVING, a scalar subquery and a derived table
    ("select count(distinct g), count(distinct v), sum(distinct g), min(distinct g), max(distinct v), count(distinct s), sum(distinct s) from fn1", "set"),
    ("select count(distinct g), sum(distinct g), count(distinct v) from fn1 where k > 100", "set"),
    ("select count(distinct g), count(distinct v) from fn0", "set"),
    ("select g, count(distinct v), count(v), count(distinct s), sum(distinct s) from fn1 group by g order by g", "order"),
    ("select g from fn1 group by g having count(distinct v) > 1 order by g", "order"),
    ("select (select count(distinct v) from fn1), (select count(distinct g) from fn1 where k < 3)", "set"),
    ("select * from (select g, count(distinct v) as n from fn1 group by g) d order by g", "order"),
    ("select count(distinct a.g) from fn1 a join fn1 b on a.k = b.k", "set"),
    ("select count(distinct k % 3), count(distinct left(v, 1)) from fn1", "set"),
    ("select count(distinct md5(v)) from fn1", "set"),
    ("select id, (select count(distinct v) from fn1 where g = series) from fn2 order by id", "order"),
    # string_agg with its own ORDER BY (nulls among the values, over no row, with GROUP BY), split_part, and what a client composes of them
    ("select string_agg(v, ',' order by k) from fn1", "set"),
    ("select string_agg(v, ',' order by k desc) from fn1 where g = 1", "set"),
    ("select string_agg(v, ',' order by k) from fn1 where false", "set"),
    ("select string_agg(v, ',' order by k) from fn1 where v is null", "set"),
    ("select g, string_agg(v, ';' order by v) from fn1 group by g order by g", "order"),
    ("select split_part('a,b,c', ',', 2), split_part('a,b,c', ',', -1), split_part('a,b,c', ',', 9), split_part(v || ':x', ':', 1) from fn1 where k = 1", "set"),
    ("select coalesce(left(md5(string_agg(a::text || ':' || b, ',' order by a)), 14), '') from (select fn1.k as a, fn2.series as b from fn1 join fn2 on fn2.id = fn1.k) d", "set"),
    ("select coalesce(left(md5(string_agg(a::text || ':' || b, ',' order by a)), 14), '') from (select fn1.k as a, fn2.series as b from fn1 join fn2 on fn2.id = fn1.k where false) d", "set"),
    ("select g, coalesce(left(md5(string_agg(k::text || ':' || coalesce(v, ''), ',' order by k)), 14), '') from fn1 group by g order by g", "order"),
    ("select k::text || ':' || g, 'n' || s, s || 'n', v || k from fn1 order by k", "order"),
    # errors PostgreSQL raises, the engine the same
    ("select md5(1)", "set"),
    ("select md5(k) from fn1", "set"),
    ("select left(5, 1)", "set"),
    ("select left(v, 2::bigint) from fn1", "set"),
    ("select left(v, k) from fn1", "set"),
    ("select md5(repeat('a', 3))", "set"),  # (refused here until docs/m3-engine.md 6ds 4 built `repeat`)
    ("select * from fn3 order by k", "order"),
]
# Refused on purpose (docs/m3-engine.md 6dl), each beside PostgreSQL 16's answer (None: an answer).
FUNCUNSUP = [
    ("select * from fn1 join fn1 on true", "42712"),
    ("select * from fn1 a join fn1 a on true", "42712"),
    ("select * from fn1 a join fn2 a on true", "42712"),
    ("select * from fn1, fn1", "42712"),
    ("select g from fn1 a join fn1 b on a.g = b.g", "42702"),
    ("select count(distinct *) from fn1", "42601"),
    ("select count(distinct g, k) from fn1", "42883"),
    ("select upper(distinct v) from fn1", "42809"),
    ("select string_agg(distinct v, ',' order by k) from fn1", "42P10"),
    ("select string_agg(distinct v, ',' order by v) from fn1", None),
    ("select count(distinct interval '1 day') from fn1", None),
    ("select count(distinct case when k = 1 then interval '1 day' else interval '24 hours' end) from fn1", None),
    ("select sum(distinct k) from fn1", None),
    ("select count(distinct v) over () from fn1", "0A000"),
    ("select id, (select count(*) from fn1 f where f.g in (select series from fn2 s where s.series = (select series from fn2 where id = o.parent))) from fn2 o", None),
]


def function_refusals(pg):
    """FUNCUNSUP (docs/m3-engine.md 6dl): each refused with a tag, and PostgreSQL 16's answer the one written beside it."""
    notes = []
    setup = [x[0] for x in FUNCFIXED[:6]]
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "fnunsup.db"), lines(setup) + lines(x[0] for x in FUNCUNSUP))
    for (sql, want), ans in zip(FUNCUNSUP, eng[len(setup):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or not ans[0].startswith("refused ") or ans[0] == "refused effect-denied":
            raise SystemExit("engine_check: %s: the engine says %s, and this is one it does not answer" % (sql, ans))
        if err != want:
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    return notes


def functions(pg):
    """FUNCFIXED, none refused and each answer PostgreSQL's; then FUNCUNSUP."""
    with tempfile.TemporaryDirectory() as d:
        feng = run_engine(os.path.join(d, "functions.db"), lines(t[0] for t in FUNCFIXED))
    def table(sql):
        m = re.match(r"(?:insert into|update|delete from) (fn\w+)", sql)
        return m.group(1) if m else "fn1"
    fcounts, ffails, _, _ = compare(pg, [(sql, how, table(sql)) for sql, how in FUNCFIXED], feng, True)
    print("engine_check: %d statements of a table joined with itself, md5, left, right, distinct aggregates and string_agg, none refused: %s" % (len(FUNCFIXED), ", ".join("%s=%d" % kv for kv in sorted(fcounts.items()))))
    notes = function_refusals(pg)
    print("engine_check: %d of them refused on purpose, each beside PostgreSQL's answer" % len(FUNCUNSUP))
    # right(t, -2147483648) is the empty text: the count's opposite is past every text's length. PostgreSQL says so from 16.16 (2026-11-12) on; before it the opposite
    # overflowed and the answer was the whole text, which is a note from an older 16 and from another major.
    sql = "select right('abc', -2147483648)"
    with tempfile.TemporaryDirectory() as d:
        ans = run_engine(os.path.join(d, "fnleast.db"), [sql])[0]
    if "R ." not in ans:
        raise SystemExit("engine_check: %s: the engine says %s, expected ''" % (sql, ans))
    err, _, rows, _ = pg.query(sql)
    got = None if err is not None or not rows else rows[0][0]
    if got != b"":
        vnum = int(pg.query("show server_version_num")[2][0][0])
        if PGMAJOR[0] == 16 and (vnum >= 160016 or got != b"abc"):
            raise SystemExit("engine_check: %s: PostgreSQL says %r (%s), expected ''" % (sql, got, err))
        notes.append("%s: %r, where PostgreSQL 16.16 says ''" % (sql, got))
    for t in ("fn1", "fn2", "fn0", "fn3"):
        pg.query("drop table " + t)
    return ffails, notes


DEEP = "[" * 101 + "]" * 101
# Texts read as JSON row by row (docs/m3-engine.md 6dm 2), each an SQL expression: those PostgreSQL 16 refuses (22P02) and some it takes, blanks between tokens.
JSONTEXTS = ["'\"a' || chr(9) || 'b\"'", "'\"\\x\"'", "'1.'", "'1x'", "'truex'", "'[1}'", "'{\"a\":1]'", "'[1] x'", "'[1,]'", "'{\"a\" 1}'",
             "chr(10) || '[1,' || chr(13) || chr(9) || '2]' || chr(10)", "'\"\\u12\"'", "'.5'", "'-'", "'1e'", "''", "'  '", "'{\"a\":1,}'", "'[1,' || chr(12) || '2]'",
             "'01'", "'nul'", "'[1 2]'", "'{\"a\":1 \"b\":2}'", "'\"\\ud834\\udd1e\"'", "'-0.5e+3'", "'[[], {}, \"\\/\"]'", "'{,}'", "'[,1]'", "'\"a\" : 1'", "'tRue'"]
JSONFIXED = [
    ("create table jt1 (k bigint primary key, a integer, b text, c smallint, d timestamptz, e timestamp, f boolean)", "ddl"),
    ("create table jt2 (k bigint primary key, p bigint, b text, n integer)", "ddl"),
    ("create table jt0 (k bigint primary key, a integer)", "ddl"),
    ("create table jt3 (k bigint primary key, j text)", "ddl"),
    ("insert into jt1 values (1, 10, 'x', 1, '2026-12-03 03:47:55.123456+00', '2026-12-03 03:47:55', true), (2, null, 'y\"z\\w', null, '2026-12-03 03:47:55.1+00', null, false), "
     "(3, -7, null, 3, null, '0005-01-01 00:00:00', null), (4, 2147483647, 'héllo/日本', -32768, '2026-01-01 00:00:00+00', '1999-12-31 23:59:59.5', true)", "write"),
    ("insert into jt1 values (5, 0, 'a' || chr(10) || 'b' || chr(9) || chr(1) || chr(127) || chr(8) || chr(12) || chr(13) || chr(31), 5, null, null, null)", "write"),
    ("insert into jt2 values (1, 1, 'q', 3), (2, 1, 'r', 1), (3, 2, null, 2), (4, 9, 's', null), (5, 1, 'r', 2), (6, 4, 'Ab', 7)", "write"),
    ("insert into jt3 values (1, '{\"b\": 1, \"a\": [1, 2.50, -0, 1e2]}'), (2, '[1, \"x\\u00e9\\\"y\", null, true]'), (3, ' {\"a\" :  1 } '), (4, '  7 '), (5, null), "
     "(6, '{\"aa\": 1, \"b\": 2, \"a\": 3, \"\": 0, \"b\": 4}'), (7, '\"\\/\\b\\f\\n\\r\\t\"'), (8, '{\"a\":1'), (9, '01'), (10, '[1,]'), "
     "(20, '{" + ", ".join('"k%d": %d' % (i, i) for i in range(1025)) + "}')", "write"),
    ("create table jt4 (k bigint primary key, j text)", "ddl"),
    ("insert into jt4 values " + ", ".join("(%d, %s)" % (i + 1, e) for i, e in enumerate(JSONTEXTS)), "write"),
    # json_build_object: every type of value and of key, nested, with case and coalesce, of no arguments, duplicate keys
    ("select json_build_object('k', k, 'a', a, 'b', b, 'c', c, 'd', d, 'e', e, 'f', f) from jt1 order by k", "order"),
    ("select json_build_object()", "set"),
    ("select json_build_object('x', 1, 'y', 'two', 'x', null, 'z', true)", "set"),
    ("select k, json_build_object(k, a, f, b, d, e, c, 'v') from jt1 where k < 5 order by k", "order"),
    ("select json_build_object('n', json_build_object('m', k, 'l', json_build_object()), 'v', case when a > 0 then 'pos' when a < 0 then 'neg' end) from jt1 order by k", "order"),
    ("select json_build_object('c', coalesce(b, '-'), 'z', coalesce(a, 0) + 1, 'w', upper(b)) from jt1 order by k desc", "order"),
    ("select json_build_object('cnt', (select count(*) from jt2), 'dist', (select count(distinct p) from jt2), 'mx', (select max(n) from jt2), 'none', (select max(a) from jt0))", "set"),
    ("select json_build_object('j', '[1,  2]'::json, 'jb', '{\"z\": 1, \"a\": [2, {}]}'::jsonb, 't', 'x'::text, 'e', '{}'::json)", "set"),
    ("select json_build_object('x', k)::text, json_build_object('y', b)::jsonb from jt1 order by k", "order"),
    ("select json_build_object(b, k) from jt1 where b is not null order by k", "order"),
    ("select json_build_object('id', k, 'kids', (select coalesce(json_agg(json_build_object('k', c.k, 'b', c.b) order by c.k), '[]'::json) from jt2 c where c.p = 1)) from jt1 where k = 1", "set"),
    ("select json_build_object('one', (select json_build_object('k', k, 'b', b) from jt1 where k = 2), 'two', (select coalesce(json_agg(b order by k), '[]'::json) from jt2 where p = 7))::text", "set"),
    # correlated subqueries (6cl's keyed path, 6dm 11): in an item, in an aggregate's argument, inside another scalar subquery
    ("select json_build_object('id', x.k, 'kids', (select coalesce(json_agg(json_build_object('k', c.k, 'b', c.b) order by c.k), '[]'::json) from jt2 c where c.p = x.k)) from jt1 x order by x.k", "order"),
    ("select json_agg(json_build_object('k', x.k, 'n', (select count(*) from jt2 c where c.p = x.k)) order by x.k) from jt1 x", "set"),
    ("select (select json_agg(json_build_object('k', x.k, 'kids', (select json_agg(c.k order by c.k) from jt2 c where c.p = x.k)) order by x.k) from jt1 x where x.k < 4)", "set"),
    # the errors
    ("select json_build_object(b, 1) from jt1", "set"),
    ("select json_build_object('a', k, b) from jt1", "set"),
    ("select json_build_object('{}'::json, k) from jt1", "set"),
    ("select json_build_object(k::text::jsonb, 1) from jt1", "set"),
    ("select b::json from jt1 where k = 1", "set"),
    ("select j::json from jt3 where k = 8", "set"),
    ("select j::jsonb from jt3 where k = 9", "set"),
    ("select '{}'::json = '{}'::json", "set"),
    ("select k from jt1 where json_build_object('k', k) = json_build_object('k', 1)", "set"),
    ("select jsonb_pretty(json_build_object('a', k)) from jt1", "set"),
    ("select jsonb_pretty(b) from jt1", "set"),
    ("select lower(k) from jt1", "set"),
    ("select upper(json_build_object('a', 1))", "set"),
    ("select greatest('[1]'::json, '[2]'::json)", "set"),
    ("select not '{}'::json", "set"),
    ("select json_build_object('a', 1) + 1", "set"),
    # json_agg of each type, with nulls, over no row, with GROUP BY and HAVING, in a scalar subquery
    ("select json_agg(k order by k) from jt1", "set"),
    ("select json_agg(b order by k desc) from jt1", "set"),
    ("select json_agg(a order by a desc nulls last) from jt1", "set"),
    ("select json_agg(a order by a nulls first) from jt1", "set"),
    ("select json_agg(d order by k), json_agg(e order by k), json_agg(f order by k), json_agg(c order by k) from jt1", "set"),
    ("select json_agg(json_build_object('k', k, 'b', b) order by k) from jt1", "set"),
    ("select json_agg(k order by k) from jt0", "set"),
    ("select coalesce(json_agg(k order by k), '[]'::json) from jt0", "set"),
    ("select p, json_agg(b order by k), count(*) from jt2 group by p order by p", "order"),
    ("select p, json_agg(n order by n desc) from jt2 group by p having count(*) > 1 order by p", "order"),
    ("select (select json_agg(k order by k) from jt2 where p = 1)", "set"),
    ("select json_agg(p order by p) from jt2", "set"),
    ("select json_agg(j::json order by k) from jt3 where k < 5", "set"),
    ("select json_agg(j::jsonb order by k) from jt3 where k < 8 and k <> 5", "set"),
    ("select json_agg(json_build_object('p', p, 'n', n) order by k), max(k) from jt2 where k > 1", "set"),
    # the casts each way, the texts kept as written; a column's text as json and as jsonb
    ("select '{\"b\":1,\"a\":[1,2]}'::json, '{\"b\":1,\"a\":[1,2]}'::jsonb, cast(' [1, {\"x\" : null}] ' as json)::text", "set"),
    ("select k, j::json, j::jsonb, j::json::jsonb::text from jt3 where k < 8 order by k", "order"),
    ("select '{\"a\":{\"b\":[]}}'::jsonb::json, '[true,false,null]'::jsonb::text", "set"),
    ("select '[1.0, 1e2, 1E-2, -0, -0.0, 0.10, 1.5e1, 1.50e1, 0.0e-3, 100e-2, 12E+1, 1e10, 123456789012345678901234567890, -12.3400e-5, 5e-1000]'::jsonb", "set"),
    ("select '{\"aa\":1,\"b\":2,\"a\":3,\"\":0,\"b\":4,\"é\":5,\"z\":6,\"ab\":{\"y\":1,\"x\":2}}'::jsonb", "set"),
    ("select '[\"\\u00e9\\ud83d\\ude00\\/\\\"\\\\\", \"\\u0001x\\u001f\\u007f\"]'::jsonb, '\"\\u00e9\"'::json", "set"),
    ("select ('[1,' || chr(10) || chr(13) || chr(9) || ' 2]')::json, ('[1,' || chr(10) || ' 2]')::jsonb", "set"),
    ("select coalesce(null::json, '[]'), coalesce(null::jsonb, ' {\"b\":1, \"a\":2} ')", "set"),
    # jsonb_pretty
    ("select jsonb_pretty('{\"b\":[1,{\"c\":{\"d\":null}}],\"a\":{\"x\":[2,3]},\"s\":\"t\\\"u, v\"}'), jsonb_pretty('7'), jsonb_pretty('\"s\"'), jsonb_pretty(null)", "set"),
    ("select k, jsonb_pretty(json_build_object('k', k, 'b', b, 'n', json_build_object('d', d))::jsonb) from jt1 order by k", "order"),
    ("select jsonb_pretty(j::jsonb) from jt3 where k in (1, 2, 6)", "set"),
    # lower and upper: the ASCII letters alone
    ("select k, lower(b), upper(b) from jt1 order by k", "order"),
    ("select lower('ÀBC dé'), upper('àbc DÉ'), upper('ß'), lower(null), upper('')", "set"),
    # ORDER BY an expression: joins, left joins, derived tables, GROUP BY, desc, ties broken by a further key
    ("select k from jt1 order by lower(coalesce(b, '')), k", "order"),
    ("select k, b from jt1 order by upper(b) desc, k", "order"),
    ("select k from jt1 order by lower(b), k desc", "order"),
    ("select k from jt1 order by lower(b) desc, k desc", "order"),
    ("select x.k, y.k from jt1 x join jt2 y on y.p = x.k order by coalesce(y.b, '') || x.b desc, y.k", "order"),
    ("select x.k, y.b from jt1 x left join jt2 y on y.p = x.k order by lower(coalesce(y.b, 'z')), x.k, y.k", "order"),
    ("select d.k from (select k, b from jt1 where k > 1) d order by coalesce(d.b, 'm'), d.k", "order"),
    ("select p, count(*) from jt2 group by p order by coalesce(p, 0) % 3, p", "order"),
    ("select k from jt1 order by a + c, k", "order"),
    ("select k, n from jt2 order by n * -1 desc, k limit 4", "order"),
    # arithmetic of scalar subqueries
    ("select (select count(*) from jt1) + (select count(*) from jt2)", "set"),
    ("select (select max(k) from jt1) * 2 - (select min(k) from jt2), (select count(*) from jt0) = 0", "set"),
    ("select (select count(*) from jt1) + 1, k from jt2 order by k", "order"),
    ("select (select max(b) from jt1) || '!'", "set"),
    # keys of every type that are not null, an argument's error before an odd count, a built object's text cast (never a constant: stable), lower of 'Z',
    # an EXISTS between a call's arguments, jsonb keys that need escaping
    ("select json_build_object(k, a, f, b, d, e, e, c, c, 'v') from jt1 where k = 1", "set"),
    ("select json_build_object('a', 1 / (a - a), 'b') from jt1 where k = 1", "set"),
    ("select json_build_object('a', 1)::text::integer from jt1 where k = 1", "set"),
    ("select (json_build_object('a', 1)::text || 'x')::json from jt1 where k = 1", "set"),
    ("select lower('XYZ@[`'), upper('xyz@[`{')", "set"),
    ("select json_build_object('e', exists (select 1 from jt2 where p = 9), 'n', 1), json_build_object('e', exists (select 1 from jt2), 'n', 2)", "set"),
    ("select '{\"a\\\"b\": 1, \"\\n\": 2, \"\\u00e9\": 3}'::jsonb", "set"),
    ("select coalesce(b, '[]'::json) from jt1", "set"),
    ("select (select x.b::text from jt1 x where x.k = 1), (select y.b from jt1 y where y.k = 4)", "set"),
    # json_agg's ORDER BY with the nulls' place
    ("select json_agg(k order by b nulls first), json_agg(k order by b desc nulls last), json_agg(b order by b desc nulls first) from jt1", "set"),
    # a scalar subquery whose item is a column or a call cast: named as the column or the call
    ("select (select json_agg(b order by k)::jsonb from jt2 where p = 1), (select k::text from jt1 where k = 2), (select max(n)::text::integer from jt2)", "set"),
    ("select (select json_build_object('k', k)::text as w from jt1 where k = 3), (select x.b::text from jt1 x where x.k = 1) || '.'", "set"),
    ("select k, (select count(*)::text from jt2 y where y.p = x.k) from jt1 x order by k", "order"),
    # by the extended protocol, a parameter used in several subqueries
    (P("select json_build_object('k', k, 'b', b, 'n', (select count(*) from jt2 where p = $1), 'kids', (select coalesce(json_agg(json_build_object('k', c.k, 'n', c.n) order by c.k), '[]'::json) from jt2 c where c.p = $1)) from jt1 where k = $1", "1"), "set"),
    (P("select json_build_object('one', (select json_build_object('k', k, 'b', b) from jt1 where k = $1), 'two', (select coalesce(json_agg(b order by k), '[]'::json) from jt2 where p = $1))::text", "2"), "set"),
    (P("select json_build_object('a', $1::int, 'b', $2::text, 'c', lower($3))", "5", "AbC", "DeF"), "set"),
    (P("select (select b from jt1 where k = $1), (select count(*) from jt2 where p = $1) + (select count(*) from jt2 where k = $1)", "1"), "set"),
]
# a json key of an ORDER BY, a GROUP BY or a DISTINCT: 42883, as PostgreSQL raises it before any row; `count` of a json (docs/m3-engine.md 6ec 4)
JSONFIXED += [("select '{}'::json from jt1 order by 1", "order"), ("select json_build_object('k', k) from jt1 group by 1", "order"),
              ("select distinct json_build_object('k', 1) from jt1", "order"), ("select count(json_build_object('k', k)) from jt1", "set")]
# each text of jt4 read as json and as jsonb, row by row
JSONFIXED += [("select k, j::json from jt4 where k = %d" % (i + 1), "set") for i in range(len(JSONTEXTS))]
JSONFIXED += [("select k, j::jsonb from jt4 where k = %d" % (i + 1), "set") for i in range(len(JSONTEXTS))]
# Refused on purpose (docs/m3-engine.md 6dm), each beside PostgreSQL 16's answer (None: an answer).
JSONUNSUP = [
    # a jsonb answer that is its own ORDER BY key: PostgreSQL sorts it as jsonb (7 before 14); the engine has no jsonb order and refuses,
    # never sorting it as its text ("14" before "7"): 6dm 1
    ("select json_build_object('n', k * 7)::jsonb from jt1 order by 1", None),
    ("select '[1,'::json", "22P02"),
    ("select k, '[1,'::json from jt0", "22P02"),
    # an object of more members than canonical keeps open at once (1,024)
    ("select j::jsonb from jt3 where k = 20", None),
    ("select (select k::text z from jt1 where k = 1)", None),
    ("select '[1,2]'::jsonb - 1", None),
    ("select '{\"a\": 1}'::jsonb - 'a'", None),
    ("select '[1]'::jsonb like '[%'", "42883"),
    ("select '[1]'::json in ('[1]', '[2]')", "42883"),
    ("select k from jt1 where json_build_object('k', k) in ('{\"k\" : 1}')", "42883"),
    ("select '[1]'::jsonb in ('[1]')", None),
    ("select '\"\\ud800\\u0041\"'::json", None),
    ("select '\"\\ud800\\u0041\"'::jsonb", "22P02"),
    ("select k from jt1 order by b nulls first", None),
    ("select (select 'x'::text from jt1 where k = 1)", None),
    ("select (select (max(k))::text from jt1)", None),
    ("create table jx (k bigint primary key, j jsonb)", None),
    ("select distinct '[1]'::json", "42883"),
    ("select json_build_object('k', k) from jt1 union select json_build_object('k', 1)", "42883"),
    ("select json_build_object('k', k) from jt1 union all select json_build_object('k', 1)", None),
    ("select '{\"a\":1}'::jsonb = '{\"a\":1}'::jsonb", None),
    ("select k from jt1 order by '{}'::jsonb", None),
    ("select greatest('{}'::jsonb, '[]'::jsonb)", None),
    ("select json_agg(k) from jt1", None),
    ("select json_agg(distinct k) from jt1", None),
    ("select json_agg(distinct k order by k) from jt1", None),
    ("select json_agg('x' order by k) from jt1", "42804"),
    ("select json_agg(b order by p) from jt2", None),
    ("select json_agg(json_build_object('k', k) order by json_build_object('k', k)) from jt1", "42883"),
    ("select '\"\\u0000\"'::json", None),
    ("select '\"\\ud800\"'::json", None),
    ("select '\"\\u0000\"'::jsonb", "22P05"),
    ("select '\"\\udc00x\"'::jsonb", "22P02"),
    ("select '%s'::json" % DEEP, None),
    ("select '1e1001'::jsonb", None),
    (P("select json_build_object('a', $1)", "x"), "42P18"),
    ("select json_build_object('a', '\\x01'::bytea)", None),
    ("select json_build_object('a', interval '1 day')", None),
    # (`json_build_object('a', 1) || 'x'` was here: answered since 6dr 4, compared in tests/engine_sibling.py)
    ("select json_build_object('a', 1)::jsonb - 'a'", None),
    ("select 1::json", "42846"),
    ("select '1'::jsonb::int", None),
    ("select json_build_object(null, 1)", "22004"),
    ("select '{\"a\":1'::json", "22P02"),
    ("select (select max(a) from jt1) / (select count(*) from jt0)", "22012"),
    ("select k from jt1 order by lower(b) nulls first", None),
    ("select json_build_object(%s)" % ", ".join("'k%d', %d" % (i, i) for i in range(51)), "54023"),
    ("create table jx (k bigint primary key, b text generated always as (json_build_object('k', k)::text) stored)", "42P17"),
]
# Answers that are PostgreSQL 16's as written here (docs/m3-engine.md 6dm): the engine must give them, PostgreSQL 16 too; another version's other answer is a note.
JSONPINNED = [
    ("select jsonb_pretty('{}')", "{\n}"),
    ("select jsonb_pretty('[]')", "[\n]"),
    ("select jsonb_pretty('{\"a\":{},\"b\":[[]]}')", "{\n    \"a\": {\n    },\n    \"b\": [\n        [\n        ]\n    ]\n}"),
    ("select json_build_object('a', 1, 'b', '{\"c\":2}'::json)::text", "{\"a\" : 1, \"b\" : {\"c\":2}}"),
    ("select json_agg(x order by x)::text from (select 1 as x) d", "[1]"),
]


def json_refusals(pg):
    """JSONUNSUP (docs/m3-engine.md 6dm): each refused with a tag, and PostgreSQL 16's answer the one written beside it."""
    notes = []
    setup = [x[0] for x in JSONFIXED[:10]]
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "jsunsup.db"), lines(setup) + lines(x[0] for x in JSONUNSUP))
    for (sql, want), ans in zip(JSONUNSUP, eng[len(setup):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or not ans[0].startswith("refused ") or ans[0] == "refused effect-denied":
            raise SystemExit("engine_check: %s: the engine says %s, and this is one it does not answer" % (sql, ans))
        if err != want:
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    return notes


def json_pinned(pg):
    """JSONPINNED: the engine gives the answer written there; so does PostgreSQL 16, and another version's other answer is a note."""
    notes = []
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "jspinned.db"), lines(x[0] for x in JSONPINNED))
    for (sql, want), ans in zip(JSONPINNED, eng):
        rows = [l for l in ans if l.startswith("R ")]
        if not ans[:1] or not ans[0].startswith("ok ") or rows != ["R " + want.encode().hex()]:
            raise SystemExit("engine_check: %s: the engine says %s, where PostgreSQL 16 says %r" % (sql, ans, want))
        err, _, prows, _ = pg.query(sql)
        got = None if err is not None or not prows else prows[0][0]
        if got != want.encode():
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL 16 says %r, expected %r" % (sql, got, want))
            notes.append("%s: %r, where PostgreSQL 16 says %r" % (sql, got, want))
    return notes


def json_clocked(pg):
    """`to_char(now() at time zone 'utc', ...)` in a built object (docs/m3-engine.md 6dm 10): what the clock says, and the same text PostgreSQL writes for that time."""
    t1 = 849088800123000        # 2026-11-27 10:00:00.123
    sql = "select json_build_object('at', to_char(now() at time zone 'utc', 'YYYY-MM-DD\"T\"HH24:MI:SS.MS\"Z\"'), 'n', (select count(*) from jt0))"
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "jsclock.db"), ["create table jt0 (k bigint primary key, a integer)", "!clock %d" % t1, sql])
    want = '{"at" : "2026-11-27T10:00:00.123Z", "n" : 0}'
    got = [l for l in eng[-1] if l != "clock"]
    if got[:1] != ["ok SELECT 1"] or "R " + want.encode().hex() not in got:
        raise SystemExit("engine_check: %s with the clock set: the engine says %s" % (sql, eng[-1]))
    err, _, rows, _ = pg.query(sql.replace("now()", "'2026-11-27 10:00:00.123+00'::timestamptz"))
    if err is not None or rows != [[want.encode()]]:
        raise SystemExit("engine_check: %s at that time: PostgreSQL says %s %s" % (sql, err, rows))


def jsons(pg):
    """JSONFIXED, none refused and each answer PostgreSQL's; then JSONUNSUP, JSONPINNED and the clock."""
    with tempfile.TemporaryDirectory() as d:
        jeng = run_engine(os.path.join(d, "json.db"), lines(t[0] for t in JSONFIXED))
    def table(sql):
        m = re.match(r"(?:insert into|update|delete from) (jt\d)", sql)
        return m.group(1) if m else "jt1"
    jcounts, jfails, _, _ = compare(pg, [(sql, how, table(sql)) for sql, how in JSONFIXED], jeng, True)
    print("engine_check: %d statements of json_build_object, json_agg, jsonb_pretty, the casts, lower and upper, ORDER BY expressions and subqueries' arithmetic, none refused: %s"
          % (len(JSONFIXED), ", ".join("%s=%d" % kv for kv in sorted(jcounts.items()))))
    notes = json_refusals(pg)
    print("engine_check: %d of them refused on purpose, each beside PostgreSQL's answer" % len(JSONUNSUP))
    notes += json_pinned(pg)
    print("engine_check: %d answers pinned to PostgreSQL 16's (jsonb_pretty of empty containers, among others)" % len(JSONPINNED))
    json_clocked(pg)
    print("engine_check: a built object with to_char(now() at time zone 'utc', ...) is what the clock says, in PostgreSQL's text")
    for t in ("jt1", "jt2", "jt0", "jt3", "jt4"):
        pg.query("drop table " + t)
    return jfails, notes


# The remaining shapes (docs/m3-engine.md 6do): correlated subqueries as joins against the room, an `in` that is any SELECT. Answered, each held to PostgreSQL 16:
# the ten shapes a client sent in forms of this repository's own, with parameters (by the extended protocol) and constants; past the text forms (48 values: `crw`,
# 300 rows, ~150 keys) and where they do not answer. The tables: nulls among the keys, an empty one, integers of two widths.
def _corr_rows():
    out = []
    for c in range(0, 300, 100):
        out.append(("insert into cro values " + ", ".join("(%d, %s, %s, 1000)" % (k, "null" if k % 37 == 0 else k % 97, "null" if k % 23 == 0 else k % 5) for k in range(c + 1, c + 101)), "write"))
        out.append(("insert into crw values " + ", ".join("(%d, %s, %d, %s)" % (k, "null" if k % 41 == 0 else (k * 7) % 151, k % 5, "null" if k % 29 == 0 else "'w%d'" % (k % 13)) for k in range(c + 1, c + 101)), "write"))
    return out


CORR_R1 = "(%(o)s.k = $1 or (%(o)s.k in (select y.k from crm x join crm y on x.g = y.g where x.k = $1 union select v.k from crl u join crl v on u.r = v.r where u.k = $1) and not exists (select 1 from crb b where (b.a = $1 and b.b = %(o)s.k) or (b.a = %(o)s.k and b.b = $1))))"
CORR_R3 = "((%(o)s.vis = 4 and $2::boolean) or (%(o)s.au is not null and (exists (select 1 from crm x join crm y on x.g = y.g join crg g on g.n = x.g and g.op where x.k = $1 and y.k = %(o)s.au) or exists (select 1 from crl u join crl v on u.r = v.r where u.k = $1 and v.k = %(o)s.au))))"
CORR_NB = "not exists (select 1 from crb b where (b.a = $1 and b.b = %(o)s.au) or (b.a = %(o)s.au and b.b = $1))"

CORRFIXED = [
    ("create table cra (k bigint primary key, nm text, vis integer, au bigint, s integer)", "ddl"),
    ("insert into cra values (1, 'a', 4, 2, 1), (2, 'b', 1, 1, 1), (3, 'c', 4, null, 2), (4, 'd', 2, 3, 1), (5, 'e', 4, 5, 2), (6, 'f', 1, 1, 3), (7, null, 4, 9, 1), (8, 'h', null, 6, null)", "write"),
    ("create table crp (k bigint primary key, n integer, t text)", "ddl"),
    ("insert into crp values (1, 10, 'x'), (2, null, ''), (4, 7, 'y'), (6, 1, 'z'), (8, 3, null)", "write"),
    ("create table crm (k bigint, g bigint, primary key (k, g))", "ddl"),
    ("insert into crm values (1, 10), (2, 10), (3, 20), (4, 20), (1, 20), (5, 30), (8, 30)", "write"),
    ("create table crl (k bigint, r bigint, primary key (k, r))", "ddl"),
    ("insert into crl values (1, 100), (6, 100), (4, 200), (5, 200), (7, 300)", "write"),
    ("create table crb (a bigint, b bigint, primary key (a, b))", "ddl"),
    ("insert into crb values (1, 3), (4, 1), (2, 8)", "write"),
    ("create table crg (n bigint primary key, op boolean)", "ddl"),
    ("insert into crg values (10, true), (20, false), (30, null)", "write"),
    ("create table cri (k bigint primary key, s integer)", "ddl"),
    ("insert into cri values (1, 1), (2, 2), (3, null)", "write"),
    ("create table crd (id bigint primary key, gp text, title text, par bigint, done boolean)", "ddl"),
    ("insert into crd values (1, 'g', 'one', 10, false), (2, null, 'two', 11, false), (3, 'h', 'three', 10, true), (4, 'g', 'four', null, false), (5, 'g', 'five', 12, null), (6, 'h', 'six', 14, false)", "write"),
    ("create table crs (id bigint primary key, ser bigint, vis integer, au bigint)", "ddl"),
    ("insert into crs values (10, 1, 4, 2), (11, 1, 1, 6), (12, 2, 4, null), (13, null, 1, 1), (14, 1, 1, 3)", "write"),
    ("create table crn (id bigint primary key, doc bigint, at timestamptz, st text)", "ddl"),
    ("insert into crn values (1, 1, '2026-01-01 10:00:00+00', 'open'), (2, 1, '2026-02-01 10:00:00+00', 'shut'), (3, 2, null, 'x'), (4, 5, '2026-03-01 00:00:00+00', null), (5, 2, '2025-01-01 00:00:00+00', 'y'), (6, null, '2026-01-01 00:00:00+00', 'z')", "write"),
    ("create table cro (k integer primary key, y integer, s integer, b integer)", "ddl"),
    ("create table crw (k integer primary key, j integer, z integer, t text)", "ddl"),
    ("create table crz (k integer primary key, v integer)", "ddl"),
    ("create table crq (k integer primary key, n integer)", "ddl"),
    ("insert into crq values (1, 1), (2, 6), (3, null)", "write"),
] + _corr_rows() + [
    # 1: an `in` of self-joins joined by UNION under an OR under an AND, beside a correlated NOT EXISTS; after a left join, after an inner join with a second ON condition
    (P("select o.k, o.nm, coalesce(e.n, -1), coalesce(e.t, '') from cra o left join crp e on e.k = o.k where " + CORR_R1 % {"o": "o"} + " order by o.k limit 200", "1"), "order"),
    (P("select o.k, o.nm, coalesce(e.n, -1), coalesce(e.t, '') from cra o left join crp e on e.k = o.k where " + CORR_R1 % {"o": "o"} + " order by o.k limit 200", "4"), "order"),
    (P("select o.k, e.t from cra o join crp e on e.k = o.k and e.t <> '' where " + CORR_R1 % {"o": "o"} + " order by o.k", "1"), "order"),
    ("select o.k from cra o where (o.k = 2 or (o.k in (select y.k from crm x join crm y on x.g = y.g where x.k = 2 union select v.k from crl u join crl v on u.r = v.r where u.k = 2) and not exists (select 1 from crb b where (b.a = 2 and b.b = o.k) or (b.a = o.k and b.b = 2)))) order by 1", "order"),
    # an `in` whose SELECT is a join 6cy's two steps do not take: run as any SELECT (6do 1)
    (P("select o.k from cra o where o.k in (select y.k from crm x join crm y on x.g = y.g and y.k <> x.k where x.k = $1) order by 1", "1"), "order"),
    (P("select o.k from cra o where o.k in (select y.k from crm x join crm y on x.g = y.g where x.k = $1 and y.k <> x.k) order by 1", "1"), "order"),
    (P("select o.k from cra o where o.k in (select distinct y.k from crm x join crm y on x.g = y.g where x.k = $1) order by 1", "1"), "order"),
    ("select o.k from cra o where o.k in (select y.k from crm x join crm y on x.g = y.g join crg g on g.n = x.g where g.op) order by 1", "order"),
    ("select o.k from cra o where o.k in (select y.k from crm as x inner join crm as y on (x.g = y.g) where (x.k = 1)) order by 1", "order"),
    ("select o.k from cra o where o.k not in (select y.k from crm x join crm y on x.g = y.g where x.k = 1) order by 1", "order"),
    # (two that were refused on purpose before 6do: an `in` of an expression over a join; a correlated `in` of a few rows)
    ("select o.k from cra o where o.k in (select a.k + b.k from crm a join crm b on a.g = b.g) order by 1", "order"),
    ("select k from cri where k in (select a.k from cra a where a.s = cri.s) order by k", "order"),
    # (and the others 6cy, 6ci and 6cl refused on purpose that 6do answers, over these tables: an `in` of a join of three tables, of a left join, with a WHERE across
    # the join, with a second ON condition, with a column of the other table its table not said; of a UNION of integers of two widths; an EXISTS whose correlation
    # is under an OR inside an AND, one not an equality, one with a LIMIT)
    ("select o.k from cra o where o.k in (select a.k from crm a join crm b on a.g = b.g join crl c on c.k = a.k) order by 1", "order"),
    ("select o.k from cra o where o.k in (select a.k from crm a left join crm b on b.g = a.k) order by 1", "order"),
    ("select o.k from cra o where o.k in (select a.k from crm a join crm b on a.g = b.g where a.k < b.k) order by 1", "order"),
    ("select o.k from cra o where o.k in (select a.k from crm a join crm b on a.g = b.g and a.k = b.k) order by 1", "order"),
    ("select o.k from cra o where o.k in (select a.k from crm a join crl b on a.k = b.k where a.g < r) order by 1", "order"),
    ("select o.k from cra o where o.k in (select k from crq union select k from crm) order by 1", "order"),
    ("select o.k from cra o where exists (select 1 from crp p where p.k = o.k and (p.n = 1 and (p.n = o.s or p.k = o.s) or p.n = 7)) order by 1", "order"),
    ("select o.k from cra o where exists (select 1 from crp p where p.k > o.k) order by 1", "order"),
    ("select o.k from cra o where exists (select 1 from crp p where p.k = o.k limit 1) order by 1", "order"),
    ("select o.k from cra o where exists (select 1 from crp p where p.k = o.k and p.n >= 0 limit 1) order by 1", "order"),
    ("select o.k from cra o where (o.k = 1 or (o.k in (select y.k from crm x join crm y on x.g = y.g and y.k <> x.k where x.k = 1 union select v.k from crl u join crl v on u.r = v.r where u.k = 1))) order by 1", "order"),
    # (integers of two widths among an `in`'s parts: widened, as PostgreSQL widens them)
    ("select o.k from cra o where o.k in (select k from crq where n > 1 union select k from crm where g = 30) order by 1", "order"),
    ("select q.k from crq q where q.n in (select k from cra where vis = 4 union select n from crq where k = 1) order by 1", "order"),
    # (and in a write, which has no room to widen them since 6dw: the pass's list must)
    ("update crq set n = n where k in (select k from crq where n > 1 union select k from crm where g = 30)", "write"),
    # 2: a correlated NOT EXISTS whose WHERE is an OR of two conjunctions; on the wide tables past the text forms
    (P("select o.k from cra o where " + CORR_NB % {"o": "o"} + " order by 1", "1"), "order"),
    (P("select count(*) from cro o where not exists (select 1 from crw w where (w.j = $1 and w.z = o.s) or (w.z = $1 and w.j = o.y))", "3"), "set"),
    # 3: a correlated EXISTS over a three-way join with a bare boolean in an ON, or'd with one over a self-join
    (P("select o.k from cra o where " + CORR_R3 % {"o": "o"} + " order by 1", "1", "true"), "order"),
    (P("select o.k from cra o where " + CORR_R3 % {"o": "o"} + " order by 1", "1", "false"), "order"),
    # 4: a column equal to an uncorrelated scalar subquery, and the rules of 2 and 3
    (P("select o.k from cra o where o.s = (select s from cri where k = $3) and " + CORR_NB % {"o": "o"} + " and " + CORR_R3 % {"o": "o"} + " order by o.k", "1", "true", "1"), "order"),
    # 5: a derived table of one parameter, beside a parameter used twice with no cast (6do 2)
    (P("select p.k from (select $2::bigint as k) p where not exists (select 1 from cra x where x.k = p.k) and " + CORR_R1 % {"o": "p"}, "1", "7"), "set"),
    (P("select p.k from (select $2::bigint as k) p where not exists (select 1 from cra x where x.k = p.k) and " + CORR_R1 % {"o": "p"}, "1", "9"), "set"),
    (P("select p.k from (select $2::bigint as k) p where p.k <> $1 and p.k in (select k from crm where g = $1)", "10", "2"), "set"),
    # 6: an aggregate hashed over a derived table that is a join with the rule of 1 and its own ORDER BY ... LIMIT
    (P("select coalesce(left(md5(string_agg(s.k::text || ':' || s.t, ',' order by s.k)), 14), '') from (select o.k, e.t from cra o join crp e on e.k = o.k where " + CORR_R1 % {"o": "o"} + " and e.t <> '' order by o.k limit 100) s", "1"), "set"),
    # 7: an `in` whose WHERE holds a scalar subquery and the rule of 3 on the `in`'s own table
    (P("select d.id, 'x', '-', d.title from crd d where not d.done and d.par in (select id from crs s where s.ser = (select ser from crs where id = $3) and " + CORR_R3 % {"o": "s"} + ") order by 1 limit 60", "1", "true", "10"), "order"),
    # 8: a correlated count by the bare table name under coalesce, beside the latest value of a key (ORDER BY ... LIMIT 1, 6do 4)
    ("select id, coalesce(gp, ''), title, coalesce(par, 0), coalesce((select count(*) from crn i where i.doc = crd.id), 0), (select st from crn where crn.doc = crd.id order by at desc limit 1) from crd order by id", "order"),
    ("select d.id, (select n.at from crn n where n.doc = d.id order by n.at limit 1), (select n.st from crn n where n.doc = d.id order by n.id desc limit 1) from crd d order by 1", "order"),
    # 9: a sum of two scalar counts, the first over an `in` whose WHERE holds a scalar subquery
    (P("select (select count(*) from crd f where f.par in (select id from crs s where s.ser = (select ser from crs where id = $1))) + (select count(*) from crn where doc = $1)", "10"), "set"),
    (P("select (select count(*) from crd f where f.par in (select id from crs s where s.ser = (select ser from crs where id = $1))) + (select count(*) from crn where doc = $1)", "1"), "set"),
    # 10: JSON of scalar counts and of a scalar subquery of a timestamptz, parameters written as literals
    ("select json_build_object('docs', (select count(*) from crd), 'n', (select count(*) from crn where doc = 1), 'last', (select max(at) from crn where doc = 1), 'first', (select at from crn where id = 5))", "set"),
    ("select jsonb_pretty(json_build_object('docs', (select count(*) from crd where not done), 'at', (select at from crn where doc = 1 order by at desc limit 1))::jsonb)", "set"),
    # EXISTS and NOT EXISTS past the text forms (6do 3, 4): keyed, a kept conjunct, among the items, a correlation that is not an equality, an expression of the outer row,
    # an OR of conjunctions, a UNION, a LIMIT
    ("select count(*) from cro o where exists (select 1 from crw w where w.j = o.y)", "set"),
    ("select count(*) from cro o where not exists (select 1 from crw w where w.j = o.y)", "set"),
    ("select o.k from cro o where exists (select 1 from crw w where w.j = o.y and w.z = 1) order by 1", "order"),
    ("select o.k, exists (select 1 from crw w where w.j = o.y and w.t = 'w3'), not exists (select 1 from crw w where o.s = w.z and w.j = o.y) from cro o order by 1", "order"),
    ("select o.k from cro o where exists (select 1 from crw w where w.j < o.y and w.z = 1 and w.t = 'w5') order by 1", "order"),
    ("select o.k from cro o where exists (select 1 from crw w where w.j = coalesce(o.y, 0)) order by 1", "order"),
    ("select o.k from cro o where exists (select 1 from crw w where (w.j = o.y and w.z = 4) or (w.k = o.k and w.t = 'w1')) order by 1", "order"),
    ("select o.k from cro o where exists (select 1 from crw w where w.j = o.y and w.z = 3 union select 1 from crd d where d.id = o.k) order by 1", "order"),
    ("select o.k from cro o where exists (select 1 from crw w where w.j = o.y limit 1) and o.k < 60 order by 1", "order"),
    (P("select o.k from cro o where o.k > $1 and not exists (select 1 from crw w where w.j = o.y and w.z <> $2) order by 1", "250", "1"), "order"),
    # (a parameter of an uncorrelated subquery the pass computes before it refuses, beside a correlated one: the statement's parameters as they were, 6do As built)
    (P("select count(*) from cro o where o.s = (select max(z) from crw where k = $1) and exists (select 1 from crw w where w.j = o.y)", "3"), "set"),
    (P("select o.k, (select max(z) from crw where k = $1), (select count(*) from crw w where w.j = o.y) from cro o where o.k < 4 order by 1", "3"), "order"),
    # (a write keeps the text forms, which have no room to fall to: a correlated EXISTS of an OR of conjunctions in an UPDATE, setting what was there)
    ("update crw set z = z where exists (select 1 from cro o where o.k = crw.k and (o.s = 1 and o.y = crw.j or o.s = 2))", "write"),
    ("update crw set z = z where exists (select 1 from cro o where o.k = crw.k and ((o.s = 1 and o.y = crw.j) or (o.s = 2)))", "write"),
    ("update crw set z = z where exists (select 1 from cro o where (o.k = crw.k and o.s = 1) or (o.y = crw.j and o.s = 2))", "write"),
    # (a WHERE with arithmetic, every other table one of the room's: 6do 5; a join of 18,000 rows before the room's, which only its key reads under the bound)
    ("select o.k from cro o where o.k + 1 < 40 and exists (select 1 from crw w where w.j = o.y) order by 1", "order"),
    ("select count(*) from cro o join crw x on x.z = o.s where exists (select 1 from crw w where w.j = o.y)", "set"),
    # (two statements of ~637,000 visits each, unkeyed over 17,220 rows: each under the bound, the two past it, so the bound is a statement's, not the run's)
    ("select count(*) from cro o join crw x on x.z = o.s where exists (select 1 from crw w where w.j < o.y and w.z = 1 and w.k < 180)", "set"),
    ("select count(*) from cro o join crw x on x.z = o.s where not exists (select 1 from crw w where w.j > o.y and w.z = 2 and w.k < 180)", "set"),
    # scalar subqueries past the text forms: a count, a max under coalesce, by the bare table name, a value of a unique key, the latest value of a key
    ("select o.k, (select count(*) from crw w where w.j = o.y) from cro o order by 1", "order"),
    ("select o.k, coalesce((select max(w.z) from crw w where w.j = o.y and w.t <> 'w1'), -1) from cro o order by 1", "order"),
    ("select k, (select count(*) from crw where crw.j = cro.y) + 1 from cro where k < 100 order by k", "order"),
    ("select o.k, (select w.t from crw w where w.k = o.y) from cro o order by 1", "order"),
    ("select o.k, (select w.k from crw w where w.j = o.y order by w.k desc limit 1), (select w.t from crw w where w.j = o.y order by w.k limit 1) from cro o order by 1", "order"),
    ("select o.k from cro o where (select count(*) from crw w where w.j = o.y) > 1 order by 1", "order"),
    ("select o.k from cro o where o.k < 50 order by (select count(*) from crw w where w.j = o.y), o.k", "order"),
    # (a HAVING's, of five keys: written as constants, 6cl)
    ("select o.s, count(*) from cro o group by o.s having count(*) > (select count(*) from crw w where w.z = o.s)", "set"),
    # `in` and `not in`, correlated and of 300 values, nulls on each side (6do 4: three-valued)
    ("select o.k from cro o where o.k in (select w.k from crw w where w.z = o.s and w.t = 'w2') order by 1", "order"),
    ("select o.k, o.y in (select w.j from crw w where w.z = o.s), o.y not in (select w.j from crw w where w.z = o.s and w.k > 200) from cro o order by 1", "order"),
    ("select o.k, o.k in (select w.k from crw w where w.j = o.y) from cro o where o.k < 80 order by 1", "order"),
    ("select count(*) from cro o where o.y in (select j from crw)", "set"),
    ("select count(*) from cro o where o.y not in (select j from crw)", "set"),
    ("select count(*) from cro o where o.y not in (select j from crw where j is not null)", "set"),
    ("select o.k, o.y in (select j from crw) from cro o order by 1", "order"),
    ("select o.k from cro o where o.k in (select k from crw where z = 1) and o.k in (select k + 0 from crw where j < 50) order by 1", "order"),
    ("select o.k, o.y in (select v from crz) from cro o where o.k < 5 order by 1", "order"),
    # inside a derived table, an `in`, an EXISTS and a UNION's part; `*` and `t.*` of a frame; nested two deep
    ("select count(*), max(d.c) from (select o.k, (select count(*) from crw w where w.j = o.y) as c from cro o where exists (select 1 from crw w where w.j = o.y and w.z = 0)) d", "set"),
    ("select d.id from crd d where d.id in (select o.k from cro o where exists (select 1 from crw w where w.j = o.y and w.z = 2)) order by 1", "order"),
    ("select count(*) from crd d where exists (select 1 from cro o where o.k = d.id and exists (select 1 from crw w where w.j = o.y and w.z = 4))", "set"),
    ("select o.k from cro o where exists (select 1 from crw w where w.j = o.y and w.z = 1) and o.k < 40 union select id from crd", "set"),
    ("select * from cro o where exists (select 1 from crw w where w.j = o.y and w.z = 3) order by k", "order"),
    ("select o.*, p.* from cro o left join crq p on p.k = o.s where not exists (select 1 from crw w where w.j = o.y) order by o.k", "order"),
    ("select * from cra o left join crp e on e.k = o.k where exists (select 1 from crw w where w.j = o.k and w.z = 4) order by 1", "order"),
    # (refused on purpose by 6do, a correlation two levels down: answered since 6dp 2, the inner EXISTS lifted into the one around it)
    ("select count(*) from crd d where exists (select 1 from cra o where exists (select 1 from crw w where w.j = d.id))", "set"),
    ("select count(*) from crd d where not exists (select 1 from cra o where exists (select 1 from crw w where w.j = d.id))", "set"),
    # (a json_agg of two sort keys beside 8 scalar subqueries, refused by 6do for the keys (6dm): answered since 6dp 4)
    ("select json_build_object('a', (select coalesce(json_agg(json_build_object('t', t) order by z, k), '[]'::json) from crw where j > 3)"
     + "".join(", 'b%d', (select coalesce(json_agg(json_build_object('t', t, 'z', z) order by k), '[]'::json) from crw where z = %d)" % (i, i % 5) for i in range(8)) + ")", "set"),
]
# What PostgreSQL answers or raises and the engine refuses on purpose (docs/m3-engine.md 6do), each beside what PostgreSQL 16 says (None: an answer).
CORRUNSUP = [
    ("select o.k, (select w.k from crw w where w.z = o.s order by w.z limit 1) from cro o", None),
    ("select o.k, (select w.k from crw w where w.j = o.y) from cro o", "21000"),
    ("select o.k, (select count(*) from crw w where w.j < o.y) from cro o", None),
    ("select o.k, (select w.k from crw w where w.j = o.y order by w.k limit 2) from cro o", "21000"),
    ("select o.k, (select w.k from crw w where w.j = o.y order by w.k limit 1 offset 1) from cro o", None),
    ("select o.k from cro o join crq q on q.k = o.s and exists (select 1 from crw w where w.j = o.y)", None),
    ("select o.y, count(*) from cro o group by o.y having count(*) > (select count(*) from crw w where w.j = o.y)", None),
    ("select o.k from cro o where exists (select 1 from crw w where w.j is not distinct from o.y and w.z = 2)", None),
    ("update cro set b = 1 where exists (select 1 from crw w where w.j = cro.y)", None),
    ("select count(*) from cro o where not exists (select 1 from crw w join crw v on v.z = w.z where w.j > o.b and v.k > o.k)", None),
    ("select count(*) from cro o, crq q where q.k = o.s and exists (select 1 from crw w where w.j = o.y)", None),
    ("select o.k from cro o where exists (select 1 from crw w where w.j = o.y + 0)", None),
    ("select o.k from cro o where exists (select 1 from crw w join crd d on d.id = w.k and d.par = o.k)", None),
    ("select o.y, (select count(*) from crw w where w.j = o.y) from cro o group by o.y", None),
    ("select o.k from cro o where o.y = any (select j from crw)", None),
    ("select o.k from cro o where o.k in (select k from crw union select t from crw)", "42804"),
    # (a json_agg of two sort keys beside 40 scalar subqueries: refused in 6do for the two keys (6dm); the keys are answered since 6dp 4, and this is refused
    # now for its nesting. The one beside 8 is in CORRFIXED)
    ("select json_build_object('a', (select coalesce(json_agg(json_build_object('t', t) order by z, k), '[]'::json) from crw where j > 3)"
     + "".join(", 'b%d', (select coalesce(json_agg(json_build_object('t', t, 'z', z) order by k), '[]'::json) from crw where z = %d)" % (i, i % 5) for i in range(40)) + ")", None),
    ("select o.k, (select count(*) from crw w where w.j = o.y and w.z < o.s) from cro o", None),
    ("select o.k from cro o where exists (select 1 from crw w where w.j = o.y limit 0)", None),
    ("select count(*) from cro o left join (select distinct j from crw) d on d.j = o.y where o.k + 1 < 40", None),
]



def corr_long():
    """Statements the pass refuses, made long (docs/m3-engine.md 6do, found after the build): many scalar subqueries, EXISTS, `in`s and items, long text, deep
    nesting, up to the 16 KiB of a statement and past it. Each must be answered or refused with a tag, and the program go on: a region of src/corr.cho grew with
    the statement's text and trapped at 1,044 bytes."""
    agg = "(select coalesce(json_agg(json_build_object('t', t, 'z', z) order by k), '[]'::json) from crw where z = %d)"
    two = "(select coalesce(json_agg(json_build_object('t', t) order by z, k), '[]'::json) from crw where j > %d)"
    out = []
    for n in (0, 1, 7, 8, 9, 16, 40, 100, 140):
        # a json_agg of two sort keys (refused in 6dm, answered since 6dp 4) beside n others: answered, or refused with a tag past the room
        out.append("select json_build_object('a', " + two % 3 + "".join(", 'b%d', %s" % (i, agg % (i % 5)) for i in range(n)) + ")")
    for n in (1, 15, 16, 17, 40, 90):
        # correlated counts among the items, past the room's 16 tables and the 96 edits
        out.append("select o.k" + "".join(", (select count(*) from crw w where w.j = o.y and w.z <> %d) as c%d" % (i % 5, i) for i in range(n)) + " from cro o order by 1")
    for n in (2, 16, 30, 60):
        out.append("select count(*) from cro o where " + " and ".join("exists (select 1 from crw w where w.j = o.y and w.k <> %d)" % i for i in range(n)))
        out.append("select count(*) from cro o where " + " or ".join("o.y in (select w.j from crw w where w.z = o.s and w.k > %d)" % i for i in range(n)))
    for n in (100, 2000, 8000, 15500, 17000):
        # long text: a literal, and items, beside a correlated EXISTS the rewrite takes
        out.append("select o.k, '" + "x" * n + "' from cro o where exists (select 1 from crw w where w.j < o.y and w.k < 3) order by 1")
        out.append("select " + ", ".join("o.k + %d" % i for i in range(n // 10)) + " from cro o where exists (select 1 from crw w where w.j = o.y) order by 1")
    for n in (2, 5, 9, 14):
        # nested, each naming the one around it
        q = "select 1 from crw w%d where w%d.j = w%d.k" % (n, n, n - 1)
        for i in range(n - 1, 0, -1):
            q = "select 1 from crw w%d where w%d.j = w%d.k and exists (%s)" % (i, i, i - 1, q)
        out.append("select count(*) from cro w0 where exists (%s)" % q)
    return out


def corr_long_check():
    """corr_long() through the test program: each statement answered or refused with a tag, none ending the run (the program answers a last SELECT)."""
    setup = [x[0] for x in CORRFIXED if str(x[0]).startswith(("create table", "insert into"))]
    stmts = corr_long()
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "clong.db"), lines(setup) + stmts + ["select 1"])
    got = [str(a[0]) if a else "" for a in eng[len(setup):]]
    bad = [(s[:80], g) for s, g in zip(stmts, got) if not (g.startswith(("ok ", "error ")) or re.match(r"refused [a-z0-9-]+$", g))]
    if len(got) != len(stmts) + 1 or got[-1] != "ok SELECT 1" or bad:
        raise SystemExit("engine_check: long statements the pass refuses: %d answers for %d, %s" % (len(got), len(stmts) + 1, bad[:3]))
    tags = {}
    for g in got[:-1]:
        k = g.split(" ")[0] if not g.startswith("refused") else g
        tags[k] = tags.get(k, 0) + 1
    print("engine_check: %d long statements the pass refuses, each answered or refused with a tag, the program going on: %s" % (len(stmts), sorted(tags.items())))

def corr_refusals(pg):
    """CORRUNSUP (docs/m3-engine.md 6do): each refused with a tag, and PostgreSQL 16's answer the one written beside it."""
    notes = []
    setup = [x[0] for x in CORRFIXED if str(x[0]).startswith(("create table", "insert into"))]
    with tempfile.TemporaryDirectory() as d:
        eng = run_engine(os.path.join(d, "cunsup.db"), lines(setup) + lines(x[0] for x in CORRUNSUP))
    for (sql, want), ans in zip(CORRUNSUP, eng[len(setup):]):
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or not ans[0].startswith("refused ") or ans[0] == "refused effect-denied":
            raise SystemExit("engine_check: %s: the engine says %s, and this is one it does not answer" % (sql, ans))
        if err != want:
            if PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    return notes


def correlated(pg):
    """CORRFIXED, none refused and each answer PostgreSQL's; then CORRUNSUP."""
    with tempfile.TemporaryDirectory() as d:
        ceng = run_engine(os.path.join(d, "corr.db"), lines(t[0] for t in CORRFIXED))
    def table(sql):
        m = re.match(r"(?:insert into|update|delete from) (cr\w)", sql)
        return m.group(1) if m else "cra"
    ccounts, cfails, _, _ = compare(pg, [(sql, how, table(sql)) for sql, how in CORRFIXED], ceng, True)
    print("engine_check: %d statements of correlated subqueries as joins against the room and of an `in` that is any SELECT, none refused: %s"
          % (len(CORRFIXED), ", ".join("%s=%d" % kv for kv in sorted(ccounts.items()))))
    notes = corr_refusals(pg)
    print("engine_check: %d of them refused on purpose, each beside PostgreSQL's answer" % len(CORRUNSUP))
    corr_long_check()
    for t in ("cra", "crp", "crm", "crl", "crb", "crg", "cri", "crd", "crs", "crn", "cro", "crw", "crz", "crq"):
        pg.query("drop table " + t)
    return cfails, notes


def history(seed):
    """AS OF (docs/m3-engine.md 6n): what the tables held at a point of a random history of writes is what `!asof` reads there later: from another process after a commit, after a sweep and more writes,
    and on a fork that has gone its own way; and the branch that was forked from is as it was."""
    rng = random.Random(seed * 7919 + 5)
    g = Gen(rng)
    g.spoil_checks = False
    names = ["ta", "tb", "tc"]
    added = [0]
    dumps = ["select * from %s order by k" % n for n in names + ["th"]]
    tables = {}
    # a table the random writes do not know, written by a fixed transaction after each run of them: whatever the seed drew, every point has before it a
    # committed transaction of several statements that wrote one key more than once
    lines = ["create table th (k integer primary key, v integer)"]
    fixed = [0]
    for name in names[:2]:
        tables[name] = g.table(name)
        lines.append(tables[name].ddl())

    def writes(n):
        out = []
        while len(out) < n:
            g.t = tables[rng.choice(sorted(tables))]
            r = rng.random()
            if r < 0.03:
                name = rng.choice(names)
                if name in tables:
                    out.append("drop table %s" % name)
                tables[name] = g.table(name)
                out.append(tables[name].ddl())
            elif r < 0.07:
                sql = ddl_more(g, added)
                if sql.startswith("alter"):
                    out.append(sql)
            elif r < 0.13:
                # a transaction of several writes: a key written twice in it has ONE record, of what it held before (6n); a rollback leaves none
                g2 = [g.insert(), g.update(), g.update(), g.delete(), g.update()][:rng.randrange(2, 6)]
                out += ["begin"] + g2 + [rng.choice(["commit", "commit", "rollback"])]
            elif r < 0.55:
                out.append(g.insert())
            elif r < 0.85:
                out.append(g.update())
            else:
                out.append(g.delete())
        i = fixed[0]
        fixed[0] += 1
        out += ["begin", "insert into th values (%d, 0)" % i, "update th set v = v + 1 where k = %d" % i, "update th set v = v + 1",
                "delete from th where k = %d" % (i - 2), "update th set v = v + 3 where k = %d" % i, "commit"]
        return out

    def checkpoint():
        return ["!txn", "!mark"] + dumps + ["!mark"]

    def read(out):
        """the `txn` numbers and the blocks between pairs of marks"""
        txns = [int(l.split()[1]) for l in out.split("\n") if l.startswith("txn ")]
        blocks, cur, inside = [], [], False
        for l in out.split("\n"):
            if l == "mark":
                if inside:
                    blocks.append("\n".join(cur))
                cur, inside = [], not inside
            elif inside:
                cur.append(l)
        return txns, blocks

    def run(path, script):
        r = subprocess.run([EXE, path], input="\n".join(script) + "\n", capture_output=True, text=True)
        if r.returncode != 0 or "\nerr " in r.stdout or "engine-damaged" in r.stdout or "engine-io" in r.stdout:
            raise SystemExit("engine_check: history: status %d: %s" % (r.returncode, r.stdout[-300:]))
        return read(r.stdout)

    def asof(points):
        script = []
        for t, _ in points:
            script += ["!asof %d" % t, "!mark"] + dumps + ["!mark"]
        return script + ["!asof -"]

    def check(what, points, blocks):
        if len(blocks) != len(points):
            raise SystemExit("engine_check: history, %s: %d answers for %d points" % (what, len(blocks), len(points)))
        for (t, want), got in zip(points, blocks):
            if got != want:
                raise SystemExit("engine_check: history, %s: AS OF transaction %d the tables are not what they were then\n     then: %s\n     now:  %s" % (what, t, want[:300], got[:300]))

    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "history.db")
        script = list(lines)
        for _ in range(8):
            script += writes(25) + checkpoint()
        txns, blocks = run(path, script + ["!commit"])
        points = list(zip(txns, blocks))
        if len(points) != 8 or len(set(txns)) < 6:
            raise SystemExit("engine_check: history: the transactions did not advance: %s" % txns)
        # the same process cannot have been asked (the numbers were not known): another one, after the commit
        _, got = run(path, asof(points))
        check("after a commit, from another process", points, got)
        # a sweep, more writes, more points: the old points still read the same, and so do the new
        script = ["!sweep"]
        for _ in range(3):
            script += writes(25) + checkpoint()
        txns, blocks = run(path, script + ["!commit", "!sweep"])
        points += list(zip(txns, blocks))
        _, got = run(path, asof(points) + ["!mark"] + dumps + ["!mark"])
        check("after a sweep and more writes", points, got[:-1])
        tip = got[-1]
        if tip != points[-1][1]:
            raise SystemExit("engine_check: history: after `!asof -` the tables are not the tip's")
        # a fork goes its own way: its history up to the fork is the branch's, and the branch is untouched
        script = ["!fork 1", "!branch 1"] + writes(40) + checkpoint()
        txns, blocks = run(path, script + ["!commit"])
        forked = points + list(zip(txns, blocks))
        _, got = run(path, ["!branch 1"] + asof(forked) + ["!branch 0", "!mark"] + dumps + ["!mark"] + asof(points))
        check("on a fork", forked, got[:len(forked)])
        if got[len(forked)] != tip:
            raise SystemExit("engine_check: history: the branch changed when its fork was written to")
        check("on the branch, after its fork was written to", points, got[len(forked) + 1:])
        # nothing may be written while the past is being read
        r = subprocess.run([EXE, path], input="!asof %d\ninsert into ta (k) values (1)\n" % points[0][0], capture_output=True, text=True)
        if "refused engine-as-of-write" not in r.stdout:
            raise SystemExit("engine_check: history: a write AS OF a past transaction: %s" % r.stdout[-200:])
        r = subprocess.run([EXE, path], input="!asof %d\nalter table ta rename to tren\n" % points[0][0], capture_output=True, text=True)
        if "refused engine-unsupported" not in r.stdout or "ok " in r.stdout:
            raise SystemExit("engine_check: history: a table renamed AS OF a past transaction: %s" % r.stdout[-200:])
        r = subprocess.run([EXE, path], input="!asof %d\ntruncate ta\n" % points[0][0], capture_output=True, text=True)
        if "refused engine-unsupported" not in r.stdout or "ok " in r.stdout:
            raise SystemExit("engine_check: history: a truncate AS OF a past transaction: %s" % r.stdout[-200:])
        r = subprocess.run([EXE, path], input="!asof %d\ncreate sequence hsq\n!asof -\nselect nextval('hsq')\n" % points[0][0], capture_output=True, text=True)
        if "refused engine-unsupported" not in r.stdout or "ok " in r.stdout:
            raise SystemExit("engine_check: history: a sequence made AS OF a past transaction: %s" % r.stdout[-200:])
        return len(points), len(forked)


def past_by_value():
    """A read of the past reads no index (docs/m3-engine.md 6bo): an index has no history, and the entries in the tree a past read is given are the present's."""
    with tempfile.TemporaryDirectory() as d:
        script = ["create table pv (k integer primary key, a integer, b text)", "create index pva on pv (a)", "create index pvb on pv (b)",
                  "insert into pv values (1, 5, 'x'), (2, 5, 'y'), (4, 7, 'x')", "!commit", "!txn",
                  "update pv set a = 6, b = 'z' where k = 1", "delete from pv where k = 2", "insert into pv values (3, 5, 'x')", "update pv set a = 5 where k = 4", "!commit"]
        r = subprocess.run([EXE, os.path.join(d, "pv.db")], input="\n".join(script) + "\n", capture_output=True, text=True)
        t = [int(l.split()[1]) for l in r.stdout.split("\n") if l.startswith("txn ")]
        if r.returncode != 0 or len(t) != 1:
            raise SystemExit("engine_check: the past by value: %s" % r.stdout[-300:])
        asks = ["select k from pv where a = 5", "select k from pv where b = 'x'", "select count(*) from pv where a = 6", "select k from pv order by a desc limit 1"]
        script = ["!asof %d" % t[0], "!mark"] + asks + ["!mark", "!via", "!asof -", "!mark"] + asks + ["!mark", "!via"]
        r = subprocess.run([EXE, os.path.join(d, "pv.db")], input="\n".join(script) + "\n", capture_output=True, text=True)
        blocks, cur, inside, via = [], [], False, []
        for l in r.stdout.split("\n"):
            if l == "mark":
                if inside:
                    blocks.append(cur)
                cur, inside = [], not inside
            elif inside and l.startswith("R "):
                cur.append(l[2:])
            elif l.startswith("via "):
                via.append(int(l[4:]))
        want = [["31", "32", "31", "34", "30", "34"], ["33", "34", "33", "34", "31", "31"]]
        if r.returncode != 0 or blocks != want or via != [0, 4]:
            raise SystemExit("engine_check: the past by value: the answers then and now %r (should be %r), read by an index %r (should be [0, 4])" % (blocks, want, via))


def first_rows():
    """ORDER BY an indexed column with a LIMIT reads as many rows as it gives (docs/m3-engine.md 6bo, slice 4): that is the point of it, and no answer shows it."""
    with tempfile.TemporaryDirectory() as d:
        script = ["create table fr1 (k integer primary key, a integer)", "create index fr1a on fr1 (a)",
                  "insert into fr1 values " + ", ".join("(%d, %s)" % (i, "null" if i % 10 == 0 else str(1000 - i)) for i in range(300)), "!commit"]
        asks = [("select k from fr1 order by a limit 3", 3), ("select k from fr1 order by a desc limit 2 offset 1", 3), ("select k from fr1 order by a limit 5 offset 268", 273),
                ("select k from fr1 order by a desc limit 40", 40), ("select k from fr1 order by a limit 0", 0), ("select k from fr1 where a = 999", 1),
                # an UPDATE and a DELETE are given their rows by the index too, and no others
                ("update fr1 set a = a where a = 998", 1), ("update fr1 set k = k + 1000 where a >= 990 and a <= 992", 2), ("delete from fr1 where a = 997", 1),
                # (the row of 990 and of 980 has a null there; `<` is read as `<=`, so the row of 983 is given and the WHERE takes it out)
                ("delete from fr1 where a >= 980 and a < 983", 3), ("select k from fr1 where a = 997", 0)]
        for sql, _ in asks:
            script += [sql, "!viarows"]
        r = subprocess.run([EXE, os.path.join(d, "fr1.db")], input="\n".join(script) + "\n", capture_output=True, text=True)
        seen = [int(l[8:]) for l in r.stdout.split("\n") if l.startswith("viarows ")]
        got = [b - a for a, b in zip([0] + seen, seen)]
        if r.returncode != 0 or got != [n for _, n in asks]:
            raise SystemExit("engine_check: rows read by an index for %r: %r" % (asks, got))


def clocked(pg):
    """now() (docs/m3-engine.md 6bp, slice 2): with the test program's clock set, what the clock says; and what no clock changes, held to PostgreSQL."""
    def run(script):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([EXE, os.path.join(d, "clock.db")], input="\n".join(script) + "\n", capture_output=True, text=True)
        blocks, cur = [], None
        for l in r.stdout.split("\n"):
            if l.startswith(("ok ", "refused ", "error ")):
                cur = [l]
                blocks.append(cur)
            elif cur is not None and l.startswith(("R ", "T ")):
                cur.append(l[0] + " " + " ".join("-" if x == "-" else "" if x == "." else bytes.fromhex(x).decode() if l[0] == "R" else x for x in l.split()[1:]))
        return r.returncode, blocks
    make = "create table fn1 (k integer primary key, at timestamptz not null default now(), d timestamp default now(), n text)"
    t1, t2 = 849088800123000, 849088801999000        # 2026-11-27 10:00:00.123 and 10:00:01.999
    s1, s2 = "2026-11-27 10:00:00.123", "2026-11-27 10:00:01.999"
    script = [make, "insert into fn1 (k) values (0)", "select now() from fn1", "!clock %d" % t1,
              "insert into fn1 (k, n) values (1, 'a')", "insert into fn1 values (2, '2020-01-01', null, 'b')", "select k, at, d from fn1 order by k",
              "select now(), cast(now() as text), cast(now() as timestamp) from fn1 where k = 1", "select k from fn1 where at = now()", "select k from fn1 where at < now() and d is null",
              "begin", "insert into fn1 (k) values (3)", "select count(*) from fn1 where at = now() and d = now()", "commit",
              "!clock %d" % t2, "insert into fn1 (k, d) values (4, '2000-01-01')", "select k, at, d from fn1 order by at desc, k limit 2", "select k from fn1 where at = now()",
              "update fn1 set d = now() where k = 2", "select k, d from fn1 where k = 2", "delete from fn1 where at < now()", "select k from fn1 order by k",
              "insert into fn1 (k) values (4) on conflict (k) do update set d = now() returning k, d",
              "create table fn2 (k integer primary key, n integer default now())", "create table fn2 (k integer primary key, n text default now())",
              "alter table fn1 add column x timestamptz default now()", "create table fn3 (k integer primary key, d timestamp default random())", "!indexes"]
    rc, got = run(script)
    want = [["ok CREATE 0"], ["refused engine-unsupported"], ["refused engine-unsupported"],
            ["ok INSERT 1"], ["ok INSERT 1"], ["ok SELECT 2", "T 23 1184 1114", "R 1 %s+00 %s" % (s1, s1), "R 2 2020-01-01 00:00:00+00 -"],
            ["ok SELECT 1", "T 1184 25 1114", "R %s+00 %s+00 %s" % (s1, s1, s1)], ["ok SELECT 1", "T 23", "R 1"], ["ok SELECT 1", "T 23", "R 2"],
            ["ok BEGIN 0"], ["ok INSERT 1"], ["ok SELECT 1", "T 20", "R 2"], ["ok COMMIT 0"],
            ["ok INSERT 1"], ["ok SELECT 2", "T 23 1184 1114", "R 4 %s+00 2000-01-01 00:00:00" % s2, "R 1 %s+00 %s" % (s1, s1)], ["ok SELECT 1", "T 23", "R 4"],
            ["ok UPDATE 1"], ["ok SELECT 1", "T 23 1114", "R 2 %s" % s2], ["ok DELETE 3"], ["ok SELECT 1", "T 23", "R 4"],
            ["ok INSERT 1", "T 23 1114", "R 4 %s" % s2],
            ["refused engine-unsupported"], ["refused engine-unsupported"], ["refused engine-unsupported"], ["refused unknown-construct"]]
    if rc != 0 or got != want:
        diff = [(i, g, w2) for i, (g, w2) in enumerate(zip(got, want)) if g != w2][:2]
        raise SystemExit("engine_check: now() with the clock set: %r (%d answers for %d)" % (diff, len(got), len(want)))
    # what no clock changes: the same on PostgreSQL, whose clock is its own
    same = [make, "begin", "insert into fn1 (k, n) values (1, 'a')", "insert into fn1 (k) values (2)", "select count(*) from fn1 where at = now() and d = now()",
            "select now() = now(), now() > '2020-01-01', now() < '9000-01-01', now() is null, cast(now() as text) = cast(at as text) from fn1 where k = 1",
            "select k from fn1 where at <= now() order by k", "update fn1 set d = null where at = now()", "select count(*) from fn1 where d is null", "commit",
            "select count(*), min(at) = max(at), min(at) <= now() from fn1", "select k from fn1 where at > now()", "drop table fn1"]
    rc, got = run(["!clock %d" % t1] + same)
    for sql, ans in zip(same, got):
        err, oids, rows, tag = pg.query(sql)
        mine = [l[2:].split(" ") for l in ans if l.startswith("R ")]
        types = [[int(x) for x in l[2:].split()] for l in ans if l.startswith("T ")]
        theirs = [["-" if v is None else v.decode() for v in r] for r in rows]
        if err is not None or not ans[0].startswith("ok ") or mine != theirs or (types and types[0] != oids):
            raise SystemExit("engine_check: now(), %s: the engine says %r, PostgreSQL %r %r %r" % (sql, ans, err, oids, theirs))
    # intervals beside the clock (docs/m3-engine.md 6di): a window back from now() in a WHERE, a time ahead of it in a VALUES list and an insert's SELECT, a number
    # of minutes by a parameter; held to what the clock says
    script = [make, "!clock %d" % t1, "insert into fn1 (k, at) values (1, '2026-11-26 09:00:00+00'), (2, '2026-11-26 11:00:00+00'), (3, '2026-11-27 09:55:00+00')",
              "select k from fn1 where at > now() - interval '24 hours' order by k", "insert into fn1 (k, at) values (4, now() + interval '30 days')",
              "insert into fn1 (k, at) select 5, now() + interval '30 days'", "insert into fn1 (k, at, d) values (6, now() - interval '1 hour', now() at time zone 'utc' + interval '1 mon')",
              "!params %s" % b"6".hex(), "select k from fn1 where at >= now() - ($1::int * interval '1 minute') order by k",
              "!params %s" % b"5".hex(), "select k from fn1 where at >= now() - ($1::int * interval '1 minute') order by k",
              "update fn1 set d = now() - interval '1 day' where k = 1", "select k, at - now(), to_char(at, 'YYYY-MM-DD HH24:MI:SS.MS'), d from fn1 where k in (1, 4, 6) order by k",
              "select k from fn1 where at < now() - interval '1 day 59 minutes' order by k", "!clock %d" % t2, "select k from fn1 where at > now() - interval '24 hours' order by k"]
    rc, got = run(script)
    want = [["ok CREATE 0"], ["ok INSERT 3"], ["ok SELECT 2", "T 23", "R 2", "R 3"], ["ok INSERT 1"], ["ok INSERT 1"], ["ok INSERT 1"],
            ["ok SELECT 3", "T 23", "R 3", "R 4", "R 5"], ["ok SELECT 2", "T 23", "R 4", "R 5"], ["ok UPDATE 1"],
            ["ok SELECT 3", "T 23 1186 25 1114", "R 1 -1 days -01:00:00.123 2026-11-26 09:00:00.000 2026-11-26 10:00:00.123", "R 4 30 days 2026-12-27 10:00:00.123 2026-11-27 10:00:00.123",
             "R 6 -01:00:00 2026-11-27 09:00:00.123 2026-12-27 10:00:00.123"], ["ok SELECT 1", "T 23", "R 1"], ["ok SELECT 5", "T 23", "R 2", "R 3", "R 4", "R 5", "R 6"]]
    if rc != 0 or got != want:
        diff = [(i, g, w2) for i, (g, w2) in enumerate(zip(got, want)) if g != w2][:2]
        raise SystemExit("engine_check: intervals beside now(): %r (%d answers for %d)" % (diff, len(got), len(want)))
    # and what no clock changes, PostgreSQL's
    same = [make, "insert into fn1 (k) values (1)", "select k, now() - interval '1 day' < now(), now() + interval '1 mon' > now(), now() - now(), (now() at time zone 'utc') at time zone 'utc' = now() from fn1",
            "select count(*) from fn1 where at > now() - interval '1 second' and at < now() + interval '1 second'", "drop table fn1"]
    rc, got = run(["!clock %d" % t1] + same)
    for sql, ans in zip(same, got):
        err, oids, rows, tag = pg.query(sql)
        mine = [l[2:].split(" ") for l in ans if l.startswith("R ")]
        types = [[int(x) for x in l[2:].split()] for l in ans if l.startswith("T ")]
        theirs = [["-" if v is None else v.decode() for v in r] for r in rows]
        if err is not None or not ans[0].startswith("ok ") or mine != theirs or (types and types[0] != oids):
            raise SystemExit("engine_check: intervals and now(), %s: the engine says %r, PostgreSQL %r %r %r" % (sql, ans, err, oids, theirs))


def erasure():
    """A DELETE keeps the row in the history (it is read AS OF before it); an erase of its key removes the row and its past, and two commits and a sweep later no byte of the page file holds it
    (docs/m3-engine.md 6c, 6n, D-M3-2). What was not erased is still there."""
    one, two, three = "MARKER-ROW-ONE-xyzzy", "MARKER-ROW-TWO-plugh", "MARKER-ROW-THREE-frotz"
    settle = ["!commit", "!sweep", "!commit", "!sweep"]

    def heads(out):
        return [b[0] if b else "" for b in out]

    def texts(block):
        return [bytes.fromhex(l.split()[1]).decode() for l in block if l.startswith("R ")]

    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "erase.db")
        salts = {}   # key -> every salt the engine gave it: its key's and each of its versions' (docs/m3-engine.md 6ag)

        def note(out):
            for b in out:
                for line in b:
                    if line.startswith("C "):
                        f = line.split()
                        salts.setdefault(bytes.fromhex(f[2]), set()).update(bytes.fromhex(x) for x in f[5:8] if x != "-")

        note(run_engine(path, ["create table er (k integer primary key, s text)", "insert into er values (1, '%s'), (2, '%s'), (3, '%s')" % (one, two, three), "!commit"]))
        data = open(path, "rb").read()
        if one.encode() not in data or two.encode() not in data or three.encode() not in data:
            raise SystemExit("engine_check: the rows are not in the page file after a commit")
        # an update and a delete: what the rows were stays in the history, in the file and to AS OF
        newer = "THIRD-NEW-rezrov"
        note(run_engine(path, ["update er set s = 'CHANGED-VALUE-nitfol' where k = 1", "delete from er where k = 2", "update er set s = '%s' where k = 3" % newer] + settle))
        data = open(path, "rb").read()
        if sorted(len(v) for v in salts.values()) != [2, 3, 3] or any(x not in data for v in salts.values() for x in v):
            raise SystemExit("engine_check: the salts of the rows and of their past are not all in the page file (%s)" % sorted(len(v) for v in salts.values()))
        if one.encode() not in data or two.encode() not in data:
            raise SystemExit("engine_check: the history of an updated and of a deleted row is not in the page file")
        out = run_engine(path, ["!asof 2", "select s from er order by k", "!asof -", "select s from er order by k"])
        if texts(out[0]) != [one, two, three] or texts(out[1]) != ["CHANGED-VALUE-nitfol", newer]:
            raise SystemExit("engine_check: before the erase, AS OF and now read %s and %s" % (texts(out[0]), texts(out[1])))
        # an erase of a key: of a row that is there (with a past) and of one that is gone (with a past)
        out = run_engine(path, ["!erase delete from er where k = 1", "!erase delete from er where k = 2", "!erase delete from er where k = 9",
                                "!erase delete from er where s = 'x'", "!erase delete from er", "!erase delete from er where k = 3 and s = 'y'"] + settle)
        if heads(out) != ["ok ERASE 3", "ok ERASE 2", "ok ERASE 0", "refused engine-unsupported", "refused engine-unsupported", "refused engine-unsupported"]:
            raise SystemExit("engine_check: the erases answered %s" % heads(out))
        data = open(path, "rb").read()
        for gone in (one, two, "CHANGED-VALUE-nitfol"):
            if gone.encode() in data:
                raise SystemExit("engine_check: %s is still in the page file after its key was erased, two commits and a sweep" % gone)
        if three.encode() not in data or newer.encode() not in data:
            raise SystemExit("engine_check: a row that was not erased, or its past, is gone from the page file")
        # and so are its salts: the key's and every version's; those of the row that was not erased are there
        for key, kept in ((b"[1]", False), (b"[2]", False), (b"[3]", True)):
            for x in salts[key]:
                if (x in data) != kept:
                    raise SystemExit("engine_check: a salt of the row %s is %s the page file after the erase" % (key.decode(), "not in" if kept else "still in"))
        # the row that was not erased still has its past: what it held before its update is read AS OF before it
        out = run_engine(path, ["!asof 2", "select s from er order by k", "!asof 4", "select s from er order by k", "!asof -", "select s from er order by k"])
        if [texts(b) for b in out] != [[three], [three], [newer]]:
            raise SystemExit("engine_check: after the erase, AS OF and now read %s" % [texts(b) for b in out])
        # a dropped table keeps its history like a deleted row: its rows are read AS OF before the drop, until their keys are erased
        run_engine(path, ["drop table er"] + settle)
        if three.encode() not in open(path, "rb").read():
            raise SystemExit("engine_check: the history of a dropped table is not in the page file")
        out = run_engine(path, ["!asof 5", "select s from er order by k", "!asof 2", "select s from er order by k"])
        if texts(out[0]) != [newer] or texts(out[1]) != [three]:
            raise SystemExit("engine_check: a dropped table AS OF before the drop reads %s" % out)
        # with no seed to make salts of, a statement that writes a row is refused and one that reads is not (6ag); a column added writes every row of its table (6ai)
        out = run_engine(path, ["create table ns (k integer primary key, v integer)", "insert into ns values (1, 1), (2, 2)", "!unseed", "insert into ns values (3, 3)", "update ns set v = 9 where k = 1",
                                "update ns set k = 7 where k = 2", "update ns set v = 1 where k = 1", "delete from ns where k = 2", "select count(*) from ns", "alter table ns add column z integer default 0"])
        if heads(out) != ["ok CREATE 0", "ok INSERT 2", "refused engine-no-entropy", "refused engine-no-entropy", "refused engine-no-entropy", "ok UPDATE 1", "ok DELETE 1", "ok SELECT 1", "refused engine-no-entropy"]:
            raise SystemExit("engine_check: with no seed the statements answered %s" % heads(out))
        # where a statement is refused is said by its tag: where it is read (the lexer's, the parser's), where it is lowered, or by the engine; and a parameter in a statement that
        # is no query is refused where the statement is lowered or made (docs/m3-engine.md 6ak)
        out = run_engine(os.path.join(d, "tags.db"), ["create table q (k integer primary key, v integer)", "select \"abc", "select from where", "select nosuch from q", "select k from q where k in (select q2.k from q q2 where q2.v = q.k offset 1)",
                                                      "!params 35", "create table zz (k integer primary key, v integer default $1)", "!params 35", "alter table q add column c integer default $1",
                                                      "!params 35", "create index qi on q (v) where k = $1", "!params 35", "create sequence sq start $1", "select count(*) from q"])
        want = ["ok CREATE 0", "refused unterminated", "refused reserved-word", "refused unknown-column", "refused subquery", "refused unknown-construct", "refused unknown-construct", "refused engine-unsupported", "refused syntax", "ok SELECT 1"]
        if [h for h in heads(out) if h and not h.startswith("params")] != want:
            raise SystemExit("engine_check: the tags of refusals are %s" % heads(out))
        # text that is not UTF-8 is PostgreSQL's error 22021, which it raises as the message arrives (docs/m3-engine.md 6eu), and the engine goes on
        r = subprocess.run([EXE, path], input=b"create table u8 (k integer primary key, s text)\ninsert into u8 values (1, '\xff\xfe')\ninsert into u8 values (2, 'a\xc3')\ninsert into u8 values (3, '\xc3\xb1')\nselect k from u8\n", capture_output=True)
        heads = [b.split(b"\n")[0] for b in r.stdout.split(b"\n.\n")]
        if r.returncode != 0 or heads[1] != b"error 22021" or heads[2] != b"error 22021" or heads[3] != b"ok INSERT 1" or heads[4] != b"ok SELECT 1":
            raise SystemExit("engine_check: text that is not UTF-8: %s" % heads)
        # (and a parameter's value that is not UTF-8, which src/estr.cho does not see: a byte no character begins with, a character cut short)
        r = subprocess.run([EXE, path], input=b"create table u9 (k integer primary key, s text)\n!params ff\ninsert into u9 values (1, $1)\n!params 61c3\n"
                           b"insert into u9 values (2, $1)\n!params c3b1\ninsert into u9 values (3, $1)\nselect k from u9\n", capture_output=True)
        heads = [b.split(b"\n")[0] for b in r.stdout.split(b"\n.\n")]
        if r.returncode != 0 or heads[1:5] != [b"refused engine-unsupported", b"refused engine-unsupported", b"ok INSERT 1", b"ok SELECT 1"]:
            raise SystemExit("engine_check: a parameter that is not UTF-8: %s" % heads)
        # escape strings (docs/m3-engine.md 6eu): a value, each kind of error by its SQLSTATE, and one after what the engine does not parse refused; and
        # (6ev) a U&'...' string, an error of one, a string right after a string, a string not closed, a UESCAPE before a token the engine does not read
        r = subprocess.run([EXE, path], input=b"select E'a\\\\b\\x41\\u00e9'\nselect E'\\u12'\nselect E'\\u0000'\nselect E'\\xff'\nselec E'\\u0000'\nselect E'a\n"
                           b"select u&'d\\0061t\\+000061'\nselect U&'\\D83D'\nselect 'a' 'b'\nselect '\nselect U&'a' UESCAPE 1.5\n", capture_output=True)
        heads = [b.split(b"\n")[0] for b in r.stdout.split(b"\n.\n")]
        want = [b"ok SELECT 1", b"error 22025", b"error 42601", b"error 22021", b"refused engine-ambiguous-error", b"error 42601", b"ok SELECT 1", b"error 42601",
                b"error 42601", b"error 42601", b"refused unicode-escape"]
        if r.returncode != 0 or heads[:11] != want or b"R 615c6241c3a9" not in r.stdout or b"R 64617461" not in r.stdout:
            raise SystemExit("engine_check: escape strings: %s" % heads)


def derive(rd, sql, how, name):
    """A SELECT of the history read as a derived table (docs/m3-engine.md 6dj): whole, counted, or in another; its rows in no order."""
    h = "count" if how == "count" else "set"
    r = rd.random()
    if r < 0.45:
        return ("select * from (%s) d" % sql, h, name)
    if r < 0.7:
        return ("select count(*) from (%s) d" % sql, "set", name)
    return ("select * from (select * from (%s) a) b" % sql, h, name)


def split_items(text):
    """The items of a list at its own depth, as written (quotes and parentheses kept whole)."""
    out, cur, depth, quote = [], "", 0, False
    for ch in text:
        if quote:
            cur += ch
            if ch == "'":
                quote = False
            continue
        if ch == "'":
            quote = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
            continue
        cur += ch
    out.append(cur.strip())
    return out


def restate(rs, sql, how, name, tables):
    """A write of the history written again (docs/m3-engine.md 6dk), from a stream of its own: an insert of one row as `insert ... select ... from` another table
    of the history (its numbers computed there now and then), a write with RETURNING as a writing `with` whose rows are counted or read."""
    m = re.match(r"(insert into \w+(?: \([^)]*\))?) values \((.*)\)((?: on conflict do nothing)?(?: returning .*)?)$", sql)
    r = rs.random()
    if m and r < 0.15 and "), (" not in m.group(2):
        items = [("coalesce(%s, %s)" % (x, x) if re.fullmatch(r"-?\d+", x) and rs.random() < 0.5 else x) for x in split_items(m.group(2))]
        other = rs.choice(sorted(tables))
        tail = rs.choice([" limit 1", "", " where false", " limit 2"])
        return ("%s select %s from %s%s%s" % (m.group(1), ", ".join(items), other, tail, m.group(3)), how, name)
    ret = re.search(r" returning (.*)$", sql)
    if ret and r > 0.7 and not sql.startswith("insert into %s select" % name) and " select " not in sql:
        main = rs.choice(["select count(*) from w", "select count(*) from w", "select * from w"])
        return ("with w as (%s) %s" % (sql, main), "with", name)
    return (sql, how, name)


def funcsel(rf, t):
    """A SELECT of the history's table `t` joined with itself, or with `md5`, `left`, `right` or `count(distinct ...)` (docs/m3-engine.md 6dl), drawn from a stream of
    its own: its rows in no order."""
    cols = [c[0] for c in t.cols]
    texts = [c[0] for c in t.cols if c[1] == "text"]
    ints = [c[0] for c in t.cols if c[1] in ("integer", "smallint")]
    r = rf.random()
    if r < 0.45:
        on = " and ".join("a.%s %s b.%s" % (c, rf.choice(["=", "=", "<>", "<"]), c) for c in rf.sample(cols, rf.choice([1, 1, 2]) if len(cols) > 1 else 1))
        items = rf.choice(["a.%s, b.%s" % (rf.choice(cols), rf.choice(cols)), "count(*)", "a.*", "b.%s" % rf.choice(cols)])
        sql = "select %s from %s a %s %s b on %s" % (items, t.name, rf.choice(["join", "join", "left join"]), t.name, on)
        if rf.random() < 0.3:
            sql += " where a.%s is not null" % rf.choice(cols)
        if rf.random() < 0.15:
            sql = "select count(*) from (%s) d" % sql.replace("select a.*", "select a.%s" % cols[0])
        return sql
    if r < 0.75 and texts:
        c = rf.choice(texts)
        n = rf.choice(ints) if ints and rf.random() < 0.3 else str(rf.choice(SMALL))
        return "select md5(%s), left(%s, %s), right(%s, %s) from %s" % (c, c, n, c, rf.choice(["2", "-1", "0"]), t.name)
    c = rf.choice(cols)
    if rf.random() < 0.5:
        g = rf.choice(cols)
        return "select %s, count(distinct %s), count(%s) from %s group by %s" % (g, c, c, t.name, g)
    return "select count(distinct %s), min(distinct %s) from %s" % (c, c, t.name)


def jsonsel(rj, t, tables):
    """A SELECT of json_build_object, json_agg, jsonb_pretty, an ORDER BY of lower(...) or a sum of two counts (docs/m3-engine.md 6dm), of the history's table `t`,
    drawn from a stream of its own."""
    cols = [c for c in t.cols if c[1] in INTS or c[1] in ("text", "boolean") + TIMETYPES]
    names = [c[0] for c in cols] or [t.cols[0][0]]
    keys = ", ".join(t.key_cols())
    texts = [c[0] for c in t.cols if c[1] == "text"]
    r = rj.random()
    if r < 0.3:
        pick = rj.sample(names, min(len(names), rj.choice([1, 2, 3])))
        obj = "json_build_object(%s)" % ", ".join("'%s', %s" % (c, c) for c in pick)
        if rj.random() < 0.3:
            obj = "jsonb_pretty(%s::jsonb)" % obj
        return ("select %s from %s order by %s" % (obj, t.name, keys), "order", t.name)
    if r < 0.55:
        c = rj.choice(names)
        k = t.key_cols()[0]
        what = c if rj.random() < 0.5 else "json_build_object('k', %s, 'v', %s)" % (k, c)
        return ("select json_agg(%s order by %s%s) from %s" % (what, k, rj.choice(["", " desc"]), t.name), "set", t.name)
    if r < 0.8 and texts:
        c = rj.choice(texts)
        return ("select %s from %s order by %s(coalesce(%s, ''))%s, %s" % (keys, t.name, rj.choice(["lower", "upper"]), c, rj.choice(["", " desc"]), keys), "order", t.name)
    other = rj.choice(sorted(tables))
    return ("select (select count(*) from %s) + (select count(*) from %s)" % (t.name, other), "set", t.name)


def corrsel(rc, t, tables):
    """A SELECT with a correlated subquery (docs/m3-engine.md 6do): EXISTS, NOT EXISTS, `in`, a count, a max, between the history's table `t` and one of its
    tables, by two columns of one kind, drawn from a stream of its own."""
    u = tables[rc.choice(sorted(tables))]
    def kind(c):
        return "int" if c[1] in INTS else c[1]
    pairs = [(a[0], b[0]) for a in t.cols for b in u.cols if kind(a) == kind(b) and kind(a) in ("int", "text")]
    keys = ", ".join("a." + k for k in t.key_cols())
    if not pairs:
        return ("select count(*) from %s a where exists (select 1 from %s b)" % (t.name, u.name), "set", t.name)
    x, y = rc.choice(pairs)
    r = rc.random()
    if r < 0.3:
        return ("select %s from %s a where %sexists (select 1 from %s b where b.%s = a.%s) order by %s" % (keys, t.name, rc.choice(["", "not "]), u.name, y, x, keys), "order", t.name)
    if r < 0.5:
        return ("select %s, (select count(*) from %s b where b.%s = a.%s) from %s a order by %s" % (keys, u.name, y, x, t.name, keys), "order", t.name)
    if r < 0.7:
        return ("select %s, a.%s %sin (select b.%s from %s b) from %s a order by %s" % (keys, x, rc.choice(["", "not "]), y, u.name, t.name, keys), "order", t.name)
    if r < 0.85:
        z = rc.choice(u.key_cols())
        return ("select %s, (select max(b.%s) from %s b where b.%s = a.%s) from %s a order by %s" % (keys, z, u.name, y, x, t.name, keys), "order", t.name)
    return ("select count(*) from %s a where a.%s in (select b.%s from %s b where b.%s = a.%s)" % (t.name, x, y, u.name, y, x), "set", t.name)


# The places in the last history `generate` made of the SELECTs `jsonsel` put there (after a SELECT of the history, never in its place: 6dm, gate 2).
JSONPUT = set()
BYDEFAULT = set()   # (6es) the inserts that give a value to a `generated by default` identity, or write DEFAULT
NEXTPUT = set()
CORRPUT = set()
SHAPEPUT = set()


def origin_of(i):
    """Which stream the history's statement `i` came from: a SELECT put in by 6dm, 6dn, 6do or 6dp, or the history's own."""
    return "json" if i in JSONPUT else "nextval" if i in NEXTPUT else "corr" if i in CORRPUT else "shape" if i in SHAPEPUT else "history"


def generate(rng, n, params=True, jsons=False):
    """A random history of `n` statements, as (sql, how it is compared, the table it is about); `params`: some go with parameters, by the extended protocol; `jsons`:
    with JSON's SELECTs put among them (`jsonsel`), outside transactions, the other statements as they were."""
    g = Gen(rng)
    tables = {}
    stmts = []   # (sql, how, table name)
    for name in ["ta", "tb", "tc"][:rng.randrange(2, 4)]:
        tables[name] = g.table(name)
        stmts.append((tables[name].ddl(), "ddl", name))
    spare = 0
    added = [0]
    open_txn = False
    rs = random.Random(SEED * 733 + 5)
    rf = random.Random(SEED * 389 + 13)
    rj = random.Random(SEED * 547 + 29)
    rn = random.Random(SEED * 613 + 37)
    rc = random.Random(SEED * 709 + 43)
    rsh = random.Random(SEED * 827 + 59)
    JSONPUT.clear()
    BYDEFAULT.clear()
    NEXTPUT.clear()
    CORRPUT.clear()
    SHAPEPUT.clear()
    while len(stmts) - len(JSONPUT) - len(NEXTPUT) - len(CORRPUT) - len(SHAPEPUT) < n:
        # a transaction now and then: a few statements, then a commit or a rollback (and, rarely, one of those out of place)
        rt = rng.random()
        if not open_txn and rt < 0.03:
            stmts.append(("begin", "ddl", "ta"))
            open_txn = True
        elif open_txn and rt < 0.22:
            stmts.append((rng.choice(["commit", "commit", "rollback"]), "ddl", "ta"))
            open_txn = False
        elif rt > 0.997:
            stmts.append((rng.choice(["commit", "rollback", "begin"]), "ddl", "ta"))
            open_txn = stmts[-1][0] == "begin"
        g.t = tables[rng.choice(sorted(tables))]
        r = rng.random()
        if open_txn and r < 0.065:
            # the generator's idea of the tables is not taken back by a rollback: no DDL inside a transaction here (the fixed statements have some)
            r = 0.5
        if r < 0.012:
            stmts.append((g.t.ddl(rng.random() < 0.5), "ddl", g.t.name))
        elif r < 0.02:
            # a table is dropped and another definition made under its name
            name = g.t.name
            stmts.append(("drop table %s" % name, "ddl", name))
            tables[name] = g.table(name)
            stmts.append((tables[name].ddl(), "ddl", name))
        elif r < 0.055:
            stmts.append((ddl_more(g, added), "ddl", g.t.name))
        elif r < 0.065:
            spare += 1
            bad = g.table("tz%d" % spare)
            if bad.key2 is not None:
                bad.spoil = rng.choice(["", "two", "twice", "nope"])
            stmts.append((bad.ddl(rng.random() < 0.3) + rng.choice(["", "", " "]), "ddl", bad.name))
            stmts.append(("drop table %s" % bad.name, "ddl", bad.name))
        elif r < 0.35:
            stmts.append((g.insert(), "write", g.t.name))
            if g.marked:
                BYDEFAULT.add(len(stmts) - 1)
        elif r < 0.52:
            stmts.append((g.update(), "write", g.t.name))
        elif r < 0.6:
            stmts.append((g.delete(), "write", g.t.name))
        elif r < 0.64:
            stmts.append(("select * from %s order by %s" % (g.t.name, ", ".join(g.t.key_cols())), "order", g.t.name))
        elif r < 0.74:
            sql, how = gselect(g)
            stmts.append((sql, how, g.t.name))
        elif r < 0.82:
            stmts.append(jselect(g, tables))
        else:
            sql, how = g.select()
            stmts.append((sql, how, g.t.name))
        if stmts[-1][1] in ("set", "order", "count") and str(stmts[-1][0]).startswith("select ") and g.rd.random() < 0.15:
            stmts[-1] = derive(g.rd, *stmts[-1])
        if stmts[-1][1] in ("set", "order", "count") and str(stmts[-1][0]).startswith("select ") and stmts[-1][2] in tables and rf.random() < 0.08:
            stmts[-1] = (funcsel(rf, tables[stmts[-1][2]]), "set", stmts[-1][2])
        if stmts[-1][1] == "write" and str(stmts[-1][0]).startswith(("insert ", "update ", "delete ")):
            stmts[-1] = restate(rs, stmts[-1][0], stmts[-1][1], stmts[-1][2], tables)
        if params and stmts[-1][1] != "ddl" and rng.random() < 0.3:
            stmts[-1] = (parametrise(rng, stmts[-1][0]),) + stmts[-1][1:]
        if jsons and not open_txn and stmts[-1][1] in ("set", "order", "count") and str(stmts[-1][0]).startswith("select ") and stmts[-1][2] in tables and rj.random() < 0.12:
            JSONPUT.add(len(stmts))
            stmts.append(jsonsel(rj, tables[stmts[-1][2]], tables))
        if jsons and rn.random() < 0.03:
            # a SELECT that draws (6dn), in a transaction or not, of the history's sequences or one that is not there, from a stream of its own
            NEXTPUT.add(len(stmts))
            t = rn.choice(sorted(tables))
            stmts.append((rn.choice(["select nextval('sq1')", "select nextval('sq2')", "select nextval('sq1'), nextval('sq1')", "select nextval('sq1') + 1 as n, nextval('sq2')",
                                     "select nextval('nope')", "select greatest(nextval('sq1'), 4)", "select nextval('sq2'), (select count(*) from %s)" % t,
                                     "select (nextval('sq2'))::text", "select -nextval('sq1'), 'x' as w", "select nextval('sq1') - nextval('sq2')"]), "order", t))
        if jsons and rc.random() < 0.04:
            # a SELECT with a correlated subquery (6do), from a stream of its own
            CORRPUT.add(len(stmts))
            stmts.append(corrsel(rc, tables[rc.choice(sorted(tables))], tables))
        if jsons and not open_txn and stmts[-1][1] in ("set", "order", "count") and str(stmts[-1][0]).startswith("select ") and stmts[-1][2] in tables and rsh.random() < 0.05:
            # a SELECT of 6dp's shapes, from a stream of its own, after a SELECT of the history as 6dm's are
            SHAPEPUT.add(len(stmts))
            stmts.append(engine_shapes.shapesel(rsh, tables[stmts[-1][2]], tables))
    if open_txn:
        stmts.append(("commit", "ddl", "ta"))
    return stmts


def main():
    admin("drop database if exists %s" % DB)
    r = admin("create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" % DB)
    if r.returncode != 0:
        raise SystemExit("engine_check: " + r.stderr)
    # (times are written and read in the session's zone: the engine's is UTC, and so is PostgreSQL's here, 6bp)
    admin("alter database %s set timezone to 'UTC'" % DB)
    pg = Pg(DB)
    version = pg.query("show server_version")[2][0][0].decode().split()[0]
    PGMAJOR[0] = int(version.split(".")[0])
    if os.environ.get("ENGINE_CHECK_ONLY") == "subquery":
        # (the subqueries' part alone, which their mutants are judged by: tests/mutants.py)
        sfails, notes = subqueries(pg)
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if sfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (sfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "statements":
        # (the statements' part alone, which their mutants are judged by: tests/mutants.py)
        tfails, notes = statements(pg)
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if tfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (tfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "functions":
        # (the functions' part alone, which their mutants are judged by: tests/mutants.py)
        ffails, notes = functions(pg)
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if ffails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (ffails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "json":
        # (the JSON part alone, which its mutants are judged by: tests/mutants.py)
        jfails, notes = jsons(pg)
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if jfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (jfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "jcol":
        # (6ec's part alone, which its mutants are judged by: tests/mutants.py)
        cfails, notes = engine_jcol.jcol(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if cfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (cfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "nextval":
        # (the draws' part alone, which their mutants are judged by: tests/mutants.py)
        qfails, notes = nextvals(pg)
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if qfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (qfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "correlated":
        # (the correlated subqueries' part alone, which their mutants are judged by: tests/mutants.py)
        cfails, notes = correlated(pg)
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if cfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (cfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "shapes":
        # (the last shapes' part alone, which their mutants are judged by: tests/mutants.py)
        hfails, notes = engine_shapes.shapes(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if hfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (hfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "hard":
        # (6dq's part alone, which its mutants are judged by: tests/mutants.py)
        kfails, notes = engine_hard.hard(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if kfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (kfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "sibling":
        # (6dr's part alone, which its mutants are judged by: tests/mutants.py)
        rfails, notes = engine_sibling.sibling(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if rfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (rfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "nested":
        # (6ds's part alone, which its mutants are judged by: tests/mutants.py)
        nfails, notes = engine_nested.nested(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if nfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (nfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "catalog":
        # (6dt's part alone, which its mutants are judged by: tests/mutants.py)
        afails, notes = engine_catalog.catalog(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if afails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (afails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "pgcat":
        # (6ee's part, run alone by scripts/check.sh and by its mutants: tests/mutants.py)
        gfails, notes = engine_pgcat.pgcat(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if gfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (gfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "insub":
        # (6dw's part alone, which its mutants are judged by: tests/mutants.py)
        bfails, notes = engine_insub.insub(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if bfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (bfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "keyjoin":
        # (6dx's part, run alone by scripts/check.sh and by its mutants: tests/mutants.py)
        kfails, notes = engine_keyjoin.keyjoin(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if kfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (kfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "orkey":
        # (6dz's part, run alone by scripts/check.sh and by its mutants: tests/mutants.py)
        ofails, notes = engine_keyjoin.orkey(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if ofails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (ofails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "left":
        # (6eb's part, run alone by scripts/check.sh and by its mutants: tests/mutants.py)
        lfails, notes = engine_keyjoin.left(pg, sys.modules[__name__])
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        if lfails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (lfails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    if os.environ.get("ENGINE_CHECK_ONLY") == "interval":
        # (the intervals' part alone, which their mutants are judged by: tests/mutants.py)
        ifails, notes = intervals(pg)
        for note in notes:
            print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
        clocked(pg)
        if ifails:
            raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (ifails, version))
        print("engine_check: ok (PostgreSQL %s)" % version)
        return
    stmts = generate(random.Random(SEED), N, jsons=True)
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "engine.db")
        # the two processes part where no transaction is open, at the statement of the history they parted at before JSON's SELECTs were put in it (6dm)
        orig = [j for j in range(len(stmts)) if j not in JSONPUT and j not in NEXTPUT and j not in CORRPUT and j not in SHAPEPUT]
        half = len(orig) // 2
        inside = False
        for jo, j in enumerate(orig):
            st = stmts[j]
            if jo >= half and not inside:
                half = j
                break
            if st[0] == "begin":
                inside = True
            elif st[0] in ("commit", "rollback"):
                inside = False
        else:
            half = orig[half] if half < len(orig) else len(stmts)
        eng = run_engine(path, lines(s[0] for s in stmts[:half]) + ["!commit", "!sweep"])
        eng += run_engine(path, lines(s[0] for s in stmts[half:]) + ["!commit"])
    counts, fails, refused_answered, answered = compare(pg, stmts, eng, False)
    psent = [i for i, st in enumerate(stmts) if isinstance(st[0], P)]
    jput = sorted(JSONPUT)
    jok = sum(1 for i in jput if eng[i] and not eng[i][0].startswith("refused "))
    nput = sorted(NEXTPUT)
    nok = sum(1 for i in nput if eng[i] and not eng[i][0].startswith("refused "))
    cput = sorted(CORRPUT)
    cok = sum(1 for i in cput if eng[i] and not eng[i][0].startswith("refused "))
    hput = sorted(SHAPEPUT)
    hok = sum(1 for i in hput if eng[i] and not eng[i][0].startswith("refused "))
    pok = sum(1 for i in psent if eng[i] and not eng[i][0].startswith("refused "))
    bput = sorted(BYDEFAULT)
    bok = sum(1 for i in bput if eng[i] and not eng[i][0].startswith("refused "))
    with tempfile.TemporaryDirectory() as d:
        feng = run_engine(os.path.join(d, "fixed.db"), lines(f[0] for f in FIXED))
    def ftable(sql, how):
        m = re.match(r"(?:insert into|update|delete from) (frn\d?|ffv|ftr|fid\d*|fc\d+|fg\d|fp\d|fq\d|fbd\d?|f[ksonmrcef]\d?)\b", sql)
        if m:
            # (a delete from a table that is referenced may take rows of the tables that reference it: 6ca)
            return {"fp5": "fp5+fq5+fq6+fq0+fq11+fq12"}.get(m.group(1), m.group(1))
        return "fwide" if " fwide" in sql and how == "write" else "fq" if " fq" in (sql + " ").replace(" fq ", " fq") and how == "write" else ("fy" if " fy" in sql else "fp" if " fp" in sql else "fx")
    fstmts = [(sql, how, ftable(sql, how)) for sql, how in FIXED]
    fcounts, ffails, _, _ = compare(pg, fstmts, feng, True)
    VIA[0] = 0
    with tempfile.TemporaryDirectory() as d:
        veng = run_engine(os.path.join(d, "via.db"), lines(v[0] for v in VIAFIXED))
    wanted = sum(1 for v in VIAFIXED if v[2])
    if VIA[0] != wanted:
        raise SystemExit("engine_check: %d statements read by an index, and %d should have" % (VIA[0], wanted))
    with tempfile.TemporaryDirectory() as d:
        teng = run_engine(os.path.join(d, "time.db"), lines(t[0] for t in TIMEFIXED))
    tcounts, tfails, _, _ = compare(pg, [(sql, how, "ft3" if " ft3" in str(sql) else "ft2" if " ft2" in str(sql) else "ft1") for sql, how in TIMEFIXED], teng, True)
    fails += tfails
    print("engine_check: %d statements on tables with times, none refused: %s" % (len(TIMEFIXED), ", ".join("%s=%d" % kv for kv in sorted(tcounts.items()))))
    ifails, inotes = intervals(pg)
    fails += ifails
    sfails, snotes = subqueries(pg)
    fails += sfails
    inotes += snotes
    tfails, tnotes = statements(pg)
    fails += tfails
    inotes += tnotes
    nfails, nnotes = functions(pg)
    fails += nfails
    inotes += nnotes
    jfails, jnotes = jsons(pg)
    fails += jfails
    inotes += jnotes
    qfails, qnotes = nextvals(pg)
    fails += qfails
    inotes += qnotes
    cfails, cnotes = correlated(pg)
    fails += cfails
    inotes += cnotes
    hfails, hnotes = engine_shapes.shapes(pg, sys.modules[__name__])
    fails += hfails
    inotes += hnotes
    kfails, knotes = engine_hard.hard(pg, sys.modules[__name__])
    fails += kfails
    inotes += knotes
    rfails, rnotes = engine_sibling.sibling(pg, sys.modules[__name__])
    fails += rfails
    inotes += rnotes
    nfails, nnotes = engine_nested.nested(pg, sys.modules[__name__])
    fails += nfails
    inotes += nnotes
    afails, anotes = engine_catalog.catalog(pg, sys.modules[__name__])
    fails += afails
    inotes += anotes
    bfails, bnotes = engine_insub.insub(pg, sys.modules[__name__])
    fails += bfails
    inotes += bnotes
    with tempfile.TemporaryDirectory() as d:
        ueng = run_engine(os.path.join(d, "uniq.db"), lines(u[0] for u in UNIQFIXED))
    ucounts, ufails, _, _ = compare(pg, [(sql, how, "fubr" if " fubr" in sql else "fub" if " fub" in sql else "fuh" if " fuh" in sql else "fui" if " fui" in sql else "fua") for sql, how in UNIQFIXED], ueng, True)
    fails += ufails
    print("engine_check: %d statements on a table with four unique indexes, none refused: %s" % (len(UNIQFIXED), ", ".join("%s=%d" % kv for kv in sorted(ucounts.items()))))
    _, vfails, _, _ = compare(pg, [(sql, how, "fvj" if " fvj" in str(sql) else "fvl" if " fvl" in str(sql) else "fvr" if " fvr" in str(sql) else "fvt" if " fvt" in str(sql) else "fvi") for sql, how, _ in VIAFIXED], veng, True)
    fails += vfails
    print("engine_check: %d statements read by an index and %d beside them that may not be, each with PostgreSQL's answer" % (wanted, sum(1 for v in VIAFIXED if v[1] in ("set", "order") and not v[2])))
    print("engine_check: %d fixed statements, none refused: %s" % (len(FIXED), ", ".join("%s=%d" % kv for kv in sorted(fcounts.items()))))
    fails += ffails
    notes = order_dependent(pg) + inotes
    print("engine_check: %d statements whose outcome depends on PostgreSQL's order are refused as such, and %d that are refused on purpose" % (len(DEP), len(UNSUP)))
    for note in notes:
        print("engine_check: NOTE (PostgreSQL %s) %s" % (version, note))
    npoints, nforked = history(SEED)
    print("engine_check: AS OF %d points of a history reads what was there, from another process, after a sweep and more writes, and on a fork (%d points); the branch is untouched by its fork" % (npoints, nforked))
    past_by_value()
    first_rows()
    clocked(pg)
    print("engine_check: now() is what the clock says, the same through a transaction; a column's default now() is taken at each insert; what no clock changes is PostgreSQL's answer")
    print("engine_check: ORDER BY an indexed column with a LIMIT reads the rows it gives and no more")
    print("engine_check: a read of the past by an indexed column's value reads the table as it was, and no index")
    erasure()
    print("engine_check: a deleted row and a dropped table stay in the history; an erased key is gone from the page file two commits and a sweep later, with every salt it had, and from every AS OF")
    print("engine_check: %d statements (seed %d): %s" % (len(stmts), SEED, ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    print("engine_check: %d of the statements have parameters and go by the extended protocol; the engine answers %d of them (rows, changes or the error)" % (len(psent), pok))
    print("engine_check: %d inserts give a value to a `generated by default` identity or write DEFAULT (6es); the engine answers %d of them" % (len(bput), bok))
    print("engine_check: %d SELECTs of json_build_object, json_agg, jsonb_pretty, lower, upper and subqueries' sums put in the history (6dm); the engine answers %d of them" % (len(jput), jok))
    print("engine_check: %d SELECTs that draw from sequences put in the history (6dn); the engine answers %d of them (the values, or the error)" % (len(nput), nok))
    print("engine_check: %d SELECTs with a correlated subquery put in the history (6do); the engine answers %d of them" % (len(cput), cok))
    print("engine_check: %d SELECTs of 6dp's shapes put in the history; the engine answers %d of them" % (len(hput), hok))
    if pok * 3 < len(psent):
        raise SystemExit("engine_check: the engine refuses more than two thirds of the statements with parameters")
    print("engine_check: PostgreSQL answers %d that the engine refuses, of %d it answers in all" % (refused_answered, refused_answered + answered))
    if fails:
        raise SystemExit("engine_check: %d disagreements (PostgreSQL %s)" % (fails, version))
    if refused_answered * 2 > refused_answered + answered:
        raise SystemExit("engine_check: the engine refuses more than half of what PostgreSQL answers")
    print("engine_check: ok (PostgreSQL %s)" % version)


if __name__ == "__main__":
    main()
