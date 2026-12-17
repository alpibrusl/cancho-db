#!/usr/bin/env python3
"""Drivers on the engine's server alone (docs/m3-engine.md 6cz): declared parameter types and binary parameters.

    PG_E2E_PORT=5532 python3 tests/engine_drivers.py ENGINE_SERVER ENGINECHECK

  * Beside PostgreSQL, message by message: Parse declaring each of the seven types the engine has (and `varchar`, 6et), Bind by text and by binary values (the least and greatest
    of each integer, a negative, a null, a quote and an empty text, times before and after 2000 and at the ends of the engine's range); a `$1` inside a string, a comment and a
    quoted name; the answers the same. Refused, with their tags: a type the engine has not, a binary value of a parameter of no type that is not inferred (6ey), an `int4` of three bytes.
  * (6ew) Parameters declared `numeric`, as pgJDBC's setBigDecimal sends them: compared with, inserted into and updated into each integer column, a text
    and a boolean; limit and offset; arithmetic; Described; by text and binary values, with text and binary results; beside PostgreSQL, every message, or
    its SQLSTATE where it raises an error. What the engine does not answer exactly is refused, with its tag.
  * (6ex, 6ey) Parameters in coalesce, nullif, greatest, least and CASE, declared or of no type; a parameter of no type described as PostgreSQL infers it
    (6ey), or its error at Parse (42P18, 42P08), and its value read as that type (22P02, 22003 at Bind); what is not inferred refused `untyped-parameter`.
  * The drivers of build/venv (scripts/drivers_setup.sh) against the server: psycopg2, psycopg 3, pg8000 and asyncpg through a parametrised insert,
    executemany, a select by parameter, a transaction that commits and one that rolls back, their rows the same.
"""
import os
import re
import struct
import subprocess
import sys
import tempfile

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_wire as ew  # noqa: E402  (the server, the client, the checks)

check, Server, Client, message = ew.check, ew.Server, ew.Client, ew.message
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PG = int(os.environ.get("PG_E2E_PORT", "5532"))

# PostgreSQL's identifiers of the seven types, in the table's column order after the key
TYPES = [("b", "boolean", 16), ("i8", "bigint", 20), ("i2", "smallint", 21), ("i4", "integer", 23), ("t", "text", 25), ("ts", "timestamp", 1114),
         ("tz", "timestamptz", 1184)]


def binary(oid, v):
    """PostgreSQL's binary form of the Python value `v` of the type `oid`."""
    if v is None:
        return None
    if oid == 16:
        return b"\x01" if v else b"\x00"
    if oid == 25:
        return v.encode()
    size = {20: 8, 21: 2, 23: 4, 1114: 8, 1184: 8}[oid]
    return v.to_bytes(size, "big", signed=True)


def text(oid, v):
    if v is None:
        return None
    if oid == 16:
        return "t" if v else "f"
    if oid in (1114, 1184):
        return None  # given in binary only
    return str(v)


def parse(name, sql, oids):
    return message(b"P", name + b"\0" + sql.encode() + b"\0" + struct.pack(">H", len(oids)) + b"".join(struct.pack(">I", o) for o in oids))


def bind(name, values, formats):
    """Bind to the unnamed portal: `values` already bytes (or None), `formats` the codes as sent."""
    body = b"\0" + name + b"\0" + struct.pack(">H", len(formats)) + b"".join(struct.pack(">H", f) for f in formats) + struct.pack(">H", len(values))
    for v in values:
        body += struct.pack(">i", -1) if v is None else struct.pack(">i", len(v)) + v
    return message(b"B", body + struct.pack(">H", 0))


def run(c, msgs):
    c.s.sendall(b"".join(msgs) + message(b"S", b""))
    return c.answer(c.until_ready())


EXEC = message(b"E", b"\0" + struct.pack(">I", 0))
DESC = message(b"D", b"P\0")
ROWS = [
    (1, True, 9223372036854775807, 32767, 2147483647, "it's", 0, 1),
    (2, False, -9223372036854775808, -32768, -2147483648, "", -1, -86400000000),
    (3, None, None, None, None, None, None, None),
    (4, True, -1, -1, -1, "ñ", 852076800000000, 1000000),
    (5, False, 0, 0, 0, "x y", -63082281600000000, 252423993599999999),
]


def wire_beside(d):
    srv = Server(os.path.join(d, "typed.db"))
    db = "cdb_typed" + os.environ.get("E2E_DB", "")
    subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(PG), "-U", "postgres", "-d", "postgres", "-q", "-c", "drop database if exists %s" % db, "-c", "create database %s" % db],
                   capture_output=True)
    eng, pg = Client(srv.port), Client(PG, user="postgres", database=db)
    pg.strict = False
    pg.query("set time zone 'UTC'")
    cols = ", ".join("%s %s" % (c, t) for c, t, _ in TYPES)
    for c in (eng, pg):
        c.query("create table tp (k integer primary key, %s)" % cols)
    places = ", ".join("$%d" % (i + 1) for i in range(len(TYPES) + 1))
    oids = [23] + [o for _, _, o in TYPES]
    insert = "insert into tp values (%s)" % places
    got = {}
    for name, c in (("engine", eng), ("postgres", pg)):
        out = []
        for r in ROWS:
            # binary, every value
            vals = [binary(o, v) for o, v in zip(oids, r)]
            out.append(run(c, [parse(b"", insert, oids), bind(b"", vals, [1]), EXEC])[5])
        # text, with the types declared, the times left out (a null)
        r = (10, True, 5, -6, 7, "a'b", None, None)
        out.append(run(c, [parse(b"", insert, oids), bind(b"", [None if text(o, v) is None else text(o, v).encode() for o, v in zip(oids, r)], [0]), EXEC])[5])
        # unknown (705) declares nothing, as 0 does
        out.append(run(c, [parse(b"", "insert into tp (k, t) values ($1, $2)", [23, 705]), bind(b"", [binary(23, 20), b"unknown"], [1, 0]), EXEC])[5])
        # by name, binary for some and text for others, a declared type of 0 among them
        out.append(run(c, [parse(b"ins", "insert into tp (k, i2, t) values ($1, $2, $3)", [23, 21, 0]), bind(b"ins", [binary(23, 11), binary(21, -2), b"plain"], [1, 1, 0]), EXEC])[5])
        out.append(c.query("select * from tp order by k")[4])
        # `$1` inside a string, a comment and a quoted name is no parameter
        out.append(run(c, [parse(b"", "select '$1' as a, /* $1 */ k as \"$1\" from tp where k = $1", [23]), bind(b"", [binary(23, 4)], [1]), DESC, EXEC])[2:5])
        # the declared type is the parameter's type: a smallint plus a parameter declared bigint is a bigint
        out.append(run(c, [parse(b"", "select i2 + $1 as s from tp where k = 4", [20]), bind(b"", [binary(20, 70000)], [1]), DESC, EXEC])[2:5])
        # (6et) parameters declared `varchar`, by text and by binary values, compared with a text column and answered as `varchar`; an item that is a declared
        # parameter is `?column?`, one the text casts is named by the cast, as is a number the text casts (`1::text`, `text`); a cast to `integer`
        # (seven letters) of one is an `integer`
        out.append(run(c, [parse(b"", "select $1, $2, $3::text, $4 ::bigint, $7::integer, 1::text, t from tp where t = $5 or t = $6 order by k",
                                 [1043, 25, 25, 0, 1043, 1043, 1043]),
                           bind(b"", [b"v", b"w", b"x", b"7", b"a'b", "\u00f1".encode(), b"8"], [0, 0, 0, 0, 0, 1, 0]), DESC, EXEC])[2:5])
        # (6et) a statement that answers no rows run with a row limit, as pgJDBC's executeUpdate runs one (a limit of 1): run whole
        out.append(run(c, [parse(b"", "insert into tp (k, t) values ($1, $2)", [23, 1043]), bind(b"", [b"13", b"r"], [0]), message(b"E", b"\0" + struct.pack(">I", 1))])[5])
        # DEALLOCATE ALL, as psycopg 3 sends it after a rollback: the named statements are gone, the rest is as it was
        out.append(c.query("deallocate all")[5:6] + (c.status,))
        out.append(run(c, [bind(b"ins", [b"12", b"1", b"x"], [0]), EXEC])[:1])
        out.append(c.query("DEALLOCATE PREPARE ALL ;")[5:6])
        # in a failed transaction it is refused as every statement is
        c.query("begin")
        c.query("select k from nope")
        out.append(c.query("deallocate all")[:1])
        c.query("rollback")
        got[name] = out
    for i, (a, b) in enumerate(zip(got["engine"], got["postgres"])):
        check("declared types and binary values, step %d, as PostgreSQL's" % i, a == b, (a, b))
    # refused, with their tags
    bytea = run(eng, [parse(b"", "select $1", [17]), bind(b"", [b"1"], [0]), EXEC])
    undeclared = run(eng, [parse(b"", "select x from (select k as x from tp) d where x = $1 or x = $2", []), bind(b"", [binary(23, 1)] * 2, [1]), EXEC])
    # (6ey) a binary value of a parameter of no type that PostgreSQL infers is read as that type
    inferred = [run(c, [parse(b"", "select k from tp where k = $1", []), bind(b"", [binary(23, 1)], [1]), EXEC]) for c in (eng, pg)]
    short = run(eng, [parse(b"", "select k from tp where k = $1", [23]), bind(b"", [b"\x00\x00\x01"], [1]), EXEC])
    two = run(eng, [parse(b"", "select k from tp where b = $1", [16]), bind(b"", [b"\x02"], [1]), EXEC])
    codes = run(eng, [parse(b"", "select k from tp where k = $1 or k = $2 or k = $3", [23, 23, 23]), bind(b"", [binary(23, 1)] * 3, [1, 1]), EXEC])
    code2 = run(eng, [parse(b"", "select k from tp where k = $1", [23]), bind(b"", [binary(23, 1)], [2]), EXEC])
    three = run(eng, [parse(b"", "select k from tp where k = $1", [23]), bind(b"", [binary(23, 1)], [1, 1, 1]), EXEC])
    five = run(eng, [parse(b"", "select k from tp where k = $1", [23]), bind(b"", [b"\x00\x00\x00\x00\x01"], [1]), EXEC])
    # (6fe) a row limit where rows are answered: the rows stop at it and the portal is suspended, as PostgreSQL's; a `returning` runs whole first
    limited = {}
    for name, c in (("engine", eng), ("postgres", pg)):
        limited[name] = [run(c, [parse(b"", sql, [23]), bind(b"", [b"%d" % v], [0]), message(b"E", b"\0" + struct.pack(">I", n))])
                         for sql, v, n in (("select k from tp where k > $1 order by k", 0, 2), ("select k from tp where k > $1 order by k", 0, 100),
                                           ("select k from tp where k > $1 and k < 4 order by k", 0, 3), ("insert into tp (k) values ($1), ($1 + 1) returning k", 14, 1),
                                           ("select count(*) from tp where k >= $1", 14, 1), ("delete from tp where k = $1 or k = $1 + 1 returning k", 14, 1),
                                           ("select count(*) from tp where k >= $1", 14, 0))]
    check("a type the engine has not is refused parameter-types (bytea)", bytea[:2] == ("0A000", "cancho-db: refused parameter-types"), bytea[:2])
    check("(6fe) a row limit where rows are answered stops them and suspends the portal, as PostgreSQL's (a select, a returning, run whole)",
          limited["engine"] == limited["postgres"] and [b"s" in x[6] for x in limited["engine"]] == [True, False, True, True, True, True, False],
          [(a, b) for a, b in zip(limited["engine"], limited["postgres"]) if a != b] or limited["engine"])
    check("a binary value of a parameter of no type that is not inferred is refused binary-format", undeclared[:2] == ("0A000", "cancho-db: refused binary-format"), undeclared[:2])
    check("(6ey) a binary value of a parameter of no type inferred int4 is read as PostgreSQL reads it", inferred[0] == inferred[1] and inferred[0][0] is None, inferred)
    check("an int4 of three bytes is refused binary-format", short[:2] == ("0A000", "cancho-db: refused binary-format"), short[:2])
    check("a boolean byte of 2 is refused binary-format", two[:2] == ("0A000", "cancho-db: refused binary-format"), two[:2])
    check("two format codes for three values, three for one, and a code of 2, are refused binary-format",
          codes[:2] == three[:2] == code2[:2] == ("0A000", "cancho-db: refused binary-format"), (codes[:2], three[:2], code2[:2]))
    check("an int4 of five bytes is refused binary-format", five[:2] == ("0A000", "cancho-db: refused binary-format"), five[:2])
    check("the server is alive after them", eng.query("select count(*) from tp")[4] == pg.query("select count(*) from tp")[4])
    described(eng, pg)
    numeric_beside(eng, pg)
    common_beside(eng, pg)
    untyped_beside(eng, pg)
    parts_beside(eng, pg)
    for c in (eng, pg):
        c.close()
    srv.stop()


STMT = message(b"D", b"S\0")


def nbin(s):
    """numeric's binary form of the decimal text `s`, as pgJDBC's setBigDecimal writes it and PostgreSQL's numeric_send: base-10000 groups, weight, sign, scale."""
    import decimal
    d = decimal.Decimal(s)
    sign = 0x4000 if d.is_signed() and d != 0 else 0
    ip, _, fp = format(abs(d), "f").partition(".")
    ip = ip.lstrip("0")
    ipp, fpp = ip.rjust((len(ip) + 3) // 4 * 4, "0"), fp.ljust((len(fp) + 3) // 4 * 4, "0")
    groups = [int(ipp[i:i + 4]) for i in range(0, len(ipp), 4)] + [int(fpp[i:i + 4]) for i in range(0, len(fpp), 4)]
    weight = len(ipp) // 4 - 1
    while groups and groups[0] == 0:
        groups.pop(0)
        weight -= 1
    while groups and groups[-1] == 0:
        groups.pop()
    if not groups:
        weight, sign = 0, 0
    return struct.pack(">HhHH", len(groups), weight, sign, len(fp)) + b"".join(struct.pack(">H", g) for g in groups)


N1, N2 = [1700], [1700, 1700]
# (6ew) numeric parameters, as pgJDBC's setBigDecimal declares them: (sql, oids, values, formats, result formats, what is judged). "same": every message
# beside PostgreSQL 16's (the parameters described, the columns, the rows, the tag); "run": the same, the statement not Described; "code": PostgreSQL's
# SQLSTATE, the engine's message its own
NUMERIC = [
    # comparisons with each integer column, by text values in every form numeric_in reads
    *[("select id from pn where id = $1", N1, [v], [0], [], "same") for v in ("2", "2.0", "1.5", "-0", "1e0", " 2 ", "99999999999999999999", "+2.", ".5e1", "2E-0")],
    ("select id from pn where b < $1 order by id", N1, ["20.5"], [0], [], "same"),
    ("select id from pn where s >= $1 order by id", N1, ["2.5"], [0], [], "same"),
    ("select id from pn where id in ($1, $2) order by id", N2, ["1", "3.0"], [0], [], "same"),
    ("select id from pn where id not in ($1, 2) order by id", N1, ["1.0"], [0], [], "same"),
    ("select id from pn where id between $1 and $2 order by id", N2, ["1.5", "3"], [0], [], "same"),
    ("select id from pn where $1 = $2", N2, ["1.5", "1.50"], [0], [], "same"),
    *[("select $1 < $2, $1 > $2, $1 = $2, $1 <= $2", N2, v, [0], [], "same") for v in (["-1.5", "-2"], ["-2", "-1.5"], ["-0.5", "0.5"], ["2", "-2"])],
    ("select id from pn where b = $1 or id = $2", [1700, 23], ["10.000", "3"], [0], [], "same"),
    ("select id from pn where $1 > id and t = 'x'", N1, ["1.5"], [0], [], "same"),
    ("select id from pn where id + $1 > '2.5' order by id", N1, ["1"], [0], [], "same"),
    ("select a.id, m.k from pn a join pm m on m.pid = a.id where m.k > $1 order by m.k", N1, ["15.5"], [0], [], "same"),
    ("select k from pm where pid = $1 order by k", N1, ["2.0"], [0], [], "same"),
    ("select k from pm where k >= $1 order by k", N1, ["19.99"], [0], [], "same"),
    ("select id from pn where t = $1", N1, ["1"], [0], [], "code"),
    ("select id from pn where f = $1", N1, ["1"], [0], [], "code"),
    # items and arithmetic: numeric_out's text, the scale of a sum the greater, of a product the sum
    *[("select $1", N1, [v], [0], [], "same") for v in ("1.50", "001.500", "-0.0", "1e3", "1.5e-3", "-12345678901234567890.123456789", "1E+2", "0", None, "1e-20")],
    ("select $1 as v, id + $1, $1 * 2, -$1, $1 - b, b * $1, s - $1 from pn order by id", N1, ["1.25"], [0], [], "same"),
    ("select $1 + $2, $1 * $2, $1 - $2", N2, ["1.25", "-0.75"], [0], [], "same"),
    ("select $1 * $2, $1 * $2", N2, ["-0.5", "0.0"], [0], [], "same"),
    ("select $1 + 1, - - $1, $1 - $1, $1 * $1 * $1", N1, ["99999999999.99999"], [0], [], "same"),
    ("select $1::integer, $1::text, cast($1 as bigint), $1::smallint", N1, ["2.5"], [0], [], "same"),
    ("select $1::integer, $1 = '1.50', $1 is null, t || $1 from pn order by id", N1, ["-2.5"], [0], [], "same"),
    ("select $1 is null, $1 is not null", N1, [None], [0], [], "same"),
    ("select $1 + 1, -$1, $1 * id, id - $1 from pn order by id", N1, [None], [0], [], "same"),
    # a cast the text writes declares the parameter, as a declaration does
    ("select $1::numeric, $1::numeric * 2", [0], ["1.50"], [0], [], "same"),
    ("select id from pn where id = $1::numeric", [0], ["1.0"], [0], [], "same"),
    ("select case when id > 1 then $1 else 0 end, case when id > 2 then $1 else $2 end from pn order by id", N2, ["2.5", "1"], [0], [], "same"),
    ("select id from pn where b = (select max(k) from pm where k < $1)", N1, ["25"], [0], [], "same"),
    ("select $1 || 'x'", N1, ["1.0"], [0], [], "same"),
    *[("select $1, $1 like '1%'", N1, ["1"], [0], [], "code"), ("select not $1", N1, ["1"], [0], [], "code"), ("select $1::boolean", N1, ["1"], [0], [], "code"),
      ("select $1::timestamp", N1, ["1"], [0], [], "code")],
    # limit and offset: an assignment to bigint, rounded
    *[("select id from pn order by id limit $1", N1, [v], [0], [], "same") for v in ("1.5", "2.4", "-0.4", None)],
    ("select id from pn order by id offset $1", N1, ["0.5"], [0], [], "same"),
    ("select id from pn order by id limit $1", N1, ["-1"], [0], [], "code"),
    ("select id from pn order by id offset $1", N1, ["-1"], [0], [], "code"),
    # binary values, as pgJDBC sends them, and binary results, as it asks for them once a statement is prepared on the server
    *[("select $1, $1::integer", N1, [nbin(v)], [1], [], "same") for v in ("1.50", "-2147483647.5", "0", "-0.000", "0.0001", "12345678.9", "1e-20", "100000000")],
    *[("select $1, -$1", N1, [v], [0], [1], "same") for v in ("1.50", "-12345678901234567890.123456789", "0", "0.00", "100", "0.0001", "-0.5", "10000.0001", "10000",
                                                                 "1.00000000", "100000000.000000001000")],
    ("select id from pn where id = $1 or b = $2", N2, [nbin("3.0"), nbin("10")], [1], [1], "same"),
    ("select id from pn where id = $1", N1, [b"\x00\x02\x00\x00\x00\x00\x00\x00\x00\x02\x13\x88"], [1], [], "same"),
    ("select id from pn where id = $1", N1, [b"\x00\x02\x00\x00\x00\x00\x00\x01\x00\x02\x00\x07"], [1], [], "same"),
    # inserts and updates into each column: rounded half away from zero, 22003 out of range, 42804 into a boolean
    *[("insert into pn (id) values ($1)", N1, [v], [0], [], "same") for v in ("4.5", "-5.5", "2147483647.4999", "1e3")],
    *[("insert into pn (id) values ($1)", N1, [v], [0], [], "code") for v in ("2147483647.5", "-2147483648.5")],
    ("insert into pn (id, s) values ($1, $2)", [23, 1700], ["10", "32767.5"], [0], [], "code"),
    ("insert into pn (id, b) values ($1, $2)", [23, 1700], ["11", "9223372036854775807.5"], [0], [], "code"),
    ("insert into pn (id, b, s) values ($1, $2, $3)", [23, 1700, 1700], ["12", "-9223372036854775808.4", "-32768.49"], [0], [], "same"),
    ("insert into pn (id, t) values ($1, $2)", [23, 1700], ["13", "001.50"], [0], [], "same"),
    ("insert into pn (id, b) values ($1, $2)", [1700, 1700], [nbin("14.5"), nbin("-0.5")], [1], [], "same"),
    ("insert into pn (id, f) values ($1, $2)", [23, 1700], ["15", "1"], [0], [], "code"),
    ("update pn set b = $1 where id = $2", [1700, 23], ["-7.5", "1"], [0], [], "same"),
    ("update pn set s = $1 where id = $2", [1700, 23], ["40000", "1"], [0], [], "code"),
    ("update pn set f = $1 where id = $2", [1700, 23], ["1", "1"], [0], [], "code"),
    ("update pn set b = b + $1 where id = $2", [1700, 23], ["0.5", "2"], [0], [], "same"),
    # a RETURNING, and an aggregate times a parameter, are answered when run; their statement's Describe is refused (describe-statement, engine-unsupported)
    ("update pn set s = $1 where id = $2 returning s, $1", [1700, 23], ["-0.5", "4"], [0], [], "run"),
    ("insert into pn (id, b) values ($1, $2) returning $2, b", [23, 1700], ["16", "15.5"], [0], [], "run"),
    ("select count(*) * $1, count(*) from pn", N1, ["1.5"], [0], [], "run"),
    *[("select count($1), count(*) from pn", N1, [v], [0], [], "run") for v in ("1.5", None)],
    ("select * from pn order by id", [], [], [0], [], "same"),
]
# refused by the engine, with their tags, where PostgreSQL answers (or raises an error the engine does not compute)
NUMERIC_REFUSED = [
    *[("select id from pn where id = $1", N1, [v], [0], "engine-unsupported") for v in ("NaN", "Infinity", "-Infinity", "abc", "", "1e1001")],
    ("select $1 / 2", N1, ["1"], [0], "engine-unsupported"),
    ("select $1 % 2", N1, ["5.5"], [0], "engine-unsupported"),
    ("select upper($1)", N1, ["1.5"], [0], "engine-unsupported"),
    ("select $1, $1 + 0.5", N1, ["1"], [0], "engine-unsupported"),
    ("select $1::numeric(5,2)", N1, ["1.234"], [0], "engine-unsupported"),
    ("select $1::json", N1, ["1"], [0], "engine-unsupported"),
    ("select $1 + now()", N1, ["1"], [0], "engine-unsupported"),
    ("select json_build_object('a', $1)", N1, ["1.5"], [0], "engine-unsupported"),
    ("select $1 from pn order by 1", N1, ["1"], [0], "engine-unsupported"),
    ("select distinct $1 from pn", N1, ["1"], [0], "engine-unsupported"),
    ("select distinct $1", N1, ["1"], [0], "engine-unsupported"),
    ("select id * $1, count(*) from pn group by id * $1", N1, ["1"], [0], "engine-unsupported"),
    ("select sum(id * $1), max($1) from pn", N1, ["1.5"], [0], "engine-unsupported"),
    ("select $1::integer", N1, ["2147483647.5"], [0], "engine-unsupported"),
    ("select x from (select id * $1 as x from pn) d", N1, ["2"], [0], "engine-unsupported"),
    ("select (select $1)", N1, ["2.5"], [0], "subquery"),
    ("select id from pn union select $1", N1, ["1"], [0], "cannot-lower"),
    ("select id * $1 from pn union all select 1", N1, ["1.5"], [0], "engine-unsupported"),
    ("select count(*) * $1 from pn order by 1", N1, ["1.5"], [0], "engine-unsupported"),
    ("select distinct count(*) * $1 from pn", N1, ["1.5"], [0], "engine-unsupported"),
    ("select id * $1, count(*) from pn group by 1", N1, ["1.5"], [0], "engine-unsupported"),
    ("select id from pn order by id limit $1", N1, ["9223372036854775808"], [0], "engine-unsupported"),
    # malformed binary values: NaN's sign, a digit of 10000, a short value
    *[("select id from pn where id = $1", N1, [v], [1], "binary-format")
      for v in (b"\x00\x01\x00\x00\xc0\x00\x00\x00", b"\x00\x01\x00\x00\x00\x00\x00\x00\x27\x10", b"\x00\x01\x00\x00\x00\x00\x00\x00\x00")],
]


def beside(eng, pg, cases, what):
    """Each case beside PostgreSQL (6ew, 6ex): (sql, oids, values, formats, result formats, judged). "same": every message (the parameters described, the
    columns, the rows, the tag); "run": the same, the statement not Described; "code": PostgreSQL's SQLSTATE, the engine's message its own;
    "error": PostgreSQL's SQLSTATE and message (6ey: its errors at Parse over a parameter of no type). Returns how many answered and how many raised."""
    counts = {"same": 0, "run": 0, "code": 0, "error": 0}
    for sql, oids, values, formats, rformats, judged in cases:
        values = [v.encode() if isinstance(v, str) else v for v in values]
        got = []
        for c in (eng, pg):
            c.last_params, c.strict = None, not rformats and c is eng
            msgs = [parse(b"", sql, oids)] + ([] if judged == "run" else [STMT]) + [message(b"B", bind(b"", values, formats)[5:-2] + struct.pack(">H", len(rformats))
                                                         + b"".join(struct.pack(">H", f) for f in rformats)), DESC, EXEC]
            a = run(c, msgs)
            got.append(a[0] if judged == "code" else a[:2] if judged == "error" else (a[0], a[2], a[3], a[4], a[5], c.last_params))
            if judged == "code":
                got.append(a[1])
        eng.strict = True
        if judged == "code":
            ok = got[0] == got[2] is not None and got[1] == "cancho-db: error " + got[0]
        elif judged == "error":
            ok = got[0] == got[1] and got[0][0] is not None
        else:
            ok = got[0] == got[1] and got[0][0] is None
        counts[judged] += 1
        check("%s %r %r, formats %r, results %r: as PostgreSQL 16's%s" % (what, sql[:70], values, formats, rformats, " SQLSTATE" if judged == "code" else " error" if judged == "error" else ""), ok, got)
    return counts["same"] + counts["run"], counts["code"] + counts["error"]


def refused(eng, cases, what):
    """Each case refused by the engine with its tag: (sql, oids, values, formats, tag)."""
    for sql, oids, values, formats, tag in cases:
        values = [v.encode() if isinstance(v, str) else v for v in values]
        a = run(eng, [parse(b"", sql, oids), bind(b"", values, formats), EXEC])
        check("%s %r %r: refused %s" % (what, sql[:70], values, tag), a[:2] == ("0A000", "cancho-db: refused " + tag), a[:2])


def numeric_beside(eng, pg):
    """6ew: numeric (1700) parameters beside PostgreSQL, by text and binary values, Described, with text and binary results; then what is refused."""
    for c in (eng, pg):
        c.query("create table pn (id integer primary key, b bigint, s smallint, t text, f boolean)")
        c.query("insert into pn values (1, 10, 2, 'x', true), (2, 20, 3, 'y', false), (3, null, null, null, null)")
        c.query("create table pm (k bigint primary key, pid integer)")
        c.query("create index pm_pid on pm (pid)")
        c.query("insert into pm values (10, 1), (20, 2), (30, 2)")
    same, code = beside(eng, pg, NUMERIC, "(6ew) numeric parameters")
    refused(eng, NUMERIC_REFUSED, "(6ew) numeric parameters")
    check("(6ew) the server is alive after them", eng.query("select count(*) from pn")[4] == pg.query("select count(*) from pn")[4])
    print("engine_drivers: numeric parameters (6ew), %d statements answered as PostgreSQL 16 answers them, %d raising its SQLSTATE, %d refused with their tags"
          % (same, code, len(NUMERIC_REFUSED)))

V1, V2, I4, I8, U1, U2 = [1043], [1043, 1043], [23], [20], [0], [0, 0]
# (6ex) coalesce, nullif, greatest, least and CASE over parameters as pgJDBC declares them: `varchar` (setString), `numeric` (setBigDecimal), `int4` and
# `int8` (setInt, setLong) and no type (stringtype=unspecified); judged as by `beside`. On the table `pc` (id, n integer, b bigint, d text, f boolean)
COMMON = [
    # varchar: the first argument or result with a type gives it (a CASE's ELSE first), `varchar` before `text` a `varchar`; NULLIF a `text`
    *[("select coalesce($1, 'z'), coalesce($1, d), coalesce(d, $1), greatest($1, d), least(d, $1) from pc order by id", V1, [v], [0], [], "same") for v in ("m", None)],
    ("select coalesce($1, $2), coalesce($2, $1)", [1043, 25], [None, "b"], [0], [], "same"),
    ("select coalesce($1, $2), greatest($1, $2, 'q')", V2, ["a", "b"], [0], [], "same"),
    ("select coalesce(coalesce(null, 'a'), $1), coalesce(greatest(null, null), $1), least($1, coalesce(null, null)), coalesce(null, $1)", V1, ["b"], [0], [],
     "same"),
    ('select case when id = 2 then d else $1 end from "nullif" order by id', V1, ["q"], [0], [], "same"),
    *[("select nullif($1, 'x'), nullif($1, d), nullif(d, $1) from pc order by id", V1, [v], [0], [], "same") for v in ("x", "y", "", None)],
    ("select case when id > 1 then $1 else 'q' end, case when id > 1 then $1 else d end, case when id > 1 then $1 end, case when id = 2 then d else $1 end "
     "from pc order by id", V1, ["a"], [0], [], "same"),
    ("select case when $1 = 'x' then null else $1 end, case d when $1 then 'yes' else 'no' end, case $1 when 'x' then 1 else 2 end from pc order by id", V1, ["x"],
     [0], [], "same"),
    ("select coalesce($1, d) as v, coalesce(coalesce($1, 'a'), d), coalesce($1::text, d), coalesce(nullif($1, ''), d) from pc order by id", V1, [""], [0], [], "same"),
    ("select upper(coalesce($1, d)), coalesce($1, d) || '!', length(greatest($1, d)) from pc order by id", V1, ["qq"], [0], [], "same"),
    ("select v from (select coalesce($1, d) as v, id from pc) s order by id", V1, ["m"], [0], [], "same"),
    ("select coalesce($1, d), count(*) from pc group by 1 order by 1", V1, [None], [0], [], "same"),
    ("select distinct coalesce($1, d) from pc order by 1", V1, [None], [0], [], "same"),
    ("select coalesce($1, d), coalesce($2, d) from pc order by id", V2, [b"\xc3\xb1", None], [1], [1], "same"),
    ("select id from pc where coalesce(d, $1) = 'x' or greatest($1, d) = 'zz' order by id", V1, ["x"], [0], [], "same"),
    ("select id from pc where nullif(d, $1) is null order by id", V1, ["z"], [0], [], "same"),
    ("select id, d from pc order by coalesce(d, $1), id", V1, ["m"], [0], [], "same"),
    ("select id from pc order by case when id = 1 then $1 else d end desc, id", V1, ["y"], [0], [], "same"),
    ("insert into pc (id, d) values ($1, coalesce($2, 'k'))", [23, 1043], ["10", None], [0], [], "same"),
    ("update pc set d = nullif($1, '') where id = $2", [1043, 23], ["", "10"], [0], [], "same"),
    ("update pc set d = case when id = 10 then $1 else d end where id >= $2", [1043, 23], ["w", "3"], [0], [], "same"),
    *[(sql, V1, ["1"], [0], [], "code") for sql in ("select coalesce($1, n) from pc", "select coalesce($1, true)", "select greatest($1, 1)",
                                                   "select case when id = 1 then $1 else 1 end from pc", "select case when id = 1 then 1 else $1 end from pc",
                                                   "select nullif($1, 1)", "select case n when $1 then 'a' else 'b' end from pc",
                                                   "insert into pc (id, n) values (11, coalesce($1, 'k'))")],
    ("select coalesce($1, $2)", [1043, 23], ["a", "1"], [0], [], "code"),
    # numeric: integers among `numeric`s are `numeric`s; NULLIF of an integer compared with one is one
    *[("select coalesce($1, 0), coalesce($1, n), coalesce(n, $1), greatest($1, n), least($1, b), nullif(n, $1), nullif($1, 10) from pc order by id", N1, [v], [0],
       [], "same") for v in ("10", "1.50", "-0.5", None)],
    ("select coalesce($1, $2), coalesce($2, $1), greatest($1, $2), least($2, $1)", [23, 1700], ["3", "2.50"], [0], [], "same"),
    ("select coalesce($1, $2), greatest($1, $2, 2), least($1, $2)", [1700, 20], [None, "-2"], [0], [], "same"),
    ("select case when id = 1 then $1 when id = 2 then b else n end, case when id = 1 then n else $1 end from pc order by id", N1, ["0.5"], [0], [], "same"),
    ("select case when id = 1 then null end, case when n = $1 then id else b end from pc order by id", N1, ["10"], [0], [], "same"),
    ("select coalesce($1, b) * 2, coalesce($1, n) + 1, -greatest($1, n), nullif(n, $1) - 1 from pc order by id", N1, ["1.5"], [0], [], "same"),
    ("select coalesce(n, $1)::integer, coalesce(n, $1)::text, nullif(n, $1)::text, coalesce($1, n) || 'x' from pc order by id", N1, ["1.5"], [0], [], "same"),
    ("select id from pc where greatest($1, n) > 15 or coalesce(b, $1) < 0 order by id", N1, ["12.5"], [0], [], "same"),
    ("select id from pc where nullif(n, $1) is null and least(b, $1) < 150 order by id", N1, ["10.0"], [0], [], "same"),
    ("select id from pc where id in (coalesce($1, 1), 3) order by id", N1, [None], [0], [], "same"),
    ("select coalesce($1, n), nullif(n, $1), greatest($1, b) from pc order by id", N1, [nbin("10.50")], [1], [1], "same"),
    ("insert into pc (id, n, b) values ($1, coalesce($2, 0), greatest($2, 7))", [23, 1700], ["12", "4.5"], [0], [], "same"),
    ("update pc set n = greatest($1, n), b = coalesce($2, b) where id = $3", [1700, 1700, 23], ["11.5", None, "1"], [0], [], "same"),
    ("insert into pc (id, n) values (13, coalesce($1, 0))", N1, ["2147483647.5"], [0], [], "code"),
    *[(sql, N1, ["1"], [0], [], "code") for sql in ("select coalesce(d, $1) from pc", "select greatest($1, d) from pc", "select coalesce($1, now())",
                                                   "select case when id = 1 then $1 else d end from pc", "select case when id = 1 then $1 else f end from pc")],
    # int4 and int8: as integers are
    ("select coalesce($1, n), greatest($1, n, 3), least($1, b), nullif(n, $1), coalesce(b, $1) from pc order by id", I4, ["10"], [0], [], "same"),
    ("select case when id = 1 then $1 else n end, nullif(n, $1), coalesce(n, $1) from pc order by id", I8, ["30"], [0], [], "same"),
    ("select coalesce($1, d) from pc", I4, ["1"], [0], [], "code"),
    # no type: described as PostgreSQL infers it (6ey), and a simple CASE's operand of no type made a text before it compares; PostgreSQL's errors at Parse
    # where it cannot type one (42P18) or types it twice (42P08), its message too
    ("select coalesce($1, 'z'), coalesce($2, $3), nullif($4, 'x'), greatest($5, $6)", [0] * 6, ["x", None, "y", "x", "a", "b"], [0], [], "same"),
    *[("select coalesce($1, n), coalesce(n, $2), greatest($3, b), nullif($4, n), nullif(n, $5), case when id = 1 then $6 else n end from pc order by id", [0] * 6,
       [v] * 6, [0], [], "same") for v in ("10", None)],
    ("select nullif($1, $2)", [0, 23], ["5", "6"], [0], [], "same"),
    ("select coalesce($1, $2), greatest($3, $4)", [0, 1043, 0, 1043], ["x", None, None, "y"], [0], [], "same"),
    ("select id from pc where coalesce(n, $1) > 15 order by id", U1, ["20"], [0], [], "same"),
    ("update pc set n = coalesce($1, n) where id = 2", U1, ["33"], [0], [], "same"),
    ("select case $1 when 'x' then 1 else 2 end, case $2 when d then 1 else 2 end from pc order by id", U2, ["x", "x"], [0], [], "same"),
    ("select nullif('a', d), nullif(null, n), nullif('5', n) from pc order by id", [], [], [0], [], "same"),
    ("select case $1 when n then 1 else 2 end from pc", U1, ["1"], [0], [], "code"),
    *[(sql, [], [], [0], [], "code") for sql in ("select case '1' when 1 then 'a' end", "select case null when 1 then 'a' else 'b' end")],
    ("select $1 is null", U1, ["a"], [0], [], "error"),
    ("select coalesce($1, n), nullif(n, $1) from pc order by id", U1, ["10"], [0], [], "same"),
    ("select $1, coalesce($1, n) from pc", U1, ["10"], [0], [], "error"),
    ("select * from pc order by id", [], [], [0], [], "same"),
]
# refused by the engine, with their tags, where PostgreSQL answers (or raises an error the engine does not compute)
COMMON_REFUSED = [
    ("select id from pc order by coalesce($1, n), id", N1, ["15"], [0], "engine-unsupported"),
    ("select distinct greatest($1, n) from pc", N1, ["15"], [0], "engine-unsupported"),
    ("select coalesce($1, 'z')", I4, ["5"], [0], "engine-unsupported"),
    ("select coalesce($1, 'z')", N1, ["5"], [0], "engine-unsupported"),
    ("select nullif('q', n) from pc", [], [], [0], "engine-unsupported"),
    ("select coalesce($1, d) from pc union all select d from pc", V1, ["m"], [0], "engine-unsupported"),
    ("select (select coalesce($1, d) from pc where id = 1)", V1, ["m"], [0], "subquery"),
    ("select coalesce($1, d)::varchar from pc", V1, ["m"], [0], "engine-unsupported"),
]


def common_beside(eng, pg):
    """6ex: coalesce, nullif, greatest, least and CASE over parameters beside PostgreSQL; then what is refused."""
    for c in (eng, pg):
        c.query("create table pc (id integer primary key, n integer, b bigint, d text, f boolean)")
        c.query("insert into pc values (1, 10, 100, 'x', true), (2, null, 200, null, false), (3, 30, null, 'z', null)")
        # (a table whose name is the cast the lowering writes a NULLIF's null under: its column is no NULLIF's null)
        c.query('create table "nullif" (id integer primary key, d text)')
        c.query("insert into \"nullif\" values (1, 'x'), (2, 'y')")
    same, code = beside(eng, pg, COMMON, "(6ex) parameters in coalesce, nullif, greatest, least, CASE")
    refused(eng, COMMON_REFUSED, "(6ex) parameters in coalesce, nullif, greatest, least, CASE")
    check("(6ex) the server is alive after them", eng.query("select * from pc order by id")[4] == pg.query("select * from pc order by id")[4])
    print("engine_drivers: coalesce, nullif, greatest, least and CASE over parameters (6ex), %d statements answered as PostgreSQL 16 answers them, %d raising its "
          "SQLSTATE, %d refused with their tags" % (same, code, len(COMMON_REFUSED)))


# (6ey) parameters of no type (pgJDBC's stringtype=unspecified, setNull, asyncpg): each described as PostgreSQL 16 infers it, its value read as that type,
# PostgreSQL's error where it cannot type one. On the table `pu` (id, n integer, b bigint, s smallint, d text, f boolean, ts timestamp, tz timestamptz)
U3 = [0, 0, 0]
UNTYPED = [
    ("select $1", U1, ["a"], [0], [], "same"),
    ("select $1, $2 from pu order by id", U2, ["a", None], [0], [], "same"),
    *[("select id from pu where %s order by id" % w, U1, [v], [0], [], "same") for w, v in (
        ("id = $1", "2"), ("$1 = id", "2"), ("b = $1", "200"), ("s = $1", "3"), ("d = $1", "x"), ("f = $1", "t"), ("ts = $1", "2020-01-01"),
        ("tz = $1", "2020-01-01 00:00+00"), ("d like $1", "x%"), ("id <> $1", " 1 "), ("n >= $1", "+11"), ("id in ($1, 3)", "1"), ("$1 in (1, 2)", "1"),
        ("n in ($1, b)", "10"), ("n = $1 or $1 is null", None), ("$1::int is null or n = $1", "10"), ("$1 between 1 and n", "5"), ("f = $1 and $1", "true"),
        ("upper(d) = upper($1)", "X"), ("length($1) = id", "ab"), ("$1 || d = 'ax'", "a"))],
    ("select id from pu where id = $1", U1, [binary(23, 2)], [1], [1], "same"),
    ("select id from pu where b = $1", U1, [binary(20, 200)], [1], [1], "same"),
    ("select id from pu where f = $1 order by id", U1, [binary(16, False)], [1], [1], "same"),
    ("select $1 + 1, n + $1, b * $1, n % $1, s - $1 from pu order by id", U1, ["3"], [0], [], "same"),
    ("select coalesce($1, n), greatest($1, n, b), case when $2 then $1 end, not $2 from pu order by id", U2, ["7", "f"], [0], [], "same"),
    ("select $1::int, $2::bigint, cast($3 as smallint)", U3, ["1", "2", "3"], [0], [], "same"),
    ("select $1::text, $1", U1, ["a"], [0], [], "same"),
    ("select n, $1 from pu group by n order by n", U1, ["a"], [0], [], "same"),
    ("select id from pu order by id limit $1 offset $2", U2, ["2", "1"], [0], [], "same"),
    ("select $1::int from (select 1) x", U1, ["4"], [0], [], "same"),
    # (a client's cast next to its parameter in a statement the server does not follow: typed by it, the item named `int4`)
    ("select $1::int from pu where id in (select id from pu where n = $1::int)", U1, ["10"], [0], [], "same"),
    ("select id from pu where n = $1::int union select id from pu where b = $2::bigint order by id", U2, ["10", "200"], [0], [], "same"),
    ("insert into pu (id, n, d) values ($1, $2, $3)", U3, ["10", "11", "k"], [0], [], "same"),
    ("insert into pu values ($1, $2, $3, $4, $5, $6, $7, $8)", [0] * 8, ["11", "1", "2", "3", "q", "yes", "2021-02-03 04:05:06", None], [0], [], "same"),
    ("insert into pu (id, n) values ($1, $1)", U1, ["12"], [0], [], "same"),
    ("update pu set d = $1, b = $2 where id = $3", U3, ["w", "7", "10"], [0], [], "same"),
    ("update pu set d = $1 where n = $1", U1, ["11"], [0], [], "same"),
    ("delete from pu where id = $1", U1, ["12"], [0], [], "same"),
    # binary result formats for a statement that answers no rows, as asyncpg binds every statement (6ey)
    ("insert into pu (id, n) values ($1, $2)", U2, [binary(23, 13), binary(23, 1)], [1], [1], "same"),
    ("delete from pu where id = $1", U1, [binary(23, 13)], [1], [1], "same"),
    # PostgreSQL's errors at Parse: no type (42P18), two types or one left unknown (42P08)
    *[(sql, U2 if "$2" in sql else U1, ["1", "1"] if "$2" in sql else ["1"], [0], [], "error") for sql in (
        "select $1 is not null", "select $2::int", "select $1 from pu where n = $1", "select id from pu where $1 is null or n = $1",
        "select $1 from pu limit $1", "update pu set n = $1, b = $1", "insert into pu (id, d) values ($1, $1)", "select $1 is null, $1 = 1")],
    # PostgreSQL's errors at Bind: a value its type does not read (22P02) or out of its range (22003)
    *[("select id from pu where %s = $1" % c, U1, [v], [0], [], "error") for c, v in (
        ("id", "x"), ("id", "1.5"), ("id", "2147483648"), ("s", "40000"), ("b", "9223372036854775808"), ("f", "maybe"), ("id", ""), ("id", "1__0"))],
]
# a parameter of no type that the engine does not type (a statement in parts, an operator over it alone, a type it does not name): its Describe refused
UNTYPED_DESCRIBE = [
    "select $1 from (select 1) x",
    "select -$1",
    "select $1::timestamp with time zone",
    "select $1::int[]",
    # (one PostgreSQL's Parse raises 42883 for, lower(integer), before it would find the parameter of no type: neither error is the engine's to say)
    "select id from pu where lower(n) = 'a' or $1 is null",
]
# refused by the engine where PostgreSQL reads the value
UNTYPED_REFUSED = [
    ("select id from pu where id = $1", U1, ["0x1f"], [0], "engine-unsupported"),
    ("select id from pu where ts = $1", U1, ["garbage"], [0], "engine-unsupported"),
    # (a timestamp before an integer: the Bind reads no value past one of a type it is not followed in, as PostgreSQL may raise that one's error first)
    ("select id from pu where ts = $1 and id = $2", U2, ["garbage", "x"], [0], "engine-unsupported"),
]


# (6ez) parameters of no type in subqueries, derived tables and the SELECTs of a UNION, and beside aggregates, GROUP BY, HAVING and DISTINCT: each described as
# PostgreSQL 16 infers it, its value read as that type at the Bind, PostgreSQL's error at the Parse where it raises one. On `pu` (6ey's) and `pw` (k, pid integer, w text)
U1B = [binary(20, 2)]
PARTS = [
    # a scalar subquery, an IN's, a NOT IN's, an EXISTS's and a NOT EXISTS's, correlated or not; a subquery's item left of no type is a `text`
    ("select (select max(n) from pu where id > $1)", U1, ["2"], [0], [], "same"),
    ("select id, (select w from pw where k = $1) from pu order by id", U1, ["2"], [0], [], "same"),
    ("select id from pu where n = (select max(n) from pu where id > $1)", U1, ["1"], [0], [], "same"),
    ("select id from pu where $1 = (select max(n) from pu) order by id", U1, ["30"], [0], [], "same"),
    ("select id from pu where $1 = (select max(w) from pw) order by id", U1, ["c"], [0], [], "same"),
    ("select $1 from pu union select $2 from pw order by 1", U2, ["a", "b"], [0], [], "same"),
    ("select id from pu where d = (select $1)", U1, ["x"], [0], [], "same"),
    ("select id from pu where id in (select pid from pw where w = $1) order by id", U1, ["a"], [0], [], "same"),
    ("select id from pu where id not in (select pid from pw where w <> $1) order by id", U1, ["a"], [0], [], "same"),
    ("select id from pu where n > $1 and id in (select pid from pw where w = $2) order by id", U2, ["2", "b"], [0], [], "same"),
    ("select id from pu where id in (select pid from pw where w = $1 union select 3) order by id", U1, ["a"], [0], [], "same"),
    ("select count(*) from pu where $1::bigint in (select id from pu union select k from pw)", U1, ["2"], [0], [], "same"),
    ("select id from pu where exists (select 1 from pu where d = $1) order by id", U1, ["x"], [0], [], "same"),
    ("select id from pu p1 where exists (select 1 from pu p2 where p2.id = p1.id + $1) order by id", U1, ["1"], [0], [], "same"),
    ("select id from pu where not exists (select 1 from pw where pw.pid = pu.id and pw.w = $1) order by id", U1, ["a"], [0], [], "same"),
    ("select id from pu where exists (select 1 from pw where pid = id and w = $1) order by id", U1, ["b"], [0], [], "same"),
    ("select id from pu where n > $1 or exists (select 1 from pw where pw.pid = pu.id and w = $2) order by id", U2, ["1", "a"], [0], [], "same"),
    ("select id from pu where n > $1 and exists (select 1 from pw where pw.pid = pu.id) order by id", U1, ["5"], [0], [], "same"),
    ("select id from pu where (select count(*) from pw where pw.pid = pu.id) < $1 order by id", U1, ["2"], [0], [], "same"),
    ("select count(*) from pu where id in (select k from pw where pid = $1)", U1, ["1"], [0], [], "same"),
    ("select id from pu where id in (select k from pw where pid = $1) order by id", U1, [binary(23, 1)], [1], [1], "same"),
    # a derived table's parameter, and the SELECTs of a UNION typed together from the left (a LIMIT of the UNION a bigint)
    ("select x from (select id * $1 as x from pu) d order by x", U1, ["5"], [0], [], "same"),
    ("select count(*) from (select id from pu where n > $1) d", U1, ["1"], [0], [], "same"),
    ("select id from pu union select $1 order by 1", U1, ["5"], [0], [], "same"),
    ("select id, d from pu union select $1, 'q' order by 1", U1, ["5"], [0], [], "same"),
    ("select $1, d from pu union select id, 'q' from pu order by 1, 2", U1, ["5"], [0], [], "same"),
    ("select n from pu union select b from pu union select $1 order by 1", U1, ["5"], [0], [], "same"),
    ("select d from pu union select $1 order by 1", U1, ["q"], [0], [], "same"),
    ("select id from pu where d = $1 union select k from pw order by 1", U1, ["x"], [0], [], "same"),
    ("select $1 from pu union select w from pw order by 1", U1, ["x"], [0], [], "same"),
    ("select id from pu union all select k from pw where k > $1 order by 1", U1, ["1"], [0], [], "same"),
    # (a UNION's LIMIT and OFFSET `bigint`s, described, not written: the engine's UNION takes no cast there, so its values are not read at the Bind)
    ("select id from pu union select k from pw order by 1 limit $1", U1, ["2"], [0], [], "same"),
    ("select id from pu where d = $1 union all select k from pw order by 1 limit $2 offset $3", U3, ["a", "2", "1"], [0], [], "same"),
    # beside aggregates, GROUP BY, HAVING and DISTINCT: typed, cast and read at the Bind
    ("select count(*) > $1, sum(n) + $2 from pu", U2, ["1", "5"], [0], [], "same"),
    ("select count(*) + $1 from pu", U1, [None], [0], [], "same"),
    ("select count(*) > $1 from pu", U1, U1B, [1], [1], "same"),
    ("select n, count(*) from pu group by n having count(*) > $1 order by n", U1, ["1"], [0], [], "same"),
    ("select n, count(*) from pu group by n having sum(n) > $1 order by n", U1, ["5"], [0], [], "same"),
    ("select n, count(*) from pu group by n order by n limit $1", U1, ["5"], [0], [], "same"),
    ("select n, count(*) from pu where id > $1 group by n order by n", U1, ["1"], [0], [], "same"),
    ("select n + $1, count(*) from pu group by n order by 1", U1, ["5"], [0], [], "same"),
    ("select n, count(*) from pu group by 1 having count(*) < $1 order by 1", U1, ["5"], [0], [], "same"),
    ("select count(distinct n) + $1, max(n) - $2, min(d) || $2 from pu", U2, ["5", "1"], [0], [], "same"),
    ("select max(d) = $1 from pu", U1, ["z"], [0], [], "same"),
    ("select distinct n, $1 from pu order by 1", U1, ["5"], [0], [], "same"),
    ("select n from pu where id > $1 group by 1 order by 1", U1, ["1"], [0], [], "same"),
    ("select id, count(*) from pu group by id having $1 = 'x' order by id", U1, ["x"], [0], [], "same"),
    ("select id, (select count(*) from pw where pw.pid = pu.id) + $1 from pu order by id", U1, ["5"], [0], [], "same"),
    # PostgreSQL's errors: at the Parse (42P18) and at the Bind (22P02) in a subquery and beside an aggregate
    ("select (select $1 is null)", U1, ["1"], [0], [], "error"),
    ("select id from pu where exists (select 1 from pw where $1 is null)", U1, ["1"], [0], [], "error"),
    ("select (select max(n) from pu where id > $1)", U1, ["x"], [0], [], "error"),
    ("select count(*) > $1 from pu", U1, ["x"], [0], [], "error"),
    ("select sum(n) > $1 from pu", U1, ["1.5"], [0], [], "error"),
    ("select id from pu union select $1 from pw order by 1", U1, ["1.5"], [0], [], "error"),
    # PostgreSQL's errors at the Parse that the engine raises as it runs, with its own message (6ey 3): its SQLSTATE
    *[(sql, U1, ["1"], [0], [], "code") for sql in ("select id from pu where id = (select $1)", "select min(d) || $1, max(b) - $1 from pu")],
    # (a grouping PostgreSQL's Parse refuses, 42803: in doubt, its value not read at the Bind, the engine's 42803 as it runs)
    ("select n, count(*) from pu where id > $1", U1, ["x"], [0], [], "code"),
    ("select n from pu where id > $1 group by d", U1, ["x"], [0], [], "code"),
    # (a grouping PostgreSQL takes, a key the number of an item: its value read at the Bind)
    ("select n from pu where id > $1 group by 1 order by 1", U1, ["x"], [0], [], "error"),
    # a WITH's query (the engine does not describe a WITH: run without a Describe)
    ("with c as (select id from pu where n > $1) select id from c order by id", U1, ["5"], [0], [], "run"),
    # writes
    ("update pu set n = (select max(n) from pu where id > $1) where id = 2", U1, ["2"], [0], [], "same"),
    ("insert into pw values (9, (select max(id) from pu), $1)", U1, ["z"], [0], [], "same"),
    ("delete from pw where pid in (select id from pu where id = $1)", U1, ["3"], [0], [], "same"),
    ("update pu set n = $1 where id = (select max(id) from pu)", U1, ["31"], [0], [], "same"),
    ("select * from pw order by k", [], [], [0], [], "same"),
]
# typed now, and refused by the engine as it runs, with the tag a declared type has (PostgreSQL answers, or raises 42883, 42P10)
PARTS_REFUSED = [
    ("select (select $1)", U1, ["5"], [0], "subquery"),
    ("select $1 union select id from pu", U1, ["5"], [0], "cannot-lower"),
    ("select id from pu union select $1 limit $2", U2, ["5", "2"], [0], "engine-unsupported"),
    ("select id from pu union select k from pw order by 1 limit $1", U1, ["x"], [0], "engine-unsupported"),
    ("select id from pu where n in (select $1)", U1, ["5"], [0], "engine-unsupported"),
    ("select n, count(*) from pu group by id having n > $1", U1, ["5"], [0], "engine-unsupported"),
    ("select distinct n + $1 from pu order by n", U1, ["5"], [0], "engine-unsupported"),
    ("select n from pu where id > $1 group by d", U1, ["x"], [0], "engine-unsupported"),     # a grouping in doubt not Described: PostgreSQL's 42803
    ("select sum(b) + $1 from pu", U1, ["5"], [0], "engine-unsupported"),
]
# not followed: a parameter of a statement whose FROM is a derived table or a WITH's query, one in two parts, a correlated subquery whose statement joins, ANY,
# INTERSECT: its Describe refused untyped-parameter
# typed, and refused by the engine as it runs: the parameters a Describe gives before its refusal are PostgreSQL's
PARTS_TYPED = ["select (select $1)", "select $1 union select id from pu"]
PARTS_DESCRIBE = [
    "select x from (select id as x from pu) d where x > $1",
    "select id from pu where n = $1 or id in (select id from pu where b = $1)",
    "select pu.id from pu join pu q on q.id = pu.id where exists (select 1 from pu r where r.n = pu.n and r.d = $1)",
    "select id from pu where n > any (select n from pu where d = $1)",
    "select id from pu intersect select $1",
]


def parts_beside(eng, pg):
    """6ez: parameters of no type in the parts of a statement and beside aggregates, beside PostgreSQL; then what is refused, and the Describes refused."""
    for c in (eng, pg):
        c.query("create table pw (k integer primary key, pid integer, w text)")
        c.query("insert into pw values (1, 1, 'a'), (2, 1, 'b'), (3, 3, 'c')")
    same, code = beside(eng, pg, PARTS, "(6ez) parameters of no type in parts")
    for sql in PARTS_DESCRIBE:
        a = run(eng, [parse(b"", sql, [0] * max(int(x) for x in re.findall(r"\$(\d+)", sql))), STMT])
        check("(6ez) parameters of no type: the Describe of %r refused untyped-parameter" % sql, a[:2] == ("0A000", "cancho-db: refused untyped-parameter"), a[:2])
    refused(eng, PARTS_REFUSED, "(6ez) parameters of no type in parts")
    for sql in PARTS_TYPED:
        got = []
        for c in (eng, pg):
            c.last_params = None
            run(c, [parse(b"", sql, [0]), STMT])
            got.append(c.last_params)
        check("(6ez) the parameters of %r described as PostgreSQL's" % sql, got[0] == got[1] is not None, got)
    check("(6ez) the server is alive after them", eng.query("select * from pu order by id")[4] == pg.query("select * from pu order by id")[4])
    print("engine_drivers: parameters of no type in subqueries, derived tables, UNIONs and beside aggregates (6ez), %d statements answered as PostgreSQL 16 "
          "answers them, %d raising its SQLSTATE, %d refused with their tags, %d refused as they run described as PostgreSQL describes them, %d Describes refused "
          "untyped-parameter" % (same, code, len(PARTS_REFUSED), len(PARTS_TYPED), len(PARTS_DESCRIBE)))


def untyped_beside(eng, pg):
    """6ey: parameters of no type beside PostgreSQL; then the Describes refused untyped-parameter and the values refused."""
    for c in (eng, pg):
        c.query("create table pu (id integer primary key, n integer, b bigint, s smallint, d text, f boolean, ts timestamp, tz timestamptz)")
        c.query("insert into pu values (1, 10, 100, 1, 'x', true, '2020-01-01', '2020-01-01 00:00+00'), (2, null, 200, 2, null, false, null, null), "
                "(3, 30, null, 3, 'z', null, null, null)")
    same, code = beside(eng, pg, UNTYPED, "(6ey) parameters of no type")
    for sql in UNTYPED_DESCRIBE:
        a = run(eng, [parse(b"", sql, [0] * sql.count("$")), STMT])
        check("(6ey) parameters of no type: the Describe of %r refused untyped-parameter" % sql, a[:2] == ("0A000", "cancho-db: refused untyped-parameter"), a[:2])
    refused(eng, UNTYPED_REFUSED, "(6ey) parameters of no type")
    # (a client's cast after a blank, in a statement the server does not follow: its parameter described as the client's cast types it (6et 3), as
    # PostgreSQL describes it; the columns are not, the statement refused as it runs (6dp 8))
    sql = "select $1 ::integer, n from pu where n in (select n from pu where id = $1)"
    got = []
    for c in (eng, pg):
        c.last_params = None
        run(c, [parse(b"", sql, [0]), STMT])
        got.append(c.last_params)
    check("(6ey) parameters of no type: the parameters of %r described as PostgreSQL's" % sql, got[0] == got[1] == [23], got)
    check("(6ey) the server is alive after them", eng.query("select * from pu order by id")[4] == pg.query("select * from pu order by id")[4])
    print("engine_drivers: parameters of no type (6ey), %d statements answered as PostgreSQL 16 answers them, %d raising its SQLSTATE and message, %d "
          "Describes refused untyped-parameter, %d values refused with their tags" % (same, code, len(UNTYPED_DESCRIBE), len(UNTYPED_REFUSED)))


def described(eng, pg):
    """A Describe of a statement (6da), beside PostgreSQL: the columns of what reads, NoData for what does not answer rows, and nothing run."""
    for c in (eng, pg):
        c.query("create table tr (k integer primary key, w text)")
        c.query("insert into tr values (1, 'one'), (4, 'four')")
        c.query("create sequence dz1")
        c.query("create sequence dz2 maxvalue 2")
        c.query("select nextval('dz2')")
        c.query("select nextval('dz2')")
    before = [c.query("select * from tp order by k")[4] for c in (eng, pg)]
    cases = [
        ("select k, t, ts from tp where k = $1", []),
        ("select k, i2 + 1 as up, b, null::integer as nothing, cast(i8 as text) from tp", []),
        ("select a.k, b.w from tp a join tr b on a.k = b.k where a.k > $1 and b.w <> $2", []),
        ("select count(*), max(t) from tp where k < $1::integer", []),
        ("select t from tp where k = $1", [23]),
        ("insert into tp (k) values ($1)", []),
        ("update tp set t = $1 where k = $2", []),
        ("delete from tp where k = $1", []),
        ("create table tq (k integer primary key)", []),
        ("begin", []),
        # a SELECT that draws (6dn 7): described, and nothing drawn
        ("select nextval('dz1')", []),
        ("select nextval('dz1'), $1::int as a, nextval('dz1')::text, (nextval('dz1')), nextval('dz1') - 1", []),
        ("select nextval('dz2')", []),
    ]
    for sql, oids in cases:
        got = []
        for c in (eng, pg):
            a = run(c, [parse(b"", sql, oids), STMT])
            got.append((a[0], a[2], a[3], a[6]))
        check("a Describe of the statement %r: its columns, or NoData, as PostgreSQL's" % sql[:60], got[0] == got[1], got)
    # by name
    got = []
    for c in (eng, pg):
        run(c, [parse(b"named_d", "select k as key from tp where t = $1", [])])
        a = run(c, [message(b"D", b"Snamed_d\0")])
        got.append((a[2], a[3], a[6]))
    check("a Describe of a statement by name, as PostgreSQL's", got[0] == got[1], got)
    missing = run(eng, [message(b"D", b"Snope\0")])
    check("a Describe of a statement that is not there is 26000", missing[0] == "26000", missing[:2])
    # the parameters' types: a cast's, a declaration's, else text
    params = run(eng, [parse(b"", "select k from tp where k = $1::bigint and t = $2 and b = $3", [0, 0, 16]), STMT])
    raw = [x for x in params[6:7]]
    check("the parameters are described by their cast or declaration, else as text", eng.last_params == [20, 25, 16], (eng.last_params, raw))
    after = [c.query("select * from tp order by k")[4] for c in (eng, pg)]
    check("nothing described was run: the rows are as they were", before == after and before[0] == before[1], (before, after))
    drawn = [c.query("select nextval('dz1')")[4] + c.query("select nextval('dz1')")[4] for c in (eng, pg)]
    check("nothing described was drawn: the sequence gives its first value, then the next", drawn == [[[b"1"], [b"2"]], [[b"1"], [b"2"]]], drawn)
    # as a driver sends it: the Describe draws nothing and the Execute after it draws (the quiet run ends with the Describe)
    drawn = [run(c, [parse(b"", "select nextval('dz1')", []), STMT, bind(b"", [], []), EXEC])[4] + c.query("select nextval('dz1')")[4] for c in (eng, pg)]
    check("a draw described and run in one Sync draws once, as PostgreSQL's", drawn == [[[b"3"], [b"4"]], [[b"3"], [b"4"]]], drawn)
    for sql in ("insert into tp (k) values ($1) returning k", "select setval('dz1', 5)", "select pg_advisory_unlock_all()", "select pg_advisory_lock($1)",
                "select k from tp where k = $65", "values (1, 2)", "show work_mem"):
        a = run(eng, [parse(b"", sql, []), STMT])
        check("a Describe of %r is refused describe-statement" % sql, a[:2] == ("0A000", "cancho-db: refused describe-statement"), a[:2])
    # in a failed transaction, as PostgreSQL: 25P02
    got = []
    for c in (eng, pg):
        c.query("begin")
        c.query("select k from nope")
        a = run(c, [parse(b"", "select k from tp", []), STMT])
        got.append(a[0])
        c.query("rollback")
    check("a Describe of a statement that reads, in a failed transaction, is 25P02 as PostgreSQL's", got == ["25P02", "25P02"], got)
    run(eng, [parse(b"", "select 1", [])])


DRIVERS = r'''
import sys, asyncio
port = int(sys.argv[1])
def say(name, f):
    try:
        print(name + "|ok " + repr(f()))
    except Exception as e:
        print(name + "|error " + str(e).splitlines()[0])
def psycopg3():
    import psycopg
    c = psycopg.connect(host="127.0.0.1", port=port, user="u", dbname="main", password="x", sslmode="disable")
    cur = c.cursor()
    cur.execute("create table p3 (k bigint primary key, v text, n integer)"); c.commit()
    cur.execute("insert into p3 values (%s, %s, %s)", (1, "a", -5)); c.commit()
    cur.executemany("insert into p3 values (%s, %s, %s)", [(2, "b", 7), (3, "it's", None), (4000000000, "", 2147483647)]); c.commit()
    cur.execute("insert into p3 values (%s, %s, %s)", (5, "gone", 0)); c.rollback()
    cur.execute("select k, v, n from p3 where k >= %s order by k", (2,)); r = cur.fetchall()
    cur.execute("select count(*) from p3"); r.append(cur.fetchone()); c.close(); return r
def psycopg2_():
    import psycopg2
    c = psycopg2.connect(host="127.0.0.1", port=port, user="u", dbname="main", password="x", sslmode="disable")
    cur = c.cursor()
    cur.execute("create table p2 (k bigint primary key, v text, n integer)"); c.commit()
    cur.execute("insert into p2 values (%s, %s, %s)", (1, "a", -5)); c.commit()
    cur.executemany("insert into p2 values (%s, %s, %s)", [(2, "b", 7), (3, "it's", None), (4000000000, "", 2147483647)]); c.commit()
    cur.execute("insert into p2 values (%s, %s, %s)", (5, "gone", 0)); c.rollback()
    cur.execute("select k, v, n from p2 where k >= %s order by k", (2,)); r = cur.fetchall()
    cur.execute("select count(*) from p2"); r.append(cur.fetchone()); c.close(); return r
def pg8000_():
    import pg8000.native
    c = pg8000.native.Connection("u", host="127.0.0.1", port=port, database="main", password="x")
    c.run("create table p8 (k bigint primary key, v text, n integer)")
    c.run("insert into p8 values (:k, :v, :n)", k=1, v="a", n=-5)
    for k, v, n in [(2, "b", 7), (3, "it's", None), (4000000000, "", 2147483647)]:
        c.run("insert into p8 values (:k, :v, :n)", k=k, v=v, n=n)
    c.run("begin")
    c.run("insert into p8 values (:k, :v, :n)", k=5, v="gone", n=0)
    c.run("rollback")
    r = [tuple(x) for x in c.run("select k, v, n from p8 where k >= :k order by k", k=2)]
    r.append(tuple(c.run("select count(*) from p8")[0]))
    c.close()
    return r
def asyncpg_():
    import asyncpg
    async def go():
        c = await asyncpg.connect(host="127.0.0.1", port=port, user="u", database="main", password="x", ssl=False)
        await c.execute("create table pa (k bigint primary key, v text, n integer)")
        await c.execute("insert into pa values ($1, $2, $3)", 1, "a", -5)
        for k, v, n in [(2, "b", 7), (3, "it's", None), (4000000000, "", 2147483647)]:
            await c.execute("insert into pa values ($1, $2, $3)", k, v, n)
        try:
            async with c.transaction():
                await c.execute("insert into pa values ($1, $2, $3)", 5, "gone", 0)
                raise KeyError("rolled back")
        except KeyError:
            pass
        r = [tuple(x) for x in await c.fetch("select k, v, n from pa where k >= $1 order by k", 2)]
        r.append(tuple((await c.fetch("select count(*) from pa"))[0]))
        await c.close()
        return r
    return asyncio.run(go())
say("psycopg 3", psycopg3); say("psycopg2", psycopg2_); say("pg8000", pg8000_); say("asyncpg", asyncpg_)
'''


def drivers(d):
    py = os.path.join(ROOT, "build", "venv", "bin", "python")
    if not os.path.exists(py):
        check("the drivers are installed (scripts/drivers_setup.sh)", False, py)
        return
    srv = Server(os.path.join(d, "drivers.db"))
    script = os.path.join(d, "drivers_run.py")
    with open(script, "w") as f:
        f.write(DRIVERS)
    out = subprocess.run([py, script, str(srv.port)], capture_output=True, text=True, timeout=120)
    lines = dict(line.split("|", 1) for line in out.stdout.splitlines() if "|" in line)
    want = "ok [(2, 'b', 7), (3, \"it's\", None), (4000000000, '', 2147483647), (4,)]"
    check("psycopg 3 against the engine alone: parameters, executemany, a commit and a rollback", lines.get("psycopg 3") == want, (lines.get("psycopg 3"), out.stderr[-300:]))
    check("psycopg2 against the engine alone, the same rows", lines.get("psycopg2") == want, lines.get("psycopg2"))
    check("pg8000 against the engine alone (6da), the same rows", lines.get("pg8000") == want, lines.get("pg8000"))
    check("asyncpg against the engine alone (6ey: it reads the parameters' types PostgreSQL infers), the same rows", lines.get("asyncpg") == want, lines.get("asyncpg"))
    check("the server is alive after the drivers", srv.alive())
    srv.stop()


def main():
    with tempfile.TemporaryDirectory() as d:
        wire_beside(d)
        drivers(d)
    if ew.FAILED:
        print("FAIL engine drivers: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine drivers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
