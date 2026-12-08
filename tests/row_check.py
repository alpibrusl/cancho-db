#!/usr/bin/env python3
"""The engine's rows against PostgreSQL (src/row.cho, docs/m3-engine.md D-M3-6, slice M3c).

    PG_E2E_PORT=5532 python3 tests/row_check.py build/rowcheck [TABLES]

For random tables (1 to 8 columns of the engine's types, names of several lengths so that jsonb's key order matters, a primary key of 1 to 3 columns) and random rows (nulls, the limits of 64-bit integers, empty
strings, quotes, backslashes, control characters, text in several scripts, binary bytes), the same rows are put into PostgreSQL 16 and the engine's encoding of them is given to `rowcheck`. Checked, for every row:
the image equals `to_jsonb(row)::text` byte for byte; the plain key equals `jsonb_build_array(<key columns>)::text`; and the rows sorted by their stored keys are in PostgreSQL's order of the key columns
(text with `COLLATE "C"`). Then tables with `json` columns (docs/m3-engine.md 6ec) of random JSON texts (blanks, keys given twice, numbers of every form,
escapes, nesting): the image is again `to_jsonb`'s, which writes each json as `jsonb` does. Also: definitions and rows that are not well formed are refused,
a json column's value that is no JSON, or one the image cannot be made of, among them.
"""
import os
import random
import struct
import subprocess
import sys

EXE = sys.argv[1]
TABLES = int(sys.argv[2]) if len(sys.argv) > 2 else 40
PORT = os.environ.get("PG_E2E_PORT", "5532")
DB = os.environ.get("E2E_DB", "cdb_rowcheck")
FAILED = []
PSQL = ["psql", "-h", "127.0.0.1", "-p", PORT, "-U", "postgres", "-At", "-q", "-v", "ON_ERROR_STOP=1"]


def check(name, ok, detail=""):
    if not ok:
        print("FAIL %s   %s" % (name, str(detail)[:400]))
        FAILED.append(name)


def pg(db, sql):
    r = subprocess.run(PSQL + ["-d", db, "-F", "\t"], input=sql, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("row_check: psql failed: " + r.stderr[:400])
    return [l.split("\t") for l in r.stdout.split("\n") if l]


TYPES = {1: ["bigint"], 5: ["integer"], 6: ["smallint"], 2: ["boolean"], 3: ["text", "varchar"], 4: ["bytea"], 7: ["timestamp"], 8: ["timestamptz"]}
# a time is the microseconds since 2000-01-01 (docs/m3-engine.md 6bp): the first and the last a year from 1 to 9999 has
TIME_LO, TIME_HI = -63082281600000000, 252455615999999999
TEXTS = ["", "a", "ana@example.org", 'say "hi"', "back\\slash", "tab\there", "line\nbreak", "\r\x08\x0c", "\x01\x1f\x7f", "ñandú", "日本語", "🙂 emoji", "{\"json\": [1]}", "'quote'", " ", "a" * 300]


def rand_value(rng, ty, sqltype, key):
    if not key and rng.random() < .15:
        return None
    if ty in (1, 5, 6):
        lim = {"bigint": 63, "integer": 31, "smallint": 15}[sqltype]
        return rng.choice([0, 1, -1, 2 ** lim - 1, -2 ** lim, rng.randrange(-2 ** lim, 2 ** lim), rng.randrange(-1000, 1000)])
    if ty == 2:
        return rng.random() < .5
    if ty in (7, 8):
        return rng.choice([0, 1, -1, TIME_LO, TIME_HI, rng.randrange(TIME_LO, TIME_HI), rng.randrange(-10 ** 15, 10 ** 15) // 1000000 * 1000000, rng.randrange(0, 10 ** 15) // 1000 * 1000])
    if ty == 3:
        if rng.random() < .5:
            return rng.choice(TEXTS)
        return "".join(chr(rng.choice([rng.randrange(1, 128), rng.randrange(0xa0, 0x250), rng.randrange(0x4e00, 0x4e80)])) for _ in range(rng.randrange(0, 12)))
    return bytes(rng.randrange(256) for _ in range(rng.choice([0, 1, 2, 5, 40])))


def enc_def(cols):
    out = struct.pack(">H", len(cols))
    for name, ty, _, pk in cols:
        out += bytes([ty, pk]) + struct.pack(">H", len(name)) + name.encode()
    return out


def enc_row(cols, row):
    out = b""
    for (name, ty, _, pk), v in zip(cols, row):
        if v is None:
            out += b"\x00"
        elif ty in (1, 5, 6, 7, 8):
            out += b"\x01" + struct.pack(">q", v)
        elif ty == 2:
            out += b"\x02" + bytes([1 if v else 0])
        elif ty in (3, 16):
            b = v.encode()
            out += b"\x03" + struct.pack(">H", len(b)) + b
        else:
            out += b"\x04" + struct.pack(">H", len(v)) + v
    return out


def sql_lit(ty, v):
    if v is None:
        return "null"
    if ty in (1, 5, 6):
        return str(v)
    if ty == 2:
        return "true" if v else "false"
    if ty in (7, 8):
        # (days and microseconds apart: an interval of so many microseconds alone is out of PostgreSQL's range)
        return "(%s '2000-01-01 00:00:00%s' + %d * interval '1 day' + %d * interval '1 microsecond')" % (TYPES[ty][0], "+00" if ty == 8 else "", v // 86400000000, v % 86400000000)
    if ty == 3:
        return "convert_from(decode('%s', 'hex'), 'UTF8')" % v.encode().hex()
    if ty == 16:
        return "convert_from(decode('%s', 'hex'), 'UTF8')::json" % v.encode().hex()
    return "decode('%s', 'hex')" % v.hex()


NUMBERS = ["0", "-0", "1e2", "1E+2", "1.50e1", "-1.5e-3", "1e-7", "0.1", "123456789012345678901234567890", "3.14159", "-12", "1.0", "2e0", "0e5", "5E-1",
           "-0.0", "9223372036854775808", "1e20", "0.000001", "12.5e-1"]
STRINGS = ['"a"', '"\\u00e9"', '"\\ud834\\udd1e"', '"\\/"', '"\\n\\t\\b\\f\\r"', '"\u00e9\u65e5"', '""', '"q\\"x"', '"\\u001F"', '"back\\\\slash"']
KEYS = ['"a"', '"b"', '"aa"', '"ab"', '""', '"z"', '"\\u0061"', '"long_key"']


def rand_json(rng, depth=0):
    """A JSON text PostgreSQL takes as json, with blanks of every kind between its tokens."""
    def bl():
        return "".join(rng.choice([" ", "", "", "\t", "\n", "\r"]) for _ in range(rng.randrange(0, 3)))
    r = rng.random()
    if depth < 4 and r < 0.25:
        return "[" + bl() + ("," + bl()).join(rand_json(rng, depth + 1) for _ in range(rng.randrange(0, 4))) + bl() + "]"
    if depth < 4 and r < 0.5:
        members = [rng.choice(KEYS) + bl() + ":" + bl() + rand_json(rng, depth + 1) for _ in range(rng.randrange(0, 5))]
        return "{" + bl() + ("," + bl()).join(members) + bl() + "}"
    if r < 0.7:
        return rng.choice(NUMBERS)
    if r < 0.9:
        return rng.choice(STRINGS)
    return rng.choice(["true", "false", "null"])


def json_tables(rng, first, count):
    """Tables of a bigint key, one to three json columns and a text: each row's image is to_jsonb's."""
    total = 0
    for t in range(first, first + count):
        cols = [["id", 1, "bigint", 1]] + [[nm, 16, "json", 0] for nm in rng.sample(["j", "body", "meta", "jj", "a"], rng.randrange(1, 4))] + [["n", 3, "text", 0]]
        rows = []
        for i in range(rng.choice([20, 40, 80])):
            rows.append([i] + [None if rng.random() < .1 else rng.choice(["", " "]) + rand_json(rng) + rng.choice(["", "  "]) for _ in cols[1:-1]] + [rand_value(rng, 3, "text", False)])
        ddl = "create table t%d (%s, primary key (id));\n" % (t, ", ".join('"%s" %s' % (c[0], c[2]) for c in cols))
        ins = "".join("insert into t%d values (%s);\n" % (t, ", ".join(sql_lit(c[1], v) for c, v in zip(cols, row))) for row in rows)
        q = "select encode(convert_to(to_jsonb(x)::text, 'UTF8'), 'hex') from t%d x order by id;\n" % t
        want = pg(DB, ddl + ins + q)
        got = [g.split(" ") for g in engine([(enc_def(cols), enc_row(cols, row)) for row in rows])]
        bad = [g for g in got if len(g) != 3]
        check("json table %d: every row is taken" % t, not bad, bad[:1])
        if bad:
            continue
        total += len(rows)
        diff = [(bytes.fromhex(g[0]), bytes.fromhex(w[0])) for g, w in zip(got, want) if g[0] != w[0]]
        check("json table %d (%d json columns, %d rows): the images are to_jsonb's" % (t, len(cols) - 2, len(rows)), not diff and len(got) == len(want), diff[:1])
    return total


def engine(pairs):
    r = subprocess.run([EXE], input="".join("%s %s\n" % (d.hex(), w.hex()) for d, w in pairs), capture_output=True, text=True)
    return r.stdout.split("\n")[:len(pairs)]


def main():
    subprocess.run(PSQL + ["-d", "postgres", "-c", "drop database if exists %s" % DB], capture_output=True)
    r = subprocess.run(PSQL + ["-d", "postgres", "-c", "create database %s encoding 'UTF8' template template0" % DB], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("row_check: " + r.stderr)
    # (a moment is written in the session's zone: the engine's is UTC, 6bp)
    subprocess.run(PSQL + ["-d", "postgres", "-c", "alter database %s set timezone to 'UTC'" % DB], capture_output=True, text=True)
    rng = random.Random(5)
    rows_total = 0
    for t in range(TABLES):
        n = rng.randrange(1, 9)
        names = set()
        while len(names) < n:
            names.add(rng.choice(["a", "b", "id", "ab", "ba", "z", "aa", "name", "email", "c1", "c10", "c2", "_x", "total_amount", "n"]) + rng.choice(["", "", "_2", "x"]))
        names = list(names)
        rng.shuffle(names)
        cols = []
        for nm in names:
            ty = rng.choice([1, 5, 6, 2, 3, 3, 4, 7, 8])
            cols.append([nm, ty, rng.choice(TYPES[ty]), 0])
        kcount = rng.randrange(1, min(3, n) + 1)
        for place, i in enumerate(rng.sample(range(n), kcount)):
            cols[i][3] = place + 1
        keycols = [c for c in sorted(cols, key=lambda c: c[3]) if c[3] > 0]
        rows, seen = [], set()
        for _ in range(rng.choice([5, 30, 80])):
            row = [rand_value(rng, c[1], c[2], c[3] > 0) for c in cols]
            k = tuple(repr(row[cols.index(c)]) for c in keycols)
            if k in seen:
                continue
            seen.add(k)
            rows.append(row)
        ddl = "create table t%d (%s, primary key (%s));\n" % (t, ", ".join('"%s" %s' % (c[0], c[2]) for c in cols), ", ".join('"%s"' % c[0] for c in keycols))
        ins = "".join("insert into t%d values (%s);\n" % (t, ", ".join(sql_lit(c[1], v) for c, v in zip(cols, row))) for row in rows)
        order = ", ".join('"%s"%s' % (c[0], ' collate "C"' if c[1] == 3 else "") for c in keycols)
        q = "select encode(convert_to(to_jsonb(x)::text, 'UTF8'), 'hex'), encode(convert_to(jsonb_build_array(%s)::text, 'UTF8'), 'hex') from t%d x order by %s;\n" % (", ".join('x."%s"' % c[0] for c in keycols), t, order)
        want = pg(DB, ddl + ins + q)
        d = enc_def(cols)
        got = engine([(d, enc_row(cols, row)) for row in rows])
        got = [g.split(" ") for g in got]
        bad = [g for g in got if len(g) != 3]
        check("table %d: every row is taken" % t, not bad, bad[:1])
        if bad:
            continue
        got.sort(key=lambda g: bytes.fromhex(g[2]))
        rows_total += len(rows)
        diff = [(bytes.fromhex(g[0]), bytes.fromhex(w[0])) for g, w in zip(got, want) if g[0] != w[0]]
        check("table %d (%d columns, %d rows): the images are to_jsonb's, in PostgreSQL's key order when sorted by the stored key" % (t, n, len(rows)), not diff and len(got) == len(want), diff[:1])
        diff = [(bytes.fromhex(g[1]), bytes.fromhex(w[1])) for g, w in zip(got, want) if g[1] != w[1]]
        check("table %d: the plain keys are jsonb_build_array's" % t, not diff, diff[:1])

    jrows = json_tables(random.Random(6), TABLES, max(4, TABLES // 4))

    # not well formed
    good_def = enc_def([["id", 1, "bigint", 1], ["v", 3, "text", 0]])
    good_row = enc_row([["id", 1, "bigint", 1], ["v", 3, "text", 0]], [7, "x"])
    cases = [
        ("a definition with no columns", struct.pack(">H", 0), good_row, "bad def"),
        ("a definition with a type 9", good_def.replace(b"\x01\x01\x00\x02id", b"\x09\x01\x00\x02id"), good_row, "bad def"),
        ("a time after the year 9999", enc_def([["id", 7, "timestamp", 1]]), b"\x01" + struct.pack(">q", TIME_HI + 1), "bad row"),
        ("a time before the year 1", enc_def([["id", 8, "timestamptz", 1]]), b"\x01" + struct.pack(">q", TIME_LO - 1), "bad row"),
        ("a smallint column holding 32768", enc_def([["id", 6, "", 1]]), b"\x01" + struct.pack(">q", 32768), "bad row"),
        ("an integer column holding -2147483649", enc_def([["id", 5, "", 1]]), b"\x01" + struct.pack(">q", -2147483649), "bad row"),
        ("a definition with an empty name", struct.pack(">H", 1) + b"\x01\x01\x00\x00", good_row, "bad def"),
        ("a definition with bytes over", good_def + b"\x00", good_row, "bad def"),
        ("a definition whose key places are 1 and 1", enc_def([["a", 1, "", 1], ["b", 1, "", 1]]), good_row, "bad def"),
        ("a definition whose key places are 2 alone", enc_def([["a", 1, "", 2], ["b", 1, "", 0]]), good_row, "bad def"),
        ("a definition cut short", good_def[:-1], good_row, "bad def"),
        ("a row with a value missing", good_def, good_row[:9], "bad row"),
        ("a row with bytes over", good_def, good_row + b"\x00", "bad row"),
        ("a row with text where the integer is", good_def, b"\x03\x00\x01a" + good_row[9:], "bad row"),
        ("a row with a null key", good_def, b"\x00" + good_row[9:], "bad row"),
        ("a row with a boolean of 2", enc_def([["id", 1, "", 1], ["b", 2, "", 0]]), b"\x01" + bytes(8) + b"\x02\x02", "bad row"),
        ("a row whose text runs past the end", good_def, good_row[:9] + b"\x03\x00\x09x", "bad row"),
        ("a json column holding no JSON", enc_def([["id", 1, "", 1], ["j", 16, "", 0]]), enc_row([["id", 1, "", 1], ["j", 16, "", 0]], [1, "{nope"]), "bad row"),
        ("a json column holding a \\u0000", enc_def([["id", 1, "", 1], ["j", 16, "", 0]]), enc_row([["id", 1, "", 1], ["j", 16, "", 0]], [1, '"\\u0000"']), "bad row"),
        ("a json column of the key", enc_def([["j", 16, "", 1]]), enc_row([["j", 16, "", 1]], ["1"]), "bad def"),
    ]
    out = engine([(d, r) for _, d, r, _ in cases])
    for (name, _, _, want), got in zip(cases, out):
        check("%s is refused (%s)" % (name, want), got == want, got)
    subprocess.run(PSQL + ["-d", "postgres", "-c", "drop database if exists %s" % DB], capture_output=True)
    print("row_check: %d tables, %d rows; %d tables of json columns, %d rows; %d failures" % (TABLES, rows_total, max(4, TABLES // 4), jrows, len(FAILED)))
    return 1 if FAILED else 0


sys.exit(main())
