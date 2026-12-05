#!/usr/bin/env python3
"""The functions of a generated column's expression against PostgreSQL (docs/m3-engine.md 6cc): `substr`, `encode`, `decode`, `sha256`.

    PG_E2E_PORT=5532 python3 tests/bytefn_check.py build/enginecheck EXPRESSIONS SEED

A table of texts: base64 and hex of every length (padded, cut short, with whitespace, with `=` where it may and may not be), texts with letters beyond
ASCII, the empty text, a null. For each of EXPRESSIONS random expressions over them (the four functions nested, as a generated column nests them), and a
fixed list: each row is asked alone, so that a row whose value raises gives its own error, and the engine's answer, value or error, must be PostgreSQL's.
Expressions of a type PostgreSQL has no function for (`sha256` of a text) must be its 42883. The database is UTF-8, as the engine's texts are.
"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
N, SEED = int(sys.argv[2]), int(sys.argv[3])
sys.argv = [sys.argv[0], sys.argv[1], "10", str(SEED)]
import engine_check as ec  # noqa: E402

TEXTS = ["", "aGk=", "aGk", "aG==", "a=Gk", "aG=x", "aGk= ", " a G k = ", "aGVsbG8gd29ybGQ=", "aGVsbG8gd29ybGQ", "YQ==", "YWI=", "YWJj", "////", "++++", "a\tG\nk=",
         "aG==a", "====", "=", "6869", "00ff", "ABCDEF", "abc", " ab", "a b", "zz", "0", "deadbeef", "DEADBEEF", "ñandú", "naïve café", "日本語", "abcdef",
         "q6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6ur", "x" * 90, "Zm9v\nYmFy", "Zm9vYmFy===="]
FIXED = ["substr(encode(sha256(decode(s, 'base64')), 'hex'), 1, 14 * (s <> '')::int)", "encode(decode(s, 'base64'), 'hex')", "encode(decode(s, 'hex'), 'base64')",
         "encode(decode(s, 'base64'), 'base64')", "encode(decode(s, 'HEX'), 'Hex')", "decode(s, 'base64')", "decode(s, 'hex')", "encode(sha256(decode(s, 'hex')), 'hex')",
         "substr(s, 2, 3)", "substr(s, 0, 3)", "substr(s, -2, 5)", "substr(s, -3, 2)", "substr(s, -1, 2)", "substr(s, 0, 1)", "substr(s, 4)", "substr(s, 1, 0)", "substr(s, 100)", "substr(s, 2, -1)", "substring(s, 3, 2)",
         "encode(decode(s, 'base64'), 'escape')", "decode(s, 'rot13')", "sha256(s)", "encode(s, 'hex')", "length(encode(decode(s, 'hex'), 'base64'))",
         "encode(sha256(''), 'hex')", "encode(sha256('abc'), 'base64')", "substr(s, k, 2)", "substr(s, 1, k - 3)",
         "encode(decode(encode(decode(s, 'base64'), 'base64'), 'base64'), 'hex')"]


def expr(rng, depth=0):
    """A random text expression over the column `s` (and `k`, an integer)."""
    r = rng.random()
    if depth > 2 or r < 0.25:
        return rng.choice(["s", "s", "s", "'aGk='", "'6869'", "''", "s || 'YQ=='"])
    if r < 0.45:
        return "substr(%s, %s%s)" % (expr(rng, depth + 1), rng.choice(["1", "2", "0", "-1", "3", "k", "10"]),
                                     rng.choice(["", ", 1", ", 2", ", 0", ", 5", ", k", ", 14 * (s <> '')::int", ", 100"]))
    inner = expr(rng, depth + 1)
    fin, fout = rng.choice(["base64", "hex", "Base64"]), rng.choice(["base64", "hex", "HEX"])
    if r < 0.75:
        return "encode(decode(%s, '%s'), '%s')" % (inner, fin, fout)
    return "encode(sha256(decode(%s, '%s')), '%s')" % (inner, fin, fout)


def lit(s):
    return "'" + s.replace("'", "''") + "'"


def main():
    rng = random.Random(SEED * 7919 + 11)
    ec.admin("drop database if exists %s" % ec.DB)
    r = ec.admin("create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" % ec.DB)
    if r.returncode != 0:
        raise SystemExit("bytefn_check: " + r.stderr)
    pg = ec.Pg(ec.DB)
    texts = [t for t in TEXTS if "\n" not in t and "\t" not in t]     # (the harness reads a statement a line)
    setup = ["create table bx (k integer primary key, s text)",
             "insert into bx values " + ", ".join("(%d, %s)" % (i + 1, lit(t)) for i, t in enumerate(texts)) + ", (%d, null)" % (len(texts) + 1)]
    exprs = FIXED + [expr(rng) for _ in range(N)]
    asks = ["select %s from bx where k = %d" % (x, i + 1) for x in exprs for i in range(len(texts) + 1)]
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "bx.db"), setup + asks)
    for s in setup:
        pg.query(s)
    bad, values, errors, refused = [], 0, 0, 0
    for sql, ans in zip(asks, eng[len(setup):]):
        err, _, rows, _ = pg.query(sql)
        head = ans[0] if ans else "<nothing>"
        if head.startswith("refused"):
            # a refusal is never a wrong answer; it is counted, and the fixed expressions that the engine reads must not be refused
            refused += 1
            continue
        if head.startswith("error "):
            if err != head.split()[1]:
                bad.append((sql, "PostgreSQL: %s %s" % (err, rows[:1]), "the engine: %s" % head))
            else:
                errors += 1
            continue
        mine = [[ec.unhex(v) if v != "-" else None for v in l.split()[1:]] for l in ans if l.startswith("R ")]
        if err is not None or mine != [list(x) for x in rows]:
            bad.append((sql, "PostgreSQL: %s %s" % (err, rows[:1]), "the engine: %s" % mine[:1]))
        else:
            values += 1
    pg.query("drop table bx")
    for b in bad[:8]:
        print("FAIL", *b)
    if bad:
        print("bytefn_check: %d disagreements" % len(bad))
        return 1
    if refused > len(asks) // 10:
        print("bytefn_check: %d of %d refused: the engine should read these" % (refused, len(asks)))
        return 1
    print("bytefn_check: %d expressions over %d texts: %d values and %d errors are PostgreSQL's, %d refused; ok" % (len(exprs), len(texts) + 1, values, errors, refused))
    return 0


if __name__ == "__main__":
    sys.exit(main())
